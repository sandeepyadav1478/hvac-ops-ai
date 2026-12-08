"""Part B: grouping, money, the investigators, the fact-check and the review step. No network, no keys."""
import csv
import json
import shutil

import pytest

from chs import llm
from chs.llm import ROOT
from chs.llm import ToolError
from chs.partb import investigate, review, triage, writer

DATA = ROOT / "sample_data" / "partB"


@pytest.fixture(scope="module")
def data():
    return triage.load(DATA)


@pytest.fixture(scope="module")
def tri(data):
    return triage.triage(data)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "replay")


def group(tri, building, rule):
    return next(g for g in tri["groups"] if g["building_id"] == building and g["rule"] == rule)


def texts(g):
    return " | ".join(e["text"] for e in g["evidence"])


def test_every_flagged_meter_lands_in_exactly_one_group(tri):
    flagged = {f["meter_id"] for f in triage.load(DATA)["flags"]}
    grouped = [m["meter_id"] for g in tri["groups"] for m in g["meters"]]
    assert sorted(grouped) == sorted(flagged)
    assert tri["totals"]["so_far_aed"] == pytest.approx(sum(g["money"]["so_far_aed"] for g in tri["groups"]), abs=0.02)


def test_shared_causes_are_found(tri):
    b = group(tri, "BLK-B", "T2")  # one install batch on two floors
    assert len(b["meters"]) == 9 and "All installed between 2026-09-14 and 2026-09-16" in texts(b)
    assert "(adjacent floors)" in texts(b)
    d = group(tri, "BLK-D", "T3")  # building-wide warm supply: the plant, not 20 sensors
    assert len(d["meters"]) == 20 and d["owner_suggested"] == "plant_operator" and d["callout"]
    assert d["money"]["direction"] == "no_bill_effect" and writer.urgency_floor(d) == "today"
    e = group(tri, "BLK-E", "U2")  # stale data through one gateway
    assert e["owner_suggested"] == "developer" and "12 of 13 meters report through gateway GW-E3" in texts(e)


def test_money_direction_and_size(tri):
    e1 = group(tri, "BLK-C", "E1")
    cr01 = next(m for m in e1["meters"] if m["meter_id"] == "MTR-CR01")
    assert cr01["money"]["direction"] == "under" and cr01["money"]["extrapolated"]
    assert e1["money"]["per_night_aed"] > 250 and e1["money"]["confidence"] == "low"
    assert group(tri, "BLK-E", "E4")["money"]["direction"] == "over"
    r1 = group(tri, "BLK-A", "R1")
    assert r1["money"]["direction"] == "held" and "exactly 450.0 kWh" in texts(r1)
    assert r1["money"]["wrong_credit_if_billed_raw_aed"] == pytest.approx(450.0)  # 2 meters x 450 kWh x 0.5
    assert group(tri, "BLK-C", "F2")["money"]["so_far_aed"] == 0
    assert group(tri, "BLK-B", "U1")["money"]["direction"] == "no_error_visible"  # catch-up after missed nights


def test_meter_money_arithmetic():
    hist = [{"night": f"2026-11-{d:02d}", "kwh": 100 + 25 * i, "m3": 50 + 10 * i} for i, d in enumerate(range(10, 16))]
    hist.append({"night": "2026-11-16", "kwh": hist[-1]["kwh"], "m3": hist[-1]["m3"] + 10})  # 10 m3, 0 kWh
    flag = {"rule": "E1", "first_flagged_night": "2026-11-16", "nights_in_a_row": 1}
    m = triage.meter_money({"typical_kwh_per_night": 25.0}, [flag], hist, {"typical_kwh_per_m3": 2.326})
    assert m["ratio"] == 2.5 and m["ratio_source"] == "own history"
    assert m["direction"] == "under" and m["per_night_kwh"] == pytest.approx(25.0) and m["so_far_kwh"] == pytest.approx(25.0)


def good(g, **kw):
    d = {"cause": g["usual_cause"], "confidence": "medium", "evidence_ids": [g["evidence"][0]["id"]],
         "owner": g["owner_suggested"], "urgency": "routine", "title": g["rule_plain"],
         "what_to_check": ["Check the sensors"], "why_it_matters": "Bills may be wrong."}
    return {**d, **kw}


def step(*blocks, stop="tool_use", tokens=1000):
    return {"content": list(blocks), "stop_reason": stop, "model": "fake", "usage": {"input_tokens": tokens, "output_tokens": 100}}


def use(name, inp, id):
    return {"type": "tool_use", "id": id, "name": name, "input": inp}


def fake_model(monkeypatch, g01_steps, tokens=1000):
    """G01's first investigator answers with g01_steps in order; every other loop is refused."""
    q = list(g01_steps)
    monkeypatch.setenv("LLM_MODE", "live")

    def fake(model, system, messages, tools, effort, max_tokens, timeout):
        if '"group_id": "G01"' in messages[0]["content"][0]["text"] and model == investigate.MODELS[0] and q:
            return q.pop(0)
        return step(stop="refusal", tokens=tokens)
    monkeypatch.setattr(llm, "_claude_step", fake)


@pytest.mark.parametrize("bad", [
    {"cause": "Sensor fault on MTR-Z9999"},                 # invented meter
    {"why_it_matters": "This loses AED 999,999 a night."},  # invented number
    {"what_to_check": ["Reboot gateway GW-Q7"]},            # invented gateway
    {"evidence_ids": ["G01-e99"]},                          # evidence that does not exist
    {"cause": "Probably T1", "confidence": "high", "evidence_ids": []},  # cause without evidence
])
def test_fact_check_rejects_hallucinated_findings(tri, bad):
    g = tri["groups"][0]
    assert writer.check(good(g), g) == []
    assert writer.check(good(g, **bad), g)


def test_investigator_reads_then_its_checked_finding_is_used(tri, data, monkeypatch):
    finding = good(tri["groups"][0], cause="New meters commissioned without temperature sensors", evidence_ids=["G01-t1"])
    fake_model(monkeypatch, [step(use("readings", {"meter_id": "MTR-CR01", "nights": 5}, "t1")),
                             step(use("submit_finding", {**finding, "cause": "Fault on MTR-Z9999"}, "t2")),
                             step(use("submit_finding", finding, "t3"))])
    out = writer.draft(tri, investigate.run(tri, data))
    g01 = out["work_orders"][0]
    assert g01["drafted_by"] == "ai" and g01["cause"].startswith("New meters")
    assert g01["urgency"] == "today"  # the AI said routine; AED 300+/night overrides it
    assert g01["evidence"][0].startswith("MTR-CR01, readings")  # the cited tool result, worded by code
    trace = out["ai"]["groups"]["G01"]["trace"]
    assert any("Not accepted" in (e.get("error") or "") for e in trace)  # the invented meter went back to the model
    assert all(w["drafted_by"] == "template" for w in out["work_orders"][1:])  # refused by Haiku, then Sonnet
    assert len(out["ai"]["groups"]["G02"]["errors"]) == 2 and 0 < out["ai"]["est_cost_usd"] < 1


def test_caps_stop_investigations(tri, data, monkeypatch):
    monkeypatch.setattr(investigate, "MAX_GROUPS", 2)
    found = investigate.run(tri, data)  # replay mode, no cassettes
    assert "over the cap of 2 groups" in found["findings"]["G03"]["errors"][0]
    monkeypatch.setattr(investigate, "MAX_GROUPS", 40)
    monkeypatch.setattr(investigate, "WORKERS", 1)
    fake_model(monkeypatch, [], tokens=4_000_000)  # USD 0.40 per Haiku call: G01 alone passes the cap
    found = investigate.run(tri, data)
    assert len(found["findings"]["G01"]["errors"]) == 2
    assert all("cost cap" in found["findings"][g["group_id"]]["errors"][0] for g in tri["groups"][1:])


def test_read_tools_return_facts_worked_out_by_code(tri, data):
    g = next(g for g in tri["groups"] if g["building_id"] == "BLK-E" and g["rule"] == "U2")
    ts, ev, raw = investigate.tools(g, data, investigate.make_index(tri, data))
    run = {t.name: t.run for t in ts}
    gw = run["gateway_meters"]({"gateway_id": "GW-E3"})
    assert len(gw["rows"]) >= 12 and gw["summary"].startswith(f"{len(gw['rows'])} flagged meters report through gateway GW-E3")
    assert all(r["group_id"] and r["rules_tonight"] for r in gw["rows"])
    batch = run["install_batch"]({"meter_id": group(tri, "BLK-B", "T2")["meters"][0]["meter_id"]})
    assert sum(r["building_id"] == "BLK-B" and "T2" in r["rules_tonight"] for r in batch["rows"]) == 8  # the rest of the batch
    nights = run["readings"]({"meter_id": "MTR-CR01", "nights": 3})["rows"]
    assert len(nights) == 3 and all({"night", "days", "kwh_used", "m3_used"} <= set(n) for n in nights)
    with pytest.raises(ToolError):
        run["flagged_nearby"]({"meter_id": "MTR-NOPE"})
    assert [e["id"] for e in ev] == [f"{g['group_id']}-t1", f"{g['group_id']}-t2", f"{g['group_id']}-t3"] and len(raw) == 3


def test_ai_down_gives_template_drafts(tri, data):
    out = writer.draft(tri, investigate.run(tri, data))  # replay mode, no cassettes
    assert out["ai"]["error"] and all(w["drafted_by"] == "template" for w in out["work_orders"])
    assert all(w["confidence"] == "cannot_tell" and "replay mode" in w["template_reason"] for w in out["work_orders"])
    md = writer.summary_md(tri, out)
    assert f"{tri['totals']['so_far_aed']:,.2f}" in md and "Nothing has been sent" in md


def test_review_decisions(tri, data):
    wos = writer.draft(tri, investigate.run(tri, data))["work_orders"]
    a, e, r = wos[0], wos[1], wos[2]
    review.apply_decision(a, "approve", "Mona")
    with pytest.raises(ValueError):
        review.apply_decision(a, "reject", "Mona", reason="changed mind")  # already decided
    with pytest.raises(ValueError):
        review.apply_decision(e, "edit", "Mona", edits={"to": "the_moon"})
    with pytest.raises(ValueError):
        review.apply_decision(e, "edit", "Mona", edits={"meters": []})  # facts are not editable
    review.apply_decision(e, "edit", "Mona", edits={"to": "developer", "urgency": "today"})
    with pytest.raises(ValueError):
        review.apply_decision(r, "reject", "Mona")  # reason required
    review.apply_decision(r, "reject", "Mona", reason="duplicate of last week's order")
    assert (a["status"], e["status"], r["status"]) == ("approved", "approved", "rejected")
    assert e["to"] == "developer" and e["review"]["edited_fields"] == ["to", "urgency"]
    md = review.approved_md({"night": "x", "work_orders": wos})
    assert a["wo_id"] in md and e["wo_id"] in md and r["wo_id"] not in md


def test_runs_on_another_nights_file(tmp_path):
    for f in DATA.iterdir():
        shutil.copy(f, tmp_path / f.name)
    path = tmp_path / "reading_flag.csv"
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(r for r in rows if r["building_id"] != "BLK-C")
    t = triage.triage(triage.load(tmp_path))
    assert t["flags"] < 113 and all(g["building_id"] != "BLK-C" for g in t["groups"])
    rows[0]["rule"] = "Z9"
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    with pytest.raises(ValueError, match="Z9"):
        triage.load(tmp_path)
    json.dumps(t)  # output is plain JSON
