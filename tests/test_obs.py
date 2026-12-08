"""Observability: request IDs, JSON access logs and Prometheus metrics. No network, no keys."""
import io
import json
import logging

from chs import api, obs
from test_api import AS, SARA, X, client, script  # noqa: F401  (client is a fixture)


def metric(c, name: str) -> float:
    text = c.get("/metrics", headers=AS["admin"]).text
    return sum(float(l.rsplit(" ", 1)[1]) for l in text.splitlines() if l.startswith(name))


def test_request_id_reaches_the_response_and_the_conversation_log(client, monkeypatch, tmp_path):
    script(monkeypatch, X())
    r = client.post("/chat", headers={**AS["channel"], "X-Request-ID": "req-123"},
                    json={"phone": SARA, "messages": [{"type": "text", "content": "AC not cooling"}]})
    assert r.headers["X-Request-ID"] == "req-123"
    conv, _ = api._chats[SARA]
    lines = [json.loads(l) for l in conv.log.path.read_text().splitlines()]
    assert {l.get("request_id") for l in lines if l["event"] != "start"} == {"req-123"}
    bad = client.get("/health", headers={"X-Request-ID": "not ok\n"}).headers["X-Request-ID"]
    assert bad != "not ok\n" and len(bad) == 32  # a malformed ID is replaced, never echoed


def test_metrics_count_requests_ai_outcomes_guards_and_drafts(client, monkeypatch):
    buf = logging.StreamHandler(io.StringIO())
    buf.setFormatter(obs._Json())
    obs.log.addHandler(buf)
    misses, guards = metric(client, 'chs_ai_calls_total{kind="claude",mode="replay",outcome="replay_miss"}'), \
        metric(client, 'chs_events_total{detail="reply_replaced"')
    assert client.post("/triage", headers=AS["admin"], json={}).status_code == 200  # replay, no recordings: misses
    script(monkeypatch, X(reply="Our engineer will come at 10:00", reply_en="Our engineer will come at 10:00"))
    client.post("/chat", headers=AS["channel"], json={"phone": SARA, "messages": [{"type": "text", "content": "AC broken"}]})
    assert metric(client, 'chs_events_total{detail="reply_replaced"') == guards + 1  # the time promise was blocked
    assert metric(client, 'chs_ai_calls_total{kind="claude",mode="replay",outcome="replay_miss"}') > misses
    assert metric(client, 'chs_partb_drafts_total{drafted_by="template"}') >= 33
    assert metric(client, 'chs_http_requests_total{method="POST",route="/triage",status="200"}') >= 1
    assert client.get("/metrics", headers=AS["dispatcher"]).status_code == 403
    obs.log.removeHandler(buf)
    logged = [json.loads(l) for l in buf.stream.getvalue().splitlines()]
    chat = next(l for l in logged if l["route"] == "/chat")
    assert chat["user"] == "whatsapp" and chat["status"] == 200 and SARA not in json.dumps(logged)  # no phone numbers
