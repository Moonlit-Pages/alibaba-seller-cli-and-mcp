"""Regressions for reconciling a combo with a stored remote identity."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from seller_ops.listing import Listing


class SellerListingFix2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.listing = Listing(Path(self.tmp.name) / "seller")
        self.listing.init()
        self.old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()

    def _combo(self, product_key, title, remote_id=None, status="timeout_unverified"):
        with self.listing._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO listing_products(product_key,data_json,ready,readiness_json,updated_at) VALUES(?,?,1,'{}',?)",
                (product_key, json.dumps({"category_id": "cat"}), self.old),
            )
            return db.execute(
                "INSERT INTO combos(product_key,front_keyword,back_keyword,title,keywords_field,status,title_key,compact_title,alibaba_product_id,reserved_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (product_key, "front-" + product_key, "back", title, "extra", status, title.lower(), title.lower().replace(" ", ""), remote_id, self.old, self.old),
            ).lastrowid

    @staticmethod
    def _candidate(remote_id, title="Target"):
        return {"id": remote_id, "subject": title, "category_id": "cat", "seller_verified": True}

    def test_reconcile_adopts_its_stored_id_even_with_another_exact_candidate(self):
        combo = self._combo("target", "Target", "own-id")
        self.listing._call = lambda *args, **kwargs: {
            "items": [self._candidate("own-id"), self._candidate("other-id")],
            "complete": True,
        }

        result = self.listing.reconcile(combo, confirm=True)

        self.assertEqual(result["decision"], "adopt")
        with self.listing._db() as db:
            self.assertEqual(
                tuple(db.execute("SELECT status,alibaba_product_id FROM combos WHERE id=?", (combo,)).fetchone()),
                ("published", "own-id"),
            )

    def test_reconcile_still_excludes_an_id_owned_by_another_combo(self):
        combo = self._combo("target", "Target")
        self._combo("owner", "Owner", "claimed-id", status="published")
        self.listing._call = lambda *args, **kwargs: {
            "items": [self._candidate("claimed-id")],
            "complete": True,
        }

        self.assertEqual(self.listing.reconcile(combo)["decision"], "ambiguous")

    def test_reconcile_does_not_replace_a_stored_id_missing_from_the_list(self):
        combo = self._combo("target", "Target", "missing-id")
        self.listing._call = lambda *args, **kwargs: {
            "items": [self._candidate("different-id")],
            "complete": True,
        }

        result = self.listing.reconcile(combo, confirm=True)

        self.assertEqual(result["decision"], "ambiguous")
        self.assertFalse(result["applied"])
        with self.listing._db() as db:
            self.assertEqual(
                tuple(db.execute("SELECT status,alibaba_product_id FROM combos WHERE id=?", (combo,)).fetchone()),
                ("timeout_unverified", "missing-id"),
            )

    def test_reconcile_releases_a_stored_id_when_the_complete_list_is_empty(self):
        combo = self._combo("target", "Target", "missing-id")
        self.listing._call = lambda *args, **kwargs: {"items": [], "complete": True}

        result = self.listing.reconcile(combo, confirm=True)

        self.assertEqual(result["decision"], "release")
        with self.listing._db() as db:
            self.assertEqual(
                tuple(db.execute("SELECT status,alibaba_product_id FROM combos WHERE id=?", (combo,)).fetchone()),
                ("pending", None),
            )


if __name__ == "__main__":
    unittest.main()
