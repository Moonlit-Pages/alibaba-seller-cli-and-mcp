"""Offline tests for Phase C: rendering, copy generation, upload, catalog APIs."""

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageDraw

from seller_ops.listing import Listing, ListingError
from seller_ops.listing_catalog import (
    normalize_category_attributes, normalize_group, normalize_video_page,
    normalize_video_relations, product_id_transform,
)


def make_photo(path: Path, size=(900, 800), rect=(100, 120, 500, 600)):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).rectangle(rect, fill=(30, 70, 120))
    image.save(path, "JPEG", quality=92)


class MockChat:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                owner.calls.append({"path": self.path, "payload": payload})
                if owner.responses:
                    content = owner.responses.pop(0)
                else:
                    content = owner.responses[-1]
                body = json.dumps({
                    "choices": [{"message": {"role": "assistant", "content": content}}],
                    "usage": {"prompt_tokens": 121, "completion_tokens": 77},
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class PhaseCRenderingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.company = Path(self.tmp.name) / "company"
        self.lst = Listing(self.company)
        self.lst._mkdir()
        media = self.lst.root / "media-source"
        make_photo(media / "hero.jpg")
        make_photo(media / "side.jpg", size=(700, 900), rect=(100, 150, 400, 700))
        self.spec = {
            "brand": "TestBrand", "product_name": "Test Paper Cutter", "model": "T1",
            "assets": {"hero": "media-source/hero.jpg"},
            "pages": [
                {"type": "hero", "tagline": "TEST CUTTER", "badges": ["T1"],
                 "stats": [{"value": "10", "label": "Sheets"}]},
                {"type": "spec_table", "title": "Specifications", "rows": [
                    {"name": "Model", "value": "T1"}, {"name": "Format", "value": "A4"},
                    {"name": "Material", "value": "Steel"}]},
            ],
        }

    def test_detail_render_is_dry_by_default_and_confirm_creates_jpegs(self):
        out = "renders/test-detail"
        dry = self.lst.render_detail(spec=self.spec, out_dir=out, confirm=False)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["page_count"], 2)
        self.assertFalse((self.lst.root / out).exists())
        result = self.lst.render_detail(spec=self.spec, out_dir=out, confirm=True)
        self.assertEqual(result["page_count"], 2)
        self.assertEqual([row["file"] for row in result["images"]],
                         ["01_hero.jpg", "02_spec_table.jpg"])
        for row in result["images"]:
            path = Path(row["path"])
            self.assertTrue(path.is_file())
            self.assertEqual(row["width"], 1200)
            with Image.open(path) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertEqual(image.width, 1200)

    def test_main_images_are_square_1000px(self):
        assets = {"hero": "media-source/hero.jpg", "side": "media-source/side.jpg", "scenes": []}
        dry = self.lst.prepare_main_images(assets=assets, out_dir="renders/test-main", confirm=False)
        self.assertTrue(dry["dry_run"])
        result = self.lst.prepare_main_images(assets=assets, out_dir="renders/test-main", confirm=True)
        self.assertEqual(result["image_count"], 2)
        self.assertEqual([row["file"] for row in result["images"]], ["01_hero.jpg", "02_side.jpg"])
        for row in result["images"]:
            self.assertEqual((row["width"], row["height"]), (1000, 1000))

    def test_invalid_spec_paths_and_output_are_rejected(self):
        bad = {**self.spec, "unexpected": 1}
        with self.assertRaises(ListingError) as caught:
            self.lst.render_detail(spec=bad, confirm=False)
        self.assertEqual(caught.exception.code, "invalid_detail_spec")
        with self.assertRaises(ListingError) as caught:
            self.lst.render_detail(spec=self.spec, out_dir="not-renders/x", confirm=True)
        self.assertEqual(caught.exception.code, "invalid_output_path")
        with self.assertRaises(ListingError) as caught:
            self.lst.render_detail(spec=self.spec, spec_file="../outside.json", confirm=False)
        self.assertEqual(caught.exception.code, "invalid_path")
        escape = dict(self.spec)
        escape["assets"] = {"hero": "../outside.jpg"}
        with self.assertRaises(ListingError):
            self.lst.render_detail(spec=escape, out_dir="renders/escape", confirm=True)

    def test_cjk_font_and_missing_glyph_detection(self):
        windows_font = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "msyh.ttc"
        if not windows_font.is_file():
            self.skipTest("no local CJK font on this host")
        spec = {
            "brand": "JACC", "product_name": "A4 裁纸器", "assets": {"hero": "media-source/hero.jpg"},
            "pages": [{"type": "spec_table", "title": "规格参数", "rows": [
                {"name": "型号", "value": "GLC410P"}, {"name": "材质", "value": "塑料"},
                {"name": "工作台", "value": "12 英寸"}]}],
        }
        result = self.lst.render_detail(spec=spec, out_dir="renders/test-cjk", confirm=True, cjk="auto")
        self.assertTrue(result["cjk_text_detected"])
        self.assertTrue(result["cjk_font"].lower().endswith("msyh.ttc"))
        # A real local font path with no CJK coverage (Inter) is rejected.
        inter = Path(__file__).resolve().parents[1] / "seller_ops" / "rendering" / "typefaces" / "Inter-Regular.ttf"
        with patch.dict(os.environ, {"ALIBABA_CJK_FONT": str(inter), "ALIBABA_CJK_FONT_BOLD": str(inter)}):
            with self.assertRaises(ListingError) as caught:
                self.lst.render_detail(spec=spec, out_dir="renders/test-cjk-bad", confirm=True, cjk="auto")
        self.assertEqual(caught.exception.code, "font_missing_glyph")


class PhaseCCopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lst = Listing(Path(self.tmp.name) / "company")
        self.lst._mkdir()

    def test_ai_copy_is_disabled_without_key_and_dry_run_does_not_call(self):
        mock = MockChat([json.dumps({"title": "X"})])
        self.addCleanup(mock.close)
        with patch.dict(os.environ, {"ALIBABA_COPY_API_BASE": mock.base, "ALIBABA_COPY_API_KEY": "", "ALIBABA_COPY_MODEL": "mock-model"}):
            dry = self.lst.generate_copy("product_detail", {"product_name": "Test"}, confirm=False)
            self.assertTrue(dry["dry_run"])
            self.assertEqual(mock.calls, [])
            with self.assertRaises(ListingError) as caught:
                self.lst.generate_copy("product_detail", {"product_name": "Test"}, confirm=True)
        self.assertEqual(caught.exception.code, "ai_not_configured")

    def test_product_copy_generation_normalizes_and_logs_usage(self):
        content = json.dumps({
            "title": "test product!!", "highlights": "Short fact-based highlight",
            "detail_version": "lite", "modules": [{"type": "text", "text": "Body 1"}],
            "attributes": [{"name": "Material", "value": "Steel"}], "company_intro": "Company intro",
            "keywords": ["cutter"], "faqs": [{"question": "Q?", "answer": "A."}],
        })
        mock = MockChat([content])
        self.addCleanup(mock.close)
        with patch.dict(os.environ, {
            "ALIBABA_COPY_API_BASE": mock.base, "ALIBABA_COPY_API_KEY": "test-key",
            "ALIBABA_COPY_MODEL": "mock-model",
        }):
            result = self.lst.generate_copy("product_detail", {
                "product_name": "Test Product", "brand": "JACC",
                "facts": {"Material": "Steel"}, "detail_version": "lite", "detail_image_count": 2,
            }, confirm=True)
        self.assertEqual(result["kind"], "product_detail")
        self.assertEqual(result["content"]["title"], "Test Product")
        self.assertEqual(result["content"]["detail_version"], "lite")
        self.assertEqual(result["usage"], {"input_tokens": 121, "output_tokens": 77})
        self.assertTrue(result["review_required"])
        self.assertEqual(len(mock.calls), 1)
        self.assertEqual(mock.calls[0]["path"], "/v1/chat/completions")
        self.assertEqual(mock.calls[0]["payload"]["model"], "mock-model")
        self.assertTrue((self.lst.root / "ai-usage.jsonl").is_file())
        self.assertIn('"output_tokens": 77', (self.lst.root / "ai-usage.jsonl").read_text(encoding="utf-8"))

    def test_product_copy_defaults_to_economic_detail_version(self):
        content = json.dumps({
            "title": "Test Product", "highlights": "Short fact-based highlight",
            "detail_version": "premium", "modules": [{"type": "text", "text": "Body 1"}],
            "attributes": [{"name": "Material", "value": "Steel"}],
            "company_intro": "Company intro", "keywords": ["cutter"],
            "faqs": [],
        })
        mock = MockChat([content])
        self.addCleanup(mock.close)
        with patch.dict(os.environ, {
            "ALIBABA_COPY_API_BASE": mock.base, "ALIBABA_COPY_API_KEY": "test-key",
            "ALIBABA_COPY_MODEL": "mock-model",
        }):
            result = self.lst.generate_copy("product_detail", {
                "product_name": "Test Product", "facts": {"Material": "Steel"},
                "detail_image_count": 2,
            }, confirm=True)
        self.assertEqual(result["content"]["detail_version"], "lite")
        self.assertIn("经济简装版 (lite)", mock.calls[0]["payload"]["messages"][1]["content"])

    def test_detail_spec_generation_retries_once_on_validation_error(self):
        invalid = json.dumps({"pages": [{"type": "hero"}]})
        valid = json.dumps({"pages": [{"type": "spec_table", "title": "Specifications", "rows": [
            {"name": "A", "value": "1"}, {"name": "B", "value": "2"}, {"name": "C", "value": "3"}]}]})
        mock = MockChat([invalid, valid])
        self.addCleanup(mock.close)
        with patch.dict(os.environ, {
            "ALIBABA_COPY_API_BASE": mock.base, "ALIBABA_COPY_API_KEY": "test-key",
            "ALIBABA_COPY_MODEL": "mock-model",
        }):
            result = self.lst.generate_copy("detail_spec", {
                "brand": "JACC", "product_name": "Test Product", "facts": {"A": "1"},
            }, confirm=True)
        self.assertEqual(result["kind"], "detail_spec")
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(result["pages"][0]["type"], "spec_table")
        self.assertEqual(len(mock.calls), 2)


class UploadAndCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.company = Path(self.tmp.name) / "company"

    def test_upload_image_multipart_sync_and_content_cache(self):
        class UploadHTTP:
            def __init__(self):
                self.calls = []

            def request(self, method, url, body=None, headers=None, timeout=30):
                self.calls.append({"method": method, "url": url, "body": body, "headers": headers})
                query = parse_qs(urlparse(url).query)
                if query.get("method") == ["alibaba.icbu.photobank.upload"]:
                    return 200, json.dumps({"alibaba_icbu_photobank_upload_response": {
                        "upload_image_response": {"file_id": "555", "photobank_url": "//sc04.example/x.jpg"},
                    }}).encode()
                raise AssertionError(f"unexpected {method} {url}")

        http = UploadHTTP()
        lst = Listing(self.company, http)
        lst._mkdir()
        lst._write(lst.secret_file, {"app_key": "key", "app_secret": "secret", "redirect_uri": "https://www.alibaba.com",
                                     "access_token": "token", "expires_at": 9999999999}, secret=True)
        make_photo(lst.root / "media" / "hero.jpg")
        first = lst.upload_image("media/hero.jpg")
        self.assertEqual(first["file_id"], "555")
        self.assertEqual(first["url"], "https://sc04.example/x.jpg")
        self.assertFalse(first["cached"])
        self.assertEqual(len(http.calls), 1)
        self.assertIn(b'name="image_bytes"', http.calls[0]["body"])
        self.assertIn(b"hero.jpg", http.calls[0]["body"])
        self.assertEqual(parse_qs(urlparse(http.calls[0]["url"]).query).get("session"), ["token"])
        second = lst.upload_image("media/hero.jpg")
        self.assertTrue(second["cached"])
        self.assertEqual(len(http.calls), 1)
        with self.assertRaises(ListingError) as caught:
            lst.upload_image("outside.jpg")
        self.assertEqual(caught.exception.code, "invalid_path")

    def test_video_relation_requires_video_id(self):
        lst = Listing(self.company)
        with self.assertRaises(ListingError) as caught:
            lst.video_relations(None)
        self.assertEqual(caught.exception.code, "video_id_required")

    def test_publish_xml_defaults_detail_page_to_economic_type_4(self):
        lst = Listing(self.company)
        xml = lst._xml({
            "category_id": "1", "title": "T", "keywords": [], "attributes": {},
            "price_tiers": [], "moq": 1, "description": "<p>x</p>",
        }, [], "template")
        self.assertIn('<field id="productDescType" type="singleCheck"><value>4</value></field>', xml)
        self.assertNotIn('<field id="productDescType" type="singleCheck"><value>5</value></field>', xml)

    def test_catalog_normalizers_are_pure(self):
        attrs = normalize_category_attributes("9", {"attributes": [
            {"en_name": "Power", "required": "true", "parent_attr_id": -1,
             "attribute_values": [{"sku_value": "false", "attr_value_id": 1, "en_name": "Manual"}]},
            {"en_name": "Brand", "required": False, "parent_attr_id": -1, "attribute_values": []},
        ]})
        self.assertEqual(attrs["required"], ["Power"])
        self.assertIs(attrs["attributes"][0]["required"], True)
        self.assertIs(attrs["attributes"][0]["attribute_values"][0]["sku_value"], False)
        group = normalize_group({"product_group": {"group_id": -1, "children_group": [{"group_id": 1, "group_name": "A"}]}})
        self.assertEqual(group["children"], [{"group_id": 1, "group_name": "A"}])
        page = normalize_video_page({"result": {"model": {"total_count": 1, "list": [{"id": 5, "video_id": "v", "title": "T"}], "current_page": 1, "page_size": 5}}})
        self.assertEqual(page["videos"][0]["id"], 5)
        self.assertEqual(normalize_video_relations({"result": {"model": [{"product_id": "x"}]}})["product_ids"], ["x"])
        self.assertEqual(product_id_transform({"secret_id": "s"}, "encrypt"), "s")
        self.assertEqual(product_id_transform({"id": 123}, "decrypt"), "123")


if __name__ == "__main__":
    unittest.main()
