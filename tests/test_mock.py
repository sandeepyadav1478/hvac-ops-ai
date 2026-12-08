"""LLM_MODE=mock: the AI path runs end to end offline, spends nothing and saves nothing."""
import pytest

from chs import evals, llm, mock


@pytest.fixture(autouse=True)
def mock_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("CHS_RUNS_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_MODE", "mock")
    monkeypatch.setattr(llm, "CASSETTES", tmp_path / "cassettes")


def test_mock_runs_the_ai_path_for_both_parts_and_keeps_every_invariant(tmp_path):
    r = evals.run(1, tmp_path / "eval")
    assert r["mode"] == "mock" and r["invariant_failures"] == []
    assert all(c["no_ai"] == 0 for c in r["cases"].values())  # every case went through the (mock) AI
    assert r["score"]["passed"] == r["score"]["of"]
    assert not (tmp_path / "cassettes").exists() and llm.spend_today() == 0.0
    assert "not a model" in (tmp_path / "eval" / "report.md").read_text()


@pytest.mark.parametrize("fault", ["promise", "invent", "junk"])
def test_a_misbehaving_ai_never_breaks_an_invariant(fault, tmp_path, monkeypatch):
    monkeypatch.setenv("CHS_MOCK_FAULT", fault)
    r = evals.run(1, tmp_path / "eval")
    assert r["invariant_failures"] == []
    no_ai = [c["no_ai"] for c in r["cases"].values()]
    assert all(no_ai) if fault == "junk" else not any(no_ai)  # junk falls back everywhere; the others are fixed or caught
    if fault == "promise":
        assert "reply_replaced" in "".join(p.read_text() for p in (tmp_path / "eval").rglob("*.jsonl"))
    if fault == "invent":
        assert r["score"]["passed"] == r["score"]["of"]  # each finding was sent back, fixed and accepted


def test_daily_cap_applies_in_mock_mode_too(monkeypatch):
    monkeypatch.setenv("CHS_AI_DAILY_USD", "0")
    with pytest.raises(llm.LLMError, match="daily AI budget reached"):
        llm._cassette("claude", {"n": 1}, lambda: pytest.fail("no API in mock mode"))


def test_unknown_voice_note_is_treated_as_unclear(tmp_path):
    f = tmp_path / "note.ogg"
    f.write_bytes(b"not a sample recording")
    w, meta = llm.transcribe(f)
    assert meta["mode"] == "mock" and w["text"] == ""


def test_mock_has_no_answer_for_a_plain_json_call():
    with pytest.raises(llm.LLMError):
        mock.answer("claude", {"messages": [], "schema": {}})
