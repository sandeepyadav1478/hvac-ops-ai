"""Part A human approval step. approve() is the only code path that sends a customer a visit time."""
import datetime as dt

from chs.parta import store
from chs.parta.assistant import DUBAI
from chs.parta.messages import msg


def table() -> str:
    """Render the dispatcher's queue as a fixed-width table.

    Returns:
        One row per ticket, oldest first, or "Queue is empty."
    """
    rows = [f"{'TICKET':<15}{'STATUS':<25}{'URG':<5}{'VERIFIED':<10}{'MACHINE':<14}{'ASKED FOR':<24}SUMMARY"]
    for i in store.tickets():
        t = i["ticket"]
        status = f"approved: {i['dispatcher']['visit_time']}" if i["dispatcher"] else t["status"]
        rows.append(f"{i['ticket_id']:<15}{status[:24]:<25}{t['urgency_suggested']:<5}{str(t['customer_verified']):<10}"
                    f"{(t['machine_serial'] or '?'):<14}{(t['customer_requested_time'] or '-')[:22]:<24}{t['issue_summary_en'][:70]}")
    return "\n".join(rows) if len(rows) > 1 else "Queue is empty."


def find(ticket_id: str) -> dict:
    """Fetch one queued ticket.

    Args:
        ticket_id: e.g. "WA-261130-004".

    Returns:
        The queue item: ticket_id, created_at, updated_at, ticket and dispatcher (None until approved).

    Raises:
        KeyError: no ticket has this ID.
    """
    item = store.get(ticket_id)
    if not item:
        raise KeyError(f"no ticket {ticket_id}")
    return item


def approve(ticket_id: str, visit_time: str, by: str, callback_verified: bool = False) -> str:
    """Approve a ticket and send the customer its visit time, in fixed text.

    The decision and the outgoing message are written in one transaction, and only if the
    ticket is still unapproved, so two dispatchers cannot both confirm it.

    Args:
        ticket_id: the ticket to approve.
        visit_time: the slot the dispatcher has booked, sent to the customer as written.
        by: the dispatcher's name, kept on the ticket and on the outgoing message.
        callback_verified: True once an unverified sender has been phoned back and checked.

    Returns:
        The message queued for the customer.

    Raises:
        ValueError: the time or name is blank, or the ticket is already approved.
        KeyError: no ticket has this ID.
        PermissionError: the sender is unverified and callback_verified is False.
    """
    if not visit_time.strip() or not by.strip():
        raise ValueError("a visit time and the dispatcher's name are both required")
    item = find(ticket_id)
    if item["dispatcher"]:
        raise ValueError(f"{ticket_id} was already approved by {item['dispatcher']['approved_by']}")
    t = item["ticket"]
    if not t["customer_verified"] and not callback_verified:
        raise PermissionError("sender is unverified: call them back to verify, then approve with --callback-verified")
    now = dt.datetime.now(DUBAI).isoformat(timespec="seconds")
    text = msg("confirm", t["customer_language"], time=visit_time, id=ticket_id)
    decision = {"approved_by": by, "visit_time": visit_time, "approved_at": now, "callback_verified": callback_verified}
    message = {"at": now, "to": t["contact_phone"], "sent_by": f"dispatcher:{by}", "text": text}
    if not store.approve(ticket_id, decision, message):
        raise ValueError(f"{ticket_id} was approved by someone else just now")
    return text
