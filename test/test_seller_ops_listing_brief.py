"""Offline tests for the schema-driven brief → draft pipeline."""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from seller_ops.listing import Listing, ListingError
from seller_ops.listing_brief import BriefError, describe_readback, readback_values

SCHEMA_XML = """<itemSchema>
  <field id="productTitle" name="Product name" type="input"><rules><rule name="requiredRule" value="true"/></rules></field>
  <field id="icbuCatProp" type="complex"><fields>
    <field id="p-1" name="Place of Origin" type="singleCheck"><rules><rule name="requiredRule" value="true"/></rules>
      <options><option displayName="China" value="100"/></options></field>
    <field id="p-2" name="Brand Name" type="input"/>
  </fields></field>
  <field id="saleProp" type="complex"><fields>
    <field id="p-3" name="Color" type="multiCheck">
      <options><option displayName="Red" value="10"/></options></field>
  </fields></field>
  <field id="scImages" name="Product images" type="complex"><rules><rule name="requiredRule" value="true"/></rules><fields>
    <field id="scImages_0" type="input"/><field id="scImages_1" type="input"/>
  </fields></field>
  <field id="detailImage" name="Details" type="multiComplex"><rules><rule name="requiredRule" value="true"/></rules><fields>
    <field id="gallery" type="singleCheck"><rules><rule name="requiredRule" value="true"/></rules>
      <options><option displayName="Detail shot" value="300"/></options></field>
    <field id="images" type="multiComplex"><rules><rule name="requiredRule" value="true"/></rules><fields>
      <field id="imageURL" type="input"/>
    </fields></field>
  </fields></field>
  <field id="priceUnit" name="Unit" type="singleCheck"><rules><rule name="requiredRule" value="true"/></rules>
    <options><option displayName="Piece/Pieces" value="4"/></options></field>
  <field id="saleType" name="Sell product by" type="singleCheck"><rules><rule name="requiredRule" value="true"/></rules>
    <options><option displayName="Unit" value="normal"/><option displayName="Batch" value="batch"/></options></field>
  <field id="scPrice" name="Price setting" type="singleCheck"><rules><rule name="requiredRule" value="true"/></rules>
    <options><option displayName="Tiered pricing by quantity" value="1"/></options></field>
  <field id="minOrderQuantity" type="input"/>
  <field id="productDescType" type="singleCheck">
    <options><option displayName="经济简装型" value="4"/><option displayName="全能精装版" value="5"/><option displayName="Ordinary editor" value="2"/></options></field>
  <field id="ladderPeriod" type="complex"><fields>
    <field id="ladderPeriod_0" type="complex"><fields><field id="quantity" type="input"/><field id="day" type="input"/></fields></field>
  </fields></field>
  <field id="ladderPrice" type="complex"><fields>
    <field id="ladderPrice_0" type="complex"><fields><field id="quantity" type="input"/><field id="price" type="input"/></fields></field>
  </fields></field>
</itemSchema>"""

BRIEF = {
    "category_id": "123",
    "language": "en_US",
    "languag": "ignored typo",
    "content": {
        "title": "Test Product!",
        "titel": "ignored typo",
    },
    "facts": {"Place of Origin": "China", "Colour": "Red"},
    "sale_props": {"Color": ["Blue"]},
    "price": {"unit": "Piece", "moq": 10, "tiers": [[10, "5.00"], [100, "4.50"]]},
    "lead_time": [[1000, 15]],
    "images": {
        "main": [{"file_id": "f1", "url": "https://img.example/1.jpg"}],
        "detail": ["https://img.example/detail.jpg"],
    },
}


class FakeHTTP:
    def __init__(self, schema_xml=SCHEMA_XML, readback_xml=None):
        self.schema_xml = schema_xml
        self.readback_xml = readback_xml
        self.last_submitted_xml = None
        self.calls = []

    def request(self, method, url, body=None, headers=None, timeout=30):
        self.calls.append({"method": method, "url": url, "body": body})
        parsed = urlparse(url)
        if method == "GET" and parsed.path == "/sync":
            query = parse_qs(parsed.query)
            if query.get("method") == ["alibaba.icbu.product.schema.get"]:
                return 200, json.dumps({"data": self.schema_xml, "biz_success": True}).encode()
        if method == "POST":
            form = parse_qs(body.decode("utf-8"))
            target = form.get("method", [""])[0]
            if target == "alibaba.icbu.product.schema.add.draft":
                request = json.loads(form["param_product_top_publish_request"][0])
                self.last_submitted_xml = request["xml"]
                return 200, json.dumps({"biz_success": True, "product_id": "9001"}).encode()
            if target == "alibaba.icbu.product.schema.render.draft":
                xml = self.readback_xml or self.last_submitted_xml
                return 200, json.dumps({"biz_success": True, "data": xml}).encode()
        raise AssertionError(f"unexpected HTTP boundary call: {method} {url}")


class BriefPipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.http = FakeHTTP()
        self.listing = Listing(Path(self.tmp.name) / "company", self.http)
        self.listing._mkdir()
        self.listing._write(self.listing.secret_file, {
            "app_key": "key", "app_secret": "secret", "redirect_uri": "https://www.alibaba.com",
            "access_token": "token", "expires_at": 9999999999,
        }, secret=True)

    def test_schema_is_parsed_and_cached(self):
        schema = self.listing.brief_schema("123")
        self.assertEqual(schema["summary"]["required"][:1], ["productTitle"])
        self.assertEqual(schema["summary"]["required_attributes"], ["Place of Origin"])
        self.assertFalse(schema["cached"])
        self.assertEqual(len(self.http.calls), 1)
        cached = self.listing.brief_schema("123")
        self.assertTrue(cached["cached"])
        self.assertEqual(len(self.http.calls), 1)

    def test_preview_maps_options_reports_typos_and_does_not_default_lead_time(self):
        preview = self.listing.brief_preview(BRIEF)
        self.assertTrue(preview["dry_run"])
        self.assertTrue(preview["ready_for_draft"], preview["missing_required"])
        self.assertEqual(preview["title"], "Test Product")
        self.assertEqual(preview["field_values"]["priceUnit"], "4")
        self.assertEqual(preview["field_values"]["productDescType"], "4")
        self.assertEqual(preview["field_values"]["icbuCatProp"]["p-1"], "100")
        self.assertEqual(preview["field_values"]["ladderPrice"]["ladderPrice_0"], {"quantity": 10, "price": "5.00"})
        self.assertEqual(preview["field_values"]["ladderPeriod"]["ladderPeriod_0"], {"quantity": 1000, "day": 15})
        self.assertEqual(len(preview["field_values"]["scImages"]), 1)
        self.assertEqual(preview["field_values"]["detailImage"][0]["gallery"], "300")
        self.assertIn("fileId=\"f1\"", preview["xml"])
        warnings = " | ".join(preview["warnings"])
        self.assertIn("unknown brief key 'languag'", warnings)
        self.assertIn("unknown content key 'titel'", warnings)
        self.assertIn("Colour", warnings)
        self.assertIn("did you mean 'Color'", warnings)
        self.assertIn("title was normalized", warnings)

        missing_lead = copy.deepcopy(BRIEF)
        missing_lead.pop("lead_time")
        preview = self.listing.brief_preview(missing_lead)
        self.assertFalse(preview["ready_for_draft"])
        self.assertIn("ladderPeriod", preview["missing_required"])
        self.assertIn("lead_time is required", " | ".join(preview["warnings"]))
        self.assertNotIn("ladderPeriod", preview["field_values"])

    def test_detail_page_default_is_economic_type_4_not_premium_5(self):
        preview = self.listing.brief_preview(BRIEF)
        self.assertEqual(preview["field_values"]["productDescType"], "4")
        self.assertIn('<field id="productDescType" type="singleCheck"><value>4</value></field>',
                      preview["xml"])

        premium = copy.deepcopy(BRIEF)
        premium["product_desc_type"] = "5"
        self.assertEqual(self.listing.brief_preview(premium)["field_values"]["productDescType"], "5")

    def test_invalid_inputs_are_rejected_before_any_write(self):
        cases = [
            ({**BRIEF, "category_id": "not-a-category"}, "invalid_category_id"),
            ({**BRIEF, "images": {"main": ["local-file.jpg"], "detail": []}}, "invalid_main_image"),
            ({**BRIEF, "images": {"main": [{"file_id": "f1", "url": "https://img.example/1.jpg"}], "detail": ["local-detail.jpg"]}}, "invalid_detail_image"),
            ({**BRIEF, "price": {"unit": "Piece", "moq": 0, "tiers": [[10, "5"]]}}, "invalid_price"),
            ({**BRIEF, "lead_time": [[1000, -1]]}, "invalid_lead_time"),
        ]
        for brief, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(ListingError) as caught:
                    self.listing.brief_preview(brief)
                self.assertEqual(caught.exception.code, code)
                self.assertFalse(any(call["method"] == "POST" for call in self.http.calls))

    def test_draft_is_dry_run_by_default_then_confirmed_once(self):
        preview = self.listing.brief_preview(BRIEF)
        before = len(self.http.calls)
        dry = self.listing.brief_draft(BRIEF, confirm=False)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["network_writes"], 0)
        self.assertEqual(len(self.http.calls), before)

        with self.assertRaises(ListingError) as gate:
            self.listing.brief_draft(BRIEF, confirm=True)
        self.assertEqual(gate.exception.code, "publish_not_allowed")
        self.assertEqual(len(self.http.calls), before)

        with patch.dict(os.environ, {"ALIBABA_SELLER_ALLOW_PUBLISH": "owner-approved"}):
            result = self.listing.brief_draft(BRIEF, confirm=True)
            self.assertTrue(result["draft"])
            self.assertTrue(result["dry_run"] is False)
            self.assertEqual(result["product_id"], "9001")
            self.assertEqual(result["status"], "draft_verified")
            self.assertTrue(result["verified"])
            self.assertTrue(result["verification"]["title_matches"])
            self.assertTrue(result["verification"]["main_images_present"])
            self.assertTrue(result["verification"]["detail_images_present"])
            self.assertEqual(result["readback"]["title"], "Test Product")
            posts = [call for call in self.http.calls if call["method"] == "POST"]
            self.assertEqual(len(posts), 2)
            targets = [parse_qs(post["body"].decode("utf-8"))["method"][0] for post in posts]
            self.assertEqual(targets, ["alibaba.icbu.product.schema.add.draft", "alibaba.icbu.product.schema.render.draft"])
            # The request is a draft call, never schema.add (live publish).
            self.assertNotIn("alibaba.icbu.product.schema.add", targets)

            duplicate = self.listing.brief_draft(BRIEF, confirm=True)
            self.assertTrue(duplicate["duplicate"])
            self.assertEqual(duplicate["product_id"], "9001")
            self.assertEqual(len([call for call in self.http.calls if call["method"] == "POST"]), 2)

    def test_incomplete_draft_is_refused_before_write(self):
        broken = copy.deepcopy(BRIEF)
        broken["content"].pop("title")
        with patch.dict(os.environ, {"ALIBABA_SELLER_ALLOW_PUBLISH": "owner-approved"}):
            with self.assertRaises(ListingError) as caught:
                self.listing.brief_draft(broken, confirm=True)
        self.assertEqual(caught.exception.code, "brief_incomplete")
        self.assertIn("productTitle", str(caught.exception))
        self.assertFalse(any(call["method"] == "POST" for call in self.http.calls))

    def test_confirmation_must_be_a_boolean(self):
        with self.assertRaises(ListingError) as caught:
            self.listing.brief_draft(BRIEF, confirm="true")
        self.assertEqual(caught.exception.code, "confirm_boolean_required")

    def test_readback_reader_extracts_values_and_multi_complex(self):
        preview = self.listing.brief_preview(BRIEF)
        values = readback_values(preview["xml"])
        self.assertEqual(values["productTitle"]["value"], "Test Product")
        self.assertEqual(values["icbuCatProp"]["p-1"]["value"], "100")
        self.assertEqual(values["detailImage"][0]["gallery"]["value"], "300")
        self.assertEqual(values["detailImage"][0]["images"][0]["imageURL"]["value"], "https://img.example/detail.jpg")
        readback = describe_readback(preview["xml"])
        self.assertEqual(readback["main_images"], 1)
        self.assertEqual(readback["detail_images"], 1)
        checks = Listing._draft_readback_checks(preview, readback)
        self.assertTrue(checks["all_required_checks"], checks)
        bad = dict(readback, title="Different")
        checks = Listing._draft_readback_checks(preview, bad)
        self.assertFalse(checks["title_matches"])
        self.assertFalse(checks["all_required_checks"])

    def test_required_schema_option_mismatch_is_reported(self):
        brief = copy.deepcopy(BRIEF)
        brief["price"]["unit"] = "Piece"
        preview = self.listing.brief_preview(brief)
        self.assertEqual(preview["field_values"]["priceUnit"], "4")
        bad = copy.deepcopy(BRIEF)
        bad["price"]["unit"] = "NotAUnit"
        preview = self.listing.brief_preview(bad)
        self.assertIn("priceUnit: 'NotAUnit' is not an allowed option", " | ".join(preview["warnings"]))

    def test_local_images_stay_pending_in_preview_then_auto_upload_on_confirm(self):
        local = copy.deepcopy(BRIEF)
        local["images"] = {"main": [{"path": "media/hero.jpg"}], "detail": [{"path": "media/detail.jpg"}]}
        preview = self.listing.brief_preview(local)
        self.assertEqual(len(preview["pending_media"]), 2)
        self.assertFalse(preview["ready_for_draft"])
        self.assertIn("scImages", preview["missing_required"])
        before = len(self.http.calls)
        dry = self.listing.brief_draft(local, confirm=False)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(len(dry["pending_media"]), 2)
        self.assertEqual(len(self.http.calls), before)
        self.assertFalse(any(call["method"] == "POST" for call in self.http.calls))

        uploads = []

        def fake_upload(path, group_id=None):
            uploads.append(path)
            file_id = "555" if "hero" in path else "556"
            return {"file_id": file_id, "url": f"https://cdn.example/{path.rsplit('/', 1)[-1]}", "cached": False}

        original = self.listing.upload_image
        self.listing.upload_image = fake_upload
        try:
            with patch.dict(os.environ, {"ALIBABA_SELLER_ALLOW_PUBLISH": "owner-approved"}):
                result = self.listing.brief_draft(local, confirm=True)
        finally:
            self.listing.upload_image = original
        self.assertTrue(result["verified"])
        self.assertEqual(result["status"], "draft_verified")
        self.assertEqual(uploads, ["media/hero.jpg", "media/detail.jpg"])
        self.assertEqual([row["kind"] for row in result["uploaded_media"]], ["main", "detail"])
        posts = [call for call in self.http.calls if call["method"] == "POST"]
        draft_form = parse_qs(posts[0]["body"].decode("utf-8"))
        request = json.loads(draft_form["param_product_top_publish_request"][0])
        self.assertIn('fileId="555"', request["xml"])
        self.assertIn("https://cdn.example/detail.jpg", request["xml"])
        self.assertEqual(result["readback"]["main_images"], 1)
        self.assertEqual(result["readback"]["detail_images"], 1)


if __name__ == "__main__":
    unittest.main()
