"""Regressions for the seven post-merge listing review findings."""
import csv
import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from seller_ops.listing import Listing, ListingError


class SellerListingFix1(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.listing=Listing(Path(self.tmp.name)/"tenant"); self.listing.init()

    def _pending(self):
        now=datetime.now(timezone.utc).isoformat()
        with self.listing._db() as db:
            db.execute("INSERT INTO listing_products VALUES('p','{}',1,'{}',0,?)",(now,))
            return db.execute("INSERT INTO combos(product_key,front_keyword,back_keyword,title,keywords_field,status,title_key,compact_title,created_at) VALUES('p','front','back','Title','extra','pending','title','title',?)",(now,)).lastrowid

    def test_claim_refusal_does_not_settle_another_workers_reservation(self):
        combo=self._pending(); token=self.listing.claim(combo,quota_limit=1,day="2026-12-09")
        with mock.patch.object(self.listing,"claim",return_value=None), mock.patch.dict(os.environ,{"ALIBABA_SELLER_ALLOW_PUBLISH":"owner-approved"}):
            # Recreate the stale queue snapshot while preserving the other claim.
            with self.listing._db() as db: db.execute("UPDATE combos SET status='pending' WHERE id=?",(combo,))
            original_db=self.listing._db
            # run snapshots pending, then the claim owner is visible again.
            def refused(*args,**kwargs):
                with original_db() as db: db.execute("UPDATE combos SET status='publishing' WHERE id=?",(combo,))
                return None
            with mock.patch.object(self.listing,"claim",side_effect=refused):
                self.listing.run(confirm=True,workers=1,posts_per_day=1,call_interval=0)
        with self.listing._db() as db:
            self.assertEqual(tuple(db.execute("SELECT status,reservation_token FROM combos WHERE id=?",(combo,)).fetchone()),("publishing",token))
            self.assertEqual(db.execute("SELECT reserved FROM daily_quotas WHERE day='2026-12-09'").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT token FROM product_reservations WHERE combo_id=?",(combo,)).fetchone()[0],token)

    def test_upload_preview_preserves_product_and_images(self):
        self.listing.init("item"); folder=self.listing.root/"inbox"/"item"
        product=json.loads((folder/"product.json").read_text()); product.update(category_id="10",title="Title",attributes={"a":"b"},images=["a.jpg"])
        (folder/"product.json").write_text(json.dumps(product)); (folder/"images"/"a.jpg").write_bytes(b"new")
        self.listing._write(self.listing.config_file,{"shipping_template_id":"7"})
        with self.listing._db() as db:
            db.execute("INSERT INTO products VALUES('item','published_unverified','remote-1','Old','kept','now')")
            db.execute("INSERT INTO images VALUES('item',0,'old.jpg','oldhash','remote-url')")
        self.listing.upload("item",confirm=False)
        with self.listing._db() as db:
            self.assertEqual(tuple(db.execute("SELECT status,product_id,error FROM products WHERE product_key='item'").fetchone()),("published_unverified","remote-1","kept"))
            self.assertEqual(tuple(db.execute("SELECT file_name,sha256,photobank_url FROM images WHERE product_key='item'").fetchone()),("old.jpg","oldhash","remote-url"))

    def test_more_than_six_images_is_rejected_before_network(self):
        self.listing.init("item"); folder=self.listing.root/"inbox"/"item"
        product=json.loads((folder/"product.json").read_text()); product["images"]=[f"{i}.jpg" for i in range(7)]
        (folder/"product.json").write_text(json.dumps(product))
        with mock.patch.object(self.listing,"_call") as call, self.assertRaises(ListingError) as caught:
            self.listing.validate("item")
        self.assertEqual(caught.exception.code,"validation_failed"); call.assert_not_called()

    def test_csv_import_records_actual_collection_time(self):
        path=self.listing.root/"keywords.csv"
        with path.open("w",newline="",encoding="utf-8") as stream: csv.writer(stream).writerows([["keyword","search"],["approved phrase",10]])
        self.listing.keywords_import(path)
        self.assertIsNotNone(self.listing.keywords_list()["items"][0]["collected_at"])

    def test_root_relative_xlsx_relationship_is_read_from_archive_root(self):
        source=self.listing.root/"products.xlsx"; changed=self.listing.root/"root-relative.xlsx"
        with zipfile.ZipFile(source) as src, zipfile.ZipFile(changed,"w") as dst:
            for info in src.infolist():
                data=src.read(info.filename)
                if info.filename=="xl/_rels/workbook.xml.rels": data=data.replace(b'Target="worksheets/',b'Target="/xl/worksheets/')
                dst.writestr(info,data)
        self.assertIn("Products",self.listing._xlsx_rows(changed))

    def test_product_identity_survives_definitive_readback_error(self):
        root=self.listing.root/"approved"; root.mkdir(); (root/"a.jpg").write_bytes(b"a")
        source={"category_id":"10","language":"en_US","name_en":"Exact title","attributes":{},"images":["a.jpg"],"image_hashes":{"a.jpg":hashlib.sha256(b"a").hexdigest()},"image_root":str(root),"price_tiers":[],"moq":1,"seed_keywords":[]}
        now=datetime.now(timezone.utc).isoformat(); provenance=json.dumps([{"text":"Exact title","source_field":"product_name_en","source_value":"Exact title"}])
        with self.listing._db() as db:
            db.execute("INSERT INTO listing_products VALUES('p',?,1,'{}',0,?)",(json.dumps(source),now))
            combo=db.execute("INSERT INTO combos(product_key,front_keyword,back_keyword,title,keywords_field,status,title_key,compact_title,created_at,provenance_json) VALUES('p','front','back','Exact title','extra','pending','exact title','exacttitle',?,?)",(now,provenance)).lastrowid
        token=self.listing.claim(combo); self.listing._write(self.listing.config_file,{"shipping_template_id":"7"})
        def call(path,*args,**kwargs):
            if path.endswith("shipping/templates"): return {"templates":[{"id":"7","carrier":"EMS"}]}
            if path.endswith("schema/get"): return {"required":[]}
            if path.endswith("photobank/upload"): return {"url":"u","file_id":"f"}
            if path.endswith("schema/add"): return {"data":{"product_id":"remote-1"}}
            raise ListingError("api_error","read rejected")
        with mock.patch.object(self.listing,"_call",side_effect=call), self.assertRaises(ListingError) as caught:
            self.listing._publish_combo({"id":combo},token)
        self.assertEqual(caught.exception.code,"timeout_unverified"); self.assertTrue(caught.exception.ambiguous)
        with self.listing._db() as db: self.assertEqual(db.execute("SELECT alibaba_product_id FROM combos WHERE id=?",(combo,)).fetchone()[0],"remote-1")

    def test_current_source_must_still_contain_approved_provenance(self):
        combo=self._pending(); now=datetime.now(timezone.utc).isoformat()
        source={"category_id":"10","language":"en_US","name_en":"New title","seed_keywords":[]}
        provenance=json.dumps([{"text":"Old title","source_field":"product_name_en","source_value":"Old title"}])
        with self.listing._db() as db:
            db.execute("UPDATE listing_products SET data_json=?,updated_at=? WHERE product_key='p'",(json.dumps(source),now))
            db.execute("UPDATE combos SET provenance_json=? WHERE id=?",(provenance,combo))
        token=self.listing.claim(combo); self.listing._write(self.listing.config_file,{"shipping_template_id":"7"})
        with mock.patch.object(self.listing,"_call") as call, self.assertRaises(ListingError) as caught: self.listing._publish_combo({"id":combo},token)
        self.assertEqual(caught.exception.code,"stale_title_provenance"); call.assert_not_called()

    def test_changed_workbook_source_invalidates_draft_and_pending_combos(self):
        workbook=self.listing.root/"fixture.xlsx"; workbook.write_bytes(b"fixture")
        images=self.listing.root/"images"; images.mkdir()
        for index in range(6): (images/f"{index}.jpg").write_bytes(str(index).encode())
        def sheets(name):
            return {
                "Products":[["product_code","product_name_ko","product_name_en","language","category_id","price","currency","moq","inventory","attributes","description_html"],["p","Supplied",name,"en_US","10","1","USD","1","2",'{"a":"b"}',"Supplied detail"]],
                "Logistics":[["product_code","weight_kg"],["p","1"]],
                "Images":[["product_code","image_url_or_path","sequence"]]+[["p",f"{i}.jpg",str(i)] for i in range(6)],
                "_meta":[["schema_version"],["2"]],
            }
        self.listing._write(self.listing.config_file,{"shipping_template_id":"7"})
        with mock.patch.object(self.listing,"_xlsx_rows",return_value=sheets("First title")): self.listing.import_workbook(workbook,confirm=True)
        now=datetime.now(timezone.utc).isoformat()
        with self.listing._db() as db:
            for status,front in (("draft","one"),("pending","two"),("published","three")):
                db.execute("INSERT INTO combos(product_key,front_keyword,back_keyword,title,keywords_field,status,title_key,compact_title,created_at) VALUES('p',?,? ,?,'extra',?,?,?,?)",(front,"back",front,status,front,front,now))
        with mock.patch.object(self.listing,"_xlsx_rows",return_value=sheets("Changed title")): self.listing.import_workbook(workbook,confirm=True)
        with self.listing._db() as db: self.assertEqual([x[0] for x in db.execute("SELECT status FROM combos")],["published"])

if __name__=="__main__": unittest.main()
