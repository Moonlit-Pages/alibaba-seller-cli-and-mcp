"""Bundle 2 checks through the real MCP, CLI, and localhost app entrypoints."""
import json
import os
import subprocess
import tempfile
import unittest
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from test import test_seller_ops_acceptance as acceptance

ROOT = acceptance.ROOT


class BundleTwoEntryE2E(unittest.TestCase):
    stop_server = acceptance.Acceptance.stop_server
    rpc = acceptance.Acceptance.rpc
    raw_call = acceptance.Acceptance.raw_call
    call = acceptance.Acceptance.call
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.fake_dir = Path(self.home.name) / "fake"
        self.fake_dir.mkdir()
        self.fake_plan = self.fake_dir / "responses.json"
        self.fake_plan.write_text(json.dumps({"telegram": [{"status": 429, "retry_after": 0}, {"status": 200}], "slack": [{"status": 200}]}))
        self.env = {**os.environ, "SELLER_OPS_HOME": self.home.name, "SELLER_OPS_NOTIFY_LIVE": "0", "SELLER_OPS_NOTIFY_FAKE": str(self.fake_plan), "SELLER_OPS_NOTIFY_TEST_SLEEP_ZERO": "1", "FAKE_SLACK_A": "xoxb-FAKE-A-SECRET", "FAKE_TG_B": "tg-FAKE-B-SECRET"}
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "accio/gateway-server/mcp_server.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(self.stop_server)
        self.seq = 0
        self.rpc("initialize", {"protocolVersion": "2024-11-05"})
        self.app = subprocess.Popen([sys.executable, str(ROOT / "bin/alibaba-ops"), "app", "serve", "--port", "0"], stdout=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(self.stop_app)
        self.address = self.app.stdout.readline().strip()
        self.assertRegex(self.address, r"^http://127\.0\.0\.1:\d+$")

    def stop_app(self):
        if self.app.poll() is None:
            self.app.terminate()
            self.app.wait(timeout=5)
        self.app.stdout.close()

    def get(self, path):
        with urlopen(self.address + path, timeout=5) as response:
            return response.read().decode()

    def both(self, path):
        return self.get(path), json.loads(self.get("/api" + path))

    @staticmethod
    def event(identifier, body="New wholesale inquiry", inquiry=None, timestamp="2026-12-07T00:00:00Z"):
        return {"inquiry_id": inquiry or "inquiry-" + identifier, "cid": "cid-" + identifier, "message_id": identifier, "sender": "buyer", "timestamp": timestamp, "body": body}

    def test_scenarios_a_through_h(self):
        # a: configure both tenants solely through MCP tools/call.
        self.call("setup_company_init", company_id="seller-a")
        self.call("notify_channel_add", company_id="seller-a", name="A slack", kind="slack", target="C-A", secret_ref="env:SELLER_OPS_SECRET_FAKE_SLACK_A")
        self.call("setup_company_init", company_id="seller-b")
        docs = Path(self.home.name) / "seller-b" / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        brochure = docs / "synthetic-brochure.pdf"
        brochure.write_bytes(b"synthetic brochure")
        self.call("setup_docs_add", company_id="seller-b", file=str(brochure), kind="brochure", title="B brochure", language="en", approved=True)
        channel = self.call("notify_channel_add", company_id="seller-b", name="B telegram", kind="telegram", target="10001", secret_ref="env:SELLER_OPS_SECRET_FAKE_TG_B")
        flow = self.call("flow_create", company_id="seller-b", name="B notify flow")
        self.call("flow_step_add", company_id="seller-b", flow_id=flow["id"], kind="notify", config={"channel_id": channel["id"]})
        self.call("flow_activate", company_id="seller-b", flow_id=flow["id"])

        # b: MCP is preview-only even when a live/fake transport is configured.
        first = self.call("sales_run_event", company_id="seller-b", event=self.event("b-first"))
        case_id = first["run"]["case_id"]
        self.assertFalse((self.fake_dir / "sent.jsonl").exists())
        channels_html, channels_json = self.both("/c/seller-b/channels")
        self.assertIn("preview", channels_html)
        self.assertEqual((channels_json["records"][0]["status"], channels_json["records"][0]["attempts"]), ("preview", 0))
        board_html, board_json = self.both("/c/seller-b/board")
        self.assertIn("preview", board_html)
        self.assertEqual(board_json["items"][0]["notification"]["status"], "preview")

        # c: company A cannot see B delivery, and B cannot open an A case.
        a_html, a_json = self.both("/c/seller-a/channels")
        self.assertNotIn(case_id, a_html)
        self.assertEqual(a_json["records"], [])
        a_event = self.call("sales_run_event", company_id="seller-a", event=self.event("a-only"))
        a_case_id = a_event["case_id"]
        with self.assertRaises(HTTPError) as missing:
            self.get(f"/c/seller-b/case/{a_case_id}")
        self.assertEqual(missing.exception.code, 404)
        missing.exception.close()

        # d: MCP event replay is idempotent and sends nothing else.
        self.assertEqual(self.call("sales_run_event", company_id="seller-b", event=self.event("b-first"))["processed"], 0)
        self.assertFalse((self.fake_dir / "sent.jsonl").exists())

        # e: the public CLI watch entrypoint adds one case and advances its cursor.
        inbox = Path(self.home.name) / "seller-b" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        source = inbox / "watch.json"
        source.write_text(json.dumps({"complete": True, "items": [self.event("watch-1", "Please send a catalogue", inquiry="watch-inquiry")]}))
        command = [sys.executable, str(ROOT / "bin/alibaba-ops"), "--company", "seller-b", "sales", "watch", "--once", "true", "--source", str(source)]
        watched = json.loads(subprocess.run(command, check=True, capture_output=True, text=True, env=self.env).stdout)["result"]
        self.assertEqual(watched["processed"], 1)
        cases = self.call("sales_case_list", company_id="seller-b")["items"]
        watch_id = next(item["id"] for item in cases if item["inquiry_id"] == "watch-inquiry")
        watch_board_html, watch_board_json = self.both("/c/seller-b/board")
        self.assertIn(watch_id, watch_board_html)
        self.assertIn(watch_id, [item["case_id"] for item in watch_board_json["items"]])
        watch_html, watch_json = self.both(f"/c/seller-b/case/{watch_id}")
        self.assertIn("检测来源", watch_html)
        self.assertIn(str(source), watch_html)
        self.assertEqual(watch_json["watch"]["source"], str(source))
        self.assertTrue(watch_json["watch"]["detected_at"])
        repeated = json.loads(subprocess.run(command, check=True, capture_output=True, text=True, env=self.env).stdout)["result"]
        self.assertEqual(repeated["processed"], 0)

        # f: corrected address history is masked in both representations.
        address = self.call("sales_run_event", company_id="seller-b", event=self.event("address-1", "street: 10 Original Secret Road, postal code: 11111", inquiry="address-inquiry"))
        address_id = address["run"]["case_id"]
        self.call("sales_run_event", company_id="seller-b", event=self.event("address-2", "street: 20 Corrected Road, postal code: 22222", inquiry="address-inquiry", timestamp="2026-12-08T00:00:00Z"))
        case_html, case_json = self.both(f"/c/seller-b/case/{address_id}")
        self.assertNotIn("Original Secret Road", case_html)
        self.assertNotIn("Original Secret Road", json.dumps(case_json))

        # h: the later CLI watch uses the fake transport, so its successful
        # delivery (unlike the earlier MCP previews) supplies real evidence.
        setup_html, setup_json = self.both("/c/seller-b/setup")
        channel_stage = next(item for item in setup_json["stages"] if item["stage"] == "channels")
        self.assertEqual(channel_stage["state"], "done")
        self.assertEqual(channel_stage["evidence"]["result"], "passed")
        self.assertIn("通过", setup_html)

        # g: every fetched app representation excludes credentials and webhook forms.
        responses = [channels_html, json.dumps(channels_json), board_html, json.dumps(board_json), a_html, json.dumps(a_json), watch_board_html, json.dumps(watch_board_json), watch_html, json.dumps(watch_json), case_html, json.dumps(case_json), setup_html, json.dumps(setup_json)]
        for body in responses:
            for secret in ("xoxb-FAKE-A-SECRET", "tg-FAKE-B-SECRET", self.env["FAKE_SLACK_A"], "https://hooks.slack.com"):
                self.assertNotIn(secret, body)


if __name__ == "__main__":
    unittest.main()
