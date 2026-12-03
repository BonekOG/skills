from __future__ import annotations

import csv
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE_ROOT / "scripts"))

from bookkeeping_core.db import SCHEMA_SQL  # noqa: E402
from bookkeeping_core.z3 import export_package  # noqa: E402


EXPECTED_CSV_FILES = {
    "belege.csv",
    "konten.csv",
    "buchungen.csv",
    "buchungszeilen.csv",
    "beleg_buchung.csv",
    "stammdaten.csv",
}
EXPECTED_DOCUMENTS = {
    "belege/document-1__invoice.pdf",
}
GENERATED_AT = datetime(2026, 12, 3, 10, 15, 0, tzinfo=timezone.utc)


class Z3ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary_directory = tempfile.TemporaryDirectory()
        cls.temp_path = Path(cls.temporary_directory.name)
        cls.database_path = cls.temp_path / "bookkeeping.sqlite3"
        cls.connection = sqlite3.connect(cls.database_path)
        cls.connection.row_factory = sqlite3.Row
        cls.connection.executescript(SCHEMA_SQL)
        cls._seed_database()
        cls.output_path = cls.temp_path / "Z3-2026"
        cls.result = export_package(
            cls.connection,
            year=2026,
            output=cls.output_path,
            generated_at=GENERATED_AT,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.connection.close()
        cls.temporary_directory.cleanup()

    @classmethod
    def _seed_database(cls) -> None:
        invoice_bytes = b"%PDF-1.4 invoice"
        old_invoice_bytes = b"%PDF-1.4 old invoice"
        (cls.temp_path / "invoice.pdf").write_bytes(invoice_bytes)
        (cls.temp_path / "old-invoice.pdf").write_bytes(old_invoice_bytes)
        invoice_sha = hashlib.sha256(invoice_bytes).hexdigest()
        old_invoice_sha = hashlib.sha256(old_invoice_bytes).hexdigest()
        cls.connection.executemany(
            """
            INSERT INTO accounts(code, name, kind, euer_group, sort_order)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                ("4000", "Erlöse 19 %", "revenue", "revenue_19", 4000),
                ("9000", "Bank", "asset", "asset", 9000),
                ("9200", "Umsatzsteuer", "vat_output", "vat_output", 9200),
            ),
        )
        cls.connection.executemany(
            "INSERT INTO settings(key, value) VALUES (?, ?)",
            (
                ("company_name", "Example Customer GmbH"),
                ("fiscal_year", "2026"),
                ("small_business", "0"),
                ("tax_id", "12/345/67890"),
            ),
        )
        cls.connection.executemany(
            """
            INSERT INTO documents(
                kind, number, document_date, service_date, source, source_id,
                original_path, sha256, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    "sales_invoice",
                    "2026-0001",
                    "2026-12-03",
                    "2026-12-01",
                    "test-source",
                    "ORDER-2026",
                    str(cls.temp_path / "invoice.pdf"),
                    invoice_sha,
                    "2026-12-03T11:00:00Z",
                ),
                (
                    "sales_invoice",
                    "2025-0001",
                    "2025-12-03",
                    None,
                    "test-source",
                    "ORDER-2025",
                    str(cls.temp_path / "old-invoice.pdf"),
                    old_invoice_sha,
                    "2025-12-03T11:00:00Z",
                ),
            ),
        )
        cls.connection.executemany(
            """
            INSERT INTO events(
                event_id, idempotency_key, type, occurred_at, source, source_id,
                payload_json, payload_sha256, imported_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    "event-2026",
                    "test:2026",
                    "sales_invoice_paid",
                    "2026-12-03T10:15:00Z",
                    "test-source",
                    "ORDER-2026",
                    json.dumps(
                        {
                            "tax_case": "standard_19",
                            "counterparty": {
                                "role": "customer",
                                "name": "Example Customer",
                                "street": "Example Street 1",
                                "postal_code": "10115",
                                "city": "Berlin",
                                "country": "DE",
                                "vat_id": "DE123456789",
                            },
                            "lines": [
                                {
                                    "net_cents": 10_000,
                                    "tax_cents": 1_900,
                                    "gross_cents": 11_900,
                                }
                            ],
                        }
                    ),
                    "c" * 64,
                    "2026-12-03T11:00:00Z",
                ),
                (
                    "event-2025",
                    "test:2025",
                    "sales_invoice_paid",
                    "2025-12-03T10:15:00Z",
                    "test-source",
                    "ORDER-2025",
                    json.dumps(
                        {
                            "tax_case": "standard_19",
                            "lines": [
                                {
                                    "net_cents": 500,
                                    "tax_cents": 0,
                                    "gross_cents": 500,
                                }
                            ],
                        }
                    ),
                    "d" * 64,
                    "2025-12-03T11:00:00Z",
                ),
            ),
        )
        cls.connection.executemany(
            """
            INSERT INTO journal_entries(entry_id, event_id, booking_date, description, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                ("entry-2026", "event-2026", "2026-12-03", "Test payment", "2026-12-03T11:00:00Z"),
                ("entry-2025", "event-2025", "2025-12-03", "Old payment", "2025-12-03T11:00:00Z"),
            ),
        )
        cls.connection.executemany(
            """
            INSERT INTO journal_lines(
                entry_id, line_no, account_code, debit_cents, credit_cents,
                tax_rate_bp, tax_case, document_id, memo
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ("entry-2026", 1, "9000", 11900, 0, 0, "standard_19", 1, "Zahlung"),
                (
                    "entry-2026",
                    2,
                    "4000",
                    0,
                    10000,
                    1900,
                    "standard_19",
                    1,
                    "Erlös; mit Semikolon",
                ),
                ("entry-2026", 3, "9200", 0, 1900, 1900, "standard_19", 1, "Umsatzsteuer"),
                ("entry-2025", 1, "9000", 500, 0, 0, "standard_19", 2, "Zahlung"),
                ("entry-2025", 2, "4000", 0, 500, 0, "standard_19", 2, "Erlös"),
            ),
        )
        cls.connection.commit()

    def test_expected_files_and_aggregate_result(self) -> None:
        expected = EXPECTED_CSV_FILES | {"index.xml", "manifest.json", "belege"}
        self.assertEqual(
            {path.name for path in self.output_path.iterdir()},
            expected,
        )
        self.assertTrue((self.output_path / "belege/document-1__invoice.pdf").is_file())
        self.assertFalse(self.result["ok"])
        self.assertEqual(self.result["year"], 2026)
        self.assertEqual(self.result["table_count"], 6)
        self.assertEqual(self.result["row_count"], 13)
        self.assertFalse(self.result["dtd_included"])
        self.assertEqual(self.result["documents_included"], 1)
        self.assertEqual(self.result["documents_missing"], 0)
        self.assertEqual(self.result["warning_codes"], ["official_dtd_missing"])
        self.assertEqual(
            set(self.result["files"]),
            EXPECTED_CSV_FILES | {"index.xml"},
        )
        for filename in self.result["files"]:
            self.assertNotIn("/", filename)
            self.assertNotIn("\\", filename)

    def test_index_xml_is_parseable_and_uses_dtd_element_order(self) -> None:
        tree = ET.parse(self.output_path / "index.xml")
        root = tree.getroot()
        self.assertEqual(root.tag, "DataSet")
        self.assertEqual([child.tag for child in root], ["Version", "DataSupplier", "Media"])
        self.assertEqual(root.findtext("Version"), "2026.1")
        self.assertEqual(root.findtext("DataSupplier/Name"), "Example Customer GmbH")
        self.assertEqual(root.findtext("Media/Name"), "Z3-Geschäftsjahr-2026")

        tables = root.findall("Media/Table")
        self.assertEqual(
            [table.findtext("URL") for table in tables],
            [
                "belege.csv",
                "konten.csv",
                "buchungen.csv",
                "buchungszeilen.csv",
                "beleg_buchung.csv",
                "stammdaten.csv",
            ],
        )
        for table in tables:
            children = [child.tag for child in table]
            self.assertEqual(
                children,
                [
                    "URL",
                    "Name",
                    "Description",
                    "UTF8",
                    "DecimalSymbol",
                    "DigitGroupingSymbol",
                    "Range",
                    "VariableLength",
                ],
            )
            self.assertEqual(table.findtext("Range/From"), "2")
            self.assertEqual(table.findtext("DecimalSymbol"), ",")
            self.assertEqual(table.findtext("DigitGroupingSymbol"), ".")
            variable = table.find("VariableLength")
            self.assertIsNotNone(variable)
            assert variable is not None
            self.assertEqual(variable.findtext("ColumnDelimiter"), ";")
            self.assertEqual(variable.findtext("RecordDelimiter"), "\r\n")
            self.assertEqual(variable.findtext("TextEncapsulator"), '"')
            self.assertEqual(
                [child.tag for child in variable][:4],
                [
                    "ColumnDelimiter",
                    "RecordDelimiter",
                    "TextEncapsulator",
                    "VariablePrimaryKey",
                ],
            )
            self.assertTrue(variable.findall("VariablePrimaryKey"))
            self.assertTrue(
                variable.findall("VariablePrimaryKey")
                or variable.findall("VariableColumn")
            )

        self.assertTrue(
            all(
                value.text == "YYYY-MM-DD"
                for value in root.findall(".//Date/Format")
            )
        )
        accuracy_by_column = {
            name.text: accuracy.text
            for column in root.findall(".//VariableColumn")
            if (name := column.find("Name")) is not None
            if (accuracy := column.find("Numeric/Accuracy")) is not None
        }
        self.assertEqual(accuracy_by_column["betrag_netto"], "2")
        self.assertEqual(accuracy_by_column["ust_betrag"], "2")
        self.assertEqual(accuracy_by_column["position"], "0")

    def test_csv_headers_crlf_and_numeric_format(self) -> None:
        expected_headers = {
            "belege.csv": [
                "beleg_id",
                "belegnummer",
                "belegart",
                "belegdatum",
                "leistungsdatum",
                "geschaeftspartner_rolle",
                "geschaeftspartner_name",
                "strasse",
                "postleitzahl",
                "ort",
                "land",
                "ust_id",
                "dateiname",
                "sha256",
                "quelle",
                "quellen_id",
                "erstellt_am",
            ],
            "konten.csv": [
                "konto_id",
                "kontonummer",
                "kontobezeichnung",
                "kontotyp",
                "euer_gruppe",
            ],
            "buchungen.csv": [
                "buchung_id",
                "event_id",
                "buchungsdatum",
                "geschaeftsfall",
                "quelle",
                "quellen_id",
                "waehrung",
                "betrag_netto",
                "ust_betrag",
                "betrag_brutto",
                "steuerfall",
                "importiert_am",
            ],
            "buchungszeilen.csv": [
                "buchungszeile_id",
                "buchung_id",
                "position",
                "konto_id",
                "soll_haben",
                "betrag_netto",
                "ust_satz_prozent",
                "ust_betrag",
                "betrag_brutto",
                "beschreibung",
            ],
            "beleg_buchung.csv": ["beleg_id", "buchung_id", "zuordnung_typ"],
            "stammdaten.csv": [
                "stammdaten_id",
                "kategorie",
                "schluessel",
                "wert",
                "wert_typ",
                "gueltig_ab",
            ],
        }
        for filename, expected in expected_headers.items():
            payload = (self.output_path / filename).read_bytes()
            self.assertEqual(payload.count(b"\n"), payload.count(b"\r\n"))
            rows = list(
                csv.reader(
                    io.StringIO(payload.decode("utf-8"), newline=""),
                    delimiter=";",
                )
            )
            self.assertEqual(rows[0], expected)

        line_rows = list(
            csv.DictReader(
                io.StringIO(
                    (self.output_path / "buchungszeilen.csv").read_text(
                        encoding="utf-8", newline=""
                    ),
                    newline="",
                ),
                delimiter=";",
            )
        )
        self.assertEqual([row["soll_haben"] for row in line_rows], ["S", "H", "H"])
        self.assertEqual(
            [row["betrag_netto"] for row in line_rows],
            ["119,00", "100,00", "0,00"],
        )
        self.assertEqual(
            [row["ust_betrag"] for row in line_rows],
            ["0,00", "0,00", "19,00"],
        )
        self.assertEqual(
            [row["betrag_brutto"] for row in line_rows],
            ["119,00", "100,00", "19,00"],
        )
        self.assertEqual(
            [row["ust_satz_prozent"] for row in line_rows],
            ["0,00", "19,00", "19,00"],
        )
        self.assertEqual(line_rows[1]["beschreibung"], "Erlös; mit Semikolon")

        beleg_rows = list(
            csv.DictReader(
                io.StringIO(
                    (self.output_path / "belege.csv").read_text(
                        encoding="utf-8", newline=""
                    ),
                    newline="",
                ),
                delimiter=";",
            )
        )
        self.assertEqual(beleg_rows[0]["belegdatum"], "2026-12-03")
        self.assertEqual(beleg_rows[0]["leistungsdatum"], "2026-12-01")
        self.assertEqual(beleg_rows[0]["geschaeftspartner_name"], "Example Customer")
        self.assertEqual(beleg_rows[0]["ort"], "Berlin")

    def test_foreign_key_declarations_match_exported_tables(self) -> None:
        root = ET.parse(self.output_path / "index.xml").getroot()
        declarations: dict[str, set[tuple[str, str]]] = {}
        for table in root.findall("Media/Table"):
            url = table.findtext("URL")
            assert url is not None
            variable = table.find("VariableLength")
            assert variable is not None
            declarations[url] = {
                (foreign_key.findtext("Name"), foreign_key.findtext("References"))
                for foreign_key in variable.findall("ForeignKey")
            }

        self.assertEqual(
            declarations["buchungszeilen.csv"],
            {
                ("buchung_id", "buchungen"),
                ("konto_id", "konten"),
            },
        )
        self.assertEqual(
            declarations["beleg_buchung.csv"],
            {("beleg_id", "belege"), ("buchung_id", "buchungen")},
        )

    def test_manifest_hashes_and_missing_dtd_warning(self) -> None:
        manifest = json.loads(
            (self.output_path / "manifest.json").read_text(encoding="utf-8")
        )
        expected_hashed_files = EXPECTED_CSV_FILES | EXPECTED_DOCUMENTS | {"index.xml"}
        self.assertEqual(set(manifest["files"]), expected_hashed_files)
        for filename, expected_hash in manifest["files"].items():
            actual = hashlib.sha256((self.output_path / filename).read_bytes()).hexdigest()
            self.assertEqual(actual, expected_hash)
        self.assertFalse(manifest["ok"])
        self.assertFalse(manifest["dtd_included"])
        self.assertEqual(
            [warning["code"] for warning in manifest["warnings"]],
            ["official_dtd_missing"],
        )
        self.assertIn("incomplete for an audit handover", manifest["warnings"][0]["message"])

    def test_zip_output_contains_same_files(self) -> None:
        zip_path = self.temp_path / "Z3-2026.zip"
        result = export_package(
            self.connection,
            year=2026,
            output=zip_path,
            generated_at=GENERATED_AT,
        )
        with zipfile.ZipFile(zip_path) as archive:
            self.assertEqual(
                set(archive.namelist()),
                EXPECTED_CSV_FILES | EXPECTED_DOCUMENTS | {"index.xml", "manifest.json"},
            )
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["warnings"][0]["code"], "official_dtd_missing")
        self.assertTrue(result["manifest_path"].endswith("!/manifest.json"))

    def test_return_value_is_privacy_safe(self) -> None:
        serialized = json.dumps(self.result, ensure_ascii=False)
        for private_value in (
            "Example Customer GmbH",
            "2026-0001",
            "/private/invoice.pdf",
            "12/345/67890",
            "11900",
        ):
            self.assertNotIn(private_value, serialized)


if __name__ == "__main__":
    unittest.main()
