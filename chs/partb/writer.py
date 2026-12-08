"""Part B: turn the triage facts and the investigators' findings into draft work orders and a summary.

An investigator (investigate.py) writes the words of a finding: cause, confidence, owner, steps.
check() is the fact-check it must pass to be accepted: a meter, unit, gateway, rule code or number
that is not in the group's facts or the investigator's tool results, or evidence that does not
exist, is rejected. A group with no accepted finding gets a plain template draft from the rule
table. Money is never taken from the AI.
"""
import datetime as dt
import json
import re

from chs.partb import triage as triage_mod
from chs.partb.triage import RULES

OWNERS = ["site_team", "developer", "plant_operator"]
URGENCY = ["routine", "this_week", "today"]

STR = {"type": "string"}
FINDING = {"type": "object", "additionalProperties": False,
           "required": ["cause", "confidence", "evidence_ids", "owner", "urgency", "title", "what_to_check", "why_it_matters"],
           "properties": {"cause": STR, "confidence": {"type": "string", "enum": ["high", "medium", "low", "cannot_tell"]},
                          "evidence_ids": {"type": "array", "items": STR},
                          "owner": {"type": "string", "enum": OWNERS},
                          "urgency": {"type": "string", "enum": URGENCY},
                          "title": STR, "what_to_check": {"type": "array", "items": STR}, "why_it_matters": STR}}

ID = re.compile(r"\b(?:MTR-[A-Z0-9]+|GW-[A-Z0-9]+|BLK-[A-Z]|[A-E]-R?\d{2,4})\b")
RULE_CODE = re.compile(r"\b[RTEFU][1-5]\b")
NUM = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")


def _num(n: str) -> str:
    n = n.replace(",", "")
    return n.rstrip("0").rstrip(".") if "." in n else n


def tokens(text: str) -> set[str]:
    return set(ID.findall(text)) | set(RULE_CODE.findall(text)) | {_num(n) for n in NUM.findall(text)}


def facts(g: dict) -> dict:
    """What the AI sees for one group: everything it may cite, nothing else."""
    m = g["money"]
    return {"group_id": g["group_id"], "building": f"{g['building_name']} ({g['building_id']})", "rule": g["rule"],
            "rule_means": g["rule_plain"], "usual_cause_per_rule_table": g["usual_cause"],
            "standard_checks": RULES[g["rule"]]["checks"], "severity": g["severity"],
            "owner_suggested_by_rule_table": g["owner_suggested"],
            "money": {"direction": m["direction"], "per_night_aed": m["per_night_aed"], "so_far_aed": m["so_far_aed"],
                      "note": m["note"]},
            "evidence": g["evidence"],
            "meters": [{k: x[k] for k in ("meter_id", "unit", "floor", "gateway_id", "unit_type", "installed", "rules",
                                          "nights_in_a_row", "first_flagged_night")} for x in g["meters"]]}


def check(draft: dict, g: dict, seen: str = "") -> list[str]:
    """Problems with one AI draft; an empty list means it may be used. `seen` is tool output it may also cite."""
    problems = []
    ev_ids = {e["id"] for e in g["evidence"]}
    if bad := set(draft["evidence_ids"]) - ev_ids:
        problems.append(f"cites evidence that does not exist: {sorted(bad)}")
    if draft["confidence"] != "cannot_tell" and not draft["evidence_ids"]:
        problems.append("claims a cause without citing evidence")
    if not draft["title"].strip() or not draft["cause"].strip() or not draft["what_to_check"]:
        problems.append("empty title, cause or steps")
    allowed = tokens(json.dumps(facts(g), ensure_ascii=False) + " " + seen) | {"0", "1", "2"}
    text = " ".join([draft["title"], draft["cause"], draft["why_it_matters"], *draft["what_to_check"]])
    if bad := tokens(text) - allowed:
        problems.append(f"mentions things not in this group's facts: {sorted(bad)}")
    return problems


def urgency_floor(g: dict) -> str:
    """Code-decided minimum urgency, so a large loss can never be filed as routine."""
    m = g["money"]
    if m["per_night_aed"] >= 50 or m["so_far_aed"] >= 500 or (g["callout"] and m["direction"] == "no_bill_effect"):
        return "today"
    if m["so_far_aed"] > 0 or g["severity"] == "High":
        return "this_week"
    return "routine"


def where(g: dict) -> str:
    ms = g["meters"]
    units = [m["unit"] for m in ms]
    floors = sorted({m["floor"] for m in ms})
    gws = sorted({m["gateway_id"] for m in ms})
    u = ", ".join(units[:8]) + (f" and {len(units) - 8} more" if len(units) > 8 else "")
    f = f"floor {floors[0]}" if len(floors) == 1 else f"floors {floors[0]} to {floors[-1]}"
    return f"{g['building_name']} ({g['building_id']}), {len(ms)} meter(s): {u}; {f}; gateway {', '.join(gws)}"


def money_line(g: dict) -> str:
    m = g["money"]
    if m["direction"] in ("under", "over", "held", "mixed"):
        kind = {"under": "under-billing", "over": "over-billing", "held": "bill to hold", "mixed": "mixed"}[m["direction"]]
        s = (f"AED {m['per_night_aed']:,.2f} per night at risk ({kind}); AED {m['so_far_aed']:,.2f} so far"
             f"{' (extrapolated past the 14-night history)' if m['extrapolated'] else ''}; "
             f"confidence in the amount: {m['confidence']}. {m['note']}")
    else:
        s = m["note"]
    if m["wrong_credit_if_billed_raw_aed"]:
        s += f" If billed as read, the negative reading would wrongly credit AED {m['wrong_credit_if_billed_raw_aed']:,.2f}."
    return s


def template(g: dict) -> dict:
    n = len(g["meters"])
    return {"cause": f"Usual cause for this rule: {g['usual_cause']}. Not assessed by AI.", "confidence": "cannot_tell",
            "evidence_ids": [], "owner": g["owner_suggested"], "urgency": urgency_floor(g),
            "title": f"{g['rule_plain']}: {n} meter{'s' if n > 1 else ''} in {g['building_name']}",
            "what_to_check": RULES[g["rule"]]["checks"], "why_it_matters": f"{g['rule_plain']}. {g['money']['note']}"}


def draft(tri: dict, found: dict) -> dict:
    """Work orders for every group: the accepted finding where there is one, the template otherwise.

    Args:
        tri: triage.triage() output.
        found: investigate.run() output: {"ai": ..., "findings": {group_id: finding record}}.

    Returns:
        {"night", "generated_at", "ai", "work_orders"}; every work order has status "draft".
    """
    wos = []
    for g in tri["groups"]:
        f = found["findings"].get(g["group_id"]) or {}
        d, how, why = f.get("draft"), "ai", None
        if not d:
            d, how, why = template(g), "template", "; ".join(f.get("errors") or ["not investigated"])
        urgency = max(d["urgency"], urgency_floor(g), key=URGENCY.index)
        evidence = g["evidence"] + f.get("evidence", [])
        ev = {e["id"]: e["text"] for e in evidence}
        wos.append({"wo_id": f"WO-{tri['night']}-{g['group_id']}", "group_id": g["group_id"], "to": d["owner"],
                    "urgency": urgency, "title": d["title"], "where": where(g), "what_to_check": d["what_to_check"],
                    "why": d["why_it_matters"], "money": money_line(g), "cause": d["cause"],
                    "confidence": d["confidence"], "evidence": [ev[i] for i in d["evidence_ids"]],
                    "all_evidence": [e["text"] for e in evidence],
                    "meters": [m["meter_id"] for m in g["meters"]], "aed": g["money"],
                    "drafted_by": how, "template_reason": why, "status": "draft", "review": None})
    return {"night": tri["night"], "generated_at": dt.datetime.now().isoformat(timespec="seconds"), "ai": found["ai"],
            "work_orders": wos}


def summary_md(tri: dict, out: dict) -> str:
    t, wos = tri["totals"], out["work_orders"]
    n_ai = sum(w["drafted_by"] == "ai" for w in wos)
    held_credit = sum(g["money"]["wrong_credit_if_billed_raw_aed"] for g in tri["groups"])
    ai = out["ai"]
    lines = [f"# Morning triage: night of {tri['night']}", "",
             f"{tri['flags']} flags on {tri['meters']} meters, in {len(tri['groups'])} groups. "
             f"Drafts: {n_ai} written by AI, {len(wos) - n_ai} from the rule-table template. "
             f"Nothing has been sent: every work order waits for review (`chs review`).", "",
             f"AI: mode {ai['mode']}, model {ai['model']}"
             + (f", error: {ai['error']}" if ai["error"] else "")
             + (f", est. cost USD {ai['est_cost_usd']}" if ai["est_cost_usd"] is not None else "")
             + f", {ai['seconds']} s.", "",
             f"## Money at risk (worked out by code, tariff AED {tri['tariff_aed_per_kwh']}/kWh)", "",
             "| | AED so far |", "|---|---:|",
             f"| Under-billing (lost unless billed on an estimate) | {t['under_so_far_aed']:,.2f} |",
             f"| Over-billing (credit and dispute risk) | {t['over_so_far_aed']:,.2f} |",
             f"| Bills to hold (running total went backwards) | {t['held_so_far_aed']:,.2f} |",
             f"| **Total at risk** | **{t['so_far_aed']:,.2f}** |",
             f"| **Per night, if nothing is fixed** | **{t['per_night_aed']:,.2f}** |", "",
             f"Separately, billing the backwards readings as read would issue AED {held_credit:,.2f} of wrong credits: hold those bills.", "",
             "## Groups, largest money first", "",
             "| WO | Building | Rule | Meters | To | Urgency | Cause (confidence) | AED/night | AED so far |",
             "|---|---|---|---:|---|---|---|---:|---:|"]
    for g, w in zip(tri["groups"], wos):
        lines.append(f"| {g['group_id']} | {g['building_id']} | {g['rule']} | {len(g['meters'])} | {w['to']} | {w['urgency']} | "
                     f"{w['cause'][:90]} ({w['confidence']}) | {g['money']['per_night_aed']:,.2f} | {g['money']['so_far_aed']:,.2f} |")
    lines += ["", "## Draft work orders", ""]
    for w in wos:
        lines += [f"### {w['wo_id']}: {w['title']}", "",
                  f"**To:** {w['to']}  **Urgency:** {w['urgency']}  **Drafted by:** {w['drafted_by']}"
                  + (f" (why not AI: {w['template_reason']})" if w["template_reason"] else ""), "",
                  f"**Where:** {w['where']}", "",
                  f"**Likely cause:** {w['cause']} (confidence: {w['confidence']})", "",
                  "**Evidence:**", *[f"- {e}" for e in (w["evidence"] or w["all_evidence"])], "",
                  "**What to check:**", *[f"{i}. {s}" for i, s in enumerate(w["what_to_check"], 1)], "",
                  f"**Why it matters:** {w['why']}", "", f"**Money:** {w['money']}", ""]
    lines += ["## How the money is worked out", "", triage_mod.__doc__.split("\n\n", 1)[1].strip(), ""]
    return "\n".join(lines)
