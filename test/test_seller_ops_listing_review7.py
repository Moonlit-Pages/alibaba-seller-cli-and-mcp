"""Strict service booleans and resilient workbook image validation."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from seller_ops.listing import Listing
from seller_ops.service import OpsError, SellerOps


ROOT = Path(__file__).resolve().parents[1]


class ListingServiceBooleanTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.environment = mock.patch.dict(os.environ, {"SELLER_OPS_HOME": self.home.name})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.service = SellerOps("synthetic")
        self.addCleanup(self.service.close)

    def test_non_boolean_confirm_values_are_rejected_before_listing_boundary(self):
        calls = (
            ("listing_upload", ("item",)),
            ("listing_import", ("unused.xlsx",)),
            ("listing_run", ()),
            ("listing_reconcile", (1,)),
        )
        for value in ("false", "0", "yes", "true", 1, None):
            for method, arguments in calls:
                with self.subTest(value=value, method=method), mock.patch.object(
                    self.service, "_listing"
                ) as listing_boundary:
                    with self.assertRaises(OpsError) as caught:
                        getattr(self.service, method)(*arguments, confirm=value)
                    self.assertEqual(caught.exception.error["code"], "confirm_boolean_required")
                    listing_boundary.assert_not_called()

    def test_approve_still_requires_literal_true(self):
        for value in (False, "false", "0", "yes", "true", 1, None):
            with self.subTest(value=value), mock.patch.object(
                self.service, "_listing"
            ) as listing_boundary:
                with self.assertRaises(OpsError) as caught:
                    self.service.listing_approve(1, confirm=value)
                self.assertEqual(caught.exception.error["code"], "confirm_true_required")
                listing_boundary.assert_not_called()

    def test_omitted_and_false_confirm_reach_safe_listing_paths(self):
        imported = self.service.s.directory / "listing" / "input.xlsx"
        imported.parent.mkdir(parents=True)
        imported.write_bytes(b"fixture")
        for confirm in (False,):
            for omitted in (True, False):
                listing = mock.Mock()
                listing.upload.return_value = "upload"
                listing.import_workbook.return_value = "import"
                listing.run.return_value = "run"
                listing.reconcile.return_value = "reconcile"
                keyword = {} if omitted else {"confirm": confirm}
                with self.subTest(omitted=omitted), mock.patch.object(
                    self.service, "_listing", return_value=listing
                ):
                    self.assertEqual(self.service.listing_upload("item", **keyword), "upload")
                    self.assertEqual(self.service.listing_import(imported, **keyword), "import")
                    self.assertEqual(self.service.listing_run(**keyword), "run")
                    self.assertEqual(self.service.listing_reconcile(1, **keyword), "reconcile")
                listing.upload.assert_called_once_with("item", confirm=False, draft=False)
                listing.import_workbook.assert_called_once_with(imported.resolve(), False)
                listing.run.assert_called_once_with(False, 3, 20, 3, 1.5)
                listing.reconcile.assert_called_once_with(1, False)

    def test_boolean_true_reaches_each_listing_operation_unchanged(self):
        listing = mock.Mock()
        listing.upload.return_value = "upload"
        listing.import_workbook.return_value = "import"
        listing.approve.return_value = "approve"
        listing.run.return_value = "run"
        listing.reconcile.return_value = "reconcile"
        imported = self.service.s.directory / "listing" / "input.xlsx"
        imported.parent.mkdir(parents=True)
        imported.write_bytes(b"fixture")
        with mock.patch.object(self.service, "_listing", return_value=listing):
            self.assertEqual(self.service.listing_upload("item", confirm=True), "upload")
            self.assertEqual(self.service.listing_import(imported, confirm=True), "import")
            self.assertEqual(self.service.listing_approve(1, confirm=True), "approve")
            self.assertEqual(self.service.listing_run(confirm=True), "run")
            self.assertEqual(self.service.listing_reconcile(1, confirm=True), "reconcile")
        listing.upload.assert_called_once_with("item", confirm=True, draft=False)
        listing.import_workbook.assert_called_once_with(imported.resolve(), True)
        listing.approve.assert_called_once_with(1, True)
        listing.run.assert_called_once_with(True, 3, 20, 3, 1.5)
        listing.reconcile.assert_called_once_with(1, True)

    def test_non_boolean_draft_is_rejected_before_listing_boundary(self):
        with mock.patch.object(self.service, "_listing") as listing_boundary:
            with self.assertRaises(OpsError) as caught:
                self.service.listing_upload("item", confirm=True, draft="false")
        self.assertEqual(caught.exception.error["code"], "draft_boolean_required")
        listing_boundary.assert_not_called()

    def test_cli_rejects_non_boolean_confirm_values(self):
        for value in ("false", "0", "yes", "true", 1, None):
            with self.subTest(value=value):
                process = subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "bin/alibaba-ops"),
                        "--company",
                        "cli-synthetic",
                        "listing",
                        "upload",
                        "--input",
                        json.dumps({"product_key": "item", "confirm": value}),
                    ],
                    text=True,
                    capture_output=True,
                    env={**os.environ, "SELLER_OPS_HOME": self.home.name},
                    check=False,
                )
                self.assertEqual(process.returncode, 1)
                self.assertEqual(json.loads(process.stdout)["error"]["code"], "confirm_boolean_required")


class WorkbookImageSequenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.listing = Listing(Path(self.temporary.name) / "synthetic")
        self.listing.init()

    def test_invalid_image_sequence_fails_only_its_product(self):
        workbook = self.listing.root / "sequence.xlsx"
        workbook.write_bytes(b"fixture")
        products_header = [
            "product_code", "product_name_ko", "product_name_en", "language",
            "category_id", "price", "currency", "moq", "inventory", "attributes",
        ]
        sheets = {
            "Products": [
                products_header,
                ["bad", "Bad", "Bad item", "en", "10", "1", "USD", "1", "1", "{}"],
                ["good", "Good", "Good item", "en", "10", "1", "USD", "1", "1", "{}"],
            ],
            "Logistics": [
                ["product_code", "weight_kg"],
                ["bad", "1"],
                ["good", "1"],
            ],
            "Images": [
                ["product_code", "image_url_or_path", "sequence"],
                ["bad", "missing.jpg", "not-a-number"],
                ["good", "missing.jpg", "1"],
            ],
            "_meta": [["schema_version"], ["2"]],
        }
        with mock.patch.object(self.listing, "_xlsx_rows", return_value=sheets):
            result = self.listing.import_workbook(workbook)
        self.assertEqual([row["product_key"] for row in result["rows"]], ["bad", "good"])
        self.assertIn("invalid-image-sequence", result["rows"][0]["codes"])
        self.assertEqual(result["rows"][0]["outcome"], "failed")
        self.assertNotIn("invalid-image-sequence", result["rows"][1]["codes"])


if __name__ == "__main__":
    unittest.main()
