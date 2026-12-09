import sys
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from ebay_invoice_export import ebay  # noqa: E402
from ebay_invoice_export.errors import ProviderHttpError  # noqa: E402


class ClockSkewTests(unittest.TestCase):
    def test_future_window_is_reanchored_on_server_date(self):
        server_now = datetime.now(timezone.utc) - timedelta(minutes=10)
        calls = []

        class Fake(ebay.EbayOrders):
            def access_token(self):
                return "t"

            def _get_page(self, token, window, offset):
                calls.append(window)
                if len(calls) == 1:
                    raise ProviderHttpError(
                        "HTTP 400",
                        400,
                        '{"errors":[{"errorId":30850}]}',
                        format_datetime(server_now, usegmt=True),
                    )
                return SimpleNamespace(json=lambda: {"orders": [{"orderId": "1"}]})

        orders = Fake(SimpleNamespace()).fetch(
            datetime.now(timezone.utc) - timedelta(days=1), datetime.now(timezone.utc)
        )
        self.assertEqual(len(orders), 1)
        self.assertEqual(len(calls), 2)
        end = calls[1].split("..")[1].rstrip("]")
        end_dt = datetime.strptime(end, "%Y-%m-%dT%H:%M:%S.000Z").replace(tzinfo=timezone.utc)
        self.assertLessEqual(end_dt, server_now)

    def test_error_code_names_ebay_error(self):
        exc = ProviderHttpError("x", 400, '{"errors":[{"errorId":30850}]}')
        self.assertEqual(exc.error_code, "ebay_http_400_30850")


if __name__ == "__main__":
    unittest.main()
