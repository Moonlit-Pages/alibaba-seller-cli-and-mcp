"""Regression coverage for stdio seller operations using synthetic data only."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from seller_ops.service import SellerOps
from test.seller_ops_test_utils import temporary_seller_ops_home


ROOT = Path(__file__).resolve().parents[1]
SELLER_PREFIXES = ("setup_", "flow_", "sales_", "deal_", "notify_", "ads_", "cert_", "report_")


def minimally_validate(schema, value):
    """Validate the object keywords used by our MCP schemas without a dependency."""
    if not isinstance(value, dict):
        return False
    properties = schema.get("properties", {})
    if any(name not in value for name in schema.get("required", [])):
        return False
    if schema.get("additionalProperties") is False and any(name not in properties for name in value):
        return False
    for name, item in value.items():
        rule = properties.get(name, {})
        if "const" in rule and item != rule["const"]:
            return False
        if rule.get("type") == "boolean" and not isinstance(item, bool):
            return False
    return True


class Seller55Review3Stdio(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        fake = Path(self.home.name) / "fail-if-called.json"
        fake.write_text(json.dumps({"mock": [{"status": 500}]}))
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "accio/gateway-server/mcp_server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env={
                **os.environ,
                "SELLER_OPS_HOME": self.home.name,
                "SELLER_OPS_NOTIFY_LIVE": "1",
                "SELLER_OPS_NOTIFY_FAKE": str(fake),
            },
        )
        self.addCleanup(self.stop_server)
        self.seq = 0
        self.rpc("initialize", {"protocolVersion": "2024-11-05"})
        self.tools = self.rpc("tools/list")["tools"]

    def stop_server(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        self.proc.stdin.close()
        self.proc.stdout.close()

    def rpc(self, method, params=None):
        self.seq += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.seq, "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())["result"]

    def call(self, name, arguments):
        answer = self.rpc("tools/call", {"name": name, "arguments": arguments})
        return json.loads(answer["content"][0]["text"])

    def test_all_seller_ops_schemas_match_confirmation_runtime_gate(self):
        seller_tools = [tool for tool in self.tools if tool["name"].startswith(SELLER_PREFIXES)]
        preview_tools = {"listing_upload", "listing_import", "listing_run", "listing_reconcile", "listing_brief_draft",
                         "listing_detail_render", "listing_main_images", "listing_copy_generate"}
        self.assertTrue(seller_tools)
        for tool in seller_tools:
            with self.subTest(tool=tool["name"]):
                schema = tool["inputSchema"]
                props = schema["properties"]
                sample = {name: "synthetic" for name in schema.get("required", []) if name != "confirm"}
                if tool.get("annotations", {}).get("readOnlyHint"):
                    self.assertNotIn("confirm", props)
                    self.assertTrue(minimally_validate(schema, sample))
                elif tool["name"] in preview_tools:
                    self.assertEqual(props.get("confirm"), {"type": "boolean"})
                    self.assertNotIn("confirm", schema["required"])
                    self.assertTrue(minimally_validate(schema, sample))
                    self.assertTrue(minimally_validate(schema, {**sample, "confirm": False}))
                    self.assertTrue(minimally_validate(schema, {**sample, "confirm": True}))
                else:
                    self.assertEqual(props.get("confirm"), {"type": "boolean", "const": True})
                    self.assertIn("confirm", schema["required"])
                    self.assertFalse(minimally_validate(schema, sample))
                    self.assertFalse(minimally_validate(schema, {**sample, "confirm": False}))
                    self.assertTrue(minimally_validate(schema, {**sample, "confirm": True}))

        company_dir = Path(self.home.name) / "schema-fixture"
        for supplied in ({}, {"confirm": False}):
            answer = self.call("setup_company_init", {"company_id": "schema-fixture", **supplied})
            self.assertEqual(answer["error"]["code"], "confirm_true_required")
            self.assertFalse(company_dir.exists())
        self.assertTrue(self.call("setup_company_init", {"company_id": "schema-fixture", "confirm": True})["ok"])
        read = self.call("setup_status", {"company_id": "schema-fixture"})
        self.assertTrue(read["ok"], read)

    def test_refused_accounts_create_no_storage(self):
        for company in ("linea", "NOT VALID"):
            answer = self.call("setup_company_init", {"company_id": company, "confirm": True})
            self.assertEqual(answer["error"]["code"], "account_refused")
        self.assertFalse((Path(self.home.name) / "linea").exists())
        self.assertEqual(list(Path(self.home.name).iterdir()), [Path(self.home.name) / "fail-if-called.json"])

    def test_live_mcp_notify_send_and_channel_test_are_preview_only(self):
        company = "preview-fixture"
        self.assertTrue(self.call("setup_company_init", {"company_id": company, "confirm": True})["ok"])
        channel = self.call("notify_channel_add", {"company_id": company, "name": "synthetic", "confirm": True})["result"]
        event = {"inquiry_id": "i1", "cid": "c1", "message_id": "m1", "sender": "buyer", "timestamp": "2026-01-01T00:00:00Z", "body": "synthetic"}
        case = self.call("sales_ingest", {"company_id": company, **event, "confirm": True})["result"]["case"]
        tested = self.call("notify_channel_test", {"company_id": company, "channel_id": channel["id"], "confirm": True})["result"]
        self.assertEqual((tested["status"], tested["tested"], tested["reason"]), ("preview", False, "mcp_preview_only"))
        sent = self.call("notify_send", {"company_id": company, "channel_id": channel["id"], "event_type": "new_inquiry", "case_id": case["id"], "idempotency_key": "preview", "confirm": True})["result"]
        self.assertEqual((sent["status"], sent["deliveries"], sent["attempts"]), ("preview", 0, 0))
        self.assertFalse((Path(self.home.name) / ".notify-fake-state.json").exists())
        status = self.call("setup_status", {"company_id": company})["result"]
        channels = next(row for row in status["stages"] if row["stage"] == "channels")
        self.assertEqual(channels["state"], "todo")
        self.assertIsNone(channels["evidence"])


class Seller55Review3Dashboard(unittest.TestCase):
    def test_corrected_import_does_not_double_count_campaign_total(self):
        with temporary_seller_ops_home(self) as home:
            old = os.environ.get("SELLER_OPS_HOME")
            os.environ["SELLER_OPS_HOME"] = home
            try:
                with SellerOps("fixture") as service:
                    service.company_init()
                    imports = Path(home) / "fixture" / "imports"
                    imports.mkdir()
                    for index, amount in enumerate(("3", "5"), 1):
                        source = imports / f"ads-{index}.json"
                        source.write_text(json.dumps({
                            "requested_dates": ["2026-01-01"],
                            "account_day": [{"date": "2026-01-01", "spend": amount, "spend_currency": "USD"}],
                            "campaign_day": [{"date": "2026-01-01", "campaign_id": "c1", "spend": amount, "spend_currency": "USD"}],
                        }))
                        service.ads_import(str(source))
                    ads = service.report_dashboard("2026-01-01", "2026-01-01")["ads"]
                    self.assertEqual(ads["total_by_currency"], {"USD": "5"})
                    self.assertEqual(ads["campaign_total_by_currency"], {"USD": "5"})
            finally:
                if old is None:
                    os.environ.pop("SELLER_OPS_HOME", None)
                else:
                    os.environ["SELLER_OPS_HOME"] = old


if __name__ == "__main__":
    unittest.main()
