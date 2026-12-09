"""Encrypted backup and verified restore."""

from __future__ import annotations

import os
import shutil
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path

from support import CliTestCase, small_business_sale


PASSPHRASE = "synthetic-test-passphrase-0123456789"


@unittest.skipUnless(shutil.which("openssl"), "openssl not installed")
class BackupTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init()
        self.cli("import-events", *self.common(), str(self.write_events("e.jsonl", [small_business_sale("sale-201")])))
        self.env = {**os.environ, "BOOKKEEPER_BACKUP_PASSPHRASE": PASSPHRASE}

    def backup(self) -> dict:
        return self.cli("backup", *self.common(), "--output-dir", str(self.root / "backups"), env=self.env)

    def test_backup_and_restore_round_trip(self) -> None:
        result = self.backup()
        backup = result["output"]
        raw = Path(backup).read_bytes()
        self.assertTrue(raw.startswith(b"Salted__"))
        self.assertNotIn(b"SQLite format 3", raw)
        self.assertNotIn(PASSPHRASE.encode(), raw)
        target = self.root / "restored" / "bookkeeping.sqlite3"
        restored = self.cli("restore", "--input", backup, "--target", str(target), "--json", env=self.env)
        self.assertEqual(restored["audit_chain"], "ok")
        self.assertEqual(restored["events"], 1)
        with closing(sqlite3.connect(self.db)) as a, closing(sqlite3.connect(target)) as b:
            query = "SELECT row_hash FROM audit_log ORDER BY seq"
            self.assertEqual(a.execute(query).fetchall(), b.execute(query).fetchall())
        verify = self.cli("verify", "--db", str(target), "--json")
        self.assertTrue(verify["ok"])

    def test_wrong_passphrase_and_tampering_fail(self) -> None:
        backup = self.backup()["output"]
        wrong = {**os.environ, "BOOKKEEPER_BACKUP_PASSPHRASE": "another-wrong-passphrase-123"}
        result = self.cli("restore", "--input", backup, "--target", str(self.root / "x.sqlite3"), "--json", env=wrong, expect=3)
        self.assertIn(result["error"], {"decryption_failed", "backup_archive_invalid", "backup_manifest_invalid"})
        data = bytearray(Path(backup).read_bytes())
        data[len(data) // 2] ^= 0xFF
        Path(backup).write_bytes(bytes(data))
        tampered = self.cli("restore", "--input", backup, "--target", str(self.root / "y.sqlite3"), "--json", env=self.env, expect=3)
        self.assertEqual(tampered["error"], "backup_checksum_mismatch")
        self.assertFalse((self.root / "y.sqlite3").exists())
        # Without the sidecar the encrypted manifest digests still catch it.
        Path(backup + ".json").unlink()
        tampered = self.cli("restore", "--input", backup, "--target", str(self.root / "y.sqlite3"), "--json", env=self.env, expect=3)
        self.assertIn(tampered["error"], {"decryption_failed", "backup_archive_invalid", "backup_manifest_invalid", "backup_member_mismatch"})
        self.assertFalse((self.root / "y.sqlite3").exists())

    def test_refuses_short_or_missing_passphrase_and_existing_target(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "BOOKKEEPER_BACKUP_PASSPHRASE"}
        self.assertEqual(self.cli("backup", *self.common(), "--output-dir", str(self.root), env=env, expect=2)["error"], "backup_passphrase_missing")
        env["BOOKKEEPER_BACKUP_PASSPHRASE"] = "short"
        self.assertEqual(self.cli("backup", *self.common(), "--output-dir", str(self.root), env=env, expect=2)["error"], "backup_passphrase_too_short")
        backup = self.backup()["output"]
        result = self.cli("restore", "--input", backup, "--target", str(self.db), "--json", env=self.env, expect=2)
        self.assertEqual(result["error"], "restore_target_exists")
