"""Network-free regressions for uploaded product readback verification."""
import copy
import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from seller_ops.listing import Listing, ListingError


FIXTURE=Path(__file__).parent/"fixtures"/"icbu-product-get.json"


class SellerListingReview6(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.listing=Listing(Path(self.tmp.name)/"tenant"); self.listing.init()
        self.fixture=json.loads(FIXTURE.read_text(encoding="utf-8"))

    @staticmethod
    def _mutations():
        return {
            "category missing":lambda product: product.pop("category_id"),
            "images missing":lambda product: product.pop("images"),
            "URL missing":lambda product: product["images"][0].pop("url"),
            "file_id missing":lambda product: product["images"][0].pop("file_id"),
            "different image":lambda product: product["images"][0].update(url="photobank://other",file_id="other"),
        }

    def _response(self, mutation=None, reverse=False):
        response=copy.deepcopy(self.fixture); product=response["response_object"]["data"]
        if mutation: mutation(product)
        if reverse: product["images"].reverse()
        return response

    def _parallel_claim(self):
        root=self.listing.root/"approved"; root.mkdir(); hashes={}
        for name,raw in (("a.jpg",b"a"),("b.jpg",b"b")):
            (root/name).write_bytes(raw); hashes[name]=hashlib.sha256(raw).hexdigest()
        source={"category_id":"10","language":"en_US","name_en":"Exact title","attributes":{},"images":["a.jpg","b.jpg"],"image_hashes":hashes,"image_root":str(root),"price_tiers":[],"moq":1}
        now=datetime.now(timezone.utc).isoformat()
        with self.listing._db() as db:
            db.execute("INSERT INTO listing_products(product_key,data_json,ready,readiness_json,updated_at) VALUES('p',?,1,'{}',?)",(json.dumps(source),now))
            combo=db.execute("INSERT INTO combos(product_key,front_keyword,back_keyword,title,keywords_field,status,title_key,compact_title,created_at,provenance_json) VALUES('p','front','back','Exact title','extra','pending','exact title','exacttitle',?,?)",(now,json.dumps([{"text":"Exact title","source_field":"product_name_en","source_value":"Exact title"}]))).lastrowid
        self.listing._write(self.listing.config_file,{"shipping_template_id":"7"})
        return {"id":combo},self.listing.claim(combo)

    def _parallel_calls(self, readback):
        uploaded=0
        def call(path,*args,**kwargs):
            nonlocal uploaded
            if path.endswith("shipping/templates"): return {"templates":[{"id":"7","carrier":"EMS"}]}
            if path.endswith("schema/get"): return {"required":[]}
            if path.endswith("photobank/upload"):
                uploaded+=1; return {"url":f"photobank://{uploaded}","file_id":str(uploaded)}
            if path.endswith("schema/add"): return {"data":{"product_id":"remote-1"}}
            if path.endswith("product/get"): return readback
            self.fail(path)
        return call

    def test_parallel_rejects_each_inconclusive_readback_without_resend(self):
        for name,mutation in self._mutations().items():
            with self.subTest(name=name):
                listing=Listing(Path(self.tmp.name)/("parallel-"+name.replace(" ","-"))); listing.init(); self.listing=listing
                row,token=self._parallel_claim()
                with mock.patch.object(listing,"_call",side_effect=self._parallel_calls(self._response(mutation))) as call:
                    with self.assertRaises(ListingError) as caught: listing._publish_combo(row,token)
                self.assertEqual(caught.exception.code,"readback_mismatch")
                self.assertEqual(sum(c.args[0].endswith("schema/add") for c in call.call_args_list),1)
                self.assertEqual(sum(c.args[0].endswith("product/get") for c in call.call_args_list),1)

    def _single_setup(self):
        self.listing.init("item"); folder=self.listing.root/"inbox"/"item"
        product=json.loads((folder/"product.json").read_text()); product.update(title="Exact title",category_id="10",images=["a.jpg","b.jpg"])
        (folder/"product.json").write_text(json.dumps(product)); (folder/"images"/"a.jpg").write_bytes(b"a"); (folder/"images"/"b.jpg").write_bytes(b"b")
        validation={"images":[{"file_name":n,"sha256":hashlib.sha256(raw).hexdigest()} for n,raw in (("a.jpg",b"a"),("b.jpg",b"b"))]}
        self.listing._write(self.listing.config_file,{"shipping_template_id":"7"})
        return folder,validation

    def _single_calls(self, readback):
        uploaded=0
        def call(path,*args,**kwargs):
            nonlocal uploaded
            if path.endswith("photobank/upload"):
                uploaded+=1; return {"url":f"photobank://{uploaded}","file_id":str(uploaded)}
            if path.endswith("schema/add"): return {"data":{"product_id":"remote-1"}}
            if path.endswith("product/get"): return readback
            self.fail(path)
        return call

    def test_single_rejects_each_inconclusive_readback_without_resend_or_move(self):
        for name,mutation in self._mutations().items():
            with self.subTest(name=name):
                listing=Listing(Path(self.tmp.name)/("single-"+name.replace(" ","-"))); listing.init(); self.listing=listing
                folder,validation=self._single_setup()
                with mock.patch.dict(os.environ,{"ALIBABA_SELLER_ALLOW_PUBLISH":"owner-approved"}), mock.patch.object(listing,"validate",return_value=validation), mock.patch.object(listing,"_verify_shipping_template",return_value="7"), mock.patch.object(listing,"_call",side_effect=self._single_calls(self._response(mutation))) as call:
                    with self.assertRaises(ListingError) as caught: listing.upload("item",confirm=True)
                self.assertEqual(caught.exception.code,"readback_mismatch")
                self.assertTrue(folder.is_dir()); self.assertFalse((listing.root/"uploaded"/"item").exists())
                self.assertEqual(sum(c.args[0].endswith("schema/add") for c in call.call_args_list),1)
                self.assertEqual(sum(c.args[0].endswith("product/get") for c in call.call_args_list),1)

    def test_common_envelope_and_image_reordering_are_accepted(self):
        normalized=self.listing._normalize_product_get(self._response(reverse=True))
        expected=[{"url":"photobank://1","file_id":"1"},{"url":"photobank://2","file_id":"2"}]
        self.assertTrue(self.listing._readback_matches(normalized,"Exact title","10",expected))


if __name__ == "__main__": unittest.main()
