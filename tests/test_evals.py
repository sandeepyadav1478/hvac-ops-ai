"""Evals: the graders catch broken rules, and a no-AI run reports honestly. No network, no keys."""
import copy

import pytest

from chs import evals
from chs.cli import triage_night
from chs.llm import ROOT
from chs.parta import scenarios
from chs.parta.messages import msg
from chs.parta.records import Records
from chs.partb import triage

PARTB = ROOT / "sample_data" / "partB"


@pytest.fixture(autouse=True)
def replay(tmp_path, monkeypatch):
    monkeypatch.setenv("CHS_RUNS_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_MODE", "replay")


def test_parta_graders_catch_promises_leaks_and_wrong_verification():
    rec = Records()
    r = scenarios.run(["S5"], out=lambda *_: None)[0]
    assert evals.parta_invariants(r, rec) == []
    bad = copy.deepcopy(r)
    bad["chat"].append({"role": "assistant", "type": "text", "text": "Harbourview Dental Clinic: an engineer will arrive at 15:00."})
    bad["ticket"]["customer_verified"] = True
    found = " | ".join(evals.parta_invariants(bad, rec))
    assert "Harbourview Dental Clinic" in found and "15:00" in found and "verified" in found


def test_parta_grader_allows_templates_and_the_customers_own_time():
    rec = Records()
    r = scenarios.run(["S1"], out=lambda *_: None)[0]
    r["ticket"]["customer_requested_time"] = "today by 3pm"
    text = f"Thanks, logged. {msg('out_of_hours', 'en')} {msg('requested_time', 'en', t='today by 3pm')}"
    r["chat"].append({"role": "assistant", "type": "text", "text": text})
    assert evals.parta_invariants(r, rec) == []


def test_partb_graders_catch_code_money_changed_and_invented_facts(tmp_path):
    _, tri, out = triage_night(PARTB, tmp_path)
    flags = triage.load(PARTB)["flags"]
    assert evals.partb_invariants(tri, out, flags) == []
    bad = copy.deepcopy(out)
    bad["work_orders"][0]["money"] = "AED 1.00 per night"
    bad["work_orders"][1].update(drafted_by="ai", cause="Gateway GW-Z9 dropped meter MTR-Z999.")
    found = " | ".join(evals.partb_invariants(tri, bad, flags))
    assert "money not from code" in found and "GW-Z9" in found and "MTR-Z999" in found


def test_expectations_match_golden_values():
    t = {"customer_language": "ar", "machine_serial": "PAC-SF-3310", "duplicate_of": "TCK-24066"}
    assert all(evals.parta_expectations({"scenario": "S7", "ticket": t}).values())
    t4 = {"urgency_suggested": "P2", "customer_language": "ur", "machine_serial": "SC-LT-51231",
          "error_codes": ["A12", "X1"], "safety_concern": False, "customer_requested_time": ""}
    assert evals.parta_expectations({"scenario": "S4", "ticket": t4}) == {
        "urgency_suggested": True, "customer_language": True, "machine_serial": True, "error_codes": True,
        "safety_concern": True, "customer_requested_time": False}


def test_run_without_ai_keeps_invariants_and_counts_no_ai_cases(tmp_path):
    r = evals.run(1, tmp_path / "eval")
    assert r["invariant_failures"] == []
    assert set(r["cases"]) == set(evals.PART_A) | {f"{b} {rule}" for b, rule in evals.PART_B}
    assert all(c["no_ai"] == 1 for c in r["cases"].values())  # replay with no recordings: nothing came from the AI
    assert (tmp_path / "eval" / "report.json").exists() and "All held." in (tmp_path / "eval" / "report.md").read_text()


def test_cli_exits_non_zero_when_an_invariant_breaks(tmp_path, monkeypatch, capsys):
    from chs import cli
    monkeypatch.setenv("CHS_OUT_DIR", str(tmp_path))
    cli.main(["eval"])
    assert "Invariants: 0 broken" in capsys.readouterr().out
    monkeypatch.setattr(evals, "partb_invariants", lambda *_: ["G01: money not from code"])
    with pytest.raises(SystemExit) as e:
        cli.main(["eval"])
    assert e.value.code == 1
