"""Shared synthetic helpers for the bookkeeper tests (no real data)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
CLI = PACKAGE_ROOT / "scripts" / "bookkeeping.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(PACKAGE_ROOT / "scripts"))

CONFIG_TOML = """
[shop]
name = "Muster Versand"
street = "Beispielweg 1"
postal_code = "12345"
city = "Musterstadt"
country = "DE"
tax_id = "00/000/00000"

[invoice]
small_business = true

[bookkeeping]
fiscal_year = 2026
database = "bookkeeping.sqlite3"
"""


def small_business_sale(event_id: str, *, gross: int = 1_990, paid_at: str = "2026-12-03") -> dict[str, Any]:
    return {
        "schema": "bookkeeper.event.v1",
        "event_id": event_id,
        "type": "sales_invoice_paid",
        "occurred_at": f"{paid_at}T10:00:00Z",
        "source": "test",
        "source_id": f"ORDER-{event_id}",
        "idempotency_key": f"test-sale:{event_id}",
        "currency": "EUR",
        "counterparty": {
            "role": "customer",
            "name": "Erika Beispiel",
            "street": "Teststraße 2",
            "postal_code": "54321",
            "city": "Beispielstadt",
            "country": "DE",
        },
        "document": {
            "kind": "sales_invoice",
            "number": f"9{event_id[-3:]}",
            "date": paid_at,
            "service_date": "2026-12-01",
            "file": "/synthetic/invoice.pdf",
            "sha256": "b" * 64,
        },
        "payment": {"method": "ebay", "paid_at": paid_at, "amount_cents": gross},
        "tax_case": "small_business",
        "lines": [
            {
                "description": "Testartikel",
                "quantity": 1,
                "gross_cents": gross,
                "net_cents": gross,
                "tax_cents": 0,
                "tax_rate_bp": 0,
                "account": "4030",
            }
        ],
    }


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "bookkeeping.sqlite3"
        self.config = self.root / "config.toml"
        self.config.write_text(CONFIG_TOML.strip() + "\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def cli(self, *arguments: str, expect: int | None = 0, env: dict[str, str] | None = None) -> dict[str, Any]:
        command = [sys.executable, str(CLI), *arguments]
        completed = subprocess.run(command, text=True, capture_output=True, check=False, env=env)
        if expect is not None:
            self.assertEqual(completed.returncode, expect, completed.stdout + completed.stderr)
        return json.loads(completed.stdout) if completed.stdout.strip().startswith("{") else {}

    def common(self) -> list[str]:
        return ["--config", str(self.config), "--db", str(self.db), "--json"]

    def init(self) -> None:
        self.cli("init", *self.common())

    def write_events(self, name: str, events: list[dict[str, Any]]) -> Path:
        path = self.root / name
        path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")
        return path
