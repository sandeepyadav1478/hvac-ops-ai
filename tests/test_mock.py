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


def test_unknown_voice_note_is_treated_as_unclear(tmp_path):
    f = tmp_path / "note.ogg"
    f.write_bytes(b"not a sample recording")
    w, meta = llm.transcribe(f)
    assert meta["mode"] == "mock" and w["text"] == ""


def test_mock_has_no_answer_for_a_plain_json_call():
    with pytest.raises(llm.LLMError):
        mock.answer("claude", {"messages": [], "schema": {}})
