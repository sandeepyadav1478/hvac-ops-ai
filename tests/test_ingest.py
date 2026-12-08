"""Ingestion pipeline: bad folders are rejected whole, good ones are stored once."""
import csv
import json
import shutil

import pytest

from chs import ingest
from chs.llm import ROOT
from chs.parta import store
from chs.parta.records import Records

A, B = ROOT / "sample_data" / "partA", ROOT / "sample_data" / "partB"


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setenv("CHS_RUNS_DIR", str(tmp_path / "runs"))


def copy(src, dst):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("audio", "images"))
    return dst


def stored_batches() -> int:
    with store._tx() as con:
        return con.execute("SELECT COUNT(*) FROM ingest_batches").fetchone()[0]


def test_same_files_are_stored_once_and_read_back():
    first = ingest.ingest(A)
    again = ingest.ingest(A)
    assert first["new"] and not again["new"] and again["batch_id"] == first["batch_id"]
    assert first["counts"] == {"customers": 7, "machines": 15, "open_tickets": 2, "contracts": 2}
    assert ingest.ingest(B)["counts"]["reading_flag"] == 113 and stored_batches() == 2
    rec = Records()
    assert rec.contract_label({"contract_id": "AMC-8x5"}).startswith("Annual maintenance")
    assert rec.customer_by_phone("+971500000101")[0] and stored_batches() == 2


def test_rejects_shared_phone_and_unknown_site_and_stores_nothing(tmp_path):
    d = copy(A, tmp_path / "a")
    c = json.loads((d / "customers.json").read_text())
    c["customers"][1]["contacts"][0] |= {"phone": c["customers"][0]["contacts"][0]["phone"], "authorised": True}
    (d / "customers.json").write_text(json.dumps(c))
    m = json.loads((d / "machines.json").read_text())
    m["machines"][0]["site_id"] = "NOWHERE"
    (d / "machines.json").write_text(json.dumps(m))
    with pytest.raises(ingest.IngestError) as e:
        ingest.ingest(d)
    assert any("authorised phone" in p for p in e.value.problems)
    assert any("unknown site_id NOWHERE" in p for p in e.value.problems)
    assert stored_batches() == 0


def test_rejects_bad_cells_with_their_line_and_missing_columns(tmp_path):
    d = copy(B, tmp_path / "b")
    path = d / "readings_last14.csv"
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    rows[4]["cooling_kwh"] = "twelve"
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=[k for k in rows[0] if k != "volume_m3"] + ["volume_m3"])
        w.writeheader()
        w.writerows(rows)
    lines = (d / "meters.csv").read_text().splitlines()
    (d / "meters.csv").write_text("\n".join([lines[0].replace("gateway_id", "gw")] + lines[1:]))
    with pytest.raises(ingest.IngestError) as e:
        ingest.ingest(d)
    assert "readings_last14.csv line 6 cooling_kwh='twelve': could not convert" in "\n".join(e.value.problems)
    assert "meters.csv: missing columns ['gateway_id']" in e.value.problems
    assert stored_batches() == 0


def test_rejects_a_folder_that_is_neither_part(tmp_path):
    with pytest.raises(ingest.IngestError, match="not a Part A or Part B"):
        ingest.ingest(tmp_path)
