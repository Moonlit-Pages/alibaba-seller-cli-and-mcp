"""Bundle 3 scenario 7 through real MCP, CLI, and app entrypoints."""
import json
import os
import subprocess
import sys
from urllib.error import HTTPError
from pathlib import Path
from urllib.request import urlopen

from test.test_seller_ops_acceptance import Acceptance, ROOT


class BundleThreeEntryE2E(Acceptance):
    BUYER_COMPANY = "Northstar Example Retail 1681"
    BUYER_ADDRESS = "1681 Synthetic Harbor Road"
    BUYER_PHONE = "+1 202 555 1681"

    def _start_app(self):
        env = {**os.environ, "SELLER_OPS_HOME": self.home.name, "SELLER_OPS_TODAY": "2026-01-10"}
        app = subprocess.Popen([sys.executable, str(ROOT / "bin/alibaba-ops"), "app", "serve", "--port", "0"], stdout=subprocess.PIPE, text=True, env=env)
        self.addCleanup(self._stop_app, app)
        address = app.stdout.readline().strip()
        self.assertRegex(address, r"^http://127\.0\.0\.1:\d+$")
        return app, address

    @staticmethod
    def _stop_app(app):
        if app.poll() is None:
            app.terminate()
            app.wait(timeout=5)
        app.stdout.close()

    def _both(self, address, path, responses):
        with urlopen(address + path, timeout=5) as response:
            html = response.read().decode()
        with urlopen(address + "/api" + path, timeout=5) as response:
            raw = response.read().decode()
        responses.extend((html, raw))
        return html, json.loads(raw)

    def _assert_synthetic_buyer_redacted(self, responses):
        self.assertGreater(len(responses), 0)
        joined = "\n".join(responses)
        for private_value in (self.BUYER_COMPANY, self.BUYER_ADDRESS, self.BUYER_PHONE):
            self.assertNotIn(private_value, joined)

    def test_representative_inquiry_end_to_end(self):
        company = "representative-1681"
        start, end = "2026-01-01", "2026-01-07"
        self.call("setup_company_init", company_id=company)
        docs = Path(self.home.name) / company / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        brochure_path = docs / "representative-brochure.pdf"
        brochure_path.write_bytes(b"synthetic representative brochure")
        brochure = self.call("setup_docs_add", company_id=company, file=str(brochure_path), kind="brochure", title="Representative brochure", language="en", approved=True)
        flow = self.call("flow_create", company_id=company, name="representative inquiry flow")
        flow = self.call("flow_step_add", company_id=company, flow_id=flow["id"], kind="ask_missing", config={"fields": ["company_name"], "question": "Please provide company_name."})
        first_node = flow["steps"][0]["id"]
        flow = self.call("flow_step_add", company_id=company, flow_id=flow["id"], kind="wait_for_reply", config={"follow_up_after": 172800})
        second_node = flow["steps"][1]["id"]
        self.call("flow_activate", company_id=company, flow_id=flow["id"])
        _, address = self._start_app()
        responses = []
        measurements = []

        def measure(stage, case_id=None):
            _, board = self._both(address, f"/c/{company}/board", responses)
            _, report = self._both(address, f"/c/{company}/report?start={start}&end={end}", responses)
            item = None if case_id is None else next(row for row in board["items"] if row["case_id"] == case_id)
            position = None
            if case_id is not None:
                _, case = self._both(address, f"/c/{company}/case/{case_id}", responses)
                position = case["position"]
                self.assertEqual(item["current_stage"], position["current_node"])
                self.assertEqual(item["deal_stage"], position["deal_stage"])
                self.assertEqual(item["next_action"], position["next_action"])
                self.assertEqual(report["summary"]["flow_stages"].get(position["current_node"]), 1)
            summary = report["summary"]
            row = {
                "stage": stage,
                "node": None if item is None else item["current_stage"],
                "deal_stage": None if item is None else item["deal_stage"],
                "next_action": None if item is None else item["next_action"],
                "new": summary["inquiries"],
                "response": summary["response_rate"],
                "quote": summary["quote_conversion_rate"],
                "confirmed": summary["quote_to_confirmed_rate"],
            }
            if measurements:
                self.assertNotEqual(row, measurements[-1])
            measurements.append(row)
            return summary

        s0 = measure("S0")
        self.assertEqual(s0["inquiries"], 0)
        for name in ("response_rate", "quote_conversion_rate", "quote_to_confirmed_rate"):
            self.assertEqual(s0[name], {"numerator": 0, "denominator": 0, "value": None})
        inquiry = self.call("sales_run_event", company_id=company, event={"inquiry_id": "representative-inquiry", "cid": "representative-cid", "message_id": "representative-message-1", "sender": "buyer", "timestamp": "2026-01-01T00:00:00Z", "body": "Please send a company profile for a synthetic sample purchase."})
        case_id = inquiry["run"]["case_id"]
        s1 = measure("S1", case_id)
        self.assertEqual(measurements[-1]["node"], first_node)
        self.assertEqual((s1["inquiries"], s1["response_rate"]["numerator"], s1["response_rate"]["denominator"]), (1, 0, 1))
        self.assertEqual((s1["quote_conversion_rate"]["numerator"], s1["quote_conversion_rate"]["denominator"]), (0, 1))
        preview = self.call("sales_doc_send", company_id=company, case_id=case_id, doc_id=brochure["id"], idempotency_key="representative-brochure")
        sent = self.call("sales_doc_send", company_id=company, case_id=case_id, doc_id=brochure["id"], idempotency_key="representative-brochure", confirm_token=preview["confirm_token"], send=True)
        self.assertEqual(sent["status"], "sent")
        s2 = measure("S2", case_id)
        self.assertEqual((s2["response_rate"]["numerator"], s2["response_rate"]["denominator"]), (1, 1))
        self.call("sales_run_event", company_id=company, event={"inquiry_id": "representative-inquiry", "cid": "representative-cid", "message_id": "representative-message-2", "sender": "buyer", "timestamp": "2026-01-02T00:00:00Z", "body": f"We are {self.BUYER_COMPANY}. street: {self.BUYER_ADDRESS}; city: Testville; postal code: 16810; country: US; recipient: Synthetic Buyer; phone: {self.BUYER_PHONE}"})
        s3 = measure("S3", case_id)
        self.assertEqual(measurements[-1]["node"], second_node)
        self.assertEqual(s3["response_rate"], s2["response_rate"])
        order = self.call("deal_order_create", company_id=company, case_id=case_id, items=[{"sku": "SYNTH-1681", "qty": 10, "unit_price": "12.50", "currency": "USD"}], shipping_fee={"status": "confirmed", "amount": "25.00", "currency": "USD"}, incoterm="DAP", valid_until="2026-02-01", idempotency_key="representative-order")
        quote = self.call("deal_quote_create", company_id=company, order_id=order["id"], valid_until="2026-02-01", idempotency_key="representative-quote")
        s4 = measure("S4", case_id)
        self.assertEqual(measurements[-1]["deal_stage"], "quote_ready")
        self.assertEqual(measurements[-1]["next_action"], "确认报价/等待发货")
        self.assertEqual(s4["deal_stages"]["quote_ready"], 1)
        self.assertEqual((s4["quote_conversion_rate"]["numerator"], s4["quote_conversion_rate"]["denominator"]), (1, 1))
        self.assertEqual((s4["quote_to_confirmed_rate"]["numerator"], s4["quote_to_confirmed_rate"]["denominator"]), (0, 1))
        self.call("deal_order_confirm", company_id=company, order_id=order["id"], confirmed_at="2026-01-03T00:00:00Z", source="manual", idempotency_key="representative-confirm")
        s5 = measure("S5", case_id)
        self.assertEqual(measurements[-1]["deal_stage"], "order_confirmed")
        self.assertEqual(measurements[-1]["next_action"], "确定订单——无后续联系")
        self.assertEqual(s5["deal_stages"]["order_confirmed"], 1)
        self.assertEqual((s5["quote_to_confirmed_rate"]["numerator"], s5["quote_to_confirmed_rate"]["denominator"]), (1, 1))
        self.assertEqual(s5["amounts"]["USD"]["confirmed_order_amount"], quote["final_total"]["amount"])
        report_html, _ = self._both(address, f"/c/{company}/report?start={start}&end={end}", responses)
        case_html, _ = self._both(address, f"/c/{company}/case/{case_id}", responses)
        board_html, _ = self._both(address, f"/c/{company}/board", responses)
        self.assertGreaterEqual(report_html.count("1/1"), 3)
        self.assertIn(second_node, case_html)
        self.assertIn("已确认", board_html)
        before = self.call("sales_case_position", company_id=company, case_id=case_id)
        self.call("sales_run_event", company_id=company, event={"inquiry_id": "representative-inquiry", "cid": "representative-cid", "message_id": "representative-message-3", "sender": "buyer", "timestamp": "2026-01-06T00:00:00Z", "body": "Synthetic buyer acknowledgement"}, now_value="2026-01-10T00:00:00Z")
        after = self.call("sales_case_position", company_id=company, case_id=case_id)
        self.assertEqual(sum(step.get("kind") == "follow_up" for run in self.call("sales_run_list", company_id=company, case_id=case_id)["items"] for step in run["steps"]), 0)
        self.assertEqual(after["path"], before["path"])
        self.assertIsNone(after["waiting"])
        self._assert_synthetic_buyer_redacted(responses)
        self.assertEqual([row["stage"] for row in measurements], ["S0", "S1", "S2", "S3", "S4", "S5"])

    def test_quote_currency_split(self):
        company = "currency-1681"
        self.call("setup_company_init", company_id=company)
        cases = []
        for index in range(3):
            event = self.call("sales_run_event", company_id=company, event={"inquiry_id": f"currency-inquiry-{index}", "cid": f"currency-cid-{index}", "message_id": f"currency-message-{index}", "sender": "buyer", "timestamp": f"2026-01-0{index + 1}T00:00:00Z", "body": "Synthetic currency quote request"})
            cases.append(event["case_id"])

        def create(case_id, key, qty, unit_price, currency, shipping_fee):
            order = self.call("deal_order_create", company_id=company, case_id=case_id, items=[{"sku": key, "qty": qty, "unit_price": unit_price, "currency": currency}], shipping_fee=shipping_fee, incoterm="DAP", valid_until="2026-02-01", idempotency_key=key + "-order")
            quote = self.call("deal_quote_create", company_id=company, order_id=order["id"], valid_until="2026-02-01", idempotency_key=key + "-quote")
            return order, quote

        usd_order, usd_quote = create(cases[0], "usd-final", 2, "10.00", "USD", {"status": "confirmed", "amount": "5.00", "currency": "USD"})
        _, pending_quote = create(cases[1], "usd-pending", 3, "10.00", "USD", {"status": "pending"})
        eur_order, eur_quote = create(cases[2], "eur-final", 4, "7.50", "EUR", {"status": "confirmed", "amount": "2.00", "currency": "EUR"})
        self.call("deal_order_confirm", company_id=company, order_id=usd_order["id"], confirmed_at="2026-01-04T00:00:00Z", source="manual", idempotency_key="usd-confirm")
        self.call("deal_order_confirm", company_id=company, order_id=eur_order["id"], confirmed_at="2026-01-04T00:00:00Z", source="manual", idempotency_key="eur-confirm")
        self.assertIsNone(pending_quote["final_total"])
        _, address = self._start_app()
        responses = []
        html, payload = self._both(address, f"/c/{company}/report?start=2026-01-01&end=2026-01-07", responses)
        amounts = payload["summary"]["amounts"]
        self.assertEqual(amounts, {"USD": {"quote_subtotal": "20.00", "pending_quote_subtotal": "30.00", "confirmed_order_amount": usd_quote["final_total"]["amount"], "unconfirmed_count": 1}, "EUR": {"quote_subtotal": "30.00", "pending_quote_subtotal": "0.00", "confirmed_order_amount": eur_quote["final_total"]["amount"], "unconfirmed_count": 0}})
        self.assertNotIn("80.00", json.dumps(payload))
        self.assertNotIn("80.00", html)
        self.assertIn("<td>USD</td>", html)
        self.assertIn("<td>EUR</td>", html)
        self._assert_synthetic_buyer_redacted(responses)

    def test_scenario_7_dashboard(self):
        events = [
            ("s7-1", "Please send your company profile", "i-s7-1"),
            ("s7-2", "Please send your company profile and quote 500 units", "i-s7-2"),
            ("s7-3", "Please send your company profile and quote 500 units", "i-s7-3"),
            ("s7-4", "New wholesale inquiry", "i-s7-4"),
        ]
        results = []
        for message, body, inquiry in events:
            results.append(self.event(body, inquiry=inquiry, cid="cid-" + inquiry, message=message))
        self.assertEqual(self.event(events[0][1], inquiry=events[0][2], cid="cid-" + events[0][2], message=events[0][0])["processed"], 0)

        orders = self.call("deal_order_list", company_id="seller-a")["items"]
        quote = self.call("deal_quote_list", company_id="seller-a", order_id=orders[0]["id"])["items"][0]
        confirmed = self.call("deal_order_confirm", company_id="seller-a", order_id=orders[0]["id"], confirmed_at="2026-01-02T00:00:00Z", source="manual", idempotency_key="s7-confirm")
        self.assertEqual(confirmed["quote_id"], quote["id"])

        imports = Path(self.home.name) / "seller-a" / "imports"
        imports.mkdir(parents=True, exist_ok=True)
        ads = imports / "s7-ads.json"
        dates = [f"2026-01-0{day}" for day in range(1, 8)]
        ads_report = {
            "account_day": [
                {"date": date, "spend": amount, "spend_currency": "USD", "spend_usd": amount}
                for date, amount in zip(dates[:6], ("10.10", "11.20", "12.30", "13.40", "14.50", "15.60"))
            ],
            "campaign_day": [],
            "product_day": [],
            "keyword_day": [],
            "requested_dates": dates,
            "covered_dates": dates[:6],
            "missing_dates": [dates[-1]],
            "missing_date_reasons": [{"date": dates[-1], "reason": "after_server_range"}],
            "server_available_until": dates[-2],
            "incomplete": True,
            "reason": "partial_period",
            "report_timezone": "America/Los_Angeles",
            "period_totals": None,
            "period_total_basis": "covered_dates",
            "seven_day_totals": {"spend": "77.10", "spend_currency": "USD"},
            "table_coverage": {
                "campaign_day": {"rows": 0, "covered_dates": [], "missing_dates": dates, "reason": "no_raw_rows"}
            },
        }
        ads.write_text(json.dumps({"result": ads_report}))
        self.assertEqual(self.call("ads_import", company_id="seller-a", path=str(ads))["imported"], 1)
        self.assertEqual(self.call("ads_import", company_id="seller-a", path=str(ads))["imported"], 0)
        dashboard = self.call("report_dashboard", company_id="seller-a", start="2026-01-01", end="2026-01-07")
        self.assertEqual((dashboard["inquiries"], dashboard["new_inquiries"]["duplicates_excluded"]), (4, 1))
        self.assertEqual((dashboard["response_rate"]["numerator"], dashboard["response_rate"]["denominator"]), (3, 4))
        self.assertEqual((dashboard["quote_conversion_rate"]["numerator"], dashboard["quote_conversion_rate"]["denominator"]), (2, 4))
        self.assertEqual((dashboard["quote_to_confirmed_rate"]["numerator"], dashboard["quote_to_confirmed_rate"]["denominator"]), (1, 2))
        self.assertTrue(dashboard["ads"]["partial"])
        self.assertEqual(dashboard["ads"]["coverage"]["missing_date_reasons"], [{"date": "2026-01-07", "reason": "after_server_range"}])
        self.assertEqual(dashboard["ads"]["coverage"]["server_available_until"], "2026-01-06")
        self.assertIsNone(dashboard["ads"]["total_by_currency"])
        self.assertEqual(dashboard["ads"]["covered_total_by_currency"], {"USD": "77.10"})
        self.assertIsNone(dashboard["ads"]["campaign_total_by_currency"])
        self.assertEqual(dashboard["ads"]["coverage"]["table_coverage"]["campaign_day"]["reason"], "no_raw_rows")
        self.assertEqual(dashboard["ads"]["report_timezone"], "America/Los_Angeles")
        self.assertEqual(dashboard["timezone_difference"], "询价以UTC为基准，广告以America/Los_Angeles为基准。")
        self.assertEqual(dashboard["ads"]["attribution"]["attributed"], 0)
        self.assertTrue(dashboard["ads"]["attribution"]["reason"])
        self.assertEqual(dashboard["amounts"]["USD"]["quote_subtotal"], "0.00")
        self.assertEqual(dashboard["amounts"]["USD"]["pending_quote_subtotal"], "8000.00")
        self.assertEqual(dashboard["amounts"]["USD"]["unconfirmed_count"], 2)
        self.assertEqual(dashboard["amounts"]["USD"]["confirmed_order_amount"], "0.00")
        self.assertEqual([(row["from"], row["to"], row["numerator"], row["denominator"]) for row in dashboard["data_links"]], [("询问", "报价", 2, 4), ("报价", "确定订单", 1, 2), ("广告", "询问", 0, None), ("广告产品", "询价预估（未确认）", 0, None)])

        waiting = next(row for row in self.call("sales_board", company_id="seller-a")["items"] if row["next_action"])
        position = self.call("sales_case_position", company_id="seller-a", case_id=waiting["case_id"])
        self.assertEqual(waiting["current_stage"], position["current_node"])
        self.assertEqual(waiting["next_action"], position["next_action"])
        same_node_count = sum(row["current_stage"] == position["current_node"] for row in self.call("sales_board", company_id="seller-a")["items"])
        self.assertEqual(dashboard["flow_stages"][position["current_node"]], same_node_count)

        env = {**os.environ, "SELLER_OPS_HOME": self.home.name, "SELLER_OPS_TODAY": "2026-01-10"}
        command = [sys.executable, str(ROOT / "bin/alibaba-ops"), "--company", "seller-a", "report", "dashboard", "--start", "2026-01-01", "--end", "2026-01-07"]
        cli = json.loads(subprocess.run(command, check=True, capture_output=True, text=True, env=env).stdout)["result"]
        cli.pop("reported_at")
        dashboard.pop("reported_at")
        self.assertEqual(cli, dashboard)

        self.call("setup_company_init", company_id="seller-b")
        app = subprocess.Popen([sys.executable, str(ROOT / "bin/alibaba-ops"), "app", "serve", "--port", "0"], stdout=subprocess.PIPE, text=True, env=env)
        try:
            address = app.stdout.readline().strip()
            with urlopen(address + "/c/seller-a/report?start=2026-01-01&end=2026-01-07", timeout=5) as response:
                html = response.read().decode()
            with urlopen(address + "/api/c/seller-a/report?start=2026-01-01&end=2026-01-07", timeout=5) as response:
                payload = json.loads(response.read().decode())
            for expected in ("新咨询", "3/4", "2/4", "1/2", "部分统计", "2026-01-07", "after_server_range", "2026-01-06", "77.10", "no_raw_rows", "咨询→报价", "报价→确认订单", "广告→咨询", "未归因原因"):
                self.assertIn(expected, html)
            self.assertEqual(payload["summary"]["ads"]["attribution"]["attributed"], 0)
            self.assertEqual(payload["summary"]["data_links"], dashboard["data_links"])
            self.assertNotIn("Example Retail", html + json.dumps(payload))
            with urlopen(address + "/", timeout=5) as response:
                companies_html = response.read().decode()
            with urlopen(address + "/api/", timeout=5) as response:
                companies_json = json.loads(response.read().decode())
            seller_a = next(row for row in companies_json["companies"] if row["company_id"] == "seller-a")
            self.assertEqual((seller_a["response_rate"]["numerator"], seller_a["response_rate"]["denominator"]), (3, 4))
            self.assertEqual((seller_a["quote_conversion_rate"]["numerator"], seller_a["quote_conversion_rate"]["denominator"]), (2, 4))
            self.assertIn("3/4", companies_html)
            self.assertIn("2/4", companies_html)
            with urlopen(address + "/api/c/seller-b/report?start=2026-01-01&end=2026-01-07", timeout=5) as response:
                seller_b = json.loads(response.read().decode())
            self.assertEqual(seller_b["summary"]["inquiries"], 0)
            self.assertNotIn(waiting["case_id"], json.dumps(seller_b))
            with self.assertRaises(HTTPError) as missing:
                urlopen(address + "/c/seller-b/case/" + waiting["case_id"], timeout=5)
            self.assertEqual(missing.exception.code, 404)
            missing.exception.close()
            with urlopen(address + "/c/seller-a/report?start=2025-01-01&end=2025-01-02", timeout=5) as response:
                empty_html = response.read().decode()
            self.assertIn("—", empty_html)
        finally:
            app.terminate()
            app.wait(timeout=5)
            app.stdout.close()

        other = self.call("report_dashboard", company_id="seller-b", start="2026-01-01", end="2026-01-07")
        self.assertEqual(other["inquiries"], 0)

        empty = self.call("report_dashboard", company_id="seller-a", start="2025-01-01", end="2025-01-02")
        self.assertIsNone(empty["response_rate"]["value"])

    def test_ads_product_attribution(self):
        event = self.call(
            "sales_run_event",
            company_id="seller-a",
            event={
                "inquiry_id": "attributed-inquiry",
                "cid": "attributed-cid",
                "message_id": "attributed-message",
                "sender": "buyer",
                "timestamp": "2026-01-03T00:00:00Z",
                "body": "Synthetic product inquiry",
                "product_ids": ["product-42"],
            },
        )
        imports = Path(self.home.name) / "seller-a" / "imports"
        imports.mkdir(parents=True, exist_ok=True)
        path = imports / "attributed-ads.json"
        path.write_text(json.dumps({
            "account_day": [{"date": "2026-01-03", "spend": "1.00", "spend_currency": "USD", "spend_usd": "1.00"}],
            "campaign_day": [],
            "product_day": [{"date": "2026-01-03", "product_id": "product-42", "spend": "1.00", "spend_currency": "USD", "spend_usd": "1.00"}],
            "keyword_day": [],
            "requested_dates": ["2026-01-03"],
            "covered_dates": ["2026-01-03"],
            "missing_dates": [],
            "missing_date_reasons": [],
            "server_available_until": "2026-01-03",
            "incomplete": False,
            "report_timezone": "America/Los_Angeles",
            "table_coverage": {},
        }))
        self.assertEqual(self.call("ads_import", company_id="seller-a", path=str(path))["imported"], 1)
        result = self.call("report_dashboard", company_id="seller-a", start="2026-01-03", end="2026-01-03")
        self.assertEqual(result["ads"]["attribution"]["attributed"], 0)
        self.assertEqual(result["ads"]["attribution"]["product_match_unverified"], 1)
        self.assertIn("product-42", event["run"].get("case_id") and self.call("sales_case_get", company_id="seller-a", case_id=event["run"]["case_id"])["product_ids"])


if __name__ == "__main__":
    import unittest
    unittest.main()
