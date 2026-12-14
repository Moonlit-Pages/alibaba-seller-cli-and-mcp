import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from seller_ops.listing import Listing, ListingError, sign
from seller_ops.mcp_tools import definitions


class NoHTTP:
    def __init__(self): self.calls = []
    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        raise AssertionError("network must not be called")


class ListingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.http = NoHTTP()
        self.listing = Listing(Path(self.temporary.name) / "company", self.http)

    def test_fixed_signature_vector(self):
        self.assertEqual(sign("/x", {"app_key": "k", "timestamp": "1", "empty": ""}, "secret"), "6A6149E296843FB35FDEC1CF3AE4B3A8FA567B4289BE3D2FC2CDE00B042D4CC7")

    def test_pending_credentials_are_rejected_without_secret_output(self):
        with self.assertRaises(ListingError) as caught:
            self.listing.connect("pending:key", "do-not-print", "https://callback.invalid")
        self.assertNotIn("do-not-print", str(caught.exception))

    def test_init_is_portable_and_closes_sqlite(self):
        result = self.listing.init("item_1")
        self.assertTrue(Path(result["database"]).is_file())
        self.assertTrue((self.listing.root / "inbox" / "item_1" / "images").is_dir())
        # Windows cannot remove a temporary tree while SQLite still owns it.
        renamed = self.listing.root.with_name("listing-renamed")
        self.listing.root.rename(renamed)
        renamed.rename(self.listing.root)

    def test_dry_run_has_no_http_and_does_not_infer_values(self):
        self.listing.init("item")
        folder = self.listing.root / "inbox" / "item"
        product = json.loads((self.listing.root / "product.example.json").read_text())
        product.update({"category_id":"10", "title":"Supplied title", "attributes":{"20":"value"}, "price_tiers":[{"min_quantity":2,"unit_price":"3.00"}], "moq":2, "description":"Supplied", "images":["01.jpg"]})
        (folder / "product.json").write_text(json.dumps(product), encoding="utf-8")
        (folder / "images" / "01.jpg").write_bytes(b"synthetic")
        (self.listing.root / "config.json").write_text('{"shipping_template_id":"7"}')
        result = self.listing.upload("item")
        self.assertTrue(result["dry_run"])
        self.assertIn("3.00", result["xml"])
        self.assertEqual(self.http.calls, [])

    def test_listing_mcp_tools_and_write_confirmation(self):
        tools = {item["name"]: item for item in definitions()}
        self.assertEqual(set(name for name in tools if name.startswith("listing_")), {
            "listing_connect","listing_status","listing_schema","listing_brief_preview","listing_brief_draft","listing_render_draft",
            "listing_detail_render","listing_main_images","listing_copy_generate","listing_category_attributes",
            "listing_category_level_attributes","listing_product_groups","listing_video_query","listing_video_relations",
            "listing_product_id_transform","listing_product_schema_render","listing_shipping","listing_init","listing_validate",
            "listing_upload","listing_list","listing_get","listing_keywords_import","listing_keywords_list","listing_import",
            "listing_plan","listing_approve","listing_run","listing_reconcile",
        })
        self.assertNotIn("confirm", tools["listing_upload"]["inputSchema"]["required"])
        self.assertEqual(tools["listing_upload"]["inputSchema"]["properties"]["confirm"], {"type": "boolean"})
        self.assertNotIn("confirm", tools["listing_get"]["inputSchema"]["required"])
        self.assertTrue(tools["listing_brief_preview"]["annotations"]["readOnlyHint"])
        self.assertEqual(tools["listing_brief_draft"]["annotations"]["destructiveHint"], True)
        self.assertEqual(tools["listing_brief_draft"]["annotations"]["idempotentHint"], False)
        self.assertEqual(tools["listing_brief_draft"]["outputSchema"]["additionalProperties"], False)
        self.assertNotIn("confirm", tools["listing_brief_draft"]["inputSchema"]["required"])


if __name__ == "__main__":
    unittest.main()
