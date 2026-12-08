"""App state in one SQLite file, runs/chs.db: Part A tickets and outbox (decision D1), and the
data batches the ingestion pipeline (chs/ingest.py) stores for both parts.

Replaces runs/queue.json, where a chat saving its ticket and a dispatcher approving it could
overwrite each other. Here a chat only updates a ticket's content, an approval only fills an
empty dispatcher field, and the approval and its outgoing message commit together.
"""
import datetime as dt
import json
import os
import pathlib
import sqlite3
from contextlib import contextmanager

from chs.llm import ROOT

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    ticket_id  TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT,
    ticket     TEXT NOT NULL,  -- JSON, already checked against ticket_schema.json
    dispatcher TEXT            -- JSON; NULL until approved, then never changed
);
CREATE TABLE IF NOT EXISTS outbox (  -- stands in for the WhatsApp send API
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id TEXT NOT NULL,
    at        TEXT NOT NULL,
    to_phone  TEXT NOT NULL,
    sent_by   TEXT NOT NULL,
    text      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_spend (  -- estimated Claude spend per UTC day, for the daily breaker
    day TEXT PRIMARY KEY,
    usd REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ingest_batches (  -- one row per accepted source folder
    batch_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,  -- parta | partb
    source      TEXT NOT NULL,
    sha256      TEXT NOT NULL,  -- of the files, so the same files are stored once
    counts      TEXT NOT NULL,  -- JSON: rows per dataset
    ingested_at TEXT NOT NULL,
    UNIQUE (kind, sha256)
);
CREATE TABLE IF NOT EXISTS ingest_rows (
    batch_id INTEGER NOT NULL REFERENCES ingest_batches (batch_id),
    dataset  TEXT NOT NULL,     -- e.g. customers, reading_flag
    seq      INTEGER NOT NULL,  -- position in the file
    row      TEXT NOT NULL,     -- JSON
    PRIMARY KEY (batch_id, dataset, seq)
);
"""
COLS = "ticket_id, created_at, updated_at, ticket, dispatcher"


def runs_dir() -> pathlib.Path:
    return pathlib.Path(os.getenv("CHS_RUNS_DIR", ROOT / "runs"))


@contextmanager
def _tx():
    """One transaction. BEGIN IMMEDIATE takes the write lock first, so a read-then-write cannot interleave."""
    runs_dir().mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(runs_dir() / "chs.db", timeout=10, isolation_level=None)
    try:
        con.executescript(SCHEMA)
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
        except BaseException:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")
    finally:
        con.close()


def _item(r: tuple) -> dict:
    return {"ticket_id": r[0], "created_at": r[1], "updated_at": r[2],
            "ticket": json.loads(r[3]), "dispatcher": json.loads(r[4]) if r[4] else None}


def tickets() -> list[dict]:
    with _tx() as con:
        return [_item(r) for r in con.execute(f"SELECT {COLS} FROM tickets ORDER BY rowid")]


def get(ticket_id: str) -> dict | None:
    with _tx() as con:
        r = con.execute(f"SELECT {COLS} FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone()
    return _item(r) if r else None


def save_ticket(ticket_id: str | None, ticket: dict, created: dt.datetime) -> str:
    """Insert or update a ticket's content and return its ID. Allocates the ID when ticket_id is None.
    Never touches the dispatcher field, so a chat cannot undo an approval."""
    now = dt.datetime.now(created.tzinfo).isoformat(timespec="seconds")
    with _tx() as con:
        if ticket_id is None:
            n = con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0]
            ticket_id = f"WA-{created:%y%m%d}-{n + 1:03d}"
        con.execute("INSERT INTO tickets (ticket_id, created_at, ticket) VALUES (?, ?, ?) "
                    "ON CONFLICT (ticket_id) DO UPDATE SET ticket = excluded.ticket, updated_at = ?",
                    (ticket_id, created.isoformat(timespec="seconds"), json.dumps(ticket, ensure_ascii=False), now))
    return ticket_id


def approve(ticket_id: str, decision: dict, message: dict) -> bool:
    """Record the dispatcher's decision and queue its message in one transaction.
    Returns False, writing nothing, if the ticket is missing or already approved."""
    with _tx() as con:
        cur = con.execute("UPDATE tickets SET dispatcher = ? WHERE ticket_id = ? AND dispatcher IS NULL",
                          (json.dumps(decision, ensure_ascii=False), ticket_id))
        if cur.rowcount == 0:
            return False
        con.execute("INSERT INTO outbox (ticket_id, at, to_phone, sent_by, text) VALUES (?, ?, ?, ?, ?)",
                    (ticket_id, message["at"], message["to"], message["sent_by"], message["text"]))
    return True


def outbox() -> list[dict]:
    with _tx() as con:
        rows = con.execute("SELECT ticket_id, at, to_phone, sent_by, text FROM outbox ORDER BY id").fetchall()
    return [dict(zip(("ticket_id", "at", "to", "sent_by", "text"), r)) for r in rows]
