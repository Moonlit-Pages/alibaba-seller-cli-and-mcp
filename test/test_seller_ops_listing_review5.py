"""Network-free regressions for draft and live upload isolation."""
import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from seller_ops.listing import Listing, ListingError


class SellerListingReview5(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.listing=Listing(Path(self.tmp.name)/"tenant"); self.listing.init()

    def _claimed(self):
        images=self.listing.root/"approved"; images.mkdir()
        hashes={}
        for name,raw in (("a.jpg",b"a"),("b.jpg",b"b")):
            (images/name).write_bytes(raw); hashes[name]=hashlib.sha256(raw).hexdigest()
        source={"category_id":"10","language":"en_US","name_en":"Exact title","attributes":{},"images":["a.jpg","b.jpg"],"image_hashes":hashes,"image_root":str(images),"price_tiers":[],"moq":1}
        now=datetime.now(timezone.utc).isoformat()
        with self.listing._db() as db:
            db.execute("INSERT INTO listing_products(product_key,data_json,ready,readiness_json,updated_at) VALUES('p',?,1,'{}',?)",(json.dumps(source),now))
            combo=db.execute("INSERT INTO combos(product_key,front_keyword,back_keyword,title,keywords_field,status,title_key,compact_title,created_at,provenance_json) VALUES('p','front','back','Exact title','extra','pending','exact title','exacttitle',?,?)",(now,json.dumps([{"text":"Exact title","source_field":"product_name_en","source_value":"Exact title"}]))).lastrowid
        token=self.listing.claim(combo); self.listing._write(self.listing.config_file,{"shipping_template_id":"7"})
        return {"id":combo},token

    def _publish_calls(self, returned_images, category="10"):
        uploaded=[]
        def call(path, *args, **kwargs):
            if path.endswith("shipping/templates"): return {"templates":[{"id":"7","carrier":"EMS"}]}
            if path.endswith("schema/get"): return {"required":[]}
            if path.endswith("photobank/upload"):
                identity={"url":"photobank://"+str(len(uploaded)+1),"file_id":str(len(uploaded)+1)}; uploaded.append(identity); return identity
            if path.endswith("schema/add"): return {"data":{"product_id":"remote-1"}}
            if path.endswith("product/get"): return {"title":"Exact title","category_id":category,"images":uploaded if returned_images is None else returned_images(uploaded)}
            self.fail(path)
        return call

    def test_parallel_readback_rejects_empty_images(self):
        row,token=self._claimed()
        with mock.patch.object(self.listing,"_call",side_effect=self._publish_calls(lambda _: [])):
            with self.assertRaises(ListingError) as caught: self.listing._publish_combo(row,token)
        self.assertEqual(caught.exception.code,"readback_mismatch")

    def test_parallel_readback_rejects_partial_images(self):
        row,token=self._claimed()
        with mock.patch.object(self.listing,"_call",side_effect=self._publish_calls(lambda images: images[:1])):
            with self.assertRaises(ListingError) as caught: self.listing._publish_combo(row,token)
        self.assertEqual(caught.exception.code,"readback_mismatch")

    def test_parallel_readback_rejects_different_category(self):
        row,token=self._claimed()
        with mock.patch.object(self.listing,"_call",side_effect=self._publish_calls(None,category="11")):
            with self.assertRaises(ListingError) as caught: self.listing._publish_combo(row,token)
        self.assertEqual(caught.exception.code,"readback_mismatch")

    def _cross_operation(self, first_draft):
        self.listing.init("item"); folder=self.listing.root/"inbox"/"item"
        product=json.loads((folder/"product.json").read_text()); product["images"]=[]
        (folder/"product.json").write_text(json.dumps(product)); self.listing._write(self.listing.config_file,{"shipping_template_id":"7"})
        paths=[]
        def call(path,*args,**kwargs):
            paths.append(path)
            if path.endswith("schema/add/draft") or path.endswith("schema/add"): return {"data":{"product_id":"draft-id" if path.endswith("draft") else "live-id"}}
            if path.endswith("product/get"): return {"title":product["title"],"category_id":product["category_id"],"images":[]}
            return {}
        with mock.patch.dict(os.environ,{"ALIBABA_SELLER_ALLOW_PUBLISH":"owner-approved"}), mock.patch.object(self.listing,"validate",return_value={"images":[]}), mock.patch.object(self.listing,"_verify_shipping_template",return_value="7"), mock.patch.object(self.listing,"_call",side_effect=call), mock.patch.object(Path,"replace",return_value=None):
            first=self.listing.upload("item",confirm=True,draft=first_draft)
            second=self.listing.upload("item",confirm=True,draft=not first_draft)
        self.assertFalse(first["duplicate"]); self.assertFalse(second["duplicate"])
        with self.listing._db() as db:
            self.assertEqual({r[0] for r in db.execute("SELECT operation FROM uploads")},{"draft","publish"})
        self.assertIn("/icbu/product/schema/add/draft",paths); self.assertIn("/icbu/product/schema/add",paths)

    def test_draft_then_publish_are_distinct_operations(self): self._cross_operation(True)
    def test_publish_then_draft_are_distinct_operations(self): self._cross_operation(False)

    def test_legacy_upload_rows_are_explicitly_marked(self):
        database=self.listing.db_file
        with self.listing._db() as db:
            db.execute("DROP TABLE uploads")
            db.execute("CREATE TABLE uploads(id INTEGER PRIMARY KEY,product_key TEXT,idempotency_key TEXT UNIQUE,status TEXT,product_id TEXT,created_at TEXT)")
            db.execute("INSERT INTO uploads VALUES(1,'p','old','uploaded','1','now')")
        with self.listing._db() as db:
            self.assertEqual(db.execute("SELECT operation FROM uploads WHERE id=1").fetchone()[0],"legacy")
        self.assertTrue(database.exists())


if __name__ == "__main__": unittest.main()
