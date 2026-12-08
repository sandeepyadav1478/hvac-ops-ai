"""Observability: JSON logs, a request ID carried into every log line, and Prometheus metrics.

The API serves the metrics at /metrics (admins only). The request ID (the caller's X-Request-ID,
or a new one) is returned on every response and written into each conversation's JSONL log, so
one ID links an HTTP call to everything the assistant did for it.
Metric names start with chs_. Labels never hold phone numbers, names or message text.
shortcut: metrics live in the API process (one worker); the CLI's runs are not exported. Traces
across services (OpenTelemetry) come with the queue and workers (SYSTEM_DESIGN.md section 18).
"""
import contextvars
import json
import logging
import os
import sys

from prometheus_client import Counter, Histogram

request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)

HTTP_REQUESTS = Counter("chs_http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_SECONDS = Histogram("chs_http_request_seconds", "HTTP request time", ["route"],
                         buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120))
AI_CALLS = Counter("chs_ai_calls_total", "AI calls by outcome: replayed, replay_miss, ok, error, budget_refused",
                   ["kind", "mode", "outcome"])
AI_TOKENS = Counter("chs_ai_tokens_total", "Claude tokens used by live calls", ["type"])
AI_USD = Counter("chs_ai_cost_usd_total", "Estimated Claude spend of live calls, USD")
EVENTS = Counter("chs_events_total", "Assistant guard actions and errors", ["event", "detail"])
DRAFTS = Counter("chs_partb_drafts_total", "Part B work orders by who drafted them", ["drafted_by"])

log = logging.getLogger("chs")


class _Json(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        line = {"t": self.formatTime(r, "%Y-%m-%dT%H:%M:%S"), "level": r.levelname, "msg": r.getMessage(),
                "request_id": request_id.get(), **getattr(r, "fields", {})}
        if r.exc_info:
            line["error"] = self.formatException(r.exc_info)
        return json.dumps(line, ensure_ascii=False, default=str)


def setup_logging() -> None:
    """Send the chs logger to stderr as one JSON object per line, at $CHS_LOG_LEVEL (default INFO)."""
    if not log.handlers:
        h = logging.StreamHandler(sys.stderr)
        h.setFormatter(_Json())
        log.addHandler(h)
        log.setLevel(os.getenv("CHS_LOG_LEVEL", "INFO"))
        log.propagate = False


def info(msg: str, **fields) -> None:
    """Log one structured line.

    Args:
        msg: what happened.
        fields: extra keys for the JSON line; never personal data.
    """
    log.info(msg, extra={"fields": fields})


def ai_call(kind: str, mode: str, outcome: str, usage: dict | None = None, usd: float = 0.0) -> None:
    """Count one AI call.

    Args:
        kind: claude or whisper.
        mode: the LLM mode it ran in.
        outcome: replayed, replay_miss, ok, error or budget_refused.
        usage: token counts of a live call.
        usd: its estimated cost.
    """
    AI_CALLS.labels(kind, mode, outcome).inc()
    for k, n in (usage or {}).items():
        if isinstance(n, int) and n:
            AI_TOKENS.labels(k.removesuffix("_tokens")).inc(n)
    if usd:
        AI_USD.inc(usd)


def event(name: str, data: dict) -> None:
    """Count a conversation event worth alerting on (guard actions and errors); others are ignored.

    Args:
        name: the RunLog event name.
        data: its fields; only the guard action or the error's location is used as a label.
    """
    if name == "guard":
        EVENTS.labels("guard", str(data.get("action"))).inc()
    elif name == "error":
        EVENTS.labels("error", str(data.get("where"))).inc()

