"""Required seller-ops core contract tests (C-1 through C-7)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from seller_ops.mcp_tools import execute
from seller_ops.service import OpsError, SellerOps, call

ROOT = Path(__file__).resolve().parents[1]


class CoreContracts(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.old_home = os.environ.get("SELLER_OPS_HOME")
        os.environ["SELLER_OPS_HOME"] = self.home.name
        self.addCleanup(self.restore_home)

    def restore_home(self):
        if self.old_home is None:
            os.environ.pop("SELLER_OPS_HOME", None)
        else:
            os.environ["SELLER_OPS_HOME"] = self.old_home

    def service(self, company):
        service = SellerOps(company)
        self.addCleanup(service.close)
        return service

    def case(self, service, suffix="1"):
        return service.case_ingest(
            inquiry_id="i" + suffix,
            cid="c" + suffix,
            message_id="m" + suffix,
            sender="buyer",
            timestamp="2026-01-01T00:00:00Z",
            body="sample",
        )["case"]

    def priced(self, service):
        service.pricelist_set([{"sku": "S", "currency": "USD", "tiers": [{"min_qty": 1, "unit_price": "8.00"}]}])

    def test_c1_company_boundaries_for_every_foreign_identifier(self):
        # C-1
        a = self.service("company-a")
        b = self.service("company-b")
        a.company_init()
        b.company_init()
        docs = Path(self.home.name) / "company-a" / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        synthetic = docs / "approved.pdf"
        synthetic.write_bytes(b"synthetic")
        document = a.doc_add(str(synthetic), "proposal", "proposal", approved=True)
        case = self.case(a)
        flow = a.flow_create("a-flow")
        self.priced(a)
        order = a.order_draft_create(case["id"], [{"sku": "S", "qty": 1}], {"status": "pending"}, "EXW", "2026-02-01", "order-a")
        checks = [
            call("doc_get", {"company_id": "company-b", "doc_id": document["id"]}),
            call("case_get", {"company_id": "company-b", "case_id": case["id"]}),
            call("flow_get", {"company_id": "company-b", "flow_id": flow["id"]}),
            call("order_draft_get", {"company_id": "company-b", "order_id": order["id"]}),
            call("doc_send", {"company_id": "company-b", "case_id": case["id"], "doc_id": document["id"]}),
        ]
        self.assertTrue(all(not result["ok"] and result["error"]["code"] in ("not_found", "forbidden") for result in checks))

    def test_c2_order_and_quote_idempotency_and_conflict(self):
        # C-2
        service = self.service("idem")
        case = self.case(service)
        self.priced(service)
        arguments = (case["id"], [{"sku": "S", "qty": 2}], {"status": "pending"}, "EXW", "2026-02-01", "same-order")
        first = service.order_draft_create(*arguments)
        duplicate = service.order_draft_create(*arguments)
        self.assertEqual(first["id"], duplicate["id"])
        self.assertTrue(duplicate["duplicate"])
        quote = service.quote_create(first["id"], "2026-02-01", "same-quote")
        quote_duplicate = service.quote_create(first["id"], "2026-02-01", "same-quote")
        self.assertEqual(quote["id"], quote_duplicate["id"])
        self.assertTrue(quote_duplicate["duplicate"])
        with self.assertRaises(OpsError) as conflict:
            service.order_draft_create(case["id"], [{"sku": "S", "qty": 3}], {"status": "pending"}, "EXW", "2026-02-01", "same-order")
        self.assertEqual(conflict.exception.error["code"], "idempotency_conflict")

    def test_c3_reject_total_mismatch_and_mixed_currency(self):
        # C-3
        service = self.service("money")
        case = self.case(service)
        with self.assertRaises(OpsError) as mismatch:
            service.order_draft_create(case["id"], [{"sku": "S", "qty": 1, "unit_price": "8.00", "currency": "USD"}], {"status": "confirmed", "amount": "2.00", "currency": "USD"}, "EXW", "2026-02-01", "mismatch", total_amount={"amount": "9.00", "currency": "USD"})
        self.assertEqual(mismatch.exception.error["code"], "total_mismatch")
        with self.assertRaises(OpsError) as mixed:
            service.order_draft_create(case["id"], [{"sku": "S", "qty": 1, "unit_price": "8.00", "currency": "USD"}], {"status": "confirmed", "amount": "2.00", "currency": "CAD"}, "EXW", "2026-02-01", "mixed")
        self.assertEqual(mixed.exception.error["code"], "invalid_money")

    def _notify_flow(self, service, name):
        flow = service.flow_create(name)
        flow = service.flow_step_add(flow["id"], "notify", {"message": "mock"})
        return service.flow_activate(flow["id"])

    def test_c4_retryable_transport_and_permanent_failure_are_recorded(self):
        # C-4
        service = self.service("retry")
        self._notify_flow(service, "retry-flow")
        attempts = []
        sleeps = []

        def flaky(*args, **kwargs):
            attempts.append(1)
            if len(attempts) < 3:
                error = RuntimeError("temporary transport")
                error.retryable = True
                raise error
            return {"status": "sent"}

        service.notify_send = flaky
        event = {"inquiry_id": "i", "cid": "c", "message_id": "m", "sender": "buyer", "timestamp": "2026-01-01T00:00:00Z", "body": "hello"}
        run = service.flow_run_event(event, sleep=sleeps.append)["run"]
        self.assertEqual(run["steps"][-1]["attempts"], 3)
        self.assertEqual(run["steps"][-1]["result"]["status"], "sent")
        self.assertEqual(sleeps, [1, 2])

        permanent = self.service("permanent")
        self._notify_flow(permanent, "permanent-flow")

        def broken(*args, **kwargs):
            error = RuntimeError("permanent transport")
            error.retryable = False
            raise error

        permanent.notify_send = broken
        failed = permanent.flow_run_event(dict(event, message_id="m2"))["run"]
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["steps"][-1]["attempts"], 1)
        self.assertIn("permanent transport", failed["steps"][-1]["reason"])

    def test_c5_flow_crud_validation_missing_step_and_cycle(self):
        # C-5
        service = self.service("flow")
        flow = service.flow_create("crud")
        flow = service.flow_step_add(flow["id"], "condition", {})
        first = flow["steps"][0]["id"]
        flow = service.flow_step_add(flow["id"], "condition", {})
        second = flow["steps"][1]["id"]
        flow = service.flow_step_update(flow["id"], first, config={"then": second})
        flow = service.flow_step_move(flow["id"], second, 0)
        # `second` mismatch falls through to `first`, whose match branches back
        # to `second`; mismatch/fallthrough edges participate in cycle checks.
        self.assertFalse(service.flow_validate(flow["id"])["valid"])
        flow = service.flow_step_update(flow["id"], second, config={"then": first})
        self.assertFalse(service.flow_validate(flow["id"])["valid"])
        service.flow_step_remove(flow["id"], second)
        with self.assertRaises(OpsError):
            service.flow_step_update(flow["id"], "missing-step", config={})
        with self.assertRaises(OpsError):
            service.flow_step_move(flow["id"], "missing-step", 0)
        with self.assertRaises(OpsError):
            service.flow_step_remove(flow["id"], "missing-step")

    def test_c6_injected_now_creates_overdue_follow_up_action(self):
        # C-6
        service = self.service("follow-up")
        flow = service.flow_create("follow-up")
        flow = service.flow_step_add(flow["id"], "ask_missing", {"fields": ["phone"], "follow_up_after": 3600})
        service.flow_activate(flow["id"])
        first = {"inquiry_id": "i", "cid": "c", "message_id": "m1", "sender": "buyer", "timestamp": "2026-01-01T00:00:00Z", "body": "hello"}
        service.flow_run_event(first, now_value="2026-01-01T00:00:00Z")
        second = dict(first, message_id="m2", timestamp="2026-01-01T02:00:00Z", body="still waiting")
        run = service.flow_run_event(second, now_value="2026-01-01T02:00:00Z")["run"]
        self.assertEqual(run["steps"][-1]["kind"], "follow_up")
        self.assertEqual(run["steps"][-1]["status"], "completed")

    def scrub(self, value):
        if isinstance(value, dict):
            return {
                key: self.scrub(item)
                for key, item in value.items()
                if key not in ("id", "created_at", "updated_at", "checked_at", "evidence")
                and not key.endswith("_id")
            }
        if isinstance(value, list):
            return [self.scrub(item) for item in value]
        return value

    def cli(self, company, domain, command, arguments):
        commands = command if isinstance(command, list) else [command]
        process = subprocess.run(
            [sys.executable, str(ROOT / "bin/alibaba-ops"), "--company", company, domain, *commands, "--input", json.dumps(arguments)],
            text=True,
            capture_output=True,
            check=True,
            env={**os.environ, "SELLER_OPS_HOME": self.home.name},
        )
        return json.loads(process.stdout)["result"]

    def test_c7_cli_and_mcp_parity_for_three_representative_features(self):
        # C-7
        event = {"inquiry_id": "i", "cid": "c", "message_id": "m", "sender": "buyer", "timestamp": "2026-01-01T00:00:00Z", "body": "hello"}
        cli_ingest = self.cli("cli-sales", "sales", "ingest", event)
        mcp_ingest = execute("sales_ingest", {"company_id": "mcp-sales", **event})["result"]
        self.assertEqual(self.scrub(cli_ingest), self.scrub(mcp_ingest))

        for company in ("cli-deal", "mcp-deal"):
            service = self.service(company)
            self.case(service)
            self.priced(service)
        cli_case = self.service("cli-deal").s.list("case")[0]["id"]
        mcp_case = self.service("mcp-deal").s.list("case")[0]["id"]
        order_args = {"items": [{"sku": "S", "qty": 1}], "shipping_fee": {"status": "pending"}, "incoterm": "EXW", "valid_until": "2026-02-01", "idempotency_key": "order"}
        cli_order = self.cli("cli-deal", "deal", ["order", "create"], {"case_id": cli_case, **order_args})
        mcp_order = execute("deal_order_create", {"company_id": "mcp-deal", "case_id": mcp_case, **order_args})["result"]
        self.assertEqual(self.scrub(cli_order), self.scrub(mcp_order))

        self.cli("cli-setup", "setup", ["company", "init"], {})
        execute("setup_company_init", {"company_id": "mcp-setup"})
        cli_status = self.cli("cli-setup", "setup", "status", {})
        mcp_status = execute("setup_status", {"company_id": "mcp-setup"})["result"]
        self.assertEqual(self.scrub(cli_status), self.scrub(mcp_status))


if __name__ == "__main__":
    unittest.main()
