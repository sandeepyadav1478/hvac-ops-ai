"""Part B human review: approve, edit or reject each draft work order. Nothing is sent from here;
approved work orders are written to approved.md for a person to forward."""
import datetime as dt
import json
import pathlib

from chs.partb.writer import OWNERS, URGENCY

EDITABLE = {"to", "urgency", "title", "what_to_check", "why", "cause"}


def apply_decision(wo: dict, decision: str, by: str, edits: dict | None = None, reason: str = "") -> dict:
    if not by.strip():
        raise ValueError("the reviewer's name is required")
    if wo["status"] != "draft":
        raise ValueError(f"{wo['wo_id']} was already {wo['status']} by {wo['review']['by']}")
    if decision == "edit":
        edits = edits or {}
        if not edits or (bad := set(edits) - EDITABLE):
            raise ValueError(f"edit needs fields from {sorted(EDITABLE)}" + (f", not {sorted(bad)}" if edits else ""))
        if "to" in edits and edits["to"] not in OWNERS:
            raise ValueError(f"'to' must be one of {OWNERS}")
        if "urgency" in edits and edits["urgency"] not in URGENCY:
            raise ValueError(f"'urgency' must be one of {URGENCY}")
        wo.update(edits)
        status = "approved"
    elif decision == "approve":
        status = "approved"
    elif decision == "reject":
        if not reason.strip():
            raise ValueError("a reason is required to reject")
        status = "rejected"
    else:
        raise ValueError(f"unknown decision {decision!r}")
    wo["status"] = status
    wo["review"] = {"by": by, "at": dt.datetime.now().isoformat(timespec="seconds"), "decision": decision,
                    "edited_fields": sorted(edits) if decision == "edit" else [], "reason": reason}
    return wo


def save(path: pathlib.Path, doc: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def approved_md(doc: dict) -> str:
    lines = [f"# Approved work orders: night of {doc['night']}", "", "Not sent. Forward each one to its recipient.", ""]
    for to in OWNERS:
        wos = [w for w in doc["work_orders"] if w["status"] == "approved" and w["to"] == to]
        if wos:
            lines += [f"## To: {to}", ""]
            for w in wos:
                lines += [f"### {w['wo_id']} ({w['urgency']}): {w['title']}", f"Where: {w['where']}",
                          f"Likely cause: {w['cause']} (confidence: {w['confidence']})",
                          "What to check:", *[f"{i}. {s}" for i, s in enumerate(w["what_to_check"], 1)],
                          f"Why it matters: {w['why']}", f"Money: {w['money']}",
                          f"Approved by {w['review']['by']} at {w['review']['at']}", ""]
    return "\n".join(lines)


def interactive(night_dir: pathlib.Path, by: str, ask=input, out=print) -> None:
    path = night_dir / "work_orders.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    todo = [w for w in doc["work_orders"] if w["status"] == "draft"]
    out(f"{len(todo)} draft work orders for night {doc['night']}. Reviewer: {by}")
    for w in todo:
        out(f"\n{w['wo_id']}  to {w['to']}  [{w['urgency']}]  drafted by {w['drafted_by']}\n  {w['title']}\n"
            f"  Where: {w['where']}\n  Cause: {w['cause']} ({w['confidence']})\n"
            + "".join(f"  - {s}\n" for s in w["what_to_check"]) + f"  Why: {w['why']}\n  Money: {w['money']}")
        while True:
            c = ask("[a]pprove  [e]dit  [r]eject  [s]kip  [q]uit > ").strip().lower()
            try:
                if c == "a":
                    apply_decision(w, "approve", by)
                elif c == "r":
                    apply_decision(w, "reject", by, reason=ask("reason > "))
                elif c == "e":
                    field = ask(f"field {sorted(EDITABLE)} > ").strip()
                    value = ask("new value (steps separated by ';') > ").strip()
                    if field == "what_to_check":
                        value = [s.strip() for s in value.split(";") if s.strip()]
                    apply_decision(w, "edit", by, edits={field: value})
                elif c == "q":
                    break
                elif c != "s":
                    continue
            except ValueError as e:
                out(f"  ! {e}")
                continue
            save(path, doc)
            break
        if c == "q":
            break
    (night_dir / "approved.md").write_text(approved_md(doc), encoding="utf-8")
    counts = {s: sum(w["status"] == s for w in doc["work_orders"]) for s in ("approved", "rejected", "draft")}
    out(f"\nSaved. {counts}. Approved list: {night_dir / 'approved.md'} (nothing sent)")
