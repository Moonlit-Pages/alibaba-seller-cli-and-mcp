"""End-to-end checks through the real MCP and localhost application entrypoints."""

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest import mock

from seller_ops.app import views
from seller_ops.store import Store
from test.test_seller_ops_acceptance import Acceptance

ROOT = Path(__file__).resolve().parents[1]


class AppEntryE2E(Acceptance):
    def setUp(self):
        super().setUp()
        self.app = subprocess.Popen(
            [sys.executable, str(ROOT / "bin/alibaba-ops"), "app", "serve", "--port", "0"],
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "SELLER_OPS_HOME": self.home.name},
        )
        self.addCleanup(self.stop_app)
        self.address = self.app.stdout.readline().strip()
        self.assertRegex(self.address, r"^http://127\.0\.0\.1:\d+$")

    def stop_app(self):
        if self.app.poll() is None:
            self.app.terminate()
            self.app.wait(timeout=5)
        self.app.stdout.close()

    def get(self, path, method="GET"):
        with urlopen(Request(self.address + path, method=method), timeout=5) as response:
            return response.status, response.headers, response.read().decode()

    def both(self, path):
        html = self.get(path)[2]
        payload = json.loads(self.get("/api" + path)[2])
        return html, payload

    def test_app_steps_1_through_8(self):
        home_html, home_payload = self.both("/")
        self.assertIn("seller-a", home_html)
        self.assertEqual(home_payload["companies"][0]["company_id"], "seller-a")
        html, payload = self.both("/c/seller-a/setup")
        self.assertEqual(len(payload["stages"]), 6)
        self.assertIn("account", html)
        flow_html, flow_payload = self.both("/c/seller-a/flow")
        self.assertIn("Please provide company_name.", flow_html)
        self.assertTrue(all(node["case_count"] == 0 for node in flow_payload["active_flow"]["nodes"]))

        first = self.first_inquiry()
        case_id = first["run"]["case_id"]
        board_html, board_payload = self.both("/c/seller-a/board")
        self.assertIn("等待收货地址回复", board_html)
        self.assertEqual(board_payload["items"][0]["waiting_reason"], "等待送货地址回复")
        flow_html, flow_payload = self.both("/c/seller-a/flow")
        self.assertIn("当前阶段咨询 1 条", flow_html)
        self.assertIn(1, [node["case_count"] for node in flow_payload["active_flow"]["nodes"]])
        channels_html, channels_payload = self.both("/c/seller-a/channels")
        self.assertIn("slack-test", channels_html)
        self.assertEqual(channels_payload["channels"][0]["name"], "slack-test")
        case_html, case_payload = self.both(f"/c/seller-a/case/{case_id}")
        self.assertIn("当前位置", case_html)
        self.assertTrue(any(field["state"] == "present" for field in case_payload["fields"]))
        for forbidden in ("Toronto", "Example Retail"):
            self.assertNotIn(forbidden, case_html)
            self.assertNotIn(forbidden, json.dumps(case_payload))
        link = self.call("notify_log", company_id="seller-a")["items"][0]["message"].split()[-1]
        self.assertEqual(self.get(link)[0], 200)
        self.assertEqual(self.get("/api" + link)[0], 200)

        self.event("street: 10 King St, postal code: M5H 1A1, recipient: Ada Buyer, phone: +1 416 555 0100. Actually, make that 5 samples.", message="message-2", timestamp="2026-01-02T00:00:00Z")
        board_html, board_payload = self.both("/c/seller-a/board")
        self.assertIn("freight_check", board_html)
        self.assertEqual(board_payload["items"][0]["next_action"], "freight_check")
        case_html, case_payload = self.both(f"/c/seller-a/case/{case_id}")
        self.assertIn("3→5", case_html)
        self.assertIn({"field": "quantity", "from": 3, "to": 5}, case_payload["field_history"])

        quote_run = self.event("Please quote 500 units in USD. Can you include freight?", inquiry="inquiry-quote", cid="cid-quote", message="message-quote")
        quote_case = quote_run["run"]["case_id"]
        quote_html, quote_payload = self.both(f"/c/seller-a/case/{quote_case}")
        self.assertIn("USD 4,000.00", quote_html)
        self.assertIn("待确认", quote_html)
        self.assertIn("空", quote_html)
        self.assertIsNone(quote_payload["quotes"][0]["final_total"])

        review = self.event("Can you do 6 dollars and guarantee arrival by Friday?", inquiry="inquiry-review", cid="cid-review", message="message-review")
        review_html, review_payload = self.both("/c/seller-a/board?status=review")
        self.assertIn(review["run"]["case_id"], review_html)
        self.assertIn(review["run"]["case_id"], [item["case_id"] for item in review_payload["items"]])

        ai_html, ai_payload = self.both("/c/seller-a/ai")
        generated_server = views.mcp_client_config()["mcpServers"]["alibaba-seller-ops"]
        self.assertEqual(generated_server["command"], sys.executable)
        self.assertTrue(Path(generated_server["args"][0]).is_absolute())
        self.assertTrue(Path(generated_server["args"][0]).is_file())
        http_server = ai_payload["client_config"]["mcpServers"]["alibaba-seller-ops"]
        self.assertEqual(http_server["command"], sys.executable)
        self.assertEqual(http_server["args"], generated_server["args"])
        self.assertIn("sales_run_event", ai_html)
        self.assertTrue(any(row["tool_name"] == "sales_run_event" for row in ai_payload["tool_calls"]))
        self.assertNotIn("Example Retail", ai_html)
        self.assertNotIn("Example Retail", json.dumps(ai_payload))
        report_html, report_payload = self.both("/c/seller-a/report")
        self.assertIn("业绩报表", report_html)
        self.assertEqual(report_payload["company_id"], "seller-a")

        self.call("setup_company_init", company_id="seller-b")
        with self.assertRaises(HTTPError) as error:
            self.get(f"/c/seller-b/case/{case_id}")
        self.assertEqual(error.exception.code, 404)
        error.exception.close()
        b_html, b_payload = self.both("/c/seller-b/board")
        self.assertNotIn(case_id, b_html)
        self.assertEqual(b_payload["items"], [])

        with self.assertRaises(HTTPError) as error:
            self.get("/c/seller-a/board", "POST")
        self.assertEqual(error.exception.code, 405)
        error.exception.close()
        _, headers, _ = self.get("/c/seller-a/board")
        for name in ("Content-Security-Policy", "X-Content-Type-Options", "Referrer-Policy"):
            self.assertIn(name, headers)

    def test_every_view_closes_its_store_and_returns_renderable_data(self):
        inquiry = self.first_inquiry()
        case_id = inquiry["run"]["case_id"]
        seller_ops = views.SellerOps
        retained_services = []

        def retaining_seller_ops(*args, **kwargs):
            service = seller_ops(*args, **kwargs)
            retained_services.append(service)
            return service

        self.addCleanup(lambda: [service.close() for service in retained_services])
        calls = (
            ("home", lambda: views.companies(["seller-a"])),
            ("setup", lambda: views.setup("seller-a")),
            ("channels", lambda: views.channels("seller-a")),
            ("flow", lambda: views.flow("seller-a")),
            ("board", lambda: views.board("seller-a")),
            ("case", lambda: views.case("seller-a", case_id)),
            ("ai", lambda: views.ai("seller-a")),
            ("report", lambda: views.report("seller-a")),
        )
        with mock.patch.dict(os.environ, {"SELLER_OPS_HOME": self.home.name}), mock.patch.object(
            views, "SellerOps", side_effect=retaining_seller_ops
        ):
            for kind, call_view in calls:
                with self.subTest(kind=kind):
                    data = call_view()
                    self.assertIsInstance(data, dict)
                    self.assertIn("<!doctype html>", views.html_page(kind, data))
                    self.assertEqual(Store.open_database_paths(self.home.name), [])
            self.assertIsNone(views.case("seller-a", "missing-case"))
        self.assertEqual(Store.open_database_paths(self.home.name), [])

    def test_generated_mcp_config_starts_outside_repository(self):
        config = views.mcp_client_config()["mcpServers"]["alibaba-seller-ops"]
        server_path = Path(config["args"][0])
        self.assertTrue(server_path.is_absolute())
        self.assertTrue(server_path.is_file())
        env = {**os.environ, **config["env"], "SELLER_OPS_HOME": self.home.name}
        with tempfile.TemporaryDirectory() as outside:
            process = subprocess.Popen(
                [config["command"], *config["args"]],
                cwd=outside,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            self.addCleanup(lambda: process.poll() is None and process.kill())

            def rpc(request_id, method, params=None):
                request = {"jsonrpc": "2.0", "id": request_id, "method": method}
                if params is not None:
                    request["params"] = params
                process.stdin.write(json.dumps(request) + "\n")
                process.stdin.flush()
                response = json.loads(process.stdout.readline())
                self.assertEqual(response["id"], request_id)
                self.assertNotIn("error", response)
                return response["result"]

            initialized = rpc(1, "initialize", {"protocolVersion": "2024-11-05"})
            self.assertIn("serverInfo", initialized)
            tools = rpc(2, "tools/list")["tools"]
            self.assertTrue(tools)
            process.terminate()
            process.wait(timeout=5)
            process.stdin.close()
            process.stdout.close()
            process.stderr.close()

    def test_views_work_without_iana_timezone_database_at_dst_boundary(self):
        import zoneinfo

        class BoundaryDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                instant = datetime(2026, 3, 8, 10, 0, tzinfo=timezone.utc)
                return instant.astimezone(tz)

        with mock.patch.object(zoneinfo, "ZoneInfo", side_effect=zoneinfo.ZoneInfoNotFoundError("no tzdata")), \
                mock.patch.object(views, "datetime", BoundaryDateTime), \
                mock.patch.dict(os.environ, {"SELLER_OPS_HOME": self.home.name}, clear=False):
            os.environ.pop("SELLER_OPS_TODAY", None)
            self.assertEqual(views.default_report_period(), ("2026-03-01", "2026-03-07"))
            home = views.companies(["seller-a"])
            report = views.report("seller-a")
            self.assertEqual(home["companies"][0]["recent_period"], {"start": "2026-03-01", "end": "2026-03-07"})
            self.assertEqual((report["start"], report["end"]), ("2026-03-01", "2026-03-07"))
            self.assertIn("<!doctype html>", views.html_page("home", home))
            self.assertIn("<!doctype html>", views.html_page("report", report))

    def test_missing_mcp_server_returns_error_instead_of_invalid_config(self):
        fake_file = Path(tempfile.gettempdir()) / "site-packages" / "seller_ops" / "app" / "views.py"
        with mock.patch.object(views, "__file__", str(fake_file)):
            self.assertIsNone(views.mcp_client_config())
            with mock.patch.dict(os.environ, {"SELLER_OPS_HOME": self.home.name}):
                payload = views.ai("seller-a")
        self.assertIsNone(payload["client_config"])
        self.assertEqual(payload["config_error"]["code"], "mcp_server_not_found")
        page = views.html_page("ai", payload)
        self.assertIn("源码 checkout", page)
        self.assertIn("mcp_server_not_found", page)
        self.assertNotIn(str(fake_file.parents[2] / "accio" / "gateway-server" / "mcp_server.py"), page)


if __name__ == "__main__":
    import unittest
    unittest.main()
