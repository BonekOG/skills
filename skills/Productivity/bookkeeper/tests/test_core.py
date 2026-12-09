"""Public-seam tests for the EÜR bookkeeping core."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
CLI = PACKAGE_ROOT / "scripts" / "bookkeeping.py"
SHA256 = "a" * 64
sys.path.insert(0, str(PACKAGE_ROOT / "scripts"))

from bookkeeping_core.money import format_eur  # noqa: E402


def sales_event(
    *,
    event_id: str,
    idempotency_key: str,
    tax_case: str = "standard_19",
    net: int = 10_000,
    tax: int = 1_900,
    rate: int = 1_900,
    account: str = "4000",
) -> dict[str, Any]:
    gross = net + tax
    return {
        "schema": "bookkeeper.event.v1",
        "event_id": event_id,
        "type": "sales_invoice_paid",
        "occurred_at": "2026-12-03T10:15:00Z",
        "source": "test-export",
        "source_id": f"ORDER-{event_id}",
        "idempotency_key": idempotency_key,
        "currency": "EUR",
        "counterparty": {
            "role": "customer",
            "name": "Example Customer",
            "street": "Example Street 1",
            "postal_code": "10115",
            "city": "Berlin",
            "country": "DE",
        },
        "document": {
            "kind": "sales_invoice",
            "number": f"INV-{event_id}",
            "date": "2026-12-03",
            "service_date": "2026-12-01",
            "file": "/private/invoice.pdf",
            "sha256": SHA256,
        },
        "payment": {
            "method": "bank",
            "paid_at": "2026-12-03",
            "amount_cents": gross,
        },
        "tax_case": tax_case,
        "lines": [
            {
                "description": "Article",
                "quantity": 1,
                "gross_cents": gross,
                "net_cents": net,
                "tax_cents": tax,
                "tax_rate_bp": rate,
                "account": account,
            }
        ],
    }


def expense_event(
    *,
    event_id: str,
    tax_case: str = "no_input_vat",
    net: int = 10_000,
    tax: int = 1_900,
    rate: int = 1_900,
) -> dict[str, Any]:
    gross = net + tax
    return {
        "schema": "bookkeeper.event.v1",
        "event_id": event_id,
        "type": "expense_paid",
        "occurred_at": "2026-12-04T08:00:00+00:00",
        "source": "receipt-mailbox",
        "source_id": f"RECEIPT-{event_id}",
        "idempotency_key": f"receipt:{event_id}",
        "currency": "EUR",
        "counterparty": {
            "role": "supplier",
            "name": "Deutsche Post",
        },
        "document": {
            "kind": "receipt",
            "number": f"REC-{event_id}",
            "date": "2026-12-04",
            "file": "/private/stamp.pdf",
            "sha256": SHA256,
        },
        "payment": {
            "method": "bank",
            "paid_at": "2026-12-04",
            "amount_cents": gross,
        },
        "tax_case": tax_case,
        "lines": [
            {
                "description": "Postage",
                "quantity": 1,
                "gross_cents": gross,
                "net_cents": net,
                "tax_cents": tax,
                "tax_rate_bp": rate,
                "account": "4300",
            }
        ],
    }


class BookkeepingCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "bookkeeping.sqlite3"
        self.config = self.root / "config.toml"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_cli(self, *arguments: str) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        command = [sys.executable, str(CLI), *arguments]
        completed = subprocess.run(command, text=True, capture_output=True, check=False)
        payload = json.loads(completed.stdout) if completed.stdout.strip().startswith("{") else {}
        return completed, payload

    def init_db(self) -> None:
        self.config.write_text(
            """
[shop]
name = "Test Company"
street = "Test Street 1"
postal_code = "10115"
city = "Berlin"
country = "DE"
tax_id = "12/345/67890"
vat_id = "DE123456789"

[invoice]
small_business = true

[bookkeeping]
fiscal_year = 2026
database = "bookkeeping.sqlite3"
""".strip()
            + "\n",
            encoding="utf-8",
        )
        completed, payload = self.run_cli(
            "init",
            "--config",
            str(self.config),
            "--db",
            str(self.db),
            "--json",
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["accounts"], 17)
        self.assertEqual(Path(payload["config_path"]), self.config.resolve())
        self.assertTrue(payload["small_business"])

    def test_init_uses_database_and_small_business_from_profile(self) -> None:
        config = self.root / "central.toml"
        config.write_text(
            """
[shop]
name = "Test Company"
street = "Test Street 1"
postal_code = "10115"
city = "Berlin"
country = "DE"
tax_id = "12/345/67890"

[invoice]
small_business = true

[bookkeeping]
database = "data/ledger.sqlite3"
""".strip()
            + "\n",
            encoding="utf-8",
        )
        completed, payload = self.run_cli(
            "init", "--config", str(config), "--json"
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(payload["small_business"])
        self.assertTrue((self.root / "data/ledger.sqlite3").is_file())

    def write_jsonl(self, name: str, events: list[dict[str, Any]]) -> Path:
        path = self.root / name
        path.write_text(
            "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events),
            encoding="utf-8",
        )
        return path

    def import_events(self, *paths: Path) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        return self.run_cli(
            "import-events",
            "--db",
            str(self.db),
            "--json",
            *(str(path) for path in paths),
        )

    def test_init_and_import_idempotency(self) -> None:
        self.init_db()
        event = sales_event(event_id="01J-TEST-1", idempotency_key="sale:1")
        first = self.write_jsonl("first.jsonl", [event])
        completed, payload = self.import_events(first)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(payload["imported"], 1)

        completed, payload = self.import_events(first)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(payload["duplicates"], 1)
        self.assertNotIn("INV-01J-TEST-1", completed.stdout)

        changed = sales_event(
            event_id="01J-TEST-1",
            idempotency_key="sale:1",
            net=20_000,
            tax=3_800,
        )
        conflict = self.write_jsonl("conflict.jsonl", [changed])
        completed, payload = self.import_events(conflict)
        self.assertEqual(completed.returncode, 3)
        self.assertEqual(payload["errors"][0]["error"], "idempotency_payload_conflict")

        completed, checked = self.run_cli("check", "--db", str(self.db), "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(checked["events"], 1)
        self.assertNotIn("payload_json", checked)

    def test_legacy_event_schema_is_still_accepted(self) -> None:
        self.init_db()
        event = sales_event(event_id="LEGACY-1", idempotency_key="sale:legacy")
        event["schema"] = "euer-bookkeeping.event.v1"
        completed, payload = self.import_events(
            self.write_jsonl("legacy.jsonl", [event])
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(payload["imported"], 1)

    def test_negative_profit_formatting_is_supported(self) -> None:
        self.assertEqual(format_eur(-12_345), "-123.45")

    def test_small_business_sale(self) -> None:
        self.init_db()
        event = sales_event(
            event_id="SMALL-1",
            idempotency_key="sale:small",
            tax_case="small_business",
            net=5_000,
            tax=0,
            rate=0,
            account="4030",
        )
        completed, payload = self.import_events(self.write_jsonl("small.jsonl", [event]))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(payload["imported"], 1)
        with closing(sqlite3.connect(self.db)) as connection:
            rows = connection.execute(
                """
                SELECT a.code, jl.debit_cents, jl.credit_cents
                FROM journal_lines AS jl JOIN accounts AS a ON a.code = jl.account_code
                ORDER BY jl.line_no
                """
            ).fetchall()
        self.assertIn(("9000", 5_000, 0), rows)
        self.assertIn(("4030", 0, 5_000), rows)

    def test_standard_19_sale_and_vat_split(self) -> None:
        self.init_db()
        event = sales_event(event_id="STD-1", idempotency_key="sale:standard")
        completed, _ = self.import_events(self.write_jsonl("standard.jsonl", [event]))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        with closing(sqlite3.connect(self.db)) as connection:
            rows = connection.execute(
                """
                SELECT a.code, jl.debit_cents, jl.credit_cents
                FROM journal_lines AS jl JOIN accounts AS a ON a.code = jl.account_code
                ORDER BY jl.line_no
                """
            ).fetchall()
        self.assertEqual(
            rows,
            [("9000", 11_900, 0), ("4000", 0, 10_000), ("9200", 0, 1_900)],
        )

    def test_generic_standard_rate_and_tax_free_sales(self) -> None:
        self.init_db()
        events = [
            sales_event(
                event_id="GENERIC-1",
                idempotency_key="sale:generic",
                tax_case="standard",
                net=10_000,
                tax=500,
                rate=500,
                account="4000",
            ),
            sales_event(
                event_id="FREE-1",
                idempotency_key="sale:free",
                tax_case="tax_free",
                net=8_000,
                tax=0,
                rate=0,
                account="4020",
            ),
        ]
        completed, payload = self.import_events(
            self.write_jsonl("generic-and-free.jsonl", events)
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(payload["imported"], 2)
        with closing(sqlite3.connect(self.db)) as connection:
            rows = connection.execute(
                """
                SELECT a.code, jl.debit_cents, jl.credit_cents, jl.tax_rate_bp
                FROM journal_lines AS jl JOIN accounts AS a ON a.code = jl.account_code
                ORDER BY jl.line_no
                """
            ).fetchall()
        self.assertIn(("4000", 0, 10_000, 500), rows)
        self.assertIn(("9200", 0, 500, 500), rows)
        self.assertIn(("4020", 0, 8_000, 0), rows)

    def test_reinit_preserves_existing_settings(self) -> None:
        self.init_db()
        completed, payload = self.run_cli(
            "init", "--config", str(self.config), "--db", str(self.db), "--json"
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(payload["small_business"])
        self.assertEqual(payload["fiscal_year"], 2026)

    def test_non_deductible_expense_books_gross_without_input_vat(self) -> None:
        self.init_db()
        event = expense_event(event_id="EXP-1")
        event["document"]["service_date"] = ""
        completed, _ = self.import_events(self.write_jsonl("expense.jsonl", [event]))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        with closing(sqlite3.connect(self.db)) as connection:
            rows = connection.execute(
                """
                SELECT a.code, jl.debit_cents, jl.credit_cents
                FROM journal_lines AS jl JOIN accounts AS a ON a.code = jl.account_code
                ORDER BY jl.line_no
                """
            ).fetchall()
            supplier = connection.execute(
                "SELECT street, postal_code, city, country FROM parties WHERE role = 'supplier'"
            ).fetchone()
        self.assertIn(("4300", 11_900, 0), rows)
        self.assertIn(("9000", 0, 11_900), rows)
        self.assertNotIn("9100", {row[0] for row in rows})
        self.assertEqual(supplier, ("", "", "", ""))

    def test_euer_totals_and_verify(self) -> None:
        self.init_db()
        events = [
            sales_event(event_id="E-1", idempotency_key="sale:1"),
            sales_event(
                event_id="E-2",
                idempotency_key="sale:small",
                tax_case="small_business",
                net=5_000,
                tax=0,
                rate=0,
                account="4030",
            ),
            expense_event(event_id="E-3"),
        ]
        completed, _ = self.import_events(self.write_jsonl("all.jsonl", events))
        self.assertEqual(completed.returncode, 0, completed.stderr)

        report_path = self.root / "euer.json"
        completed, _ = self.run_cli(
            "euer",
            "--db",
            str(self.db),
            "--year",
            "2026",
            "--format",
            "json",
            "--output",
            str(report_path),
            "--json",
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["revenue_cents"], 15_000)
        self.assertEqual(report["expenses_cents"], 11_900)
        self.assertEqual(report["profit_cents"], 3_100)
        self.assertTrue(report["groups"])
        self.assertTrue(report["accounts"])
        self.assertEqual(report["months"][0]["month"], "2026-12")

        html_path = self.root / "euer.html"
        completed, _ = self.run_cli(
            "euer",
            "--db",
            str(self.db),
            "--year",
            "2026",
            "--format",
            "html",
            "--output",
            str(html_path),
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Einnahmenüberschussrechnung", html_path.read_text(encoding="utf-8"))

        completed, verified = self.run_cli("verify", "--db", str(self.db), "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(verified["ok"])
        self.assertTrue(all(verified["checks"].values()))


if __name__ == "__main__":
    unittest.main()
