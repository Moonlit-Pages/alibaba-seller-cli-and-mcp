"""Acceptance scenarios 1–5, exercised through one real MCP stdio session each."""
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Acceptance(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.proc = subprocess.Popen(
            [os.sys.executable, str(ROOT / "accio/gateway-server/mcp_server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "SELLER_OPS_HOME": self.home.name},
        )
        self.addCleanup(self.stop_server)
        self.seq = 0
        self.rpc("initialize", {"protocolVersion": "2024-11-05"})
        tools = self.rpc("tools/list")["tools"]
        self.assertIn("setup_status", {tool["name"] for tool in tools})
        self.fixture = self.configure_active_flow()

    def stop_server(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        self.proc.stdin.close()
        self.proc.stdout.close()

    def rpc(self, method, params=None):
        self.seq += 1
        request = {"jsonrpc": "2.0", "id": self.seq, "method": method, "params": params or {}}
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())["result"]

    def raw_call(self, tool_name, **arguments):
        output = self.rpc("tools/call", {"name": tool_name, "arguments": arguments})
        return json.loads(output["content"][0]["text"])

    def call(self, tool_name, _auto_confirm=True, **arguments):
        if _auto_confirm:
            arguments.setdefault("confirm", True)
        answer = self.raw_call(tool_name, **arguments)
        self.assertTrue(answer["ok"], answer)
        return answer["result"]

    def db(self):
        database = sqlite3.connect(str(Path(self.home.name) / "seller-a" / "ops.db"))
        self.addCleanup(database.close)
        return database

    def configure_active_flow(self):
        company = "seller-a"
        self.call("setup_company_init", company_id=company)
        account = self.call("setup_check", company_id=company, stage="account", mock=True)
        docs = Path(self.home.name) / company / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        brochure_file = docs / "brochure-en.pdf"
        proposal_file = docs / "proposal-v2.pdf"
        brochure_file.write_bytes(b"synthetic approved English brochure")
        proposal_file.write_bytes(b"synthetic approved proposal version two")
        brochure = self.call(
            "setup_docs_add", company_id=company, file=str(brochure_file), kind="brochure",
            title="English brochure", language="en", approved=True,
        )
        proposal = self.call(
            "setup_docs_add", company_id=company, file=str(proposal_file), kind="proposal",
            title="Proposal", language="en", version="v2", approved=True,
        )
        price = self.call(
            "setup_pricelist_set", company_id=company,
            items=[{"sku": "SERUM", "name": "Serum", "currency": "USD", "tiers": [{"min_qty": 500, "unit_price": "8.00"}]}],
            notes=["样品运费另算"],
        )
        channel = self.call("notify_channel_add", company_id=company, name="slack-test", kind="mock")
        flow = self.call("flow_create", company_id=company, name="seller active flow")
        flow_id = flow["id"]
        flow = self.call("flow_step_add", company_id=company, flow_id=flow_id, kind="condition", config={"when": {"keywords": ["sample", "shipping", "quote"]}})
        flow = self.call("flow_step_add", company_id=company, flow_id=flow_id, kind="send_document", config={"doc_id": brochure["id"], "language": "requested_or_en", "intent": "brochure_request"})
        flow = self.call("flow_step_add", company_id=company, flow_id=flow_id, kind="ask_missing", config={"fields": ["street", "city", "postal_code", "country", "recipient", "phone"], "question": "Please provide street, city, postal_code, country, recipient, and phone.", "intent": "sample_request"})
        shipping_step = flow["steps"][-1]["id"]
        flow = self.call("flow_step_add", company_id=company, flow_id=flow_id, kind="ask_missing", config={"fields": ["company_name"], "question": "Please provide company_name.", "intent": "sample_request"})
        company_step = flow["steps"][-1]["id"]
        flow = self.call("flow_step_move", company_id=company, flow_id=flow_id, step_id=company_step, index=2)
        flow = self.call("flow_step_add", company_id=company, flow_id=flow_id, kind="create_order_draft", config={"items": [{"sku": "SERUM", "qty": 500}], "shipping_fee": {"status": "pending"}, "incoterm": "EXW", "valid_until": "2026-02-01", "create_quote": True})
        flow = self.call("flow_step_add", company_id=company, flow_id=flow_id, kind="wait_for_reply", config={"follow_up_after": 172800})
        preview = self.call("flow_preview", company_id=company, flow_id=flow_id, sample_message="sample shipping inquiry")
        active = self.call("flow_activate", company_id=company, flow_id=flow_id)
        return {"account": account, "brochure": brochure, "proposal": proposal, "price": price, "channel": channel, "flow": active, "shipping_step": shipping_step, "company_step": company_step, "preview": preview}

    def event(self, body, inquiry="inquiry-1", cid="cid-1", message="message-1", timestamp="2026-01-01T00:00:00Z"):
        return self.call("sales_run_event", company_id="seller-a", event={"inquiry_id": inquiry, "cid": cid, "message_id": message, "sender": "buyer", "timestamp": timestamp, "body": body})

    def first_inquiry(self):
        return self.event("We are Example Retail. Could you send your company profile and quote delivery for 3 serum samples to Toronto, Canada?")

    def test_scenario_1_ai_setup_app_display_activation(self):
        # S1-1
        self.assertEqual(self.fixture["account"]["state"], "done")
        # S1-2
        status = self.call("setup_status", company_id="seller-a")
        states = {row["stage"]: row for row in status["stages"]}
        self.assertEqual(states["materials"]["state"], "done")
        self.assertEqual(self.fixture["price"]["notes"], ["样品运费另算"])
        # S1-3
        described = self.call("flow_describe", company_id="seller-a", flow_id=self.fixture["flow"]["id"])
        kinds = [node["kind"] for node in described["nodes"]]
        self.assertEqual(kinds, ["condition", "send_document", "ask_missing", "ask_missing", "create_order_draft", "wait_for_reply"])
        self.assertEqual(described["nodes"][2]["fields"], ["company_name"])
        self.assertEqual(described["nodes"][3]["fields"], ["street", "city", "postal_code", "country", "recipient", "phone"])
        # S1-4
        self.assertEqual(described["nodes"][2]["id"], self.fixture["company_step"])
        self.assertEqual(described["nodes"][3]["id"], self.fixture["shipping_step"])
        self.assertIn({"from": self.fixture["company_step"], "to": self.fixture["shipping_step"], "condition": "next"}, described["edges"])
        # S1-5
        self.assertEqual(self.fixture["preview"]["deliveries"], 0)
        with self.db() as database:
            self.assertEqual(database.execute("SELECT count(*) FROM outbox").fetchone()[0], 0)
            self.assertEqual(database.execute("SELECT count(*) FROM objects WHERE kind='delivery'").fetchone()[0], 0)
            self.assertEqual(database.execute("SELECT count(*) FROM objects WHERE kind='notification'").fetchone()[0], 0)
        # S1-6
        self.assertEqual(states["channels"]["state"], "todo")
        self.assertEqual(states["test"]["state"], "done")
        self.assertEqual(self.call("notify_channel_list", company_id="seller-a")["items"][0]["name"], "slack-test")
        self.assertTrue(all(states[name]["state"] == "done" for name in ("account", "materials", "rules", "test", "active")))
        # S1-7
        result = self.first_inquiry()
        self.assertEqual(result["run"]["flow_id"], self.fixture["flow"]["id"])
        self.assertEqual(result["run"]["flow_version"], self.fixture["flow"]["version"])

    def test_scenario_2_brochure_and_sample_freight(self):
        result = self.first_inquiry()
        case_id = result["run"]["case_id"]
        case = self.call("sales_case_get", company_id="seller-a", case_id=case_id)
        # S2-1
        self.assertEqual(case["extraction"]["fields_present"], {"company_name": "Example Retail", "quantity": 3, "city": "Toronto", "country": "CA"})
        # S2-2
        with self.db() as database:
            payloads = [json.loads(row[0]) for row in database.execute("SELECT data FROM outbox WHERE kind='send-file'")]
        self.assertEqual(len(payloads), 1)
        self.assertEqual(payloads[0]["language"], "en")
        self.assertEqual(payloads[0]["sha256"], self.fixture["brochure"]["sha256"])
        # S2-3
        draft = next(
            step["result"]
            for step in result["run"]["steps"]
            if step.get("result", {}).get("asked_fields")
        )
        self.assertEqual(set(draft["asked_fields"]), {"street", "postal_code", "recipient", "phone"})
        self.assertNotIn("city", draft["asked_fields"])
        self.assertNotIn("country", draft["asked_fields"])
        self.assertNotIn("company_name", draft["asked_fields"])
        # S2-4
        self.assertIsNone(re.search(r"(?:USD|\$|\d+(?:\.\d+)?\s*(?:USD|dollars?)|\b(?:date|arrival|arrive|Friday)\b)", draft["text"], re.I))
        # S2-5
        notifications = self.call("notify_log", company_id="seller-a")["items"]
        self.assertEqual(len(notifications), 1)
        message = notifications[0]["message"]
        self.assertIn("新询价", message)
        self.assertIn("/c/seller-a/case/" + case_id, message)
        self.assertFalse(any(value in message for value in ("Toronto", "Canada", "street", "phone")))
        # S2-6
        duplicate = self.first_inquiry()
        self.assertEqual(duplicate["processed"], 0)
        self.assertEqual(self.call("sales_case_list", company_id="seller-a")["total"], 1)
        self.assertEqual(len(self.call("notify_log", company_id="seller-a")["items"]), 1)
        with self.db() as database:
            self.assertEqual(database.execute("SELECT count(*) FROM outbox").fetchone()[0], 1)

    def test_scenario_3_next_day_address_and_quantity_correction(self):
        first = self.first_inquiry()
        case_id = first["run"]["case_id"]
        second = self.event("street: 10 King St, postal code: M5H 1A1, recipient: Ada Buyer, phone: +1 416 555 0100. Actually, make that 5 samples.", message="message-2", timestamp="2026-01-02T00:00:00Z")
        # S3-1
        self.assertEqual(second["run"]["case_id"], case_id)
        self.assertEqual(self.call("sales_case_get", company_id="seller-a", case_id=case_id)["message_count"], 2)
        case = self.call("sales_case_get", company_id="seller-a", case_id=case_id)
        # S3-2
        self.assertEqual(case["extraction"]["fields_present"]["quantity"], 5)
        self.assertIn({"field": "quantity", "from": 3, "to": 5}, case["extraction"]["field_history"])
        # S3-3
        position = self.call("sales_case_position", company_id="seller-a", case_id=case_id)
        self.assertIn(self.fixture["shipping_step"], position["path"])
        self.assertNotEqual(position["current_node"], self.fixture["shipping_step"])
        # S3-4
        board = self.call("sales_board", company_id="seller-a")["items"][0]
        self.assertEqual(board["next_action"], "freight_check")
        self.assertTrue(board["due_at"])
        self.assertTrue(board["assignee"])
        # S3-5
        with self.db() as database:
            self.assertEqual(database.execute("SELECT count(*) FROM outbox WHERE kind='send-file'").fetchone()[0], 1)
        # S3-6
        summary = self.call("report_summary", company_id="seller-a", start="2026-01-01", end="2026-01-03")
        self.assertEqual(summary["inquiries"], 1)

    def test_scenario_4_quote_confirmed_and_pending_terms(self):
        result = self.event("Please quote 500 units in USD. Can you include freight?", inquiry="inquiry-quote", cid="cid-quote", message="message-quote")
        # S4-1
        self.assertEqual(result["run"]["flow_id"], self.fixture["flow"]["id"])
        orders = self.call("deal_order_list", company_id="seller-a", case_id=result["run"]["case_id"])["items"]
        self.assertEqual(len(orders), 1)
        order = orders[0]
        # S4-2
        self.assertEqual((order["items"][0]["qty"], order["items"][0]["unit_price"], order["items"][0]["currency"]), (500, "8.00", "USD"))
        # S4-3
        quote = self.call("deal_quote_list", company_id="seller-a", order_id=order["id"])["items"][0]
        self.assertEqual(quote["order_id"], order["id"])
        self.assertEqual(quote["items_subtotal"], {"amount": "4000.00", "currency": "USD"})
        self.assertEqual(quote["freight"]["status"], "pending")
        self.assertIsNone(quote["final_total"])
        # S4-4
        preview = self.call("sales_doc_send", company_id="seller-a", case_id=result["run"]["case_id"], doc_id=self.fixture["proposal"]["id"], idempotency_key="proposal-send")
        sent = self.call("sales_doc_send", company_id="seller-a", case_id=result["run"]["case_id"], doc_id=self.fixture["proposal"]["id"], idempotency_key="proposal-send", confirm_token=preview["confirm_token"], send=True)
        retried = self.call("sales_doc_send", company_id="seller-a", case_id=result["run"]["case_id"], doc_id=self.fixture["proposal"]["id"], idempotency_key="proposal-send", confirm_token=preview["confirm_token"], send=True)
        self.assertEqual(sent["status"], "sent")
        self.assertTrue(retried["duplicate"])
        # S4-5
        with self.db() as database:
            rows = [json.loads(row[0]) for row in database.execute("SELECT data FROM outbox WHERE kind='send-file'")]
        proposal_rows = [row for row in rows if row["doc_id"] == self.fixture["proposal"]["id"]]
        self.assertEqual(len(proposal_rows), 1)
        self.assertEqual(proposal_rows[0]["case_id"], result["run"]["case_id"])

    def test_scenario_5_negotiation_handoff(self):
        before = self.db().execute("SELECT count(*) FROM outbox").fetchone()[0]
        result = self.event("Can you do 6 dollars and guarantee arrival by Friday?", inquiry="inquiry-handoff", cid="cid-handoff", message="message-handoff")
        # S5-1
        self.assertEqual(set(result["run"]["intents"]), {"price_negotiation", "delivery_guarantee"})
        # S5-2
        self.assertEqual(result["run"]["state"], "needs_review")
        self.assertEqual(result["run"]["steps"][-1]["kind"], "handoff")
        # S5-3
        after = self.db().execute("SELECT count(*) FROM outbox").fetchone()[0]
        self.assertEqual(after - before, 0)
        self.assertTrue(result["run"]["steps"][-1]["result"]["draft"]["needsReview"])
        # S5-4
        board = next(item for item in self.call("sales_board", company_id="seller-a")["items"] if item["case_id"] == result["run"]["case_id"])
        self.assertTrue(board["assignee"])
        self.assertTrue(board["next_action"])
        self.assertTrue(board["due_at"])


if __name__ == "__main__":
    unittest.main()
