"""Data ingestion pipeline: extract -> validate -> load, one all-or-nothing batch per source folder.

A source folder is either Part A records (customers.json, machines.json, open_tickets.json) or one
Part B night (the five CSVs and one tariff*.json). Every file is checked before anything is stored:
shape, types, required values and cross-references. A folder with any problem is rejected whole,
with every problem listed, so a bad export never half-loads. Accepted rows go into runs/chs.db
(tables ingest_batches and ingest_rows) keyed by the files' sha256, so loading the same files again
stores nothing new. The app reads its data from these batches, never from the files directly.
"""
import csv
import datetime as dt
import hashlib
import io
import json
import math
import pathlib

from jsonschema import Draft202012Validator

from chs.parta.records import norm_phone, norm_serial
from chs.parta.store import _tx


class IngestError(ValueError):
    """A source folder was rejected; nothing from it was stored.

    Args:
        message: what was rejected.
        problems: every problem found, one line each; the message shows the first 20.
    """

    def __init__(self, message: str, problems: list[str] = ()):
        self.problems = list(problems)
        more = len(self.problems) - 20
        super().__init__(message + "".join(f"\n  - {p}" for p in self.problems[:20])
                         + (f"\n  ... and {more} more" if more > 0 else ""))


def _num(s: str) -> float:
    if not math.isfinite(v := float(s)):
        raise ValueError("not a finite number")
    return v


day = dt.date.fromisoformat
PARTB = {  # file -> {required column: parser}; every cell in these columns must be non-blank and parse
    "reading_flag.csv": {"flag_id": str, "night": day, "building_id": str, "building_name": str, "unit": str,
                         "floor": int, "meter_id": str, "rule": str, "severity": str, "message": str,
                         "nights_in_a_row": int, "first_flagged_night": day},
    "readings_last14.csv": {"meter_id": str, "night": day, "cooling_kwh": _num, "volume_m3": _num},
    "meters.csv": {"meter_id": str, "building_id": str, "unit": str, "floor": int, "unit_type": str,
                   "gateway_id": str, "installed": day, "typical_kwh_per_night": _num},
    "buildings.csv": {"building_id": str, "building_name": str, "meters_checked": int},
    "building_callouts.csv": {"building_id": str, "rule": str, "line": str},
}
SEVERITIES = {"High", "Medium", "Low"}

_S = {"type": "string", "minLength": 1}
_NULLABLE = {"type": ["string", "null"]}


def _items(*required: str, **props) -> dict:
    return {"type": "array", "items": {"type": "object", "required": list(required), "properties": props}}


PARTA = {  # file -> JSON Schema for the fields the assistant and dispatcher rely on
    "customers.json": {"type": "object", "required": ["customers"], "properties": {"customers": _items(
        "customer_id", "name", "language_preference", "contacts", "sites", customer_id=_S, name=_S,
        language_preference=_S, contract_id=_NULLABLE,
        contacts=_items("name", "phone", "authorised", name=_S, phone=_S, authorised={"type": "boolean"}),
        sites=_items("site_id", "name", site_id=_S, name=_S))}},
    "machines.json": {"type": "object", "required": ["machines", "contracts"], "properties": {
        "machines": _items("serial", "model", "type", "site_id", "business_critical", serial=_S, model=_S, type=_S,
                           site_id=_S, contract_id=_NULLABLE, business_critical={"type": "boolean"}),
        "contracts": {"type": "object", "additionalProperties": {
            "type": "object", "required": ["label"], "properties": {"label": _S}}}}},
    "open_tickets.json": {"type": "object", "required": ["tickets"], "properties": {"tickets": _items(
        "ticket_id", "customer_id", "status", ticket_id=_S, customer_id=_S, status=_S, machine_serial=_NULLABLE)}},
}
TARIFF = {"type": "object", "required": ["cooling_tariff_per_kwh", "typical_kwh_per_m3"], "properties": {
    "cooling_tariff_per_kwh": {"type": "number", "exclusiveMinimum": 0},
    "typical_kwh_per_m3": {"type": "number", "exclusiveMinimum": 0}}}


def _dupes(what: str, values: list) -> list[str]:
    seen, dup = set(), []
    for v in values:
        if v in seen and v not in dup:
            dup.append(v)
        seen.add(v)
    return [f"{what}: duplicate {v}" for v in dup]


def _schema(name: str, doc, schema: dict) -> list[str]:
    return [f"{name} {'/'.join(map(str, e.absolute_path)) or '(top)'}: {e.message}"
            for e in Draft202012Validator(schema).iter_errors(doc)]


def extract(source: str | pathlib.Path) -> tuple[str, dict[str, bytes]]:
    """Read a source folder's files as raw bytes.

    Args:
        source: a Part A or Part B data folder.
    Returns:
        (kind, files): kind is "parta" or "partb"; files maps file name to its bytes.
    Raises:
        IngestError: the folder is neither kind, or a required file is missing.
    """
    d = pathlib.Path(source)
    if (d / "customers.json").is_file():
        kind, names = "parta", list(PARTA)
    elif (d / "reading_flag.csv").is_file():
        kind, names = "partb", [*PARTB, *sorted(p.name for p in d.glob("tariff*.json"))]
    else:
        raise IngestError(f"{d}: not a Part A or Part B data folder (no customers.json or reading_flag.csv)")
    if missing := [n for n in names if not (d / n).is_file()]:
        raise IngestError(f"{d}: rejected", [f"missing file {n}" for n in missing])
    return kind, {n: (d / n).read_bytes() for n in names}


def validate_parta(files: dict[str, bytes]) -> tuple[dict[str, list[dict]], list[str]]:
    """Check Part A records: schema, unique IDs, and that every reference points at a real record.

    Args:
        files: customers.json, machines.json and open_tickets.json as bytes.
    Returns:
        (datasets, problems): datasets maps customers, machines, contracts and open_tickets to rows;
        problems is empty when the records are fit to load.
    """
    docs, bad = {}, []
    for name, schema in PARTA.items():
        try:
            docs[name] = json.loads(files[name])
        except ValueError as e:
            bad.append(f"{name}: not valid JSON ({e})")
            continue
        bad += _schema(name, docs[name], schema)
    if bad:
        return {}, bad
    cust, tick = docs["customers.json"]["customers"], docs["open_tickets.json"]["tickets"]
    mach, contracts = docs["machines.json"]["machines"], docs["machines.json"]["contracts"]
    bad += _dupes("customers.json customer_id", [c["customer_id"] for c in cust])
    bad += _dupes("customers.json site_id", [s["site_id"] for c in cust for s in c["sites"]])
    bad += _dupes("machines.json serial", [norm_serial(m["serial"]) for m in mach])
    bad += _dupes("open_tickets.json ticket_id", [t["ticket_id"] for t in tick])
    owner = {}  # one authorised phone must open exactly one customer's records
    for c in cust:
        for k in c["contacts"]:
            p = norm_phone(k["phone"])
            if k["authorised"] and owner.setdefault(p, c["customer_id"]) != c["customer_id"]:
                bad.append(f"customers.json: authorised phone {p} is on {owner[p]} and {c['customer_id']}")
    sites = {s["site_id"] for c in cust for s in c["sites"]}
    ids, serials = {c["customer_id"] for c in cust}, {norm_serial(m["serial"]) for m in mach}
    for x in cust + mach:
        if x.get("contract_id") and x["contract_id"] not in contracts:
            bad.append(f"{x.get('customer_id') or x['serial']}: unknown contract_id {x['contract_id']}")
    bad += [f"machines.json {m['serial']}: unknown site_id {m['site_id']}" for m in mach if m["site_id"] not in sites]
    for t in tick:
        if t["customer_id"] not in ids:
            bad.append(f"open_tickets.json {t['ticket_id']}: unknown customer_id {t['customer_id']}")
        if t.get("machine_serial") and norm_serial(t["machine_serial"]) not in serials:
            bad.append(f"open_tickets.json {t['ticket_id']}: unknown machine_serial {t['machine_serial']}")
    return {"customers": cust, "machines": mach, "open_tickets": tick,
            "contracts": [{"contract_id": k, **v} for k, v in contracts.items()]}, bad


def validate_partb(files: dict[str, bytes]) -> tuple[dict[str, list[dict]], list[str]]:
    """Check one Part B night: columns, every cell's type, known rules, and meter references.

    Args:
        files: the five CSVs and the tariff*.json file(s) as bytes.
    Returns:
        (datasets, problems): datasets maps each CSV's name (no .csv) and "tariff" to rows, with
        cells kept as the text the file had; problems is empty when the night is fit to load.
    """
    from chs.partb.triage import RULES  # here, not at the top: triage imports this module

    rows, bad = {}, []
    for name, cols in PARTB.items():
        try:
            r = csv.DictReader(io.StringIO(files[name].decode("utf-8-sig")))
            if missing := cols.keys() - set(r.fieldnames or []):
                bad.append(f"{name}: missing columns {sorted(missing)}")
                continue
            out = rows[name.removesuffix(".csv")] = list(r)
        except (UnicodeDecodeError, csv.Error) as e:
            bad.append(f"{name}: unreadable ({e})")
            continue
        for line, row in enumerate(out, start=2):  # line 1 is the header
            for col, parse in cols.items():
                v = row[col]
                try:
                    if v is None or not v.strip():
                        raise ValueError("blank")
                    parse(v)
                except ValueError as e:
                    bad.append(f"{name} line {line} {col}={v!r}: {e}")
    tariffs = [n for n in files if n.startswith("tariff")]
    if len(tariffs) != 1:
        bad.append(f"need exactly one tariff*.json, found {tariffs or 'none'}")
    else:
        try:
            rows["tariff"] = [json.loads(files[tariffs[0]])]
            bad += _schema(tariffs[0], rows["tariff"][0], TARIFF)
        except ValueError as e:
            bad.append(f"{tariffs[0]}: not valid JSON ({e})")
    if bad:
        return rows, bad
    flags, meters = rows["reading_flag"], [m["meter_id"] for m in rows["meters"]]
    if not flags:
        bad.append("reading_flag.csv: no flags")
    bad += _dupes("reading_flag.csv flag_id", [f["flag_id"] for f in flags])
    bad += _dupes("meters.csv meter_id", meters)
    bad += _dupes("readings_last14.csv meter and night", [(r["meter_id"], r["night"]) for r in rows["readings_last14"]])
    for name in ("reading_flag", "readings_last14"):
        if unknown := {r["meter_id"] for r in rows[name]} - set(meters):
            bad.append(f"{name}.csv: meters not in meters.csv: {sorted(unknown)[:10]}")
    if unknown := {f["rule"] for f in flags} - RULES.keys():
        bad.append(f"reading_flag.csv has rules this tool does not know: {sorted(unknown)}")
    if unknown := {f["severity"] for f in flags} - SEVERITIES:
        bad.append(f"reading_flag.csv: unknown severity {sorted(unknown)}")
    return rows, bad


def _sha(files: dict[str, bytes]) -> str:
    h = hashlib.sha256()
    for n in sorted(files):
        h.update(n.encode() + b"\0" + hashlib.sha256(files[n]).digest())
    return h.hexdigest()


def _batch(con, kind: str, sha: str) -> dict | None:
    r = con.execute("SELECT batch_id, kind, source, sha256, counts, ingested_at FROM ingest_batches "
                    "WHERE kind = ? AND sha256 = ?", (kind, sha)).fetchone()
    return {**dict(zip(("batch_id", "kind", "source", "sha256", "counts", "ingested_at"), r)),
            "counts": json.loads(r[4])} if r else None


def ingest(source: str | pathlib.Path) -> dict:
    """Run the pipeline for one folder: extract, validate, then store every row in one transaction.

    Args:
        source: a Part A or Part B data folder.
    Returns:
        The batch: batch_id, kind, source, sha256, counts (rows per dataset), ingested_at, and
        new (False when these exact files were already stored, in which case nothing is written).
    Raises:
        IngestError: the folder failed a check; nothing was stored.
    """
    kind, files = extract(source)
    sha = _sha(files)
    with _tx() as con:
        if b := _batch(con, kind, sha):
            return {**b, "new": False}
    rows, bad = (validate_parta if kind == "parta" else validate_partb)(files)
    if bad:
        raise IngestError(f"{source}: rejected, nothing stored", bad)
    counts = {k: len(v) for k, v in rows.items()}
    at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    with _tx() as con:
        if b := _batch(con, kind, sha):  # another process stored it while this one validated
            return {**b, "new": False}
        bid = con.execute("INSERT INTO ingest_batches (kind, source, sha256, counts, ingested_at) VALUES (?, ?, ?, ?, ?)",
                          (kind, str(pathlib.Path(source).resolve()), sha, json.dumps(counts), at)).lastrowid
        con.executemany("INSERT INTO ingest_rows (batch_id, dataset, seq, row) VALUES (?, ?, ?, ?)",
                        ((bid, ds, i, json.dumps(r, ensure_ascii=False)) for ds, rs in rows.items() for i, r in enumerate(rs)))
    return {"batch_id": bid, "kind": kind, "source": str(pathlib.Path(source).resolve()), "sha256": sha,
            "counts": counts, "ingested_at": at, "new": True}


def load(source: str | pathlib.Path) -> dict[str, list[dict]]:
    """The stored rows for a folder's current files, ingesting them first if they are new.

    Args:
        source: a Part A or Part B data folder.
    Returns:
        Dataset name -> rows, in file order (see validate_parta and validate_partb for the names).
    Raises:
        IngestError: the files are new and fail a check.
    """
    b = ingest(source)
    out = {k: [] for k in b["counts"]}
    with _tx() as con:
        for ds, row in con.execute("SELECT dataset, row FROM ingest_rows WHERE batch_id = ? ORDER BY dataset, seq",
                                   (b["batch_id"],)):
            out[ds].append(json.loads(row))
    return out
