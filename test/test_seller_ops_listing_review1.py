"""Network-boundary regressions for listing safety using synthetic data."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from seller_ops.listing import Listing, ListingError, sign
from test.seller_ops_test_utils import symlinks_supported


class ScriptedHTTP:
    def __init__(self, replies=()):
        self.replies=list(replies); self.calls=[]

    def request(self, method, url, body=None, headers=None, timeout=30):
        self.calls.append((method,url,body,headers))
        reply=self.replies.pop(0)
        if isinstance(reply,BaseException): raise reply
        return reply


class Review1Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.http=ScriptedHTTP(); self.listing=Listing(Path(self.tmp.name)/"seller",self.http)

    def _credential(self): return {"app_key":"key","app_secret":"secret","access_token":"token"}

    def _product(self, image_name="01.jpg"):
        self.listing.init("p1"); folder=self.listing.root/"inbox"/"p1"
        value={"category_id":"10","language":"en_US","title":"Synthetic item","keywords":["steel item"],"attributes":{"20":"value"},"price_tiers":[{"min_quantity":1,"unit_price":"1.00"}],"moq":1,"unit":"piece","description":"Supplied text","images":[image_name]}
        (folder/"product.json").write_text(json.dumps(value),encoding="utf-8")
        (folder/"images"/"01.jpg").write_bytes(b"synthetic-image")
        self.listing._write(self.listing.secret_file,self._credential(),secret=True)
        self.listing._write(self.listing.config_file,{"shipping_template_id":"7"})
        return folder

    def test_call_signs_form_and_multipart_text_but_not_file_bytes(self):
        self.http.replies=[(200,b'{"result":{}}')]*4
        with patch("seller_ops.listing.time.time",return_value=1):
            self.listing._call("/form",{"code":"one"},self._credential())
            self.listing._call("/form",{"code":"two"},self._credential())
            self.listing._call("/multi",credential=self._credential(),multipart=[("caption","same",None,"text/plain"),("image_bytes",b"one","x.jpg","image/jpeg")])
            self.listing._call("/multi",credential=self._credential(),multipart=[("caption","same",None,"text/plain"),("image_bytes",b"two","x.jpg","image/jpeg")])
        queries=[parse_qs(urlparse(call[1]).query) for call in self.http.calls]
        self.assertNotEqual(queries[0]["sign"],queries[1]["sign"])
        self.assertEqual(queries[2]["sign"],queries[3]["sign"])
        # Independently precomputed with Python's hmac module over Alibaba's
        # path + sorted key/value material; never derive this oracle via sign().
        expected="E9A8E3634DDA281E9C9BB15361752A1BA675A8E5E05012110DCE01D4D9AFF86D"
        self.assertEqual(queries[0]["sign"],[expected])

    def test_oauth_state_expiry_mismatch_and_single_use_make_no_token_call(self):
        started=self.listing.connect("key","secret","https://callback.invalid")
        state=started["state"]
        with self.assertRaises(ListingError) as mismatch:
            self.listing.connect("key","secret","https://callback.invalid",code="code",state="wrong")
        self.assertEqual(mismatch.exception.code,"oauth_state_invalid"); self.assertEqual(self.http.calls,[])
        credential=self.listing._read(self.listing.secret_file); credential["oauth_state_expires_at"]=int(time.time())-1
        self.listing._write(self.listing.secret_file,credential,secret=True)
        with self.assertRaises(ListingError): self.listing.connect("key","secret","https://callback.invalid",code="code",state=state)
        self.assertEqual(self.http.calls,[])
        fresh=self.listing.connect("key","secret","https://callback.invalid")
        self.http.replies=[(200,b'{"access_token":"access","refresh_token":"refresh","expires_in":3600}')]
        self.assertTrue(self.listing.connect("key","secret","https://callback.invalid",code="code",state=fresh["state"])["connected"])
        with self.assertRaises(ListingError): self.listing.connect("key","secret","https://callback.invalid",code="again",state=fresh["state"])
        self.assertEqual(len(self.http.calls),1)

    def test_product_cache_and_image_paths_cannot_escape_or_follow_symlink(self):
        if not symlinks_supported():
            self.skipTest("symbolic links are not permitted for this user")
        for key in ("../p","/tmp/p","p/q","p\\q"):
            with self.subTest(key=key), self.assertRaises(ListingError): self.listing.init(key)
        folder=self._product("../outside.jpg")
        with self.assertRaises(ListingError) as traversal: self.listing.validate("p1",schema_call=False)
        self.assertEqual(traversal.exception.code,"invalid_image")
        product=json.loads((folder/"product.json").read_text()); product["images"]=["link.jpg"]
        (folder/"product.json").write_text(json.dumps(product)); (folder/"images"/"link.jpg").symlink_to(Path(self.tmp.name)/"outside.jpg")
        (Path(self.tmp.name)/"outside.jpg").write_bytes(b"outside")
        with self.assertRaises(ListingError): self.listing.validate("p1",schema_call=False)
        product["category_id"]="/tmp/escape"; product["images"]=["01.jpg"]; (folder/"product.json").write_text(json.dumps(product))
        with self.assertRaises(ListingError): self.listing.validate("p1",schema_call=False)
        self.assertFalse((Path("/tmp")/"escape-en_US.json").exists())

    def test_confirmed_upload_requires_successful_online_schema(self):
        folder=self._product(); self.http.replies=[(200,b'{"result":{}}')]
        with patch.dict(os.environ,{"ALIBABA_SELLER_ALLOW_PUBLISH":"owner-approved"}):
            with self.assertRaises(ListingError) as caught: self.listing.upload("p1",confirm=True)
        self.assertEqual(caught.exception.code,"schema_not_verified")
        self.assertTrue(folder.exists()); self.assertEqual(len(self.http.calls),1)

    def test_malformed_response_and_missing_id_are_unverified(self):
        folder=self._product()
        self.http.replies=[(200,b'{"result":{"required":[]}}'),(200,b'{"result":{"templates":[{"id":"7","carrier":"EMS"}]}}'),(200,b'{"result":{"photobank_url":"u","file_id":"f"}}'),(200,b'{')]
        with patch.dict(os.environ,{"ALIBABA_SELLER_ALLOW_PUBLISH":"owner-approved"}):
            with self.assertRaises(ListingError) as caught: self.listing.upload("p1",confirm=True)
        self.assertTrue(caught.exception.ambiguous); self.assertTrue(folder.exists())
        with self.listing._db() as db: self.assertEqual(db.execute("SELECT status FROM uploads").fetchone()[0],"ambiguous")

        other=Listing(Path(self.tmp.name)/"other",ScriptedHTTP([(200,b'{"result":{"required":[]}}'),(200,b'{"result":{"templates":[{"id":"7","carrier":"EMS"}]}}'),(200,b'{"result":{"photobank_url":"u","file_id":"f"}}'),(200,b'{"result":{"success":true}}')]))
        self.listing=other; folder=self._product()
        with patch.dict(os.environ,{"ALIBABA_SELLER_ALLOW_PUBLISH":"owner-approved"}):
            with self.assertRaises(ListingError) as missing: self.listing.upload("p1",confirm=True)
        self.assertEqual(missing.exception.code,"timeout_unverified")
        self.assertTrue(missing.exception.ambiguous); self.assertTrue(folder.exists())

    def test_shipping_requested_id_is_exact_and_ems_is_structured(self):
        self.listing._write(self.listing.secret_file,self._credential(),secret=True)
        self.http.replies=[(200,b'{"result":{"templates":[{"id":"1","name":"EMS words only"},{"id":"2","carrier":"EMS"}]}}')]
        with self.assertRaises(ListingError) as caught: self.listing.shipping("1")
        self.assertEqual(caught.exception.code,"shipping_template_not_found")
        self.http.replies=[(200,b'{"result":{"templates":[{"id":"2","carrier":"EMS"}]}}')]
        self.assertEqual(self.listing.shipping("2")["shipping_template_id"],"2")

    def test_xml_and_publish_require_all_three_success_conditions(self):
        folder=self._product()
        replies=[(200,b'{"result":{"required":[]}}'),(200,b'{"result":{"templates":[{"id":"7","carrier":"EMS"}]}}'),(200,b'{"result":{"photobank_url":"u","file_id":"f"}}'),(200,b'{"result":{"success":true,"product_id":"99"}}'),(200,b'{"result":{"title":"Synthetic item","images":[]}}')]
        self.http.replies=replies
        with patch.dict(os.environ,{"ALIBABA_SELLER_ALLOW_PUBLISH":"owner-approved"}):
            with self.assertRaises(ListingError) as caught: self.listing.upload("p1",confirm=True)
        self.assertEqual(caught.exception.code,"readback_mismatch")
        publish_url=urlparse(self.http.calls[3][1])
        self.assertEqual((publish_url.netloc,publish_url.path),("open-api.alibaba.com","/sync"))
        publish_body=parse_qs(publish_url.query)["publish_request"][0]
        request=json.loads(publish_body); self.assertEqual(set(request),{"cat_id","xml","language"})
        root=__import__("xml.etree.ElementTree",fromlist=["ElementTree"]).fromstring(request["xml"])
        self.assertTrue(root.findall(".//field")); self.assertTrue(all(node.get("type") for node in root.findall(".//field")))
        self.assertTrue(caught.exception.ambiguous); self.assertTrue(folder.exists())
        with self.listing._db() as db:
            self.assertEqual(tuple(db.execute("SELECT status,product_id FROM uploads").fetchone()),("published_unverified","99"))


if __name__ == "__main__": unittest.main()
