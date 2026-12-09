from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from ebay_invoice_export.booking_events import (  # noqa: E402
    append_jsonl,
    sales_event,
    stamp_event,
)


class BookingEventTests(unittest.TestCase):
    def test_sales_event_is_private_idempotent_and_balanced(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            pdf = Path(temp) / "invoice.pdf"
            pdf.write_bytes(b"example pdf")
            payload = {
                "invoice_number": "2026-0001",
                "invoice_date": "2026-12-03",
                "service_date": "2026-12-01",
                "order_id": "ORDER-1",
                "buyer": {"name": "Example", "country": "DE"},
                "totals": {"gross_cents": 11900},
                "lines": [
                    {
                        "description": "Article",
                        "quantity": 1,
                        "gross_cents": 11900,
                        "net_cents": 10000,
                        "tax_cents": 1900,
                        "tax_rate_bp": 1900,
                    }
                ],
                "tax_note": "",
            }
            event = sales_event(payload, pdf_path=pdf, occurred_at="2026-12-03T12:00:00Z")
            self.assertEqual(event["schema"], "bookkeeper.event.v1")
            self.assertEqual(event["tax_case"], "standard_19")
            self.assertEqual(event["idempotency_key"], "ebay-invoice:ORDER-1")
            self.assertEqual(
                event["document"]["sha256"],
                "f0e0e0365e899bc3c990a05b651f401cd89ff7769b5aba3d4618416ed7c1b002",
            )
            self.assertEqual(len(event["document"]["sha256"]), 64)
            self.assertEqual(event["lines"][0]["net_cents"] + event["lines"][0]["tax_cents"], 11900)

    def test_jsonl_append_is_idempotent_only_at_importer(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            event = {"event_id": "one", "idempotency_key": "key"}
            append_jsonl(path, [event])
            append_jsonl(path, [event])
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(json.loads(lines[0]), event)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_stamp_event_skips_zero_and_duplicate(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            pdf = Path(temp) / "stamp.pdf"
            pdf.write_bytes(b"%PDF-1.4 stamp")
            job = {"job_file": "example.job.json", "purchased_cents": 0}
            self.assertIsNone(stamp_event(job))
            job["purchased_cents"] = 115
            job["status"] = "duplicate"
            self.assertIsNone(stamp_event(job))
            job["status"] = "bought"
            job["sheets"] = [
                {"sheet_id": "sheet-1", "pdf_path": str(pdf), "total_eur": "1.15"}
            ]
            event = stamp_event(job, occurred_at="2026-12-03T12:00:00Z")
            self.assertIsNotNone(event)
            self.assertEqual(event["lines"][0]["account"], "4300")
            self.assertEqual(event["payment"]["amount_cents"], 115)
            self.assertEqual(len(event["document"]["sha256"]), 64)
            self.assertTrue(event["document"]["file"].endswith("stamp.pdf"))


if __name__ == "__main__":
    unittest.main()
