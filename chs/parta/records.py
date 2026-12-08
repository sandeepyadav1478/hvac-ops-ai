"""Customer, machine and ticket records (CHS's JSON files, as stored by the ingestion pipeline). Pure lookups, no AI."""
import json
import pathlib
import re
import unicodedata

from chs.llm import ROOT

DATA = ROOT / "sample_data" / "partA"


def norm_phone(p: str) -> str:
    p = re.sub(r"[^\d+]", "", p or "")
    if p.startswith("00"):
        p = "+" + p[2:]
    elif p.startswith("05"):  # local UAE mobile format
        p = "+971" + p[1:]
    return p


def norm_serial(s: str) -> str:
    """'cr md 6603', 'CR-MD-6603' and Arabic-Indic digits all compare equal."""
    s = "".join(str(unicodedata.digit(c)) if c.isdigit() else c for c in (s or ""))
    return re.sub(r"[^A-Z0-9]", "", s.upper())


class Records:
    def __init__(self, data_dir: pathlib.Path = DATA):
        """Load the records from the folder's ingested batch, ingesting the folder first if it is new.

        Args:
            data_dir: Part A folder. Customers, machines, contracts and open tickets come from its
                stored batch; the ticket schema and service policy are config and are read as files.
        Raises:
            IngestError: the folder's records fail validation (see chs/ingest.py).
        """
        from chs import ingest  # here, not at the top: ingest imports this module
        rows = ingest.load(data_dir)
        self.customers, self.machines, self.open_tickets = rows["customers"], rows["machines"], rows["open_tickets"]
        self.contracts = {c["contract_id"]: c for c in rows["contracts"]}
        self.ticket_schema = json.loads((data_dir / "ticket_schema.json").read_text(encoding="utf-8"))
        self.policy = (data_dir / "service_policy.md").read_text(encoding="utf-8")

    def customer_by_phone(self, phone: str):
        """(customer, contact) when the number is an authorised contact, else (None, None)."""
        phone = norm_phone(phone)
        for c in self.customers:
            for contact in c["contacts"]:
                if norm_phone(contact["phone"]) == phone and contact.get("authorised"):
                    return c, contact
        return None, None

    def machines_for(self, customer: dict) -> list[dict]:
        sites = {s["site_id"] for s in customer["sites"]}
        return [m for m in self.machines if m["site_id"] in sites]

    def machine_by_serial(self, serial: str):
        key = norm_serial(serial)
        return next((m for m in self.machines if key and norm_serial(m["serial"]) == key), None)

    def open_tickets_for(self, customer_id: str) -> list[dict]:
        return [t for t in self.open_tickets if t["customer_id"] == customer_id]

    def contract_label(self, machine: dict) -> str:
        cid = machine.get("contract_id")
        return self.contracts[cid]["label"] if cid in self.contracts else "No contract on record"

    def private_strings(self, except_customer: dict | None = None) -> list[str]:
        """Names and serials the assistant must never show to someone who is not their owner."""
        out = []
        for c in self.customers:
            if except_customer and c["customer_id"] == except_customer["customer_id"]:
                continue
            out += [c["name"]] + [k["name"] for k in c["contacts"]] + [s["name"] for s in c["sites"]]
            out += [m["serial"] for m in self.machines_for(c)]
        return out
