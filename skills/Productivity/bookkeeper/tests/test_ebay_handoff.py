"""End-to-end handoff: eBay workflow booking events -> bookkeeper.

Uses the real event builders of ``ebay-invoice-export`` and the real outbox
importer of ``ebay-invoice-print`` with synthetic orders and stamp jobs only.
Skipped when the sibling skills are not next to this package (repository or
installed layout).
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path

from support import CLI, FIXTURES, CliTestCase

PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def _first(*candidates: Path) -> Path | None:
    return next((path for path in candidates if path.is_file()), None)


EXPORT_SCRIPTS = _first(
    PACKAGE_ROOT.parent / "ebay-invoice-export" / "scripts" / "ebay_invoice_export" / "booking_events.py",
)
WORKFLOW = _first(
    PACKAGE_ROOT.parents[1] / "Workflows" / "ebay-invoice-print" / "scripts" / "run_workflow.py",
    PACKAGE_ROOT.parent / "ebay-invoice-print" / "scripts" / "run_workflow.py",
)


def _load_workflow():
    spec = importlib.util.spec_from_file_location("run_workflow_handoff", WORKFLOW)
    module = importlib.util.module_from_spec(spec)
    sys.modules["run_workflow_handoff"] = module
    spec.loader.exec_module(module)
    return module


def synthetic_order(order_id: str, *, discount: str | None = None) -> dict:
    pricing = {
        "total": {"value": "21.70" if not discount else "20.70", "currency": "EUR"},
        "deliveryCost": {"value": "1.80", "currency": "EUR"},
    }
    if discount:
        pricing["priceDiscount"] = {"value": discount, "currency": "EUR"}
    return {
        "orderId": order_id,
        "creationDate": "2026-12-01T09:00:00.000Z",
        "pricingSummary": pricing,
        "buyer": {
            "buyerRegistrationAddress": {
                "fullName": "Erika Beispiel",
                "contactAddress": {
                    "addressLine1": "Teststraße 2",
                    "postalCode": "54321",
                    "city": "Beispielstadt",
                    "countryCode": "DE",
                },
            }
        },
        "lineItems": [
            {"title": "Testartikel", "quantity": 1, "lineItemCost": {"value": "19.90", "currency": "EUR"}}
        ],
    }


@unittest.skipUnless(EXPORT_SCRIPTS and WORKFLOW, "eBay sibling skills not present")
class EbayHandoffTests(CliTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sys.path.insert(0, str(EXPORT_SCRIPTS.parents[1]))
        from ebay_invoice_export import booking_events, ebay, models  # noqa: PLC0415
        from ebay_invoice_export.config import Seller  # noqa: PLC0415

        cls.booking_events = booking_events
        cls.ebay = ebay
        cls.models = models
        cls.seller = Seller(name="Muster Versand", street="Beispielweg 1", postal_code="12345", city="Musterstadt", tax_id="00/000/00000")
        cls.workflow = _load_workflow()

    def setUp(self) -> None:
        super().setUp()
        self.init()
        self.state = self.root / "state"
        self.pending, self.imported = self.workflow._outbox(self.state)
        self.pdfs = self.root / "pdf"
        self.pdfs.mkdir()

    def sale(self, order_id: str, number: str, **kwargs) -> dict:
        order = self.ebay.map_order(synthetic_order(order_id, **kwargs))
        payload = self.models.build_invoice_payload(order, self.seller, number, "2026-12-03", True, 1900)
        pdf = self.pdfs / f"Rechnung-{number}.pdf"
        pdf.write_bytes(b"%PDF-1.4 synthetic " + number.encode())
        return self.booking_events.sales_event(payload, pdf_path=pdf, occurred_at="2026-12-03T14:30:00Z")

    def stamps(self) -> list[dict]:
        sheet = self.pdfs / "marken.pdf"
        sheet.write_bytes(b"%PDF-1.4 synthetic stamps")
        job = {
            "status": "purchased",
            "purchased_cents": 360,
            "job_file": str(self.root / "job-20261203.json"),
            "sheets": [{"sheet_id": "S1", "pdf_path": str(sheet), "total_eur": "3,60"}],
        }
        return self.booking_events.stamp_events(job, occurred_at="2026-12-03T14:31:00Z")

    def run_import(self) -> tuple[dict, int]:
        return self.workflow._bookkeeping_import(CLI, self.state, config=str(self.config), db=self.db)

    def counts(self) -> dict[str, int]:
        with closing(sqlite3.connect(self.db)) as connection:
            return {
                "events": connection.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                "entries": connection.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0],
                "audit": connection.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0],
            }

    def test_sale_discounted_sale_and_stamp_import_once(self) -> None:
        events = [self.sale("01-00001-00001", "9001"), self.sale("01-00001-00002", "9002", discount="-1.00"), *self.stamps()]
        outbox_file = self.pending / "run-20261203-153000.jsonl"
        self.booking_events.append_jsonl(outbox_file, events)
        summary, code = self.run_import()
        self.assertEqual(code, 0, summary)
        self.assertEqual((summary["imported"], summary["duplicates"], summary["error_count"]), (3, 0, 0))
        self.assertFalse(outbox_file.exists())
        self.assertTrue((self.imported / outbox_file.name).exists())

        euer = self.cli("euer", *self.common(), "--year", "2026", "--format", "json", "--output", str(self.root / "e.json"))
        self.assertEqual(euer["revenue_cents"], 2170 + 2070)
        self.assertEqual(euer["expenses_cents"], 360)
        before = self.counts()

        # Second delivery of the same events (e.g. a retried run) is idempotent.
        shutil.copy(self.imported / outbox_file.name, self.pending / "retry.jsonl")
        summary, code = self.run_import()
        self.assertEqual(code, 0, summary)
        self.assertEqual((summary["imported"], summary["duplicates"]), (0, 3))
        self.assertEqual(self.counts(), before)
        self.assertTrue(self.cli("verify", *self.common())["ok"])

    def test_ebay_fee_from_payment_export_books_once(self) -> None:
        # The workflow emits no fee events; eBay fees arrive via the eBay
        # payments export and are booked explicitly.
        self.cli("import-csv", *self.common(), "--account", "ebay", str(FIXTURES / "sevdesk_ebay_transactions.csv"))
        fee = [r for r in self.cli("transactions", *self.common())["transactions"] if r["amount_cents"] == -420][0]
        self.cli("book-transaction", fee["tx_key"], "--expense-account", "4400", *self.common())
        self.cli("import-csv", *self.common(), "--account", "ebay", str(FIXTURES / "sevdesk_ebay_transactions.csv"))
        self.cli("book-transaction", fee["tx_key"], "--expense-account", "4400", *self.common())
        self.assertEqual(self.counts()["events"], 1)

    def test_invalid_event_keeps_file_in_outbox(self) -> None:
        bad = self.sale("01-00001-00003", "9003")
        bad["payment"]["amount_cents"] += 1
        outbox_file = self.pending / "run-bad.jsonl"
        self.booking_events.append_jsonl(outbox_file, [bad])
        summary, code = self.run_import()
        self.assertNotEqual(code, 0)
        self.assertEqual(summary["error_count"], 1)
        self.assertTrue(outbox_file.exists())
