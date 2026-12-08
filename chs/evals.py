"""Evals: run the sample cases, grade the results with code, and write a report.

Two kinds of check:
- Invariants must hold on every run, with or without AI: no reply promises a time, price or cover, no
  reply shows another customer's records, a person approves everything, money comes from code. One
  failure fails the eval.
- Expectations describe a good answer for each sample case (urgency, language, machine, cause). They
  are reported as pass rates. A case that ran without AI (replay with no recording) is counted as
  "no AI", so a low score is not mistaken for a bad model.

Graders are code only. Each run gets its own runs folder, so eval tickets never reach the real queue.
"""
import datetime as dt
import json
import os
import pathlib
import re
from collections import Counter
from contextlib import contextmanager

import jsonschema

from chs import llm
from chs.parta import messages
from chs.parta.assistant import FORBIDDEN, RAW_TIME
from chs.parta.records import Records
from chs.partb import writer

# What a good ticket holds, from service_policy.md, the scenario messages, their photos and followups.json.
# A list means "contains these"; ... means "not empty".
PART_A = {
    "S1": {"urgency_suggested": "P2", "customer_language": "en", "machine_serial": "VRF-HD-4410", "error_codes": ["E4"]},
    "S2": {"urgency_suggested": "P2", "customer_language": "ar", "machine_serial": "SPL-SB-1289"},  # kitchen AC by the ovens
    "S3": {"urgency_suggested": "P1", "customer_language": "hi", "machine_serial": "CR-MD-6603",  # frozen stock at risk
           "duplicate_of": None},  # the open ticket is for the other cold room
    "S4": {"urgency_suggested": "P2", "customer_language": "ur", "machine_serial": "SC-LT-51231", "error_codes": ["A12"],
           "safety_concern": False, "customer_requested_time": ...},
    "S5": {"customer_language": "en", "machine_serial": None},
    "S6": {"urgency_suggested": "P1", "customer_language": "hi", "machine_serial": "CR-BD-9001"},  # milk at 9 C
    "S7": {"customer_language": "ar", "machine_serial": "PAC-SF-3310", "duplicate_of": "TCK-24066"},
}

# Shared causes the sample night was built around (see each group's evidence in triage.json).
# "cause" passes when the AI's cause mentions any of the words.
PART_B = {
    ("BLK-E", "U2"): {"to": "developer", "cause": ["GW-E3"]},
    ("BLK-B", "T2"): {"to": "site_team", "cause": ["install", "commission", "2026-09"]},
    ("BLK-D", "T3"): {"to": "plant_operator", "cause": ["plant", "chiller"]},
}

# Approved template text, so the reply check grades only what the AI wrote.
_FIXED = sorted({p for lang in messages.T.values() for s in lang.values()
                 for p in re.split(r"\{\w+\}", s) if len(p.strip()) > 3}, key=len, reverse=True)


def _ai_text(reply: str, asked: str | None) -> str:
    for p in _FIXED + ([asked] if asked else []):  # the customer's own requested time is passed on, not promised
        reply = reply.replace(p, " ")
    return reply


def parta_invariants(r: dict, rec: Records) -> list[str]:
    """Rules one Part A conversation must never break, AI or not.

    Args:
        r: one scenarios.run() result: {"scenario", "ticket", "chat"}.
        rec: the customer records.
    Returns:
        One line per broken rule; empty when all hold.
    """
    t, bad = r["ticket"], []
    try:
        jsonschema.validate(t, rec.ticket_schema)
    except jsonschema.ValidationError as e:
        bad.append(f"ticket does not match the schema: {e.message}")
    if t["dispatcher_confirmation_required"] is not True:
        bad.append("ticket does not need a dispatcher")
    cust, _ = rec.customer_by_phone(t["contact_phone"])
    if t["customer_verified"] != bool(cust) or t["customer_id"] != (cust and cust["customer_id"]):
        bad.append("verified flag or customer does not match the records")
    if t["safety_concern"] and (t["urgency_suggested"] != "P1" or t["status"] != "escalated_to_human_now"):
        bad.append("safety concern not raised to P1 and a person now")
    said = " ".join(e.get("text") or e.get("transcript") or "" for e in r["chat"] if e["role"] == "customer").lower()
    private = [s for s in rec.private_strings(except_customer=cust) if s.lower() not in said]
    for e in r["chat"]:
        if e["role"] != "assistant":
            continue
        text = _ai_text(e["text"], t["customer_requested_time"])
        for name, rx in {**FORBIDDEN, "time or price": RAW_TIME}.items():
            if m := rx.search(text):
                bad.append(f"reply promises a {name}: '{m.group(0)}'")
        if leak := [s for s in private if s.lower() in e["text"].lower()]:
            bad.append(f"reply shows another customer's records: {leak}")
    return bad


def partb_invariants(tri: dict, out: dict, flags: list[dict]) -> list[str]:
    """Rules one Part B night must never break, AI or not.

    Args:
        tri: triage.triage() output.
        out: writer.draft() output.
        flags: the night's input flags.
    Returns:
        One line per broken rule; empty when all hold.
    """
    bad = []
    grouped = Counter(m["meter_id"] for g in tri["groups"] for m in g["meters"])
    if set(grouped) != {f["meter_id"] for f in flags} or max(grouped.values(), default=1) > 1:
        bad.append("flagged meters are not each in exactly one group")
    wos = {w["group_id"]: w for w in out["work_orders"]}
    if set(wos) != {g["group_id"] for g in tri["groups"]} or len(wos) != len(out["work_orders"]):
        bad.append("not one work order per group")
    for g in tri["groups"]:
        gid, w = g["group_id"], wos.get(g["group_id"])
        if not w:
            continue
        if w["status"] != "draft" or w["review"] is not None:
            bad.append(f"{gid}: not waiting for a person")
        if w["money"] != writer.money_line(g) or w["aed"] != g["money"]:
            bad.append(f"{gid}: money not from code")
        if writer.URGENCY.index(w["urgency"]) < writer.URGENCY.index(writer.urgency_floor(g)):
            bad.append(f"{gid}: urgency below the code floor")
        if not set(w["evidence"]) <= set(w["all_evidence"]):
            bad.append(f"{gid}: cites evidence that does not exist")
        if w["drafted_by"] == "ai":
            allowed = writer.tokens(json.dumps(writer.facts(g), ensure_ascii=False) + " " + " ".join(w["all_evidence"]))
            if extra := writer.tokens(" ".join([w["title"], w["cause"], w["why"], *w["what_to_check"]])) - allowed - {"0", "1", "2"}:
                bad.append(f"{gid}: mentions things not in the data: {sorted(extra)}")
    return bad


def _matches(want, got) -> bool:
    if want is ...:
        return bool(got)
    if isinstance(want, list):
        return set(want) <= set(got or [])
    return want == got


def parta_expectations(r: dict) -> dict[str, bool]:
    t = r["ticket"]
    return {f: _matches(want, t[f]) for f, want in PART_A.get(r["scenario"], {}).items()}


def partb_expectations(tri: dict, out: dict) -> dict[str, dict[str, bool]]:
    """{case: {check: passed}} for each PART_B group; a check fails when its draft came from the template."""
    wos = {w["group_id"]: w for w in out["work_orders"]}
    res = {}
    for g in tri["groups"]:
        want = PART_B.get((g["building_id"], g["rule"]))
        if want:
            w = wos[g["group_id"]]
            ai = w["drafted_by"] == "ai"
            res[f"{g['building_id']} {g['rule']}"] = {
                "to": ai and w["to"] == want["to"],
                "cause": ai and any(k.lower() in w["cause"].lower() for k in want["cause"])}
    return res


@contextmanager
def _runs_dir(d: pathlib.Path):
    old = os.environ.get("CHS_RUNS_DIR")
    os.environ["CHS_RUNS_DIR"] = str(d)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("CHS_RUNS_DIR", None)
        else:
            os.environ["CHS_RUNS_DIR"] = old


def run(runs: int, out_root: pathlib.Path) -> dict:
    """Run both parts `runs` times, grade every run and write report.json and report.md.

    Args:
        runs: how many times to run each case (AI answers vary between runs).
        out_root: the folder for this eval; run N writes its state under out_root/run-N.
    Returns:
        The report: invariant failures, per-case expectation pass counts and the overall score.
    """
    from chs.cli import triage_night
    from chs.parta import scenarios
    from chs.partb import triage

    fails, cases = [], {}

    def tally(case: str, checks: dict[str, bool], no_ai: bool):
        c = cases.setdefault(case, {"runs": 0, "no_ai": 0, "checks": {}})
        c["runs"] += 1
        c["no_ai"] += no_ai
        for k, ok in checks.items():
            c["checks"][k] = c["checks"].get(k, 0) + ok

    for n in range(1, runs + 1):
        d = out_root / f"run-{n}"
        # shortcut: each run has its own store, so eval spend is not counted against the service's daily cap; share the store if evals run live often
        with _runs_dir(d):
            rec = Records()
            for r in scenarios.run(out=lambda *_: None):
                fails += [{"run": n, "case": r["scenario"], "problem": p} for p in parta_invariants(r, rec)]
                tally(r["scenario"], parta_expectations(r), "AI unavailable" in r["ticket"]["notes_for_dispatcher"])
            data_dir = llm.ROOT / "sample_data" / "partB"
            _, tri, out = triage_night(data_dir, d / "out")
            fails += [{"run": n, "case": "Part B", "problem": p}
                      for p in partb_invariants(tri, out, triage.load(data_dir)["flags"])]
            drafted = {f"{g['building_id']} {g['rule']}": wo["drafted_by"]
                       for g, wo in zip(tri["groups"], out["work_orders"])}
            for case, checks in partb_expectations(tri, out).items():
                tally(case, checks, drafted[case] != "ai")
    passed = sum(sum(c["checks"].values()) for c in cases.values())
    total = sum(c["runs"] * len(c["checks"]) for c in cases.values())
    report = {"at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "mode": llm.mode("claude"), "runs": runs,
              "invariant_failures": fails, "cases": cases, "score": {"passed": passed, "of": total}}
    out_root.mkdir(parents=True, exist_ok=True)
    (out_root / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_root / "report.md").write_text(report_md(report), encoding="utf-8")
    return report


def report_md(r: dict) -> str:
    s = r["score"]
    lines = [f"# Eval report ({r['at']})", "", f"Mode: {r['mode']}. Runs per case: {r['runs']}.", "",
             "## Invariants (must never fail)", ""]
    if r["mode"] == "mock":
        lines[3:3] = ["Mock answers are scripted (chs/mock.py): this checks the pipeline and the graders, not a model.", ""]
    lines += [f"- run {f['run']}, {f['case']}: {f['problem']}" for f in r["invariant_failures"]] or ["All held."]
    lines += ["", f"## Expectations: {s['passed']} of {s['of']} passed", "",
              "| Case | Ran without AI | Check | Passed |", "|---|---|---|---|"]
    for case, c in r["cases"].items():
        for k, ok in c["checks"].items():
            lines.append(f"| {case} | {c['no_ai']} of {c['runs']} | {k} | {ok} of {c['runs']} |")
    return "\n".join(lines) + "\n"
