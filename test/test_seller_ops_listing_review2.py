"""Network-free regressions for the nine SELLER listing review findings."""
import hashlib
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from seller_ops.listing import Listing, ListingError
from test.seller_ops_test_utils import symlinks_supported


class SellerListingReview2(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.listing=Listing(Path(self.tmp.name)/"tenant"); self.listing.init()

    def _combo(self, product="p", front="front", title="front item back"):
        now=datetime.now(timezone.utc).isoformat()
        with self.listing._db() as db:
            return db.execute("INSERT INTO combos(product_key,front_keyword,back_keyword,title,keywords_field,status,title_key,compact_title,created_at) VALUES(?,?,?,?,?,'pending',?,?,?)",(product,front,"back",title,"extra",title,title.replace(" ",""),now)).lastrowid

    def test_imports_cannot_read_a_file_outside_tenant(self):
        outside=Path(self.tmp.name)/"outside.json"
        outside.write_text(json.dumps({"rows":[]}))
        with self.assertRaises(ListingError) as caught: self.listing.keywords_import(outside)
        self.assertEqual(caught.exception.code,"invalid_path")

    # Windows does not implement POSIX permission mode bits.
    @unittest.skipIf(os.name == "nt", "POSIX owner-only mode bits are unavailable on Windows")
    def test_storage_is_owner_only_even_with_permissive_umask(self):
        old=os.umask(0o022)
        try: self.listing.init("mode-test")
        finally: os.umask(old)
        for path in (self.listing.root,self.listing.root/"inbox",self.listing.root/"uploaded",self.listing.root/"failed"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o700)
        for path in (self.listing.db_file,self.listing.root/"product.schema.json"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)

    def test_a_product_has_one_database_reservation(self):
        first=self._combo(front="first",title="first item back")
        second=self._combo(front="second",title="second item other")
        self.assertTrue(self.listing.claim(first))
        self.assertIsNone(self.listing.claim(second))

    def test_daily_quota_is_reserved_before_transport(self):
        first=self._combo("p1","first","first item back")
        second=self._combo("p2","second","second item other")
        self.assertTrue(self.listing.claim(first,quota_limit=1))
        self.assertIsNone(self.listing.claim(second,quota_limit=1))

    def test_configuration_failure_is_definitive_not_unverified(self):
        combo=self._combo()
        with self.listing._db() as db:
            db.execute("INSERT INTO listing_products(product_key,data_json,ready,readiness_json,updated_at) VALUES('p','{}',1,'{}',?)",(datetime.now(timezone.utc).isoformat(),))
        old=os.environ.get("ALIBABA_SELLER_ALLOW_PUBLISH"); os.environ["ALIBABA_SELLER_ALLOW_PUBLISH"]="owner-approved"
        self.addCleanup(lambda: os.environ.pop("ALIBABA_SELLER_ALLOW_PUBLISH",None) if old is None else os.environ.__setitem__("ALIBABA_SELLER_ALLOW_PUBLISH",old))
        result=self.listing.run(confirm=True,workers=1,posts_per_day=1,call_interval=0)
        self.assertEqual((result["failed"],result["infra"]),(1,0))
        with self.listing._db() as db: self.assertEqual(db.execute("SELECT status FROM combos WHERE id=?",(combo,)).fetchone()[0],"failed")

    def test_keyword_with_one_matching_word_cannot_donate_claims(self):
        now=datetime.now(timezone.utc).isoformat()
        product={"code":"p","name_en":"approved item","seed_keywords":["safe phrase","other phrase"],"brand":"","attributes":{}}
        with self.listing._db() as db:
            db.execute("INSERT INTO listing_products VALUES('p',?,1,'{}',0,?)",(json.dumps(product),now))
            for keyword in ("safe phrase unsupported claim","other phrase"):
                db.execute("INSERT INTO keywords(keyword,keyword_norm,topic,source,source_date,search_index,seller_scale_index,synthetic,collected_at) VALUES(?,?,?,?,?,10,2,0,?)",(keyword,self.listing._norm(keyword),"phrase","fixture","2026-01-01",now))
        result=self.listing.plan()
        self.assertEqual(result["created"],0)

    def test_windows_atomic_write_does_not_open_directory(self):
        with mock.patch("seller_ops.listing.os.name","nt"), mock.patch("seller_ops.listing.os.open") as opened:
            self.listing._sync_directory(self.listing.root)
            self.assertFalse(self.listing._secure_dir_fd_available())
        opened.assert_not_called()

    def test_windows_image_fallback_rechecks_approved_hash(self):
        images=self.listing.root/"inbox"/"windows-images"
        images.mkdir(); image=images/"01.jpg"; image.write_bytes(b"approved")
        digest=hashlib.sha256(b"approved").hexdigest()
        with mock.patch("seller_ops.listing.Listing._secure_dir_fd_available",return_value=False):
            self.assertEqual(self.listing._read_approved_image(images,"01.jpg",digest),b"approved")
            image.write_bytes(b"changed")
            with self.assertRaises(ListingError) as caught:
                self.listing._read_approved_image(images,"01.jpg",digest)
        self.assertEqual(caught.exception.code,"invalid_image")

    def test_windows_image_fallback_rejects_symbolic_link(self):
        if not symlinks_supported():
            self.skipTest("symbolic links are not permitted for this user")
        images=self.listing.root/"inbox"/"windows-links"; images.mkdir()
        outside=Path(self.tmp.name)/"outside.jpg"; outside.write_bytes(b"approved")
        (images/"01.jpg").symlink_to(outside)
        digest=hashlib.sha256(b"approved").hexdigest()
        with mock.patch("seller_ops.listing.Listing._secure_dir_fd_available",return_value=False):
            with self.assertRaises(ListingError) as caught:
                self.listing._read_approved_image(images,"01.jpg",digest)
        self.assertEqual(caught.exception.code,"invalid_image")


if __name__ == "__main__": unittest.main()
