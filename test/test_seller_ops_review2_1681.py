"""Regression coverage for seller operations using synthetic fixtures only."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from seller_ops.service import OpsError, SellerOps
from test.seller_ops_test_utils import symlinks_supported


class Seller55Review2(unittest.TestCase):
    def setUp(self):
        self.old_home = os.environ.get("SELLER_OPS_HOME")
        self.addCleanup(self._restore_home)
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        os.environ["SELLER_OPS_HOME"] = self.home.name
        self.service = SellerOps("fixture")
        self.addCleanup(self.service.close)
        self.service.company_init()

    def _restore_home(self):
        if self.old_home is None:
            os.environ.pop("SELLER_OPS_HOME", None)
        else:
            os.environ["SELLER_OPS_HOME"] = self.old_home

    def test_allowed_root_symlink_outside_company_is_rejected(self):
        if not symlinks_supported():
            self.skipTest("symbolic links are not permitted for this user")
        outside = Path(self.home.name) / "outside"
        outside.mkdir()
        (outside / "report.json").write_text("{}")
        (Path(self.home.name) / "fixture" / "imports").symlink_to(outside)
        with self.assertRaises(OpsError):
            self.service.ads_import(str(outside / "report.json"))

    def test_channel_secret_ref_requires_seller_ops_prefix(self):
        for reference in ("env:SLACK_TOKEN", "keychain:service/account"):
            with self.assertRaises(OpsError):
                self.service.channel_add("bad-" + reference[:3], "slack", "C1", reference)
        saved = self.service.channel_add("good", "slack", "C1", "env:SELLER_OPS_SECRET_SLACK")
        self.assertEqual(saved["secret"]["name"], "SELLER_OPS_SECRET_SLACK")

    def test_ambiguous_new_inquiry_notification_is_blocked_but_flow_continues(self):
        fake = Path(self.home.name) / "responses.json"
        fake.write_text(json.dumps({"mock": [{"timeout": True}]}))
        old = os.environ.get("SELLER_OPS_NOTIFY_FAKE")
        os.environ["SELLER_OPS_NOTIFY_FAKE"] = str(fake)
        self.addCleanup(lambda: os.environ.pop("SELLER_OPS_NOTIFY_FAKE", None) if old is None else os.environ.__setitem__("SELLER_OPS_NOTIFY_FAKE", old))
        self.service.channel_add("fixture-channel")
        flow = self.service.flow_create("fixture-flow")
        self.service.flow_step_add(flow["id"], "assign", {"owner": "fixture"})
        self.service.flow_activate(flow["id"])
        event = {"inquiry_id": "i1", "cid": "c1", "message_id": "m1", "sender": "fixture", "timestamp": "2026-01-01T00:00:00Z", "body": "synthetic"}
        result = self.service.flow_run_event(event)
        self.assertEqual(result["run"]["state"], "completed")
        self.assertEqual(result["run"]["steps"][0]["status"], "failed")
        channel = self.service.channel_list()["items"][0]["id"]
        with self.assertRaises(OpsError) as blocked:
            self.service.notify_send(channel, "new_inquiry", result["run"]["case_id"], "new-inquiry:" + result["run"]["case_id"])
        self.assertEqual(blocked.exception.error["code"], "idempotency_ambiguous")
        self.assertEqual(json.loads((fake.parent / ".notify-fake-state.json").read_text())["mock"], 1)

    def test_dashboard_honors_missing_day_deduplicates_source_and_pairs_campaign_date(self):
        imports = Path(self.home.name) / "fixture" / "imports"
        imports.mkdir()
        report = imports / "ads.json"
        report.write_text(json.dumps({
            "requested_dates": ["2026-01-01", "2026-01-02"],
            "missing_dates": ["2026-01-02"], "incomplete": True,
            "account_day": [
                {"date": "2026-01-01", "spend": "3", "spend_currency": "USD", "source": "sitewide"},
                {"date": "2026-01-01", "spend": "9", "spend_currency": "USD", "source": "manual"},
                {"date": "2026-01-02", "spend": "4", "spend_currency": "USD"},
            ],
            "campaign_day": [{"date": "2026-01-01", "campaign_id": "campaign-1", "spend": "3", "spend_currency": "USD"}],
        }))
        self.service.ads_import(str(report))
        self.service.case_ingest("i2", "c2", "m2", "fixture", "2026-01-02T00:00:00Z", "synthetic", campaign_id="campaign-1")
        dashboard = self.service.report_dashboard("2026-01-01", "2026-01-02")
        self.assertEqual(dashboard["ads"]["spend_by_currency"], {"USD": "3"})
        self.assertEqual(dashboard["ads"]["coverage"]["missing_dates"], ["2026-01-02"])
        self.assertEqual(dashboard["ads"]["attribution"]["attributed"], 0)


if __name__ == "__main__":
    unittest.main()
