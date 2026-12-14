"""Network-free regressions for workbook and reconciliation behavior."""
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import seller_ops.listing as listing_module
from seller_ops.listing import Listing, ListingError, WORKBOOK_REQUIRED_HEADERS


class SellerListingReview4(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.listing=Listing(Path(self.tmp.name)/"tenant"); self.listing.init()

    def _combo(self, product, suffix):
        now=(datetime.now(timezone.utc)-timedelta(hours=2)).isoformat()
        with self.listing._db() as db:
            return db.execute("INSERT INTO combos(product_key,front_keyword,back_keyword,title,keywords_field,status,title_key,compact_title,created_at) VALUES(?,?,?,?,?,'pending',?,?,?)",(product,"front"+suffix,"back","Title "+suffix,"extra","title "+suffix,"title"+suffix,now)).lastrowid

    def test_template_required_headers_equal_import_contract(self):
        sheets=self.listing._xlsx_rows(self.listing.root/"products.xlsx")
        actual={name:{self.listing._header(value) for value in sheets[name][0] if str(value).endswith("*")} for name in WORKBOOK_REQUIRED_HEADERS}
        self.assertEqual(actual,WORKBOOK_REQUIRED_HEADERS)
        self.assertEqual(sheets["_meta"][1][0],"2")

    def test_v1_workbook_requires_regenerated_template(self):
        old=self.listing.root/"v1.xlsx"
        with mock.patch.object(listing_module,"WORKBOOK_VERSION","1"):
            self.listing._write_workbook(old)
        with self.assertRaises(ListingError) as caught: self.listing.import_workbook(old)
        self.assertEqual(caught.exception.code,"workbook_upgrade_required")
        self.assertIn("regenerate",str(caught.exception))

    def test_quota_uses_claim_day_for_release_adopt_and_ambiguous(self):
        day="2026-12-07"
        release=self._combo("release","r")
        self.assertTrue(self.listing.claim(release,quota_limit=1,day=day))
        self.listing._call=lambda *a,**k:{"items":[],"complete":True}
        later=datetime.now(timezone.utc)+timedelta(hours=2)
        self.assertEqual(self.listing.reconcile(release,confirm=True,now=later)["decision"],"release")
        replacement=self._combo("replacement","x")
        self.assertTrue(self.listing.claim(replacement,quota_limit=1,day=day))

        adopt=self._combo("adopt","a")
        self.assertTrue(self.listing.claim(adopt,quota_limit=1,day="2026-12-08"))
        with self.listing._db() as db:
            db.execute("INSERT INTO listing_products(product_key,data_json,ready,readiness_json,updated_at) VALUES('adopt',?,1,'{}',?)",(json.dumps({"category_id":"cat"}),datetime.now(timezone.utc).isoformat()))
        self.listing._call=lambda *a,**k:{"items":[{"id":"remote-1","subject":"Title a","category_id":"cat","seller_verified":True}],"complete":True}
        self.assertEqual(self.listing.reconcile(adopt,confirm=True,now=later)["decision"],"adopt")

        ambiguous=self._combo("ambiguous","m")
        self.assertTrue(self.listing.claim(ambiguous,quota_limit=1,day="2026-12-09"))
        self.listing._call=lambda *a,**k:{"items":[],"complete":False}
        self.assertEqual(self.listing.reconcile(ambiguous,confirm=True,now=later)["decision"],"ambiguous")

        success=self._combo("success","s")
        failure=self._combo("failure","f")
        self.assertTrue(self.listing.claim(success,quota_limit=1,day="2026-12-10"))
        self.assertTrue(self.listing.claim(failure,quota_limit=1,day="2026-12-11"))
        with self.listing._db() as db:
            self.listing._settle_quota(db,success,succeeded=True)
            self.listing._settle_quota(db,failure)
        with self.listing._db() as db:
            quotas={row[0]:(row[1],row[2]) for row in db.execute("SELECT day,reserved,succeeded FROM daily_quotas")}
        self.assertEqual(quotas,{day:(1,0),"2026-12-08":(0,1),"2026-12-09":(1,0),"2026-12-10":(0,1),"2026-12-11":(0,0)})

    def _failure_diagnostic(self):
        self.listing.init("bad")
        folder=self.listing.root/"inbox"/"bad"
        product=json.loads((folder/"product.json").read_text())
        product["images"]=[]; (folder/"product.json").write_text(json.dumps(product))
        self.listing._write(self.listing.config_file,{"shipping_template_id":"7"})
        old=os.umask(0)
        try:
            with mock.patch.object(self.listing,"validate",return_value={"images":[]}), mock.patch.object(self.listing,"_verify_shipping_template",return_value="7"), mock.patch.object(self.listing,"_call",side_effect=ListingError("stable_code","clean message\nnext line")):
                with mock.patch.dict(os.environ,{"ALIBABA_SELLER_ALLOW_PUBLISH":"owner-approved"}):
                    with self.assertRaises(ListingError): self.listing.upload("bad",confirm=True)
        finally: os.umask(old)
        return self.listing.root/"failed"/"bad"/"error.txt"

    def test_failure_diagnostic_is_sanitized(self):
        diagnostic=self._failure_diagnostic()
        self.assertEqual(diagnostic.read_text(),"stable_code: clean message next line\n")

    # Windows does not implement POSIX permission mode bits.
    @unittest.skipIf(os.name == "nt", "POSIX owner-only mode bits are unavailable on Windows")
    def test_failure_diagnostic_is_owner_only(self):
        diagnostic=self._failure_diagnostic()
        self.assertEqual(stat.S_IMODE(diagnostic.stat().st_mode),0o600)


if __name__ == "__main__": unittest.main()
