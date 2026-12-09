"""DATEV EXTF Buchungsstapel export and structural validation."""

from __future__ import annotations

import csv
import io
import json
import os
import unittest
from pathlib import Path

from support import FIXTURES, CliTestCase, small_business_sale

from bookkeeping_core.datev import COL, DATEV_COLUMNS, validate_extf


def stamp_expense(event_id: str) -> dict:
    return {
        "schema": "bookkeeper.event.v1",
        "event_id": event_id,
        "type": "expense_paid",
        "occurred_at": "2026-12-04T15:30:00Z",
        "source": "test",
        "source_id": event_id,
        "idempotency_key": f"test-stamp:{event_id}",
        "currency": "EUR",
        "counterparty": {"role": "supplier", "name": "Deutsche Post"},
        "document": {"kind": "receipt", "number": "SHEET-1", "date": "2026-12-04", "file": "/synthetic/stamp.pdf", "sha256": "c" * 64},
        "payment": {"method": "internetmarke", "paid_at": "2026-12-04", "amount_cents": 180},
        "tax_case": "no_input_vat",
        "lines": [{"description": "Internetmarke", "quantity": 1, "gross_cents": 180, "net_cents": 180, "tax_cents": 0, "tax_rate_bp": 0, "account": "4300"}],
    }


class DatevExportTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init()
        events = [small_business_sale("sale-101", gross=1_990), stamp_expense("stamp-101")]
        self.cli("import-events", *self.common(), str(self.write_events("e.jsonl", events)))
        self.cli("reverse", "sale-101", "--reason", "Rückgabe", "--date", "2026-12-06", *self.common())

    def export(self) -> tuple[bytes, list[list[str]]]:
        out = self.root / "out"
        out.mkdir()
        result = self.cli("datev-export", *self.common(), "--year", "2026", "--output", str(out))
        data = Path(result["output"]).read_bytes()
        records = list(csv.reader(io.StringIO(data.decode("cp1252"), newline=""), delimiter=";"))
        return data, [r for r in records if r]

    def test_structure_matches_extf_reference_layout(self) -> None:
        data, records = self.export()
        self.assertEqual(validate_extf(data), {})
        header, columns, rows = records[0], records[1], records[2:]
        self.assertEqual(header[:5], ["EXTF", "700", "21", "Buchungsstapel", "13"])
        self.assertEqual(len(header), 31)
        self.assertEqual((header[12], header[13], header[14], header[15]), ("20260101", "4", "20260101", "20261231"))
        self.assertEqual(columns, list(DATEV_COLUMNS))
        self.assertIn(b"\r\n", data)
        self.assertEqual(len(rows), 3)
        sale, stamp, storno = rows
        self.assertEqual((sale[COL["Umsatz"]], sale[COL["Soll-/Haben-Kennzeichen"]]), ("19,90", "S"))
        self.assertEqual((sale[COL["Konto"]], sale[COL["Gegenkonto (ohne BU-Schlüssel)"]]), ("1802", "4185"))
        self.assertEqual(sale[COL["BU-Schlüssel"]], "")
        self.assertEqual(sale[COL["Belegdatum"]], "0312")
        self.assertEqual(sale[COL["Leistungsdatum"]], "01122026")
        self.assertEqual((stamp[COL["Gegenkonto (ohne BU-Schlüssel)"]], stamp[COL["Soll-/Haben-Kennzeichen"]]), ("6800", "H"))
        self.assertEqual((storno[COL["Soll-/Haben-Kennzeichen"]], storno[COL["Belegfeld 1"]]), ("H", sale[COL["Belegfeld 1"]]))
        self.assertTrue(storno[COL["Buchungstext"]].startswith("Storno "))
        self.assertEqual(storno[COL["Belegdatum"]], "0612")
        # text columns quoted, numbers not
        self.assertTrue(data.decode("cp1252").splitlines()[2].startswith('19,90;"S";"EUR";'))

    def test_refuses_overwrite_and_validates_cli(self) -> None:
        data, _ = self.export()
        target = next((self.root / "out").iterdir())
        again = self.cli("datev-export", *self.common(), "--year", "2026", "--output", str(target), expect=2)
        self.assertEqual(again["error"], "datev_output_exists")
        self.assertTrue(self.cli("datev-validate", str(target), "--json")["ok"])

    def test_validator_flags_broken_files(self) -> None:
        data, _ = self.export()
        text = data.decode("cp1252").replace('"S";"EUR"', '"X";"EUR"', 1).replace(';"EXTF";', ";")
        issues = validate_extf(text.replace("19,90", "19.90").encode("cp1252"))
        self.assertIn("side", issues)
        self.assertIn("amount_format", issues)
        bu = data.decode("cp1252").splitlines()
        fields = bu[2].split(";")
        fields[COL["BU-Schlüssel"]] = "9"
        bu[2] = ";".join(fields)
        self.assertIn("bu_key_with_small_business", validate_extf("\r\n".join(bu).encode("cp1252")))


@unittest.skipUnless(
    os.environ.get("BOOKKEEPER_EXTF_REFERENCE_DIR"),
    "set BOOKKEEPER_EXTF_REFERENCE_DIR to a folder with real EXTF files (never committed)",
)
class LocalReferenceTests(unittest.TestCase):
    """Run locally against sevDesk's EXTF files; prints counts only."""

    def test_reference_files_pass_the_same_validator(self) -> None:
        folder = Path(os.environ["BOOKKEEPER_EXTF_REFERENCE_DIR"])
        files = sorted(folder.glob("EXTF_Buchungsstapel_*.csv"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(file=path.name):
                self.assertEqual(validate_extf(path.read_bytes(), small_business=True), {})
