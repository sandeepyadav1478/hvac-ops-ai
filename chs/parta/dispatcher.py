"""Part A human approval step. approve() is the only code path that sends a customer a visit time."""
import datetime as dt
import json

from chs.parta.assistant import DUBAI, load_queue, runs_dir, save_queue
from chs.parta.messages import msg


def table() -> str:
    rows = [f"{'TICKET':<15}{'STATUS':<25}{'URG':<5}{'VERIFIED':<10}{'MACHINE':<14}{'ASKED FOR':<24}SUMMARY"]
    for i in load_queue():
        t = i["ticket"]
        status = f"approved: {i['dispatcher']['visit_time']}" if i["dispatcher"] else t["status"]
        rows.append(f"{i['ticket_id']:<15}{status[:24]:<25}{t['urgency_suggested']:<5}{str(t['customer_verified']):<10}"
                    f"{(t['machine_serial'] or '?'):<14}{(t['customer_requested_time'] or '-')[:22]:<24}{t['issue_summary_en'][:70]}")
    return "\n".join(rows) if len(rows) > 1 else "Queue is empty."


def find(ticket_id: str) -> dict:
    item = next((i for i in load_queue() if i["ticket_id"] == ticket_id), None)
    if not item:
        raise KeyError(f"no ticket {ticket_id}")
    return item


def approve(ticket_id: str, visit_time: str, by: str, callback_verified: bool = False) -> str:
    """Record the dispatcher's decision and send the customer the confirmation. Returns the message."""
    if not visit_time.strip() or not by.strip():
        raise ValueError("a visit time and the dispatcher's name are both required")
    q = load_queue()
    item = next((i for i in q if i["ticket_id"] == ticket_id), None)
    if not item:
        raise KeyError(f"no ticket {ticket_id}")
    if item["dispatcher"]:
        raise ValueError(f"{ticket_id} was already approved by {item['dispatcher']['approved_by']}")
    t = item["ticket"]
    if not t["customer_verified"] and not callback_verified:
        raise PermissionError("sender is unverified: call them back to verify, then approve with --callback-verified")
    now = dt.datetime.now(DUBAI).isoformat(timespec="seconds")
    text = msg("confirm", t["customer_language"], time=visit_time, id=ticket_id)
    item["dispatcher"] = {"approved_by": by, "visit_time": visit_time, "approved_at": now,
                          "callback_verified": callback_verified}
    save_queue(q)
    with (runs_dir() / "outbox.jsonl").open("a", encoding="utf-8") as f:  # stands in for the WhatsApp send API
        f.write(json.dumps({"at": now, "to": t["contact_phone"], "ticket_id": ticket_id,
                            "sent_by": f"dispatcher:{by}", "text": text}, ensure_ascii=False) + "\n")
    return text
