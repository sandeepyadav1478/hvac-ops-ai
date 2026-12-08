"""HTTP service for both parts (FastAPI). The same code paths as the `chs` commands, over JSON.

Run: uvicorn chs.api:app (the Docker image does this). Docs at /docs.
Paths in requests (data folders, voice and image files) must sit under $CHS_DATA_ROOT
(default sample_data/), so a caller cannot make the service read other files.
Every endpoint except /health needs a bearer token whose role allows it (chs/auth.py).
"""
import json
import os
import pathlib
import re
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Path, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field, model_validator

from chs import ingest, obs
from chs.auth import User, require, users
from chs.cli import _now, load_env, out_dir, triage_night
from chs.llm import ROOT
from chs.parta import dispatcher, store
from chs.parta.assistant import Conversation
from chs.parta.records import norm_phone
from chs.partb import review

load_env()
users()  # a malformed CHS_API_TOKENS stops the service at start, not at the first request
app = FastAPI(title="CHS hvac-ops-ai", description="Part A: WhatsApp tickets and dispatcher approval. "
              "Part B: BTU-meter triage and review.")
NightId = Annotated[str, Path(pattern=r"^\d{4}-\d{2}-\d{2}$")]
REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
obs.setup_logging()


@app.middleware("http")
async def observe(request: Request, call_next):
    """Give each request an ID, then count, time and log it as one JSON line.

    Args:
        request: the incoming request; a well-formed X-Request-ID header is kept, else a new ID is made.
        call_next: the rest of the app.
    Returns:
        The response, with X-Request-ID set.
    """
    rid = request.headers.get("x-request-id", "")
    token = obs.request_id.set(rid if REQUEST_ID.match(rid) else uuid.uuid4().hex)
    t0, status = time.perf_counter(), 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = obs.request_id.get()
        return response
    finally:
        route = getattr(request.scope.get("route"), "path", "unmatched")  # the template, never the raw path
        seconds = time.perf_counter() - t0
        obs.HTTP_REQUESTS.labels(request.method, route, str(status)).inc()
        obs.HTTP_SECONDS.labels(route).observe(seconds)
        user = getattr(request.state, "user", None)
        obs.info("request", method=request.method, route=route, status=status, ms=round(seconds * 1000),
                 user=user.name if user else None, role=user.role if user else None)
        obs.request_id.reset(token)


def data_root() -> pathlib.Path:
    """The one folder request paths may point into: $CHS_DATA_ROOT, default sample_data/."""
    return pathlib.Path(os.getenv("CHS_DATA_ROOT", ROOT / "sample_data")).resolve()


def safe_path(p: str, base: pathlib.Path | None = None) -> pathlib.Path:
    """Resolve a request path and refuse anything outside the data root.

    Args:
        p: a path relative to base (or absolute, if it still lies under the data root).
        base: where relative paths start; default the data root.
    Returns:
        The resolved path.
    Raises:
        HTTPException: 400 when the path escapes the data root.
    """
    path = ((base or data_root()) / p).resolve()
    if not path.is_relative_to(data_root()):
        raise HTTPException(400, f"path must be under {data_root().name}/")
    return path


@app.exception_handler(ingest.IngestError)
def _rejected(_: Request, e: ingest.IngestError):
    return JSONResponse({"detail": str(e).splitlines()[0], "problems": e.problems}, status_code=422)


@app.exception_handler(PermissionError)
def _forbidden(_: Request, e: PermissionError):
    return JSONResponse({"detail": str(e)}, status_code=403)


@app.exception_handler(ValueError)
def _bad(_: Request, e: ValueError):
    return JSONResponse({"detail": str(e)}, status_code=400)


@app.get("/health")
def health() -> dict:
    """Liveness check.

    Returns:
        {"status": "ok", "llm_mode": the AI mode in use: replay, record, live or auto}.
    """
    return {"status": "ok", "llm_mode": os.getenv("LLM_MODE", "auto")}


@app.get("/metrics")
def metrics(_: User = Depends(require())) -> Response:
    """Prometheus metrics: requests, latency, AI calls, tokens and spend, guard actions, drafts.

    Returns:
        The metrics in Prometheus text format. Admins only.
    """
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


class Source(BaseModel):
    source: str = Field(description="data folder, relative to the data root, e.g. partB")


@app.post("/ingest")
def run_ingest(body: Source, _: User = Depends(require())) -> dict:
    """Check a data folder and store it as one batch (nothing is stored if any check fails).

    Args:
        body: the folder to ingest.
    Returns:
        The batch: batch_id, kind, sha256, counts, ingested_at, new.
    Raises:
        422 with every problem when the folder is rejected; 400 for a path outside the data root.
        Admins only.
    """
    return ingest.ingest(safe_path(body.source))


# ---- Part A ----
class Message(BaseModel):
    type: Literal["text", "voice", "image"]
    content: str | None = Field(None, max_length=4096, description="the text, for type text (WhatsApp's own limit)")
    file: str | None = Field(None, max_length=200, description="for voice and image: a file under sample_data/partA, e.g. images/x.png")

    @model_validator(mode="after")
    def _has_body(self):
        if (self.type == "text") != bool(self.content) or (self.type != "text") != bool(self.file):
            raise ValueError("a text message needs content; a voice or image message needs file")
        return self


PHONE = Field(min_length=6, max_length=24, pattern=r"^[0-9+()\- ]+$", description="the sender's number, e.g. +971500000101")


class Turn(BaseModel):
    phone: str = PHONE
    messages: list[Message] = Field(min_length=1, max_length=10, description="the messages the customer sent together")
    now: str | None = Field(None, description="pretend time for a new chat, e.g. 2026-11-28T22:00 (Dubai)")


class Phone(BaseModel):
    phone: str = PHONE


# shortcut: chats live in this process's memory and are lost on restart; one worker only. Move them
# to the database (or a queue keyed by phone) before running more than one worker.
_chats: dict[str, tuple[Conversation, threading.Lock]] = {}
_chats_lock = threading.Lock()
SENDER_LIMIT, SENDER_WINDOW_S = 20, 600  # messages per number per 10 minutes: a flood is a cost attack
_recent: dict[str, deque] = defaultdict(deque)  # shortcut: per process, like the chats


def _within_limit(phone: str, n: int) -> bool:
    """Count n new messages from this number, unless that would pass SENDER_LIMIT in the window.

    Args:
        phone: the sender, normalised so every spelling of one number shares a limit.
        n: messages in this turn.
    Returns:
        True if the turn may go ahead (and is counted); False if it must be refused.
    """
    now, q = time.monotonic(), _recent[norm_phone(phone)]
    while q and q[0] <= now - SENDER_WINDOW_S:
        q.popleft()
    if len(q) + n > SENDER_LIMIT:
        return False
    q.extend([now] * n)
    return True


def _chat(phone: str, now: str | None) -> tuple[Conversation, threading.Lock]:
    with _chats_lock:
        if phone not in _chats:
            _chats[phone] = (Conversation(phone, now=_now(now)), threading.Lock())
        return _chats[phone]


@app.post("/chat")
def chat(body: Turn, _: User = Depends(require("channel"))) -> dict:
    """One customer turn: the same assistant as `chs chat`. Turns from one phone run one at a time.

    Args:
        body: the sender's phone, the messages sent together, and an optional pretend time.
    Returns:
        {"reply": the text to send back, "ticket_id": the queued ticket or None, "status": the ticket status}.
    Raises:
        400 for a file outside sample_data/partA; 429 when the number has sent more than
        SENDER_LIMIT messages in SENDER_WINDOW_S seconds (the AI is not called).
    """
    part_a = data_root() / "partA"
    msgs = [{"type": "text", "content": m.content} if m.type == "text"
            else {"type": m.type, "file": str(safe_path(m.file, part_a))} for m in body.messages]
    with _chats_lock:
        allowed = _within_limit(body.phone, len(msgs))
    if not allowed:
        raise HTTPException(429, "too many messages from this number; try again later",
                            headers={"Retry-After": str(SENDER_WINDOW_S)})
    conv, lock = _chat(body.phone, body.now)
    with lock:
        reply = conv.handle(msgs)
        return {"reply": reply, "ticket_id": conv.ticket_id, "status": conv.status}


@app.post("/chat/end")
def chat_end(body: Phone, _: User = Depends(require("channel"))) -> dict:
    """The customer stopped replying: queue whatever the chat has so a person follows up.

    Args:
        body: the sender's phone.
    Returns:
        {"ticket_id", "status"} of the ended chat.
    Raises:
        404 when this phone has no open chat.
    """
    with _chats_lock:
        conv, lock = _chats.pop(body.phone, (None, None))
    if conv is None:
        raise HTTPException(404, "no open chat for this phone")
    with lock:
        conv.end()
    return {"ticket_id": conv.ticket_id, "status": conv.status}


@app.get("/dispatch/tickets")
def tickets(_: User = Depends(require("dispatcher"))) -> list[dict]:
    """The dispatcher's queue, oldest first.

    Returns:
        Each item: ticket_id, created_at, updated_at, ticket, dispatcher (None until approved).
    """
    return store.tickets()


@app.get("/dispatch/tickets/{ticket_id}")
def ticket(ticket_id: str, _: User = Depends(require("dispatcher"))) -> dict:
    """One queued ticket.

    Args:
        ticket_id: e.g. WA-261130-001.
    Returns:
        The queue item, as in /dispatch/tickets.
    Raises:
        404 when there is no such ticket.
    """
    try:
        return dispatcher.find(ticket_id)
    except KeyError as e:
        raise HTTPException(404, str(e)) from None


class Approval(BaseModel):
    visit_time: str = Field(description="the booked slot, sent to the customer as written")
    callback_verified: bool = Field(False, description="an unverified sender was phoned back and checked")


@app.post("/dispatch/tickets/{ticket_id}/approve")
def approve(ticket_id: str, body: Approval, user: User = Depends(require("dispatcher"))) -> dict:
    """Approve a ticket and queue the customer's confirmation (decision and message saved together).

    Args:
        ticket_id: the ticket to approve.
        body: the visit time and the callback flag. The dispatcher's name comes from their token.
    Returns:
        {"message": the text queued for the customer}.
    Raises:
        404 no such ticket; 400 blank time, or already approved; 403 unverified sender.
    """
    try:
        return {"message": dispatcher.approve(ticket_id, body.visit_time, user.name, body.callback_verified)}
    except KeyError as e:
        raise HTTPException(404, str(e)) from None


@app.get("/dispatch/outbox")
def outbox(_: User = Depends(require("dispatcher"))) -> list[dict]:
    """Messages the dispatcher has "sent" (the stand-in for the WhatsApp send API).

    Returns:
        Each message: ticket_id, at, to, sent_by, text.
    """
    return store.outbox()


# ---- Part B ----
class Night(BaseModel):
    source: str = Field("partB", description="the night's data folder, relative to the data root")


@app.post("/triage")
def run_triage(body: Night, _: User = Depends(require())) -> dict:
    """Triage one night and draft its work orders: the same run as `chs triage`.

    Args:
        body: the night's data folder (ingested first if its files are new).
    Returns:
        night, flags, groups, totals (AED), ai (mode, cost, error) and how many drafts the AI and
        the template wrote. The full drafts are at /triage/{night}/work_orders.
    Raises:
        422 with every problem when the night's files are rejected. Admins only.
    """
    _, tri, out = triage_night(safe_path(body.source))
    n_ai = sum(w["drafted_by"] == "ai" for w in out["work_orders"])
    return {"night": tri["night"], "flags": tri["flags"], "groups": len(tri["groups"]), "totals": tri["totals"],
            "ai": out["ai"], "drafted_by_ai": n_ai, "drafted_by_template": len(out["work_orders"]) - n_ai}


def _night(night: str) -> pathlib.Path:
    path = out_dir() / night / "work_orders.json"
    if not path.is_file():
        raise HTTPException(404, f"no triage for {night}; POST /triage first")
    return path


@app.get("/triage/{night}/work_orders")
def work_orders(night: NightId, _: User = Depends(require("reviewer"))) -> dict:
    """A night's draft work orders and their review state.

    Args:
        night: YYYY-MM-DD.
    Returns:
        The work_orders.json document: night, ai, work_orders.
    Raises:
        404 when the night has not been triaged.
    """
    return json.loads(_night(night).read_text(encoding="utf-8"))


class Decision(BaseModel):
    decision: Literal["approve", "edit", "reject"]
    reason: str = Field("", description="required to reject")
    edits: dict | None = Field(None, description=f"for edit: fields from {sorted(review.EDITABLE)}")


_review_lock = threading.Lock()  # work_orders.json is read, changed and written back


@app.post("/triage/{night}/work_orders/{wo_id}")
def decide(night: NightId, wo_id: str, body: Decision, user: User = Depends(require("reviewer"))) -> dict:
    """Approve, edit or reject one draft work order: the same rules as `chs review`. Nothing is sent.

    Args:
        night: YYYY-MM-DD.
        wo_id: the work order, e.g. WO-2026-11-26-G01.
        body: the decision, and the reason or edits it needs. The reviewer's name comes from their token.
    Returns:
        The updated work order. approved.md is rewritten with every approved order.
    Raises:
        404 no such night or work order; 400 when the decision breaks a review rule
        (already decided, no reason, a field that cannot be edited).
    """
    path = _night(night)
    with _review_lock:
        doc = json.loads(path.read_text(encoding="utf-8"))
        wo = next((w for w in doc["work_orders"] if w["wo_id"] == wo_id), None)
        if wo is None:
            raise HTTPException(404, f"no work order {wo_id} for {night}")
        review.apply_decision(wo, body.decision, user.name, body.edits, body.reason)
        review.save(path, doc)
        (path.parent / "approved.md").write_text(review.approved_md(doc), encoding="utf-8")
    return wo
