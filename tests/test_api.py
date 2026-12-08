"""HTTP service: the CLI's flows over JSON, with the AI scripted or replayed. No network, no keys."""
import pytest
from fastapi.testclient import TestClient

from chs import api, auth
from test_parta import MONDAY_10, SARA, UNKNOWN, X, script

TOKENS = {"channel": "channel-token-0000", "dispatcher": "dispatch-token-0000",
          "reviewer": "review-token-00000", "admin": "admin-token-000000"}
NAMES = {"channel": "whatsapp", "dispatcher": "asha", "reviewer": "ravi", "admin": "ops"}
AS = {role: {"Authorization": f"Bearer {t}"} for role, t in TOKENS.items()}
TEXT = [{"type": "text", "content": "AC not cooling"}]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CHS_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("CHS_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("LLM_MODE", "replay")
    monkeypatch.setenv("CHS_API_TOKENS", ",".join(f"{NAMES[r]}:{r}:{t}" for r, t in TOKENS.items()))
    api._chats.clear()
    api._recent.clear()  # the per-number flood limit
    return TestClient(api.app)


def test_chat_then_dispatcher_approval(client, monkeypatch):
    script(monkeypatch, X(), X())
    now = MONDAY_10.isoformat()
    r = client.post("/chat", headers=AS["channel"], json={"phone": SARA, "now": now, "messages": TEXT})
    assert r.status_code == 200 and r.json()["ticket_id"]
    tid = r.json()["ticket_id"]
    stranger = client.post("/chat", headers=AS["channel"], json={"phone": UNKNOWN, "now": now, "messages": TEXT}).json()["ticket_id"]
    assert client.post("/chat/end", headers=AS["channel"], json={"phone": SARA}).json()["ticket_id"] == tid
    assert [t["ticket_id"] for t in client.get("/dispatch/tickets", headers=AS["dispatcher"]).json()] == [tid, stranger]
    approve = lambda t, time: client.post(f"/dispatch/tickets/{t}/approve", headers=AS["dispatcher"], json={"visit_time": time})
    ok = approve(tid, "Tue 1 Dec 09:00-11:00")
    assert ok.status_code == 200 and "Tue 1 Dec 09:00-11:00" in ok.json()["message"]
    assert approve(tid, "Wed").status_code == 400  # already approved
    assert approve(stranger, "Tue").status_code == 403  # unverified sender, no call-back
    assert client.get("/dispatch/tickets/WA-000000-999", headers=AS["dispatcher"]).status_code == 404
    sent = client.get("/dispatch/outbox", headers=AS["dispatcher"]).json()
    assert [(m["ticket_id"], m["sent_by"]) for m in sent] == [(tid, "dispatcher:asha")]  # the name comes from the token


def test_triage_then_review(client):
    r = client.post("/triage", headers=AS["admin"], json={})
    assert r.status_code == 200 and r.json()["flags"] == 113 and r.json()["drafted_by_template"] == r.json()["groups"]
    night = r.json()["night"]
    wo = client.get(f"/triage/{night}/work_orders", headers=AS["reviewer"]).json()["work_orders"][0]["wo_id"]
    decide = lambda body: client.post(f"/triage/{night}/work_orders/{wo}", headers=AS["reviewer"], json=body)
    assert decide({"decision": "reject"}).status_code == 400  # no reason
    done = decide({"decision": "edit", "edits": {"urgency": "today"}}).json()
    assert done["status"] == "approved" and done["review"]["by"] == "ravi"
    assert decide({"decision": "approve"}).status_code == 400  # already decided
    assert client.get("/triage/2020-01-01/work_orders", headers=AS["reviewer"]).status_code == 404
    assert client.get("/triage/not-a-night/work_orders", headers=AS["reviewer"]).status_code == 422


def test_each_role_reaches_only_its_own_endpoints(client):
    assert client.get("/health").status_code == 200  # the only open endpoint
    assert client.get("/dispatch/tickets").status_code == 401
    assert client.get("/dispatch/tickets", headers={"Authorization": "Bearer not-a-real-token-123"}).status_code == 401
    assert client.get("/dispatch/tickets", headers=AS["channel"]).status_code == 403
    assert client.post("/chat", headers=AS["dispatcher"], json={"phone": SARA, "messages": TEXT}).status_code == 403
    assert client.post("/triage", headers=AS["reviewer"], json={}).status_code == 403  # running triage is admin work
    assert client.post("/ingest", headers=AS["dispatcher"], json={"source": "partA"}).status_code == 403
    assert client.get("/dispatch/outbox", headers=AS["admin"]).status_code == 200


def test_no_tokens_set_means_no_access_and_bad_entries_fail_at_start(client, monkeypatch):
    monkeypatch.setenv("CHS_API_TOKENS", "")
    assert client.get("/dispatch/tickets", headers=AS["admin"]).status_code == 401
    for bad in ("asha:dispatcher:short", "asha:superuser:long-enough-token-1", "nonameatall"):
        monkeypatch.setenv("CHS_API_TOKENS", bad)
        with pytest.raises(RuntimeError, match="CHS_API_TOKENS"):
            auth.users()


def test_refuses_paths_outside_the_data_root(client):
    admin = AS["admin"]
    assert client.post("/ingest", headers=admin, json={"source": "../chs"}).status_code == 400
    assert client.post("/triage", headers=admin, json={"source": "/etc"}).status_code == 400
    bad = client.post("/chat", headers=AS["channel"], json={"phone": SARA, "messages": [{"type": "image", "file": "../../pyproject.toml"}]})
    assert bad.status_code == 400 and SARA not in api._chats  # refused before a chat starts
    assert client.post("/ingest", headers=admin, json={"source": "."}).status_code == 422  # neither part: rejected, with the reason
    assert client.post("/ingest", headers=admin, json={"source": "partA"}).json()["counts"]["customers"] == 7
