"""Sales-domain delivery regression tests."""

import os
import unittest

from seller_ops.service import SellerOps
from test.seller_ops_test_utils import temporary_seller_ops_home


class SalesDeliveryTest(unittest.TestCase):
    """Verify preview never consumes a delivery idempotency key."""

    def test_preview_send_and_duplicate(self):
        with temporary_seller_ops_home(self) as home:
            os.environ["SELLER_OPS_HOME"] = home
            with SellerOps("fixture") as service:
                case = service.case_ingest(
                    inquiry_id="i",
                    cid="c",
                    message_id="m",
                    sender="buyer",
                    timestamp="2026-01-01T00:00:00Z",
                    body="sample",
                )["case"]
                preview = service.reply_send(case["id"], "hello", "reply-1")
                sent = service.reply_send(
                    case["id"],
                    "hello",
                    "reply-1",
                    confirm_token=preview["confirm_token"],
                    send=True,
                )
                duplicate = service.reply_send(
                    case["id"],
                    "hello",
                    "reply-1",
                    confirm_token=preview["confirm_token"],
                    send=True,
                )
                self.assertEqual(preview["status"], "preview")
                self.assertEqual(sent["status"], "sent")
                self.assertTrue(duplicate["duplicate"])
                count = service.s.cx.execute("SELECT count(*) FROM outbox").fetchone()[0]
                self.assertEqual(count, 1)
