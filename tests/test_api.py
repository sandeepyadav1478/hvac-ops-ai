"""HTTP service: the CLI's flows over JSON, with the AI scripted or replayed. No network, no keys."""
import pytest
from fastapi.testclient import TestClient

from chs import api
from test_parta import MONDAY_10, SARA, UNKNOWN, X, script


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CHS_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("CHS_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("LLM_MODE", "replay")
    api._chats.clear()
    return TestClient(api.app)


def test_chat_then_dispatcher_approval(client, monkeypatch):
    script(monkeypatch, X(), X())
    now = MONDAY_10.isoformat()
    r = client.post("/chat", json={"phone": SARA, "now": now, "messages": [{"type": "text", "content": "AC not cooling"}]})
    assert r.status_code == 200 and r.json()["ticket_id"]
    tid = r.json()["ticket_id"]
    stranger = client.post("/chat", json={"phone": UNKNOWN, "now": now,
                                          "messages": [{"type": "text", "content": "AC not cooling"}]}).json()["ticket_id"]
    assert client.post("/chat/end", json={"phone": SARA}).json()["ticket_id"] == tid
    assert [t["ticket_id"] for t in client.get("/dispatch/tickets").json()] == [tid, stranger]
    ok = client.post(f"/dispatch/tickets/{tid}/approve", json={"visit_time": "Tue 1 Dec 09:00-11:00", "by": "Asha"})
    assert ok.status_code == 200 and "Tue 1 Dec 09:00-11:00" in ok.json()["message"]
    assert client.post(f"/dispatch/tickets/{tid}/approve", json={"visit_time": "Wed", "by": "Asha"}).status_code == 400
    assert client.post(f"/dispatch/tickets/{stranger}/approve", json={"visit_time": "Tue", "by": "Asha"}).status_code == 403
    assert client.get("/dispatch/tickets/WA-000000-999").status_code == 404
    assert [m["ticket_id"] for m in client.get("/dispatch/outbox").json()] == [tid]


def test_triage_then_review(client):
    r = client.post("/triage", json={})
    assert r.status_code == 200 and r.json()["flags"] == 113 and r.json()["drafted_by_template"] == r.json()["groups"]
    night = r.json()["night"]
    wo = client.get(f"/triage/{night}/work_orders").json()["work_orders"][0]["wo_id"]
    url = f"/triage/{night}/work_orders/{wo}"
    assert client.post(url, json={"decision": "reject", "by": "Asha"}).status_code == 400  # no reason
    assert client.post(url, json={"decision": "edit", "by": "Asha", "edits": {"urgency": "today"}}).json()["status"] == "approved"
    assert client.post(url, json={"decision": "approve", "by": "Ravi"}).status_code == 400  # already decided
    assert client.get("/triage/2020-01-01/work_orders").status_code == 404
    assert client.get("/triage/not-a-night/work_orders").status_code == 422


def test_refuses_paths_outside_the_data_root(client):
    assert client.post("/ingest", json={"source": "../chs"}).status_code == 400
    assert client.post("/triage", json={"source": "/etc"}).status_code == 400
    bad = client.post("/chat", json={"phone": SARA, "messages": [{"type": "image", "file": "../../pyproject.toml"}]})
    assert bad.status_code == 400 and SARA not in api._chats  # refused before a chat starts
    assert client.post("/ingest", json={"source": "."}).status_code == 422  # neither part: rejected, with the reason
    assert client.post("/ingest", json={"source": "partA"}).json()["counts"]["customers"] == 7
