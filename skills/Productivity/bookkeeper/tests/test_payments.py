"""Staging of sevDesk-format bank, PayPal and eBay payment exports."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from support import FIXTURES, CliTestCase

from bookkeeping_core.payments import parse_german_amount, parse_german_date


class ParsingTests(CliTestCase):
    def test_german_amounts_and_dates(self) -> None:
        self.assertEqual(parse_german_amount("-1.234,56"), -123456)
        self.assertEqual(parse_german_amount("0,5"), 50)
        self.assertEqual(parse_german_amount("12"), 1200)
        self.assertEqual(parse_german_date("02.12.2026"), "2026-12-02")


class PaymentImportTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init()

    def count(self, sql: str) -> int:
        with closing(sqlite3.connect(self.db)) as connection:
            return int(connection.execute(sql).fetchone()[0])

    def test_import_is_idempotent_and_books_nothing(self) -> None:
        first = self.cli("import-csv", *self.common(), "--account", "ebay", str(FIXTURES / "sevdesk_ebay_transactions.csv"))
        self.assertEqual((first["rows"], first["staged"], first["duplicates"]), (3, 3, 0))
        second = self.cli("import-csv", *self.common(), "--account", "ebay", str(FIXTURES / "sevdesk_ebay_transactions.csv"))
        self.assertEqual((second["staged"], second["duplicates"]), (0, 3))
        self.assertEqual(self.count("SELECT COUNT(*) FROM payment_transactions"), 3)
        self.assertEqual(self.count("SELECT COUNT(*) FROM events"), 0)
        self.assertEqual(self.count("SELECT COUNT(*) FROM journal_entries"), 0)
        self.assertTrue(self.cli("verify", *self.common())["ok"])

    def test_status_change_in_later_export_does_not_duplicate(self) -> None:
        self.cli("import-csv", *self.common(), "--account", "bank", str(FIXTURES / "sevdesk_bank_transactions.csv"))
        changed = self.root / "later.csv"
        changed.write_text(
            (FIXTURES / "sevdesk_bank_transactions.csv").read_text(encoding="utf-8").replace('"offen"', '"Gebucht"'),
            encoding="utf-8",
        )
        again = self.cli("import-csv", *self.common(), "--account", "bank", str(changed))
        self.assertEqual(again["staged"], 0)

    def test_explicit_booking_of_an_ebay_fee(self) -> None:
        self.cli("import-csv", *self.common(), "--account", "ebay", str(FIXTURES / "sevdesk_ebay_transactions.csv"))
        listing = self.cli("transactions", *self.common(), "--unbooked")
        fees = [row for row in listing["transactions"] if row["amount_cents"] == -420]
        self.assertEqual(len(fees), 2)
        booked = self.cli("book-transaction", fees[0]["tx_key"][:16], "--expense-account", "4400", *self.common())
        self.assertEqual(booked["status"], "imported")
        repeat = self.cli("book-transaction", fees[0]["tx_key"], "--expense-account", "4400", *self.common())
        self.assertEqual(repeat["status"], "duplicate")
        self.assertEqual(self.cli("transactions", *self.common(), "--unbooked")["count"], 2)
        income = [row for row in listing["transactions"] if row["amount_cents"] > 0][0]
        refused = self.cli("book-transaction", income["tx_key"], "--expense-account", "4400", *self.common(), expect=3)
        self.assertEqual(refused["error"], "transaction_not_outgoing")
        euer = self.cli("euer", *self.common(), "--year", "2026", "--format", "json", "--output", str(self.root / "e.json"))
        self.assertEqual(euer["expenses_cents"], 420)
        self.assertTrue(self.cli("verify", *self.common())["ok"])

    def test_rejects_unknown_format(self) -> None:
        bad = self.root / "bad.csv"
        bad.write_text("Datum;Betrag\n01.01.2026;1,00\n", encoding="utf-8")
        result = self.cli("import-csv", *self.common(), "--account", "bank", str(bad), expect=3)
        self.assertEqual(result["error"], "csv_header_unrecognized")
