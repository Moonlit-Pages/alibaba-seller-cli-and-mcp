"""Contract tests for the seller-ops MCP definitions and gateway handoff."""

import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from seller_ops.mcp_tools import definitions

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "accio" / "gateway-server" / "mcp_server.py"
SPEC = importlib.util.spec_from_file_location("seller_mcp_contract", PATH)
MCP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MCP)
sys.path.insert(0, str(ROOT))


class SellerOpsMcpContractTests(unittest.TestCase):
    def test_every_tool_has_strict_envelope_title_and_honest_hints(self):
        tools = definitions()
        self.assertGreaterEqual(len(tools), 76)
        self.assertEqual(len({tool["name"] for tool in tools}), len(tools))
        for entry in tools:
            with self.subTest(tool=entry["name"]):
                schema = entry["outputSchema"]
                self.assertEqual(schema["type"], "object")
                self.assertIs(schema["additionalProperties"], False)
                self.assertEqual(schema["required"], ["ok"])
                self.assertEqual(set(schema["properties"]), {"ok", "result", "error"})
                self.assertTrue(entry["title"])
                annotations = entry["annotations"]
                self.assertIn("readOnlyHint", annotations)
                self.assertEqual(annotations["idempotentHint"], bool(annotations["readOnlyHint"]))
                if annotations["readOnlyHint"]:
                    self.assertIs(annotations["destructiveHint"], False)
                else:
                    # We only claim "additive" when we have evidence; currently
                    # every seller-ops write is conservatively marked destructive.
                    self.assertIs(annotations["destructiveHint"], True)

    def test_brief_pipeline_tools_are_exposed_and_classified(self):
        tools = {tool["name"]: tool for tool in definitions()}
        for name in ("listing_schema", "listing_brief_preview", "listing_render_draft"):
            self.assertIs(tools[name]["annotations"]["readOnlyHint"], True)
            self.assertNotIn("confirm", tools[name]["inputSchema"]["required"])
        draft = tools["listing_brief_draft"]
        self.assertIs(draft["annotations"]["readOnlyHint"], False)
        self.assertIs(draft["annotations"]["destructiveHint"], True)
        self.assertIs(draft["annotations"]["idempotentHint"], False)
        self.assertNotIn("confirm", draft["inputSchema"]["required"])
        self.assertEqual(draft["inputSchema"]["properties"]["confirm"], {"type": "boolean"})
        self.assertIn("DRAFT", draft["description"])
        self.assertIn("never live", draft["description"].lower())

    def test_gateway_returns_structured_content_and_passes_preview_confirm_boolean(self):
        fake = {"ok": True, "result": {"dry_run": True, "missing_required": []}}
        with patch.object(MCP, "seller_ops_execute", return_value=fake) as execute:
            result = MCP.dispatch({"method": "tools/call", "params": {
                "name": "listing_brief_draft",
                "arguments": {"company_id": "seller-a", "brief": {}, "confirm": False},
            }})
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"], fake)
        self.assertEqual(json.loads(result["content"][0]["text"]), fake)
        args = execute.call_args.args[1]
        self.assertIs(args["confirm"], False)
        self.assertIs(execute.call_args.kwargs["mcp"], True)

    def test_gateway_still_requires_true_for_other_write_tools(self):
        answer = MCP.dispatch({"method": "tools/call", "params": {
            "name": "sales_run_event",
            "arguments": {"company_id": "seller-a"},
        }})
        self.assertTrue(answer["isError"])
        self.assertEqual(json.loads(answer["content"][0]["text"])["error"]["code"], "confirm_true_required")

    def test_gateway_structured_content_only_for_seller_ops_answers(self):
        self.assertNotIn("structuredContent", MCP.result({"a": 1}))
        self.assertEqual(MCP.result({"ok": True}, structured=True)["structuredContent"], {"ok": True})


if __name__ == "__main__":
    unittest.main()
