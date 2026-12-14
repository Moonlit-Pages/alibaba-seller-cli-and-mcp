"""Synthetic, network-free coverage for the workbook and keyword listing flow."""

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from seller_ops.listing import Listing, ListingError


class ListingR2BTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.listing = Listing(Path(self.tmp.name) / "seller")
        self.listing.init()

    def test_template_has_five_sheets_and_import_is_dry_by_default(self):
        sheets = self.listing._xlsx_rows(self.listing.root / "products.xlsx")
        self.assertEqual(set(sheets), {"Products", "Logistics", "Images", "SKUs", "_meta"})
        result = self.listing.import_workbook(self.listing.root / "products.xlsx")
        self.assertTrue(result["dry_run"])
        self.assertEqual((result["updated"], result["failed"]), (0, 0))

    def test_json_keyword_contract_blocklist_and_upsert(self):
        source = self.listing.root / "keywords.json"
        source.write_text(json.dumps({"source":"fixture","source_date":"2026-01-01","rows":[
            {"keyword":"steel water bottle","topic":"bottle","search_index":10,"seller_scale_index":2,"metadata":{"collected_at":"2026-01-01T00:00:00Z","synthetic":False}},
            {"keyword":"custom logo bottle","topic":"bottle","search_index":20,"seller_scale_index":2,"metadata":{"collected_at":"2026-01-01T00:00:00Z","synthetic":False}}
        ]}), encoding="utf-8")
        result = self.listing.keywords_import(source)
        self.assertEqual((result["imported"], result["blocked"]), (1, 1))
        self.assertEqual(self.listing.keywords_list()["items"][0]["keyword_norm"], "steel water bottle")

    def test_claim_is_compare_and_set_and_timeout_cannot_be_reclaimed(self):
        now=datetime.now(timezone.utc).isoformat()
        with self.listing._db() as db:
            db.execute("INSERT INTO combos(product_key,front_keyword,back_keyword,title,keywords_field,status,title_key,compact_title,created_at) VALUES('p','front','back','front product back','extra','pending','front product back','frontproductback',?)",(now,))
        self.assertTrue(self.listing.claim(1))
        self.assertIsNone(self.listing.claim(1))
        with self.listing._db() as db: db.execute("UPDATE combos SET status='timeout_unverified' WHERE id=1")
        self.assertIsNone(self.listing.claim(1))

    def test_reconcile_release_adopt_and_ambiguous(self):
        old=(datetime.now(timezone.utc)-timedelta(hours=2)).isoformat()
        for index in range(3):
            with self.listing._db() as db:
                db.execute("INSERT INTO combos(product_key,front_keyword,back_keyword,title,keywords_field,status,title_key,compact_title,reserved_at,created_at) VALUES(?,?,?,?,?,'timeout_unverified',?,?,?,?)",(f'p{index}',f'f{index}',f'b{index}',f'Title {index}','extra',f'title {index}',f'title{index}',old,old))
        responses=iter((
            {"items":[],"complete":True},
            {"items":[{"id":"9","subject":"Title 1","category_id":"cat","seller_verified":True}],"complete":True},
            {"items":[],"complete":False},
        ))
        self.listing._call=lambda *a,**k: next(responses)
        with self.listing._db() as db:
            db.execute("INSERT INTO listing_products(product_key,data_json,ready,readiness_json,updated_at) VALUES('p1','{\"category_id\":\"cat\"}',1,'{}',?)",(old,))
        self.assertEqual(self.listing.reconcile(1)["decision"], "release")
        self.assertEqual(self.listing.reconcile(2)["decision"], "adopt")
        self.assertEqual(self.listing.reconcile(3)["decision"], "ambiguous")


if __name__ == "__main__":
    unittest.main()
