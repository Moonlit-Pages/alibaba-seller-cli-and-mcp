import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SellerOpsIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["SELLER_OPS_HOME"] = self.tmp.name

    def cli(self, company, command, data=None):
        p = subprocess.run(
            [
                sys.executable,
                str(ROOT / "bin/alibaba-ops"),
                "--company",
                company,
                *command.split(),
                "--input",
                json.dumps(data or {}),
            ],
            text=True,
            capture_output=True,
        )
        return p.returncode, json.loads(p.stdout)

    def test_cli_tenant_money_and_idempotency(self):
        self.assertEqual(self.cli("a", "setup company init")[0], 0)
        event = {
            "inquiry_id": "synthetic-i",
            "cid": "synthetic-c",
            "message_id": "m1",
            "sender": "synthetic-buyer",
            "timestamp": "2026-01-01T00:00:00Z",
            "body": "Company: Example",
        }
        case = self.cli("a", "sales ingest", event)[1]["result"]["case"]
        order = {
            "case_id": case["id"],
            "items": [
                {"sku": "S", "qty": "2", "unit_price": "3.10", "currency": "USD"}
            ],
            "shipping_fee": {"amount": "1.00", "currency": "USD"},
            "incoterm": "EXW",
            "valid_until": "2026-02-01",
            "idempotency_key": "o1",
        }
        first = self.cli("a", "deal order create", order)[1]["result"]
        again = self.cli("a", "deal order create", order)[1]["result"]
        self.assertEqual(first["id"], again["id"])
        self.assertTrue(again["duplicate"])
        self.assertFalse(
            self.cli("b", "sales case get", {"case_id": case["id"]})[1]["ok"]
        )
        bad = dict(
            order,
            idempotency_key="bad",
            shipping_fee={"amount": "1", "currency": "EUR"},
        )
        self.assertEqual(
            self.cli("a", "deal order create", bad)[1]["error"]["code"], "invalid_money"
        )

    def test_real_stdio_mcp(self):
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "accio/gateway-server/mcp_server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "SELLER_OPS_HOME": self.tmp.name},
        )
        self.addCleanup(self.stop_process, proc)

        def rpc(i, method, params=None):
            proc.stdin.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": i,
                        "method": method,
                        "params": params or {},
                    }
                )
                + "\n"
            )
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())["result"]

        self.assertIn(
            "serverInfo", rpc(1, "initialize", {"protocolVersion": "2024-11-05"})
        )
        names = {x["name"] for x in rpc(2, "tools/list")["tools"]}
        self.assertIn("setup_company_init", names)
        out = rpc(
            3,
            "tools/call",
            {"name": "setup_company_init", "arguments": {"company_id": "mcp-fixture", "confirm": True}},
        )
        self.assertTrue(json.loads(out["content"][0]["text"])["ok"])
        proc.terminate()
        proc.wait()

    @staticmethod
    def stop_process(proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
