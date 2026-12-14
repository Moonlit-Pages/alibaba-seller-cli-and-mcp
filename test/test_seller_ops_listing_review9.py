"""MCP preview-policy and read-only reconciliation regressions."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from seller_ops.listing import Listing, ListingError


ROOT = Path(__file__).resolve().parents[1]


class ListingPreviewMCPTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.process = subprocess.Popen(
            [sys.executable, str(ROOT / "accio/gateway-server/mcp_server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "SELLER_OPS_HOME": self.home.name},
        )
        self.addCleanup(self._stop)
        self.sequence = 0
        self._rpc("initialize", {"protocolVersion": "2024-11-05"})

    def _stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)
        self.process.stdin.close()
        self.process.stdout.close()

    def _rpc(self, method, params):
        self.sequence += 1
        request = {"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params}
        self.process.stdin.write(json.dumps(request) + "\n")
        self.process.stdin.flush()
        return json.loads(self.process.stdout.readline())["result"]

    def _call(self, name, arguments):
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        return json.loads(result["content"][0]["text"])

    def test_preview_confirmation_matrix_reaches_actual_stdio_tools_call(self):
        samples = {
            "listing_upload": {"product_key": "missing"},
            "listing_import": {"file": "missing.xlsx"},
            "listing_run": {},
            "listing_reconcile": {"combo": 1},
        }
        for name, sample in samples.items():
            for label, supplied in (("omitted", {}), ("false", {"confirm": False}), ("true", {"confirm": True})):
                with self.subTest(tool=name, confirm=label):
                    answer = self._call(name, {"company_id": "preview-policy", **sample, **supplied})
                    self.assertNotEqual(answer.get("error", {}).get("code"), "confirm_true_required")
                    self.assertNotEqual(answer.get("error", {}).get("code"), "confirm_boolean_required")
            for value in ("false", 1, None):
                with self.subTest(tool=name, invalid=value):
                    answer = self._call(name, {"company_id": "preview-policy", **sample, "confirm": value})
                    self.assertEqual(answer["error"]["code"], "confirm_boolean_required")

    def test_non_preview_writes_still_require_literal_true(self):
        for name, sample in (("listing_approve", {"combo": 1}), ("setup_company_init", {})):
            for supplied in ({}, {"confirm": False}):
                with self.subTest(tool=name, supplied=supplied):
                    answer = self._call(name, {"company_id": "strict-policy", **sample, **supplied})
                    self.assertEqual(answer["error"]["code"], "confirm_true_required")


class ReconcilePreviewContractTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.listing = Listing(Path(self.temporary.name) / "fixture")
        self.listing.init()
        old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        with self.listing._db() as database:
            database.execute(
                "INSERT INTO combos(product_key,front_keyword,back_keyword,title,keywords_field,status,title_key,compact_title,reserved_at,created_at) VALUES('p','front','back','Title','extra','timeout_unverified','title','title',?,?)",
                (old, old),
            )
            database.execute(
                "INSERT INTO product_reservations(product_key,combo_id,token,reserved_at,quota_day) VALUES('p',1,'token',?,'2026-12-08')",
                (old,),
            )
            database.execute("INSERT INTO daily_quotas(day,reserved,succeeded) VALUES('2026-12-08',1,0)")

    def _state(self):
        with self.listing._db() as database:
            return (
                tuple(database.execute("SELECT status,alibaba_product_id,reservation_token FROM combos")),
                tuple(database.execute("SELECT * FROM product_reservations")),
                tuple(database.execute("SELECT * FROM daily_quotas")),
            )

    def test_false_and_omitted_are_one_read_only_call_and_no_state_change(self):
        for supplied in ({}, {"confirm": False}):
            before = self._state()
            with mock.patch.object(self.listing, "_call", return_value={"items": [], "complete": True}) as call:
                result = self.listing.reconcile(1, **supplied)
            call.assert_called_once_with("/icbu/product/list", mock.ANY)
            self.assertEqual(self._state(), before)
            self.assertEqual(result["applied"], False)
            self.assertEqual(result["dry_run"], True)

    def test_missing_credentials_fails_before_http(self):
        with mock.patch.object(self.listing.http, "request") as request:
            with self.assertRaises(ListingError) as caught:
                self.listing.reconcile(1)
        self.assertEqual(caught.exception.code, "not_connected")
        request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
