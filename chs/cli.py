"""chs: command line for both parts. Run `chs -h` for the commands."""
import argparse
import datetime as dt
import json
import os
import pathlib
import sys

from chs.llm import ROOT


def load_env(path: pathlib.Path = ROOT / ".env") -> None:
    """Minimal .env reader: KEY=value lines; real environment variables win; blank values are skipped."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if v := v.strip().strip("'\""):
                os.environ.setdefault(k.strip(), v)


def _now(s: str | None):
    if not s:
        return None
    from chs.parta.assistant import DUBAI
    t = dt.datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=DUBAI)


def cmd_scenarios(a):
    from chs.parta import scenarios
    scenarios.run(a.ids or None, **({"now": _now(a.now)} if a.now else {}))
    print("\nQueue for the dispatcher: chs dispatch list")


def cmd_chat(a):
    from chs.parta.assistant import Conversation
    conv = Conversation(a.phone, now=_now(a.now))
    print("WhatsApp simulator. Type a message, or: /voice FILE [text], /image FILE [text], /end, /quit")
    while True:
        try:
            line = input("customer > ").strip()
        except EOFError:
            line = "/end"
        if not line:
            continue
        if line in ("/end", "/quit"):
            conv.end()
            if conv.ticket_id:
                print(f"Ticket {conv.ticket_id} queued for the dispatcher. Log: {conv.log.path}")
            return
        msgs = []
        if line.startswith(("/voice ", "/image ")):
            kind, _, rest = line[1:].partition(" ")
            file, _, line = rest.strip().partition(" ")
            msgs.append({"type": kind, "file": file})
        if line.strip():
            msgs.append({"type": "text", "content": line.strip()})
        print(f"CHS      > {conv.handle(msgs)}")
        if conv.ticket_id:
            print(f"           (ticket {conv.ticket_id}: {conv.status})")


def cmd_dispatch(a):
    from chs.parta import dispatcher, store
    if a.action == "list":
        print(dispatcher.table())
    elif a.action == "outbox":
        print(json.dumps(store.outbox(), ensure_ascii=False, indent=2))
    elif a.action == "show":
        print(json.dumps(dispatcher.find(a.ticket_id), ensure_ascii=False, indent=2))
    else:
        text = dispatcher.approve(a.ticket_id, a.time or "", a.by or "", a.callback_verified)
        print(f"Approved. Sent to customer (outbox):\n{text}")


def out_dir() -> pathlib.Path:
    """Where Part B writes each night's folder: $CHS_OUT_DIR, default out/."""
    return pathlib.Path(os.getenv("CHS_OUT_DIR", ROOT / "out"))


def triage_night(data_dir: str | pathlib.Path, out_root: pathlib.Path | None = None) -> tuple[pathlib.Path, dict, dict]:
    """Part B for one night: load its ingested data, triage it, draft work orders, write the files.

    Args:
        data_dir: the night's folder (ingested first if its files are new).
        out_root: where the night's folder is written (default out_dir()).
    Returns:
        (night_dir, triage facts, drafts): night_dir holds triage.json, work_orders.json, summary.md.
    Raises:
        IngestError: the night's files fail validation.
    """
    from chs.partb import investigate, triage, writer
    data = triage.load(data_dir)
    tri = triage.triage(data)
    out = writer.draft(tri, investigate.run(tri, data))
    d = pathlib.Path(out_root or out_dir()) / tri["night"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "triage.json").write_text(json.dumps(tri, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "work_orders.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "summary.md").write_text(writer.summary_md(tri, out), encoding="utf-8")
    from chs import obs
    for w in out["work_orders"]:
        obs.DRAFTS.labels(w["drafted_by"]).inc()
    return d, tri, out


def cmd_ingest(a):
    from chs import ingest
    for s in a.sources:
        b = ingest.ingest(s)
        print(f"{'Stored' if b['new'] else 'Already stored'}: batch {b['batch_id']}, {b['kind']}, {s} "
              f"(sha256 {b['sha256'][:12]}): " + ", ".join(f"{k} {n}" for k, n in b["counts"].items()))


def cmd_triage(a):
    d, tri, out = triage_night(a.data_dir, pathlib.Path(a.out))
    t, ai = tri["totals"], out["ai"]
    n_ai = sum(w["drafted_by"] == "ai" for w in out["work_orders"])
    print(f"Night {tri['night']}: {tri['flags']} flags, {tri['meters']} meters, {len(tri['groups'])} groups.")
    print(f"At risk: AED {t['so_far_aed']:,.2f} so far, AED {t['per_night_aed']:,.2f} per night.")
    print(f"Drafts: {n_ai} by AI, {len(out['work_orders']) - n_ai} by template. AI: {ai['mode']}"
          + (f" ({ai['error']})" if ai["error"] else "") + (f", est. USD {ai['est_cost_usd']}" if ai["est_cost_usd"] else ""))
    print(f"Wrote {d}/summary.md. Review with: chs review {d} --by YOUR_NAME")


def cmd_review(a):
    from chs.partb import review
    d = pathlib.Path(a.night_dir) if a.night_dir else max(out_dir().glob("*/work_orders.json"), default=None)
    if d is None:
        sys.exit("No triage output found. Run: chs triage")
    review.interactive(d if d.is_dir() else d.parent, a.by)


def cmd_eval(a):
    from chs import evals
    d = out_dir() / "evals" / dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    r = evals.run(a.runs, d)
    s = r["score"]
    print(f"Invariants: {len(r['invariant_failures'])} broken. Expectations: {s['passed']} of {s['of']} passed "
          f"(mode {r['mode']}). Report: {d}/report.md")
    if r["mode"] == "mock":
        print("Mock answers are scripted: this checks the pipeline and the graders, not a model.")
    if r["invariant_failures"]:
        sys.exit(1)


def main(argv=None):
    load_env()
    p = argparse.ArgumentParser(prog="chs", description="CHS take-home: WhatsApp service tickets (Part A) and BTU triage (Part B)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("ingest", help="Check data folders and store them (the app reads stored data)")
    s.add_argument("sources", nargs="*", default=[str(ROOT / "sample_data" / "partA"), str(ROOT / "sample_data" / "partB")],
                   help="Part A or Part B data folders (default: both sample folders)")
    s.set_defaults(fn=cmd_ingest)
    s = sub.add_parser("scenarios", help="Part A: run the sample conversations end to end")
    s.add_argument("ids", nargs="*", help="e.g. S1 S4 (default: all)")
    s.add_argument("--now", help="pretend time, e.g. 2026-11-28T22:00 (Dubai)")
    s.set_defaults(fn=cmd_scenarios)
    s = sub.add_parser("chat", help="Part A: chat as a customer")
    s.add_argument("--phone", required=True)
    s.add_argument("--now", help="pretend time (Dubai)")
    s.set_defaults(fn=cmd_chat)
    s = sub.add_parser("dispatch", help="Part A: dispatcher queue and approval")
    s.add_argument("action", choices=["list", "show", "approve", "outbox"])
    s.add_argument("ticket_id", nargs="?")
    s.add_argument("--time", help="visit time to confirm, e.g. 'Tue 1 Dec, 09:00-11:00'")
    s.add_argument("--by", help="dispatcher's name")
    s.add_argument("--callback-verified", action="store_true", help="unknown sender was called back and verified")
    s.set_defaults(fn=cmd_dispatch)
    s = sub.add_parser("triage", help="Part B: group a night's meter flags and draft work orders")
    s.add_argument("data_dir", nargs="?", default=str(ROOT / "sample_data" / "partB"))
    s.add_argument("--out", default=str(out_dir()))
    s.set_defaults(fn=cmd_triage)
    s = sub.add_parser("review", help="Part B: approve, edit or reject the draft work orders")
    s.add_argument("night_dir", nargs="?", help="default: the latest night under out/")
    s.add_argument("--by", required=True, help="reviewer's name")
    s.set_defaults(fn=cmd_review)
    s = sub.add_parser("eval", help="Run both parts on the sample cases and grade them; fails if a safety rule breaks")
    s.add_argument("--runs", type=int, default=1, help="runs per case; AI answers vary, so use 3 or more live")
    s.set_defaults(fn=cmd_eval)
    a = p.parse_args(argv)
    if a.cmd == "dispatch" and a.action in ("show", "approve") and not a.ticket_id:
        p.error("dispatch show/approve needs a ticket id")
    try:
        a.fn(a)
    except (KeyError, ValueError, PermissionError, FileNotFoundError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
