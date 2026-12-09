"""Storno and correction as linked, append-only events."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

from support import CliTestCase, small_business_sale


class ReversalTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init()
        self.cli("import-events", *self.common(), str(self.write_events("e.jsonl", [small_business_sale("sale-001")])))

    def snapshot(self) -> dict[str, list[tuple]]:
        with closing(sqlite3.connect(self.db)) as connection:
            return {
                table: connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                for table in ("events", "journal_entries", "journal_lines", "audit_log", "documents")
            }

    def test_reverse_appends_mirror_entry_without_touching_rows(self) -> None:
        before = self.snapshot()
        result = self.cli("reverse", "sale-001", "--reason", "Bestellung storniert", "--date", "2026-12-05", *self.common())
        self.assertEqual(result["status"], "reversed")
        after = self.snapshot()
        for table, rows in before.items():
            self.assertEqual(after[table][: len(rows)], rows, table)  # existing rows unchanged
        with closing(sqlite3.connect(self.db)) as connection:
            payload = json.loads(
                connection.execute("SELECT payload_json FROM events WHERE type = 'reversal'").fetchone()[0]
            )
            self.assertEqual(payload["reverses_event_id"], "sale-001")
            original = connection.execute(
                "SELECT account_code, debit_cents, credit_cents FROM journal_lines WHERE entry_id = 'je:sale-001' ORDER BY line_no"
            ).fetchall()
            mirror = connection.execute(
                "SELECT account_code, credit_cents, debit_cents FROM journal_lines WHERE entry_id = ? ORDER BY line_no",
                (f"je:{result['reversal_event_id']}",),
            ).fetchall()
        self.assertEqual(original, mirror)
        verify = self.cli("verify", *self.common())
        self.assertTrue(verify["checks"]["audit_hash_chain"])
        euer = self.cli("euer", *self.common(), "--year", "2026", "--format", "json", "--output", str(self.root / "e.json"))
        self.assertEqual(euer["revenue_cents"], 0)

    def test_reverse_is_idempotent_and_refuses_bad_targets(self) -> None:
        first = self.cli("reverse", "sale-001", "--reason", "x", "--date", "2026-12-05", *self.common())
        second = self.cli("reverse", "sale-001", "--reason", "x", "--date", "2026-12-05", *self.common())
        self.assertEqual(second["status"], "duplicate")
        self.assertEqual(first["reversal_event_id"], second["reversal_event_id"])
        missing = self.cli("reverse", "nope", "--reason", "x", *self.common(), expect=3)
        self.assertEqual(missing["error"], "reversal_target_not_found")
        again = self.cli("reverse", first["reversal_event_id"], "--reason", "x", *self.common(), expect=3)
        self.assertEqual(again["error"], "reversal_of_reversal")
        self.cli("import-events", *self.common(), str(self.write_events("f.jsonl", [small_business_sale("sale-002")])))
        early = self.cli("reverse", "sale-002", "--reason", "x", "--date", "2026-11-01", *self.common(), expect=3)
        self.assertEqual(early["error"], "reversal_before_original")

    def test_correction_links_replacement_and_keeps_chain_valid(self) -> None:
        replacement = small_business_sale("sale-001-v2", gross=2_490)
        replacement["corrects_event_id"] = "sale-001"
        path = self.root / "replacement.json"
        path.write_text(json.dumps(replacement), encoding="utf-8")
        result = self.cli("correct", "sale-001", "--reason", "Betrag falsch", "--file", str(path), "--date", "2026-12-05", *self.common())
        self.assertEqual(result["status"], "corrected")
        self.assertEqual(result["replacement_status"], "imported")
        euer = self.cli("euer", *self.common(), "--year", "2026", "--format", "json", "--output", str(self.root / "e.json"))
        self.assertEqual(euer["revenue_cents"], 2_490)
        self.assertTrue(self.cli("verify", *self.common())["ok"])

    def test_correction_without_reference_is_rejected_atomically(self) -> None:
        replacement = small_business_sale("sale-001-v2")
        path = self.root / "replacement.json"
        path.write_text(json.dumps(replacement), encoding="utf-8")
        result = self.cli("correct", "sale-001", "--reason", "x", "--file", str(path), *self.common(), expect=3)
        self.assertEqual(result["error"], "correction_reference_mismatch")
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)

    def test_import_of_unreversed_correction_is_rejected(self) -> None:
        replacement = small_business_sale("sale-002")
        replacement["corrects_event_id"] = "sale-001"
        result = self.cli("import-events", *self.common(), str(self.write_events("c.jsonl", [replacement])), expect=3)
        self.assertEqual(result["errors"][0]["error"], "correction_without_reversal")

    def test_tampering_with_reversal_is_detected(self) -> None:
        self.cli("reverse", "sale-001", "--reason", "x", "--date", "2026-12-05", *self.common())
        with closing(sqlite3.connect(self.db)) as connection:
            with self.assertRaises(sqlite3.DatabaseError):
                connection.execute("DELETE FROM events WHERE type = 'reversal'")
            with self.assertRaises(sqlite3.DatabaseError):
                connection.execute("UPDATE journal_lines SET debit_cents = 1 WHERE line_id = 1")
