import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_workflow.py"
spec = importlib.util.spec_from_file_location("run_workflow", SCRIPT)
wf = importlib.util.module_from_spec(spec)
sys.modules["run_workflow"] = wf
spec.loader.exec_module(wf)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def _export(self, directory):
        return {
            "output_dir": directory,
            "created": [{"order_id": "1-1", "invoice_number": "9", "items": ["X"]}],
        }

    def test_unknown_purchase_blocks(self):
        ledger = {"schema": 1, "dirs": {}, "orders": {}}
        wf._record_export(ledger, self._export("/x/a"), False)
        wf._record_stamps(ledger, {"jobs": [{"directory": "/x/a", "status": "unknown"}]}, 4)
        self.assertEqual(wf._unclear_stamps(ledger), ["/x/a"])

    def test_bought_then_no_retry(self):
        ledger = {"schema": 1, "dirs": {}, "orders": {}}
        wf._record_export(ledger, self._export("/x/a"), False)
        wf._record_stamps(
            ledger,
            {"jobs": [{"directory": "/x/a", "status": "bought", "sheets": [{"pdf_path": "/s/a.pdf"}], "purchased_cents": 180}]},
            0,
        )
        entry = ledger["dirs"]["/x/a"]
        self.assertEqual(entry["stamp_status"], "bought")
        self.assertNotIn(entry["stamp_status"], wf.STAMP_RETRY)
        self.assertEqual(entry["stamp_sheets"], ["/s/a.pdf"])

    def test_missing_job_file_is_retry_not_skip(self):
        ledger = {"schema": 1, "dirs": {}, "orders": {}}
        wf._record_export(ledger, self._export("/x/a"), False)
        wf._record_stamps(ledger, {"jobs": [], "warnings": [{"directory": "/x/a", "reason": "internetmarke-job.json fehlt"}]}, 0)
        self.assertEqual(ledger["dirs"]["/x/a"]["stamp_status"], "failed")

    def test_migration_dedupes(self):
        tmp_root = Path(self.tmp.name) / "T"
        for name in ("ebay-invoice-print-a", "ebay-invoice-print-b"):
            folder = tmp_root / name
            folder.mkdir(parents=True)
            (folder / "booking-events.jsonl").write_text(
                json.dumps({"event_id": "e1"}) + "\n" + json.dumps({"event_id": f"e-{name}"}) + "\n",
                encoding="utf-8",
            )
        old = os.environ.get("TMPDIR")
        os.environ["TMPDIR"] = str(tmp_root)
        try:
            first = wf._migrate_tmp_events(self.state)
            second = wf._migrate_tmp_events(self.state)
        finally:
            if old is None:
                os.environ.pop("TMPDIR")
            else:
                os.environ["TMPDIR"] = old
        self.assertEqual(first["migrated"], 3)
        self.assertEqual(first["duplicates"], 1)
        self.assertEqual(second["migrated"], 0)


if __name__ == "__main__":
    unittest.main()
