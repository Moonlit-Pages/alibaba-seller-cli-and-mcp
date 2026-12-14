# 文件仅供测试使用 — 不用于运行 CLI。 ID、金额和点击次数是检查操作的示例值，不是实际的卖家或客户数据。
import io
import json
import os
import subprocess
import sys
import unittest
import urllib.error
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine"))
import accio_gateway as ag  # noqa: E402
import secret_store  # noqa: E402

PW_OLD, PW_NEW = "old-fixture-password", "new-fixture-password"


class FakeStore:
    def __init__(self):
        self.v = {}

    def set_secret(self, s, a, v):
        self.v[(s, a)] = v
        return "fake"

    def get_secret(self, s, a):
        return self.v.get((s, a))


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def gateway(app_pw, store, handler):
    files = lambda: [("/x/accounts/123", {"url": "http://gateway.test.invalid", "username": "phoenix", "password": app_pw[0], "createdAt": "z"})]
    seen = []

    def opener(req, timeout=0):
        seen.append(req)
        return handler(req)
    return ag.Gateway(opener=opener, files=files, store=store), seen


def tools_body():
    return Resp(json.dumps({"success": True, "data": {"tools": [
        {"name": "query_ggs_shop_summary", "meta": {"toolkit": "alibaba-ggs"}},
        {"name": "ggs_new_publish_product", "meta": {"toolkit": "alibaba-ggs"}},
        {"name": "shopee_x", "meta": {"toolkit": "shopee"}}], "status": {"managerState": "ready"}}}).encode())


def run(argv, g):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err), patch.object(ag, "connectors", return_value=[{"label": "A", "connect_id": "alibaba:1"}]):
        code = ag.main(argv, gateway=g)
    return code, out.getvalue(), err.getvalue()


class Accio(unittest.TestCase):
    def test_gateway_url_override_does_not_use_app_address(self):
        # test-only: fake files, store and HTTP; never reads the real app home.
        with patch.dict(os.environ, {"ACCIO_GATEWAY_URL": "http://gateway.test.invalid/override/"}):
            g, _ = gateway([PW_OLD], FakeStore(), lambda req: tools_body())
            self.assertEqual(g.url, "http://gateway.test.invalid/override")

    def test_login_copies_app_password_to_store_and_never_prints_it(self):
        store, app = FakeStore(), [PW_OLD]
        g, seen = gateway(app, store, lambda req: tools_body())
        code, out, err = run(["login"], g)
        self.assertEqual(code, 0)
        self.assertEqual(store.v[("aliops-accio-gateway", "phoenix")], PW_OLD)
        self.assertNotIn(PW_OLD, out + err)
        self.assertEqual(json.loads(out)["seller_tools"], 2)

    def test_401_rereads_app_password_once_then_retries(self):
        store, app = FakeStore(), [PW_OLD]
        store.set_secret("aliops-accio-gateway", "phoenix", PW_OLD)
        app[0] = PW_NEW  # app restarted

        def handler(req):
            if req.get_header("Authorization").endswith(__import__("base64").b64encode(b"phoenix:" + PW_OLD.encode()).decode()):
                raise urllib.error.HTTPError(req.full_url, 401, "x", {}, None)
            return tools_body()
        g, seen = gateway(app, store, handler)
        code, out, err = run(["status"], g)
        self.assertEqual(code, 0)
        self.assertEqual(len(seen), 2)
        self.assertEqual(store.v[("aliops-accio-gateway", "phoenix")], PW_NEW)
        self.assertNotIn(PW_NEW, out + err)

    def test_write_tools_refused_before_any_request(self):
        store = FakeStore()
        store.set_secret("aliops-accio-gateway", "phoenix", PW_OLD)
        g, seen = gateway([PW_OLD], store, lambda req: self.fail("no request"))
        for name in ("ggs_new_publish_product", "save_or_update_ggs_auto_quote_setting", "icbu_ads_showcase_mutate", "unknown_tool_x"):
            code, out, err = run(["call", name], g)
            self.assertEqual(code, 65, name)
        self.assertEqual(seen, [])

    def test_shortcut_call_unwraps_content_and_sends_connect_id(self):
        store = FakeStore()
        store.set_secret("aliops-accio-gateway", "phoenix", PW_OLD)
        body = {"success": True, "data": {"content": [{"type": "text", "text": json.dumps({"success": True, "data": {"pv": 5}})}]}}
        g, seen = gateway([PW_OLD], store, lambda req: Resp(json.dumps(body).encode()))
        code, out, err = run(["shop", "summary", "--arg", "statisticsType=day"], g)
        self.assertEqual(code, 0, err)
        sent = json.loads(seen[-1].data)
        self.assertEqual(sent, {"name": "query_ggs_shop_summary", "arguments": {"statisticsType": "day"}, "trace": {"connectId": "alibaba:1"}})
        self.assertEqual(json.loads(out)["data"]["pv"], 5)

    def test_missing_required_arg_explained_before_any_call_and_rfq_paging_defaulted(self):
        store = FakeStore()
        store.set_secret("aliops-accio-gateway", "phoenix", PW_OLD)
        tools = {"success": True, "data": {"tools": [
            {"name": "global_hot_selling_products", "inputSchema": {"required": ["query"], "properties": {"query": {"description": "keywords"}}}},
            {"name": "rfq-quote-history-search", "inputSchema": {"required": ["pageSize", "currentPage"], "properties": {}}}]}}
        calls = []

        def handler(req):
            if req.data:
                calls.append(json.loads(req.data))
                return Resp(json.dumps({"success": True, "data": {"content": [{"type": "text", "text": "{}"}]}}).encode())
            return Resp(json.dumps(tools).encode())
        g, seen = gateway([PW_OLD], store, handler)
        feats = {"global_hot_selling_products": {"rw": "读"}, "rfq-quote-history-search": {"rw": "读"}}
        with patch.object(ag, "load_features", return_value=feats):
            code, out, err = run(["market", "hot-products"], g)
            self.assertEqual(code, 64)
            self.assertIn("--arg query=<值>", err)
            self.assertEqual(calls, [])
            code, out, err = run(["rfq", "history"], g)
        self.assertEqual(code, 0, err)
        self.assertEqual(calls[0]["arguments"], {"pageSize": 20, "currentPage": 1})

    def test_buyer_data_tools_not_written_to_file(self):
        store = FakeStore()
        store.set_secret("aliops-accio-gateway", "phoenix", PW_OLD)
        g, seen = gateway([PW_OLD], store, lambda req: self.fail("no request"))
        code, out, err = run(["conversations", "--out", "x.json"], g)
        self.assertEqual(code, 65)

    def test_dash_help_prints_command_list(self):
        for flag in ("--help", "-h"):
            code, out, err = run([flag], None)
            self.assertEqual(code, 0)
            self.assertIn("market country-rank", out)

    def _tool_gateway(self, results):
        """Gateway whose tool calls answer `results` in order; returns (gateway, sent call bodies)."""
        store = FakeStore()
        store.set_secret("aliops-accio-gateway", "phoenix", PW_OLD)
        calls, queue = [], list(results)

        def handler(req):
            if not req.data:
                return Resp(json.dumps({"success": True, "data": {"tools": []}}).encode())
            calls.append(json.loads(req.data))
            return Resp(json.dumps({"success": True, "data": {"content": [{"type": "text", "text": json.dumps(queue.pop(0))}]}}).encode())
        g, _ = gateway([PW_OLD], store, handler)
        return g, calls

    def test_tool_success_false_is_a_failure_not_an_empty_result(self):
        g, calls = self._tool_gateway([{"success": False, "errorCode": "PARAMS_INVALID", "errorMsg": "imageInfo and textInfo cannot both be empty", "data": None}])
        code, out, err = run(["product", "category"], g)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("PARAMS_INVALID imageInfo and textInfo cannot both be empty", err)
        self.assertEqual(len(calls), 1)

    def test_upstream_failed_payload_retried_then_reported(self):
        failed = {"success": True, "data": None, "payload": {"result": None, "error_info": "failed"}}
        ok = {"success": True, "data": None, "payload": {"result": [{"title": "x"}], "error_info": "success"}}
        g, calls = self._tool_gateway([failed, ok])
        code, out, err = run(["market", "hot-products", "--arg", "query=phone case"], g)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(json.loads(out)["payload"]["result"]), 1)
        self.assertEqual(len(calls), 2)
        g, calls = self._tool_gateway([failed, failed, failed])
        code, out, err = run(["market", "hot-products", "--arg", "query=phone case"], g)
        self.assertEqual(code, 1)
        self.assertIn("payload.error_info=failed", err)
        self.assertEqual(len(calls), 3)

    def test_json_string_data_comes_back_as_structure(self):
        g, _ = self._tool_gateway([{"success": True, "data": json.dumps([{"productId": 7, "title": "t"}])},
                                   {"success": True, "data": "Record does not exist."}])
        code, out, err = run(["products", "by-name", "--arg", "productName=t"], g)
        self.assertEqual(json.loads(out)["data"], [{"productId": 7, "title": "t"}])
        code, out, err = run(["products", "by-name", "--arg", "productName=t"], g)
        self.assertEqual(json.loads(out)["data"], "Record does not exist.")

    def test_shortcut_defaults_make_product_and_market_commands_usable(self):
        g, calls = self._tool_gateway([{"success": True, "data": []}, {"success": True, "data": {}}])
        self.assertEqual(run(["products", "low-score"], g)[0], 0)
        self.assertEqual(calls[0]["arguments"], {"minScore": 0, "maxScore": 5})
        self.assertEqual(run(["product", "info", "--arg", "productId=11"], g)[0], 0)
        args = calls[1]["arguments"]
        self.assertEqual((args["productId"], args["queryType"]), (11, "trunk"))
        self.assertIn("productTitle", args["componentList"])
        code, out, err = run(["market", "country-rank"], g)
        self.assertEqual(code, 64)
        self.assertIn("--arg cateId=<值>", err)
        self.assertEqual(len(calls), 2)

    def test_features_table_lists_seller_tools_with_results(self):
        code, out, err = run(["features", "--tested", "完成", "--format", "json"], None)
        rows = json.loads(out)
        self.assertGreater(len(rows), 50)
        self.assertTrue(all(r["toolkit"].startswith("alibaba") for r in rows))
        self.assertIn("alibaba-accio shop summary", [r["command"] for r in rows])


class SecretStore(unittest.TestCase):
    def test_mac_value_goes_on_stdin_hex_not_argv(self):
        with patch.object(secret_store.sys, "platform", "darwin"), \
             patch.object(secret_store.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as r:
            secret_store.set_secret("svc", "acct", "s3cret value")
        argv, kw = r.call_args.args[0], r.call_args.kwargs
        self.assertEqual(argv, ["security", "-i"])
        self.assertNotIn("s3cret", kw["input"])
        self.assertIn("s3cret value".encode().hex(), kw["input"])

    def test_windows_dpapi_value_on_stdin_path_in_env(self):
        with patch.object(secret_store.sys, "platform", "win32"), patch.object(secret_store.os, "name", "nt"), \
             patch.object(secret_store.os, "makedirs"), \
             patch.object(secret_store.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as r:
            self.assertEqual(secret_store.set_secret("svc", "acct", "s3cret"), "dpapi")
        argv, kw = r.call_args.args[0], r.call_args.kwargs
        self.assertEqual(argv[0], "powershell")
        self.assertNotIn("s3cret", " ".join(argv))
        self.assertEqual(kw["input"], "s3cret\n")
        self.assertTrue(kw["env"]["ASC_SECRET_PATH"].endswith("svc@acct.dpapi"))

    def test_bad_names_refused(self):
        with self.assertRaises(secret_store.StoreError):
            secret_store.get_secret("svc; rm", "a")


class ReadDefaults(unittest.TestCase):
    def test_model_list_default_and_override(self):
        class G:
            account_dir='/fake'
            calls=[]
            def tools(self):
                return ([{'name':'icbu_product_3d_model_list','inputSchema':{'required':['request'],'properties':{'request':{'type':'object'}}}}],{})
            def call(self,name,args,connector):
                self.calls.append(args)
                return {'items':[]}
        for argv,expected in [([],{'currentPage':1,'pageSize':10}),(['--args','{"request":{"currentPage":2,"pageSize":5}}'],{'currentPage':2,'pageSize':5})]:
            g=G()
            code,out,err=run(['call','icbu_product_3d_model_list',*argv],g)
            self.assertEqual(code,0,err)
            self.assertEqual(g.calls[-1],{'request':expected})

    def test_verified_auth_refusal_visible_in_features(self):
        code,out,err=run(['features','--search','query_user_category','--format','json'],None)
        self.assertEqual(code,0)
        self.assertIn('-32003',json.loads(out)[0]['verified_result'])


SELLER = 1000000000001


def im_conv(n, **kw):
    return {"contactAliId": 4000000000000 + n, "conversationId": "fixture-conv-%d" % n, "sellerAliId": SELLER,
            "unreadMessageCount": n % 2, "conversationModifyTime": "2026-01-02T03:04:05+00:00", "latestMessageTimestamp": 1767323045123,
            "latestMessageSenderRole": "buyer" if n % 2 else "seller", "contactLevel": "L1" if n % 3 else None,
            "contactName": "Fixture Buyer", "contactEmail": "fixture@example.com", **kw}


class FakeIm:
    """query_recent_conversation pages of 20 (cursor = page number), messages, buyer info. Records calls."""

    def __init__(self, total=45):
        self.convs = [im_conv(i) for i in range(total)]
        self.calls = []

    def __call__(self, name, args):
        self.calls.append((name, args))
        if name == "query_recent_conversation":
            page = int(args["request"].get("limitTimeStamp") or 0)
            rows = self.convs[page * 20:(page + 1) * 20]
            more = (page + 1) * 20 < len(self.convs)
            return {"success": True, "data": {"conversations": rows, "hasMore": more, "nextTimeStamp": page + 1 if more else None}}
        if name == "query_conversation_msg":
            return {"success": True, "data": {"messages": [
                {"messageId": "m1", "senderAliId": SELLER, "timestamp": 2, "isRead": True, "content": "fixture text"},
                {"messageId": "m2", "senderAliId": 4000000000001, "timestamp": 1, "isRead": False, "content": "fixture text"}]}}
        raise AssertionError(name)


class AccioInquiry(unittest.TestCase):
    def test_conversations_same_keys_as_cookie_api_and_no_names(self):
        im = FakeIm()
        res = ag.inquiry_op(im, "conversations", {"count": 20})
        self.assertEqual((res["status"], res["count"], res["hasMore"], res["nextCursor"]), ("ok", 20, True, 1))
        row = res["conversations"][1]
        self.assertEqual(sorted(row), ["buyerAliId", "chatType", "lastSendType", "lastTime", "lastType", "level", "levelSource", "modifyTime", "unread"])
        self.assertEqual((row["buyerAliId"], row["unread"], row["modifyTime"], row["lastSendType"], row["level"], row["levelSource"]),
                         ("4000000000001", 1, 1767323045000, "rec", "L1", "contactLevel"))
        self.assertEqual((res["conversations"][0]["level"], res["conversations"][0]["levelSource"]), (None, "no_level_field"))
        self.assertNotIn("Fixture Buyer", json.dumps(res))
        self.assertNotIn("fixture@example.com", json.dumps(res))

    def test_conversations_count_rounds_up_to_whole_pages_and_cursor_continues(self):
        im = FakeIm()
        res = ag.inquiry_op(im, "conversations", {"count": 21})
        self.assertEqual((res["count"], res["hasMore"]), (40, True))
        self.assertEqual(ag.inquiry_op(im, "conversations", {"count": 50, "cursor": 2})["count"], 5)

    def test_messages_and_buyer_found_by_buyer_ali_id_across_pages(self):
        im = FakeIm()
        res = ag.inquiry_op(im, "messages", {"buyerAliId": "4000000000025", "count": 5}, now=lambda: 3.0)
        self.assertEqual([m["sendType"] for m in res["messages"]], ["send", "rec"])
        self.assertEqual(res["messages"][0], {"messageId": "m1", "messageType": None, "sendType": "send", "sendTime": 2, "read": True})
        self.assertNotIn("fixture text", json.dumps(res))
        req = im.calls[-1][1]["request"]
        self.assertEqual((req["conversationId"], req["selfAliId"], req["limitTimeStamp"], req["count"]), ("fixture-conv-25", SELLER, 3000, 5))
        im.convs[4]["contactCountry"] = "US"
        buyer = ag.inquiry_op(im, "buyer", {"buyerAliId": "4000000000004"})
        self.assertEqual(buyer, {"status": "ok", "buyer": {"buyerAliId": "4000000000004", "level": "L1", "levelSource": "contactLevel", "countryCode": "US"}})
        self.assertNotIn("get_buyer_basic_info", [name for name, _ in im.calls])  # its level/country disagreed with the cookie API
        self.assertEqual(ag.inquiry_op(im, "buyer", {"buyerAliId": "4999999999999"}), {"status": "conversation_not_found"})

    def test_inquiry_id_and_unknown_op_refused_without_calls(self):
        im = FakeIm()
        for op, req in (("messages", {"inquiryId": "900000001"}), ("buyer", {"buyerAliId": "4000000000001", "tradeId": "8"}), ("send", {})):
            with self.assertRaises(ag.GatewayError) as e:
                ag.inquiry_op(im, op, req)
            self.assertEqual(e.exception.code, ag.EXIT_USAGE)
        self.assertEqual(im.calls, [])

    def test_inquiry_command_prints_one_json_line_and_maps_exit_codes(self):
        im = FakeIm()

        class G:
            account_dir = "/x"

            def call(self, name, args, connect_id):
                assert connect_id == "alibaba:1"
                return im(name, args)
        out = io.StringIO()
        with redirect_stdout(out), patch.object(ag, "connectors", return_value=[{"label": "A", "connect_id": "alibaba:1"}]):
            self.assertEqual(ag.cmd_inquiry("conversations", '{"request":{"count":1}}', G), 0)
            self.assertEqual(ag.cmd_inquiry("messages", '{"request":{"inquiryId":"1"}}', G), 64)

            def no_login():
                raise ag.GatewayError(ag.EXIT_NO_LOGIN, "无法登录")
            self.assertEqual(ag.cmd_inquiry("conversations", "{}", no_login), 2)
        lines = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual([x["status"] for x in lines], ["ok", "error", "error"])

    def test_only_read_tools_reach_the_gateway(self):
        for name in ("query_recent_conversation", "query_conversation_msg"):
            self.assertTrue(ag.is_read(name, ag.load_features()), name)


if __name__ == "__main__":
    unittest.main()
