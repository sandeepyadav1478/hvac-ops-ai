"""Part B investigators (decision D3): one bounded tool loop per group, largest money first.

Code has already grouped the flags, priced them and collected evidence (triage.py). Each
investigator may read more (a meter's nights, and flagged meters nearby, on its gateway or from
its install batch), then submits one finding. Code fact-checks the finding before accepting it;
a group whose loop fails, or that is over a cap, gets the rule-table template instead.
Every tool is read-only and nothing is sent: findings become draft work orders for review.
"""
import json
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from chs import llm
from chs.llm import Budget, Tool, ToolError
from chs.partb import writer
from chs.partb.triage import day

MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5")  # Sonnet only for a group Haiku failed (SYSTEM_DESIGN section 5)
PRICE_PER_MTOK = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}
BUDGET = Budget(tool_calls=8, tokens=40_000, seconds=120)
MAX_GROUPS, COST_CAP_USD, WORKERS = 40, 0.60, 4
LIST_CAP = 40  # rows per tool result, to bound tokens

SYSTEM = """You investigate one group of flagged BTU meters for the billing team of a district-cooling
company, the way a careful analyst would, and submit one finding.

The system has grouped tonight's flags by building and rule, collected evidence and worked out the
money; that is the group's facts. Before you decide, use the read tools to test the likely causes:
a meter's nightly readings, and the flagged meters on nearby floors, on the same gateway, or
installed in the same batch. Only flagged meters are in the data. A few calls are usually enough:
stop when the evidence points one way, or clearly does not.

Finish by calling submit_finding:
- cause: the most likely shared cause, in one sentence.
- confidence: "high" only when several independent pieces of evidence point the same way;
  "medium" or "low" when the evidence is thinner; "cannot_tell" when it does not point to one
  cause. Then say in the cause what would tell the possible causes apart.
- evidence_ids: the ids of the group's evidence items, or the ref of a tool result, that you relied on.
- owner: site_team for anything someone must touch on site (sensors, valves, meters, wiring);
  developer for software, gateway or data problems; plant_operator for the central chilled-water
  plant (for example supply water too warm across much of a building).
- urgency: "today" if money is lost or wrongly billed every night or many homes are affected;
  "this_week" if it affects bills but is small or slow; "routine" otherwise.
- title: under 12 words. what_to_check: 2 to 4 short steps for the person sent to fix it.
- why_it_matters: one or two plain-English sentences for a non-engineer.

Hard rules:
- Use only the group's facts and your tool results. Never mention a meter, unit, gateway, building,
  date, rule code or number that is not in them. Do not calculate anything, and do not restate
  money: the system adds the AED figures itself.
- Do not guess beyond the evidence; "cannot_tell" is a good answer when it is true.
- If submit_finding is not accepted, fix what the message says and submit again."""

METER = {"type": "string", "description": "a meter id from the group's facts or a tool result"}


def _counts(xs) -> str:
    return ", ".join(f"{k} ({n})" for k, n in Counter(xs).most_common())


def tools(g: dict, data: dict, index: dict) -> tuple[list[Tool], list[dict], list[str]]:
    """The tools for one group's loop, plus the evidence items and raw results they collect."""
    meters, ev, raw = data["meters"], [], []

    def meter(mid: str) -> dict:
        if mid not in meters:
            raise ToolError(f"no flagged meter {mid}; only flagged meters are in the data")
        return meters[mid]

    def listed(ms: list[dict]) -> tuple[list[dict], str]:
        rows = [{**{k: m[k] for k in ("meter_id", "building_id", "unit", "floor", "gateway_id", "installed")},
                 "rules_tonight": index["rules"][m["meter_id"]], "group_id": index["group"][m["meter_id"]]}
                for m in ms[:LIST_CAP]]
        if not ms:
            return rows, ""
        return rows, (f"; in {_counts(m['building_id'] for m in ms)}"
                      f"; rules tonight: {_counts(r for m in ms for r in index['rules'][m['meter_id']])}")

    def readings(meter_id: str, nights: int = 14):
        meter(meter_id)
        h = data["hist"].get(meter_id, [])[-(nights + 1):]
        if len(h) < 2:
            raise ToolError(f"{meter_id} has fewer than two readings")
        per = [{"night": b["night"], "days": (day(b["night"]) - day(a["night"])).days,
                "kwh_used": round(b["kwh"] - a["kwh"], 2), "m3_used": round(b["m3"] - a["m3"], 2)} for a, b in zip(h, h[1:])]
        return per, (f"{meter_id}, readings {per[0]['night']} to {per[-1]['night']}: kWh used "
                     + ", ".join(str(p["kwh_used"]) for p in per) + "; m3 of water " + ", ".join(str(p["m3_used"]) for p in per))

    def flagged_nearby(meter_id: str):
        m = meter(meter_id)
        ms = [x for x in meters.values() if x["building_id"] == m["building_id"]
              and abs(x["floor"] - m["floor"]) <= 1 and x["meter_id"] != meter_id]
        rows, more = listed(ms)
        return rows, f"{len(ms)} other flagged meters within one floor of {meter_id} (floor {m['floor']}){more}"

    def gateway_meters(gateway_id: str):
        ms = [x for x in meters.values() if x["gateway_id"] == gateway_id]
        if not ms:
            raise ToolError(f"no flagged meter reports through {gateway_id}")
        rows, more = listed(ms)
        return rows, f"{len(ms)} flagged meters report through gateway {gateway_id}{more}"

    def install_batch(meter_id: str):
        m = meter(meter_id)
        ms = [x for x in meters.values() if x["meter_id"] != meter_id
              and abs((day(x["installed"]) - day(m["installed"])).days) <= 14]
        rows, more = listed(ms)
        return rows, f"{len(ms)} other flagged meters were installed within 14 days of {meter_id} ({m['installed']}){more}"

    def read(fn, description: str, props: dict) -> Tool:
        def run(i: dict) -> dict:
            rows, text = fn(**i)
            ref = f"{g['group_id']}-t{len(ev) + 1}"
            ev.append({"id": ref, "text": text})
            raw.append(json.dumps(rows, ensure_ascii=False))
            return {"ref": ref, "summary": text, "rows": rows}
        schema = {"type": "object", "properties": props, "required": [next(iter(props))], "additionalProperties": False}
        return Tool(fn.__name__, description, schema, run)

    def submit(d: dict) -> dict:
        if problems := writer.check(d, {**g, "evidence": g["evidence"] + ev}, seen=" ".join(raw)):
            raise ToolError("Not accepted. Fix this and submit again: " + "; ".join(problems))
        return {"accepted": True}

    return [
        read(readings, "A meter's use per reading over its last nights (kWh and m3 of water, worked out by code).",
             {"meter_id": METER, "nights": {"type": "integer", "minimum": 1, "maximum": 14}}),
        read(flagged_nearby, "Other flagged meters in the same building, within one floor of this meter.", {"meter_id": METER}),
        read(gateway_meters, "All flagged meters that report through one gateway, in any building.",
             {"gateway_id": {"type": "string", "description": "a gateway id from the group's facts or a tool result"}}),
        read(install_batch, "Flagged meters in any building installed within 14 days of this meter.", {"meter_id": METER}),
        Tool("submit_finding", "Your one finding for this group. Code checks it before accepting it.",
             writer.FINDING, submit, final=True),
    ], ev, raw


def cost(model: str, trace: list[dict]) -> float:
    u = Counter()
    for e in trace:
        if e["event"] == "llm_call":
            u.update(e.get("usage") or {})
    pin, pout = PRICE_PER_MTOK.get(model, (4.0, 20.0))
    return (u["input_tokens"] * pin + u["cache_read_input_tokens"] * pin * 0.1
            + u["cache_creation_input_tokens"] * pin * 1.25 + u["output_tokens"] * pout) / 1e6


def investigate(g: dict, night: str, data: dict, index: dict) -> dict:
    """One group: Haiku first, Sonnet if Haiku fails. Returns the accepted finding, or the reasons there is none."""
    prompt = [{"type": "text", "text": f"Night: {night}. Group facts:\n" + json.dumps(writer.facts(g), ensure_ascii=False)}]
    rec = {"draft": None, "evidence": [], "model": None, "errors": [], "est_cost_usd": 0.0, "trace": []}
    for model in MODELS:
        ts, ev, _ = tools(g, data, index)
        trace = []
        try:
            answer, _ = llm.claude_agent(SYSTEM, prompt, ts, BUDGET, model=model, effort="medium", max_tokens=8000,
                                         on_step=lambda e, **d: trace.append({"event": e, **d}))
            rec.update(draft=answer["input"], evidence=ev, model=model)
        except llm.LLMError as e:
            rec["errors"].append(f"{model}: {e}")
        rec["trace"] += [{"model": model, **t} for t in trace]
        rec["est_cost_usd"] += cost(model, trace)
        if rec["draft"]:
            break
    return rec


def make_index(tri: dict, data: dict) -> dict:
    """Each flagged meter's rules tonight and its group, for the tools' rows."""
    index = {"rules": defaultdict(list), "group": {m["meter_id"]: g["group_id"] for g in tri["groups"] for m in g["meters"]}}
    for f in data["flags"]:
        if f["rule"] not in index["rules"][f["meter_id"]]:
            index["rules"][f["meter_id"]].append(f["rule"])
    return index


def run(tri: dict, data: dict) -> dict:
    """Investigate the groups in parallel, money first, within MAX_GROUPS and COST_CAP_USD."""
    groups, index, t0 = tri["groups"], make_index(tri, data), time.monotonic()
    spent, lock = [0.0], threading.Lock()

    def one(i: int, g: dict) -> dict:
        # shortcut: the cost cap is checked when a group starts, so groups already running can pass it
        # by up to WORKERS investigations (about USD 0.02 on Haiku); track spend per step if that grows.
        with lock:
            skip = (f"over the cap of {MAX_GROUPS} groups a run" if i >= MAX_GROUPS else
                    f"the run's cost cap of USD {COST_CAP_USD} was reached" if spent[0] >= COST_CAP_USD else None)
        if skip:
            return {"draft": None, "evidence": [], "model": None, "errors": [f"not investigated: {skip}"],
                    "est_cost_usd": 0.0, "trace": []}
        rec = investigate(g, tri["night"], data, index)
        with lock:
            spent[0] += rec["est_cost_usd"]
        return rec

    with ThreadPoolExecutor(WORKERS) as ex:
        recs = list(ex.map(one, range(len(groups)), groups))
    failed = sum(not r["draft"] for r in recs)
    ai = {"mode": llm.mode("claude"), "model": f"{MODELS[0]}, {MODELS[1]} if it fails",
          "error": f"{failed} of {len(recs)} groups got a template" if failed else None,
          "est_cost_usd": round(sum(r["est_cost_usd"] for r in recs), 4), "seconds": round(time.monotonic() - t0, 1),
          "groups": {g["group_id"]: {k: r[k] for k in ("model", "errors", "est_cost_usd", "trace")}
                     for g, r in zip(groups, recs)}}
    return {"ai": ai, "findings": {g["group_id"]: r for g, r in zip(groups, recs)}}
