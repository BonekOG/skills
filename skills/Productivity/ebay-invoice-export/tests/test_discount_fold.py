import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from ebay_invoice_export.booking_events import _fold_negative_lines  # noqa: E402


class DiscountFoldTests(unittest.TestCase):
    def test_discount_is_folded_into_positive_line(self):
        lines = [
            {"description": "a", "quantity": 3, "gross_cents": 2697, "net_cents": 2697, "tax_cents": 0, "tax_rate_bp": 0, "account": "4030"},
            {"description": "Rabatt", "quantity": 1, "gross_cents": -243, "net_cents": -243, "tax_cents": 0, "tax_rate_bp": 0, "account": "4030"},
        ]
        folded = _fold_negative_lines(lines)
        self.assertEqual(len(folded), 1)
        self.assertEqual(folded[0]["gross_cents"], 2454)
        self.assertTrue(all(line["gross_cents"] > 0 for line in folded))

    def test_positive_lines_unchanged(self):
        lines = [{"description": "a", "quantity": 1, "gross_cents": 100, "net_cents": 100, "tax_cents": 0, "tax_rate_bp": 0, "account": "4030"}]
        self.assertIs(_fold_negative_lines(lines), lines)


if __name__ == "__main__":
    unittest.main()
