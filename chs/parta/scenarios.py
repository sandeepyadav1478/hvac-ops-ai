"""Run the sample conversations end to end, answering follow-ups from followups.json."""
import datetime as dt
import json
import pathlib

from chs.parta.assistant import DUBAI, Conversation, runs_dir
from chs.parta.records import DATA

DEFAULT_NOW = dt.datetime(2026, 11, 30, 10, 0, tzinfo=DUBAI)  # a Monday, desk open: keeps replay stable


def _show(m: dict) -> str:
    return m["content"] if m["type"] == "text" else f"[{m['type']}: {m['file']}]"


def run(ids: list[str] | None = None, now: dt.datetime = DEFAULT_NOW, out=print,
        scenarios_file: pathlib.Path = DATA / "scenarios_visible.json") -> list[dict]:
    scenarios = json.loads(scenarios_file.read_text(encoding="utf-8"))["scenarios"]
    follow = json.loads((pathlib.Path(__file__).parent / "followups.json").read_text(encoding="utf-8"))
    results = []
    for s in scenarios:
        if ids and s["id"] not in ids:
            continue
        out(f"\n=== {s['id']}: {s['title']}  (from {s['from_phone']})")
        conv = Conversation(s["from_phone"], now=now, name=s["id"])
        for m in s["messages"]:
            out(f"  customer > {_show(m)}")
        out(f"  CHS      > {conv.handle(s['messages'])}")
        answers = list(follow.get(s["id"], []))
        while conv.ticket_id is None:
            if not answers:
                conv.end()
                break
            a = answers.pop(0)
            out(f"  customer > {a}")
            out(f"  CHS      > {conv.handle([{'type': 'text', 'content': a}])}")
        t = conv.ticket()
        out(f"  -> ticket {conv.ticket_id} | {t['status']} | {t['urgency_suggested']} | verified={t['customer_verified']} | "
            f"machine={t['machine_serial']} ({t['machine_match']}) | lang={t['customer_language']} | "
            f"asked={t['customer_requested_time']} | duplicate_of={t['duplicate_of']}")
        out(f"     {t['issue_summary_en']}")
        out(f"     log: {conv.log.path}")
        result = {"scenario": s["id"], "ticket_id": conv.ticket_id, "ticket": t,
                  "chat": [{k: v for k, v in e.items() if k != "b64"} for e in conv.entries]}
        d = runs_dir() / "scenarios"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{s['id']}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        results.append(result)
    return results
