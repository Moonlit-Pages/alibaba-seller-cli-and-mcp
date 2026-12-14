# 文件仅供测试使用 — 不用于运行 CLI。 ID、金额和点击次数是检查操作的示例值，不是实际的卖家或客户数据。
import csv
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from urllib.parse import urlencode

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine"))
import report  # noqa: E402

PRIVATE = "private-fixture-text"
# 2026-07-01 12:00 US Pacific
T_0701 = 1782932400000


def m(v):
    return {"main": str(v)}


def range_record(table, rows, total=None):
    body = urlencode({"data": json.dumps({"tableName": table})})
    return {"url": "https://www2.alibaba.com/api/data/dynamic/component/data", "body": body,
            "replay": {"kind": "range", "table": table, "page": 1},
            "json": {"data": {"queryResult": {"detailList": rows, "totalRows": total if total is not None else len(rows)}}}}


def product_row(pid, day, clicks, conv, imps=100, l3=0, mc=0, atm=0):
    return {"productId": m(pid), "timeUs": m(day), "clickCnt": m(clicks), "cvr3": m(conv), "impsCnt": m(imps),
            "l3PlusCvr3": m(l3), "mcCnt": m(mc), "atmSessionCnt": m(atm), "orderCnt": m(0), "subject": m("")}


def campaign_row(cid, day, cost, clicks, conv):
    return {"campaignId": m(cid), "campaignType": m(51), "timeUs": m(day), "cost": m(cost), "clickCnt": m(clicks), "cvr3": m(conv)}


def write_dump(pages, start="2026-07-01", end="2026-07-31"):
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "raw"))
    for page, records in pages.items():
        with open(os.path.join(d, "raw", page + ".jsonl"), "w") as fh:
            for r in records:
                fh.write(json.dumps(r) + "\n")
    with open(os.path.join(d, "manifest.json"), "w") as fh:
        json.dump({"start": start, "end": end}, fh)
    return d


CAMPAIGNS = {"url": "https://www2.alibaba.com/api/campaign/type/allList", "json": {"data": {"51": [
    {"id": 9001, "title": "fixture campaign", "subType": "ggs_ai_whole_site",
     "onlineStatus": 1, "settleStatus": "fixture-settled", "weekBudgetStatus": "fixture-week",
     "properties": {"maxPrice": 19.84, "bidType": 4, "optimizeTarget": "whole_site_fb", "budget": 600}},
    {"id": 9002, "title": "unknown status fixture", "onlineStatus": 77, "properties": {}}]}}}


def run(command, dirs, **kw):
    argv = [command] + sum((["--from", d] for d in dirs), []) + ["--format", "json"]
    for k, v in kw.items():
        argv += ["--" + k.replace("_", "-")] + ([] if v is True else [str(v)])
    buf = io.StringIO()
    with redirect_stdout(buf):
        report.main(argv)
    return json.loads(buf.getvalue())


def tables(command, dirs, **kw):
    """Every table the command returns, '_' notes included (run() only sees the JSON part)."""
    got = {}
    real = report.emit
    report.emit = lambda t, a: got.update(t)
    try:
        run_argv = [command] + sum((["--from", d] for d in dirs), [])
        for k, v in kw.items():
            run_argv += ["--" + k.replace("_", "-")] + ([] if v is True else [str(v)])
        report.main(run_argv)
    finally:
        report.emit = real
    return got


class AdsProducts(unittest.TestCase):
    def setUp(self):
        self.dump = write_dump({
            "ads-report": [
                range_record("component_ggs_whole_site_offline_product", [
                    product_row("100", "2026-07-01", 10, 2, l3=1), product_row("200", "2026-07-01", 30, 0),
                    product_row("100", "2026-08-02", 50, 5)]),  # outside the range
                range_record("component_ggs_whole_site_offline_campaign", [campaign_row(9001, "2026-07-01", 80.0, 40, 2)]),
            ],
            "ads-campaigns": [CAMPAIGNS],
        })

    def test_missing_product_cost_and_bid_stay_blank(self):
        rows = {r["product_id"]: r for r in run("ads-products", [self.dump])["product_ad_performance"]}
        p = rows["100"]
        self.assertIsNone(p["spend_actual_usd"])
        self.assertEqual(p["clicks"], 10)
        self.assertEqual(p["inquiries_cvr3"], 2)
        self.assertEqual(p["inquiries"], 0)
        self.assertIsNone(p["cost_per_inquiry_usd"])
        self.assertIsNone(p["bid_usd"])
        self.assertEqual(p["cost_filled_rows"], 0)

    def test_unrelated_product_cost_is_not_added_to_ad_spend(self):
        extra = write_dump({"showcase": [{"url": "https://x.test/api/report", "json": {"data": [
            {"productId": 100, "cost": 7.5, "statDate": "2026-07-01"}]}}]})
        rows = run("ads-products", [self.dump, extra])["product_ad_performance"]
        self.assertTrue(all(p["spend_actual_usd"] is None for p in rows))

    def test_windows_merge_without_double_counting(self):
        rows = run("ads-products", [self.dump, self.dump], start="2026-07-01", end="2026-07-31")["product_ad_performance"]
        self.assertEqual({r["product_id"]: r["clicks"] for r in rows}, {"100": 10, "200": 30})


class AdsCurrencyAndCampaignIdentity(unittest.TestCase):
    def test_currency_is_preserved_and_usd_derivatives_are_currency_safe(self):
        table = "component_ggs_whole_site_offline_campaign"
        rows = [campaign_row("9001", "2026-07-01", "US$ 1,234.56", 2, 1),
                campaign_row("9002", "2026-07-02", "CN¥ 88.00", 2, 1),
                campaign_row("9003", "2026-07-03", "KRW 12,000", 0, 0),
                campaign_row("9004", "2026-07-04", 0, 0, 0),
                {**campaign_row("9005", "2026-07-05", 1, 1, 0), "cost": m(None)}]
        d = write_dump({"ads-report": [range_record(table, rows)], "ads-campaigns": [CAMPAIGNS]})
        got = {r["campaign_id"]: r for r in run("ads-daily", [d], level="campaign")["ad_daily"]}
        self.assertEqual((got["9001"]["spend"], got["9001"]["spend_currency"], got["9001"]["spend_usd"]),
                         (1234.56, "USD", 1234.56))
        self.assertEqual((got["9002"]["spend"], got["9002"]["spend_currency"], got["9002"]["spend_usd"]),
                         (88.0, "CNY", None))
        self.assertEqual(got["9002"]["cost_reason"], "non_usd_currency")
        self.assertEqual((got["9003"]["spend"], got["9003"]["spend_currency"]), (12000.0, "KRW"))
        self.assertEqual((got["9004"]["spend"], got["9004"]["spend_currency"]), (0.0, "USD"))
        self.assertIsNone(got["9005"]["spend"])
        self.assertIn("cost/costStr", got["9005"]["cost_reason"])

    def test_campaign_name_status_and_raw_status_fields_are_exposed(self):
        d = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_campaign", [
            campaign_row("9001", "2026-07-01", 1, 1, 0), campaign_row("9999", "2026-07-01", 1, 1, 0)])],
            "ads-campaigns": [CAMPAIGNS]})
        daily = {r["campaign_id"]: r for r in run("ads-report", [d])["campaign_day"]}
        self.assertEqual(daily["9001"]["campaign_title"], "fixture campaign")
        self.assertEqual(daily["9999"]["campaign_title_reason"], "campaign_not_found")
        campaigns = {r["campaign_id"]: r for r in run("ads-campaigns", [d])["campaigns"]}
        self.assertEqual(campaigns["9001"]["online_status_label"], "在")
        self.assertEqual(campaigns["9001"]["settle_status"], "fixture-settled")
        self.assertEqual(campaigns["9001"]["week_budget_status"], "fixture-week")
        self.assertEqual(campaigns["9002"]["online_status_label"], "unknown")


class Inquiries(unittest.TestCase):
    def setUp(self):
        items = [
            {"id": 1, "createTime": T_0701, "feedbackType": 1, "targetIds": [100], "source": "main_app_detail_x", "appFrom": "Android",
             "buyerCountry": "US", "replyStatus": 1, "spam": False, "hasUnread": False, "buyerAttrs": {"sender.buyerLevel": "L3"}},
            {"id": 2, "createTime": T_0701, "feedbackType": 6, "targetIds": [], "source": "CONTACT_MKT_IMOpportunity", "appFrom": "web_weblite",
             "buyerCountry": "DE", "replyStatus": 0, "spam": True, "hasUnread": True},
        ]
        self.dump = write_dump({
            "inquiries": [{"replay": {"kind": "inquiry"}, "json": {"list": items, "fieldNames": ["id", "sender.buyerLevel", "sender.name"]}}],
            "ads-report": [range_record("component_ggs_whole_site_offline_product", [product_row("200", "2026-07-01", 3, 1, atm=1)])],
        })

    def test_filters(self):
        q = lambda **kw: [r["inquiry_id"] for r in run("inquiry-list", [self.dump], start="2026-07-01", end="2026-07-31", **kw)["inquiries"]]
        self.assertEqual(sorted(q()), ["1", "2"])
        self.assertEqual(q(unread=True), ["2"])
        self.assertEqual(q(type="product"), ["1"])
        self.assertEqual(q(country="de"), ["2"])
        self.assertEqual(q(status="1"), ["1"])
        self.assertEqual(len(q(limit=1)), 1)
        self.assertEqual(run("inquiry-list", [self.dump], start="2026-08-01", end="2026-08-31")["inquiries"], [])

    def test_by_product_counts(self):
        counts = {r["inflow"]: r["inquiries"] for r in run("inquiry-by-product", [self.dump], start="2026-07-01", end="2026-07-31")["inquiry_by_product_counts"]}
        self.assertEqual(counts, {"100": 1, "TM流入": 1})




class NoPrivateData(unittest.TestCase):
    def test_outputs_never_carry_unlisted_fields(self):
        items = [{"id": 5, "createTime": T_0701, "feedbackType": 1, "targetIds": [100], "buyerCountry": "US",
                  "subject": PRIVATE, "buyerName": PRIVATE, "email": PRIVATE, "content": PRIVATE}]
        d = write_dump({"inquiries": [{"replay": {"kind": "inquiry"}, "json": {"list": items}}],
                        "ads-report": [range_record("component_ggs_whole_site_offline_product", [product_row("100", "2026-07-01", 3, 1)])]})
        out = tempfile.mkdtemp()
        for cmd in ("inquiry-list", "inquiry-stats", "inquiry-by-product"):
            text = json.dumps(run(cmd, [d], start="2026-07-01", end="2026-07-31", out=out), ensure_ascii=False)
            self.assertNotIn(PRIVATE, text, cmd)
        for f in os.listdir(out):
            with open(os.path.join(out, f)) as fh:
                self.assertNotIn(PRIVATE, fh.read(), f)


def advisor_record(tag, products, page=1):
    return {"url": "https://mydata.alibaba.com/self/.json", "replay": {"kind": "extra", "tag": tag, "page": page},
            "json": {"successed": True, "value": {"products": {"data": products}}}}


def advisor_product(pid, views, clicks, visitors, inquiries, keywords=()):
    return {"id": pid, "subject": "fixture %s" % pid, "fullName": " Owner ", "sumProdShowNum": views, "sumProdClickNum": clicks,
            "sumProdVisitorCnt": visitors, "fav": 1, "share": 0, "cmp": 0, "sumProdFbNum": inquiries, "mcFbUv": inquiries,
            "isP4pProd": "Y", "isKwSearch": "N", "keywordEffect": [{"keyword": k, "views": "5", "clicks": "1", "p4pViews": "0", "p4pClicks": "0", "p4pCampaignStatus": "NOT_JOIN"} for k in keywords]}


class AnalyticsProducts(unittest.TestCase):
    def test_zero_denominators_leave_rates_blank(self):
        d = write_dump({'analytics-product': [advisor_record('product_stats.month.2026-07', [advisor_product(1, 0, 0, 0, 0)])]})
        out = run('analytics-products', [d], granularity='month')
        for table in ('analytics_products', 'analytics_summary'):
            self.assertIsNone(out[table][0]['ctr_pct'])
            self.assertIsNone(out[table][0]['inquiry_rate_pct'])

    def test_weeks_in_range_are_summed_and_covered_period_reported(self):
        d = write_dump({"analytics-product": [
            advisor_record("product_stats.week.2026-10-25", [advisor_product(1, 100, 10, 8, 1, ["serum"])]),
            advisor_record("product_stats.week.2026-11-01", [advisor_product(1, 50, 5, 4, 0, ["serum", "toner"]), advisor_product(2, 10, 0, 0, 0)]),
            advisor_record("product_stats.week.2026-11-01", [advisor_product(1, 50, 5, 4, 0)], page=2),  # same product again: counted once
            advisor_record("product_stats.week.2026-11-08", [advisor_product(1, 999, 99, 99, 9)]),  # after --end
            {"replay": {"kind": "extra", "tag": "product_summary.week.2026-11-01"}, "json": {"data": {"statDate": {"value": "2026-11-01"}}}},
        ]})
        out = run("analytics-products", [d], start="2026-10-28", end="2026-11-05", granularity="week")
        total = out["analytics_summary"][0]
        self.assertEqual((total["covered_start"], total["covered_end"], total["periods"]), ("2026-10-25", "2026-11-07", 2))
        p1 = next(r for r in out["analytics_products"] if r["product_id"] == "1")
        self.assertEqual((p1["views"], p1["clicks"], p1["visitors"], p1["inquiries"], p1["add_to_favorite"]), (150, 15, 12, 1, 2))
        self.assertEqual(p1["ctr_pct"], 10.0)
        self.assertEqual(p1["inquiry_rate_pct"], 8.33)
        self.assertEqual(p1["owner"], "Owner")
        self.assertEqual(sorted((k["period"], k["keyword"]) for k in out["analytics_product_keywords"]),
                         [("2026-10-25", "serum"), ("2026-11-01", "serum"), ("2026-11-01", "toner")])
        check = {c["period"]: c["statDate_matches"] for c in out["analytics_periods"]}
        self.assertEqual(check["2026-11-01"], True)

    def test_engine_week_selection(self):
        import importlib.util
        from pathlib import Path
        import datetime as dt
        spec = importlib.util.spec_from_file_location("raw_engine", Path(__file__).resolve().parent.parent / "engine" / "seller_central_raw.py")
        eng = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(eng)
        today = dt.date(2026, 11, 16)  # Monday PST: latest complete week = 2026-11-08..14 (selected 0)
        got = eng.week_selections(dt.date(2026, 10, 28), dt.date(2026, 11, 20), today)
        self.assertEqual([(w.isoformat(), n) for w, n in got], [("2026-10-25", 2), ("2026-11-01", 1), ("2026-11-08", 0)])


class Conversions(unittest.TestCase):
    def test_conversion_detail_counts_levels_and_spend_per_conversion(self):
        def conv(pid, level, ctype, page=1):
            return {"timeUs": m("2026-07-01"), "chatTime": m("2026-07-01 10:00:00"), "productId": m(pid), "fbProdId": m(pid),
                    "countryId": m("US"), "channelDisplay": m("Site Search"), "fbType": m(ctype), "buyerLevel": m(level), "senderMbrGrowthLevel": m(level)}
        rows = [conv("100", "L3", "Inquiry"), conv("100", "L1", "TM Consulting"), conv("100", "L3", "Inquiry"), conv("200", "2", "Inquiry")]
        rec = range_record("component_ggs_ad_shop_conv_detail", rows)
        rec["replay"].update({"start": "2026-07-01", "end": "2026-07-31"})
        d = write_dump({"ads-report": [rec, rec,  # same page recorded twice: counted once
                                       range_record("component_ggs_whole_site_offline_product", [product_row("100", "2026-07-01", 10, 3)]),
                                       range_record("component_ggs_whole_site_offline_campaign", [campaign_row(9001, "2026-07-01", 100.0, 40, 4)])]})
        out = run("ads-conversions", [d], start="2026-07-01", end="2026-07-31")
        s = out["conversion_summary"][0]
        self.assertEqual((s["detail_rows"], s["detail_l3plus_buyer_level"], s["spend_per_conversion_usd"]), (4, 2, 25.0))
        self.assertEqual(s["by_buyer_level"], "L3:2 L1:1 L2:1")
        self.assertEqual(s["channel_source"], "channelDisplay")


    def test_live_shapes_date_name_scope_levels_and_detail_count(self):
        """Shapes seen in the 2026-11-17 live run: timeUs is the query range, productName "0",
        no channelDisplay key, empty fbProdId, two level fields."""
        def conv(chat, pid, fb, buyer, growth, repeat="0", punish="0"):
            return {"timeUs": m("2026-07-01~2026-07-31"), "chatTime": m(chat), "productId": m(pid), "productName": m("0"),
                    "fbProdId": m(fb), "fbProductName": m(""), "countryId": m("US"), "fbType": m("atm"),
                    "buyerLevel": m(buyer), "senderMbrGrowthLevel": m(growth), "isRepeat": m(repeat), "isLowQuality": m("0"), "isPunish": m(punish)}
        rows = [conv("2026-07-03 09:00:00", "100", "100", "L1", "L3"),
                conv("2026-07-05 23:59:59", "100", "", "L3", "L4"),
                conv("2026-07-05 08:00:00", "100", "0", "L2", "L1", repeat="1"),
                conv("2026-07-10 08:00:00", "200", "200", "L0", "L3", punish="1"),
                conv("2026-07-20 08:00:00", "100", "100", "L4", "L4")]  # outside --end 2026-07-15
        rec = range_record("component_ggs_ad_shop_conv_detail", rows)
        rec["replay"].update({"start": "2026-07-01", "end": "2026-07-31"})
        rec["json"]["data"]["queryResult"]["fieldNames"] = ["chatTime", "fbProdId", "productId", "trafficChannelName"]
        named = dict(product_row("100", "2026-07-05", 7, 1), subject=m("Serum A"))
        camp = dict(campaign_row(9001, "2026-07-05", 90.0, 30, 3), l3PlusCvr3=m(2))
        d = write_dump({"ads-report": [rec, range_record("component_ggs_whole_site_offline_product", [named]),
                                       range_record("component_ggs_whole_site_offline_campaign", [camp])]})
        out = run("ads-conversions", [d], start="2026-07-01", end="2026-07-15")
        cs = out["conversions"]
        # 1. date comes from chatTime, the range filter uses it, and the daily ad match uses it
        self.assertEqual([c["conversion_date"] for c in cs], ["2026-07-03", "2026-07-05", "2026-07-05", "2026-07-10"])
        self.assertNotIn("us_date", cs[0])
        self.assertEqual([c["ad_product_clicks_on_date"] for c in cs], [None, 7, 7, None])
        # 2. "0" product name -> blank, then filled from the product table title
        self.assertEqual([c["ad_product_name"] for c in cs], ["Serum A", "Serum A", "Serum A", ""])
        self.assertEqual(cs[0]["converted_product_name"], "Serum A")
        # 3. no channelDisplay in the reply: channel blank, summary says so, key names are listed
        self.assertEqual({c["channel"] for c in cs}, {""})
        s = out["conversion_summary"][0]
        self.assertTrue(s["channel_source"].startswith("无"))
        # 4. empty or "0" fbProdId -> shop-level conversion
        self.assertEqual([(c["converted_scope"], c["converted_product_id"]) for c in cs],
                         [("product", "100"), ("", ""), ("", ""), ("product", "200")])
        # 5. both level columns, campaign-table screen values, and the detail rows
        self.assertEqual([(c["buyer_level"], c["growth_level"]) for c in cs], [("L1", "L3"), ("L3", "L4"), ("L2", "L1"), ("L0", "L3")])
        self.assertEqual((s["campaign_table_conversions"], s["campaign_table_l3plus"], s["spend_per_conversion_usd"]), (3, 2, 30.0))
        self.assertEqual((s["detail_rows"], s["detail_l3plus_buyer_level"], s["detail_l3plus_growth_level"]), (4, 1, 3))
        self.assertEqual((s["detail_valid_conversions"], s["detail_l3plus"]), (2, 3))
        self.assertIn("senderMbrGrowthLevel", s["detail_count_source"])
        self.assertEqual(s["by_scope"], "product:2 ?:2")


class ZeroNotices(unittest.TestCase):
    def acct(self, day):
        return {"timeUs": m(day), "cost": m("0.00"), "clickCnt": m(0)}

    def test_ads_off_only_when_account_campaign_and_product_tables_are_all_zero(self):
        off = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_account", [self.acct("2026-07-01"), self.acct("2026-07-02")])]})
        self.assertEqual(len(report.zero_notices(report.Dump([off], "2026-07-01", "2026-07-31"), "ads-quality")), 1)
        self.assertIn("运营状态需要单独原始", report.zero_notices(report.Dump([off], "2026-07-01", "2026-07-31"), "ads-products")[0])
        # account table reads 0 on a spending day (GGS): campaign table decides
        on = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_account", [self.acct("2026-07-01")]),
                                        range_record("component_ggs_whole_site_offline_campaign", [campaign_row("9", "2026-07-01", 12.5, 30, 1)])]})
        self.assertEqual(report.zero_notices(report.Dump([on], "2026-07-01", "2026-07-31"), "ads-quality"), [])

    def test_no_inquiry_in_period_names_the_last_one(self):
        inq = {"url": "x", "replay": {"kind": "inquiry"}, "json": {"list": [{"id": 1, "createTime": 1782950400000}]}}  # 2026-07-01 US Pacific
        d = write_dump({"inquiries": [inq]}, start="2026-08-01", end="2026-08-31")
        line = report.zero_notices(report.Dump([d], "2026-08-01", "2026-08-31"), "inquiry-list")[0]
        self.assertIn("期内0条询价（最后询价2026-07-01", line)


class AdsPeriodCoverage(unittest.TestCase):
    def account_record(self, days, available_until=None):
        record = range_record("component_ggs_whole_site_offline_account", [
            {"timeUs": m(day), "cost": m(0), "clickCnt": m(0), "impsCnt": m(0), "cvr3": m(0)}
            for day in days])
        if available_until:
            record["json"]["data"]["dynamic"] = {"filter": {"data": {"calendar": {
                "queryResult": {"beginDateTime": "2026-06-08 00:00:00",
                                "endDateTime": available_until + " 00:00:00"}}}}}
        return record

    def test_six_of_seven_days_marks_server_range_partial_and_keeps_only_covered_total(self):
        days = ["2026-11-%02d" % day for day in (30,)] + ["2026-12-%02d" % day for day in range(1, 6)]
        dump = write_dump({"ads-report": [self.account_record(days, "2026-12-05")]},
                          start="2026-11-30", end="2026-12-06")
        out = run("ads-report", [dump], start="2026-11-30", end="2026-12-06")
        self.assertEqual(out["covered_dates"], days)
        self.assertEqual(out["missing_dates"], ["2026-12-06"])
        self.assertEqual(out["missing_date_reasons"], [{"date": "2026-12-06", "reason": "after_server_range"}])
        self.assertTrue(out["incomplete"])
        self.assertEqual(out["reason"], "partial_period")
        self.assertEqual(out["server_available_until"], "2026-12-05")
        self.assertEqual(out["period_total_basis"], "covered_dates_only")
        self.assertEqual(out["period_totals"]["spend"], 0)
        self.assertIsNone(out["seven_day_totals"])
        self.assertEqual(out["report_timezone"], "America/Los_Angeles")
        self.assertEqual(out["server_timezone_note"], "服务器元中没有时区")

    def test_all_seven_days_keeps_complete_total(self):
        days = ["2026-11-30"] + ["2026-12-%02d" % day for day in range(1, 7)]
        dump = write_dump({"ads-report": [self.account_record(days, "2026-12-06")]},
                          start="2026-11-30", end="2026-12-06")
        out = run("ads-report", [dump], start="2026-11-30", end="2026-12-06")
        self.assertNotIn("incomplete", out)
        self.assertEqual(out["missing_dates"], [])
        self.assertEqual(out["seven_day_totals"]["spend"], 0)

    def test_campaign_five_days_marks_totals_partial_even_when_account_has_seven(self):
        days = ["2026-11-30"] + ["2026-12-%02d" % day for day in range(1, 7)]
        campaigns = [campaign_row(1, day, 1, 1, 0) for day in days[:5]]
        dump = write_dump({"ads-report": [self.account_record(days), range_record(
            "component_ggs_whole_site_offline_campaign", campaigns)]},
            start="2026-11-30", end="2026-12-06")
        out = run("ads-report", [dump], start="2026-11-30", end="2026-12-06")
        self.assertEqual(out["missing_dates"], days[5:])
        self.assertEqual(out["period_total_basis"], "covered_dates_only")
        self.assertEqual(out["table_coverage"]["campaign_day"]["missing_dates"], days[5:])

    def test_fallback_account_source_coverage_uses_only_the_selected_rows(self):
        days = ["2026-11-30"] + ["2026-12-%02d" % day for day in range(1, 7)]
        selected = self.account_record(days[:5])
        other = range_record("component_manual_offline_account", [
            {"timeUs": m(day), "cost": m(9), "clickCnt": m(1)} for day in days[5:]])
        dump = write_dump({"ads-report": [selected, other]}, start=days[0], end=days[-1])
        out = run("ads-report", [dump], start=days[0], end=days[-1])
        self.assertEqual(out["covered_dates"], days[:5])
        self.assertEqual(out["missing_dates"], days[5:])
        self.assertEqual(out["period_total_basis"], "covered_dates_only")
        self.assertIsNone(out["seven_day_totals"])

    def test_report_out_does_not_write_metadata_csv_files(self):
        dump = write_dump({}, start="2026-11-30", end="2026-12-06")
        with tempfile.TemporaryDirectory() as destination:
            with redirect_stdout(io.StringIO()):
                report.main(["ads-report", "--from", dump, "--format", "table", "--out", destination])
            self.assertFalse(os.path.exists(os.path.join(destination, "missing_dates.csv")))
            self.assertFalse(os.path.exists(os.path.join(destination, "covered_dates.csv")))
            self.assertTrue(os.path.exists(os.path.join(destination, "campaign_day.csv")))

    def test_empty_campaign_table_does_not_assert_zero_spend(self):
        days = ["2026-11-30"] + ["2026-12-%02d" % day for day in range(1, 7)]
        dump = write_dump({"ads-report": [self.account_record(days),
                                          range_record("component_ggs_whole_site_offline_campaign", [])]},
                          start="2026-11-30", end="2026-12-06")
        out = run("ads-report", [dump], start="2026-11-30", end="2026-12-06")
        self.assertEqual(out["table_coverage"]["campaign_day"]["reason"], "no_raw_rows")
        self.assertEqual(out["campaign_day"], [])

    def test_totals_are_currency_safe_and_prefer_campaign_over_overlapping_accounts(self):
        account = lambda table, cost: range_record(table, [
            {"timeUs": m("2026-07-01"), "cost": m(cost), "clickCnt": m(1)}])
        campaigns = range_record("component_ggs_whole_site_offline_campaign", [
            {**campaign_row("1", "2026-07-01", "US$10", 1, 0)},
            {**campaign_row("2", "2026-07-01", "CNY20", 1, 0)},
            {**campaign_row("3", "2026-07-01", "EUR ?", 1, 0)},
        ])
        dump = write_dump({"ads-report": [
            account("component_ggs_whole_site_offline_account", 100),
            account("component_manual_offline_account", 200), campaigns]},
            start="2026-07-01", end="2026-07-01")
        out = run("ads-report", [dump], start="2026-07-01", end="2026-07-01")
        totals = out["period_totals"]
        self.assertIsNone(totals["spend"])
        self.assertEqual(totals["spend_by_currency"], {"CNY": 20.0, "USD": 10.0})
        self.assertEqual(totals["spend_unknown_currency_rows"], 1)
        self.assertTrue(totals["spend_partial"])
        self.assertEqual(out["account_spend_basis"], "campaign_day sum (account tables overlap by source_table)")

    def test_ads_report_out_writes_only_tables_not_json_metadata(self):
        dump = write_dump({"ads-report": [self.account_record(["2026-07-01"])]},
                          start="2026-07-01", end="2026-07-01")
        with tempfile.TemporaryDirectory() as out:
            with redirect_stdout(io.StringIO()):
                rc = report.main(["ads-report", "--from", dump, "--start", "2026-07-01",
                                  "--end", "2026-07-01", "--out", out, "--format", "json"])
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.exists(os.path.join(out, "account_day.csv")))
            self.assertFalse(os.path.exists(os.path.join(out, "period_totals.csv")))
            self.assertFalse(os.path.exists(os.path.join(out, "report_timezone.csv")))


def pa_month(month, products):
    return {"url": "https://mydata.alibaba.com/self/.json", "replay": {"kind": "extra", "tag": "product_stats.month." + month},
            "json": {"value": {"products": {"data": [
                {"id": pid, "subject": title, "keywordEffect": [{"keyword": k, "views": str(v), "clicks": str(c), "p4pViews": "0", "p4pClicks": "0"} for k, v, c in kws]}
                for pid, title, kws in products]}}}}


def kwindex(seed, rows, nd="30d"):
    return {"url": "https://mydata.alibaba.com/self/.json?iName=vip%2FkwIndex%2FsearchWords&nd=" + nd + "&queryRaw=" + seed,
            "replay": {"kind": "extra", "tag": "kwindex." + seed, "page": 1},
            "json": {"code": 0, "data": [{"queryRaw": k, "query": k, "pv": pv, "resultCnt": rc, "clickRate": 0.05, "pvCrc": 0.1,
                                          "resultCntCrc": 0, "isInProdName": False, "isProdKeyword": False, "isP4pKeyword": False,
                                          "p4pCampaignStatus": "NOT_JOIN", "trends": [1, 2]} for k, pv, rc in rows]}}


class Keywords(unittest.TestCase):
    PRODUCTS = [("100", "Vitamin C Face Serum 50ml", [("vitamin c serum", 40, 3), ("face serum", 20, 0)]),
                ("200", "Hydrating Face Cream", [("face cream", 10, 0), ("night cream face", 5, 0)])]

    def test_seeds_come_from_our_search_terms_and_titles_with_basis(self):
        d = write_dump({"analytics-product": [pa_month("2026-07", self.PRODUCTS)]})
        seeds = run("keyword-seeds", [d])["keyword_seeds"]
        names = [x["seed"] for x in seeds]
        self.assertEqual(names[0], "face")          # in 3 search terms and 2 titles
        self.assertIn("serum", names)
        self.assertNotIn("night", names)            # one search term only
        self.assertTrue(all("搜索词" in x["basis"] for x in seeds))

    def test_product_seeds_are_its_search_terms_then_title_words(self):
        d = write_dump({"analytics-product": [pa_month("2026-07", self.PRODUCTS)]})
        seeds = run("keyword-seeds", [d], product="100")["keyword_seeds"]
        self.assertEqual([x["seed"] for x in seeds], ["vitamin c serum", "face serum", "serum", "face", "vitamin"])
        self.assertIn("2 传入搜索词", seeds[2]["basis"])

    def recommend_dump(self):
        idx = kwindex("serum", [("vitamin c serum", 900, 30), ("face serum vitamin", 500, 10), ("hair serum", 800, 5), ("face serum", 300, 300)])
        sw = range_record("component_ggs_offline_searchword", [
            {"productId": m("100"), "searchWord": m("vitamin c serum"), "timeUs": m("2026-07-03"), "impsCnt": m(50), "clickCnt": m(4),
             "fiGrowthClickCnt": m(1), "cost": m(2.0), "cvr3": m(1)}])
        return write_dump({"analytics-product": [pa_month("2026-07", self.PRODUCTS)], "keyword-index": [idx], "ads-report": [sw]})

    def test_recommend_one_product_numbers_only_ranked_by_one_score(self):
        out = tables("keywords-recommend", [self.recommend_dump()], product="vitamin", top=10)
        rows = out["keyword_recommendations"]
        self.assertEqual(list(rows[0])[:10], ["关键词", "分数", "搜索量", "竞争（卖家数量）", "出价 USD", "曝光", "单击", "CTR %", "询问", "L1+ %"])
        self.assertEqual([r["关键词"] for r in rows], ["vitamin c serum", "face serum vitamin", "face serum"])
        top = rows[0]
        # 900^2/30 * (1+3 clicks) * (1+1 inquiry) * (1+25/100) / (1+0)
        self.assertIsNone(top["分数"])  # absent bid cannot be replaced with 0
        self.assertEqual((top["曝光"], top["单击"], top["CTR %"], top["询问"], top["L1+ %"]), (40, 3, 7.5, 1, 25.0))
        self.assertIsNone(top["出价 USD"])                         # no bid field: blank, not CPC
        mid = rows[1]
        self.assertEqual((mid["曝光"], mid["单击"], mid["询问"], mid["L1+ %"]), (None, None, None, None))  # no numbers: blank
        self.assertNotIn("hair serum", [r["关键词"] for r in rows])   # only 1 title word matches
        self.assertIn("得分 = 搜索量² ÷ 竞争度", out["_keyword_recommend.md"])
        self.assertTrue(out["_head"].startswith("产品100 "))

    def test_recommend_retains_actual_search_terms_without_inventing_volume(self):
        rows = run("keywords-recommend", [self.recommend_dump()], product="200")["keyword_recommendations"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["搜索量"] is None and r["分数"] is None for r in rows))
        self.assertEqual(rows[0]["曝光"], 10)

    def test_recommend_without_product_lists_products_and_all_products_batches(self):
        d = self.recommend_dump()
        out = tables("keywords-recommend", [d])
        self.assertNotIn("keyword_recommendations", out)
        self.assertEqual([p["产品编号"] for p in out["products"]], ["100", "200"])
        self.assertIn("--product", out["_keyword_recommend.md"])
        self.assertEqual(tables("keywords-recommend", [d], product="face")["_exit"], 64)   # 2 matches: pick one
        rows = run("keywords-recommend", [d], all_products=True)["keyword_recommendations"]
        self.assertEqual({r["产品编号"] for r in rows}, {"100", "200"})

    def test_keywords_raw_lists_index_and_search_terms(self):
        idx = kwindex("serum", [("vitamin c serum", 900, 30)])
        sw = range_record("component_ggs_offline_searchword", [
            {"searchWord": m("vitamin c serum"), "timeUs": m("2026-07-03"), "impsCnt": m(50), "clickCnt": m(4), "cost": m(2.0)},
            {"searchWord": m("face serum"), "timeUs": m("2026-07-03"), "impsCnt": m(5), "clickCnt": m(0), "cost": m(0)}])
        d = write_dump({"keyword-index": [idx], "ads-report": [sw]})
        out = run("keywords", [d])
        self.assertEqual(len([r for r in out["keywords"] if "searchword" in r["source"]]), 2)
        self.assertEqual(out["keyword_index"][0]["search_index"], 900)


class ListApiWindow(unittest.TestCase):
    """Live 2026-11-18: getVipEffectiveProductsAndStats lists only month selected 1..3 / week 1..12; an older
    week (selected 13) still has total 304 but products.data is empty. The summary API serves older periods:
    2026-07 totalProductCount 256, totalVisitProductCount 137, totalFbProductCount 1."""

    def summary(self, gran, key, stat_date, products, visits, inquiries):
        return {"replay": {"kind": "extra", "tag": "product_summary.%s.%s" % (gran, key)},
                "json": {"code": 0, "data": {"statDate": {"value": stat_date}, "totalProductCount": {"value": products},
                                             "totalVisitProductCount": {"value": visits}, "totalFbProductCount": {"value": inquiries}}}}

    def stats(self, gran, key, selected, products):
        rec = advisor_record("product_stats.%s.%s" % (gran, key), products)
        if selected is not None:
            rec["replay"]["selected"] = str(selected)
        return rec

    def test_week_extra_selected_uses_selected_base_one(self):
        # _expand_extras: selected = back + selectedBase. Live week selected=1 is the latest complete week, so the
        # pages.json week extras (product_stats.week, product_summary.week, traffic_keywords.week) use base 1.
        import json as _json
        from pathlib import Path
        pages = _json.loads((Path(__file__).resolve().parent.parent / "engine" / "pages.json").read_text())
        page = next(p for p in pages["pages"] if p["key"] == "analytics-product")
        week_extras = {x["tag"]: x for x in page["extra"] if x.get("perWeek")}
        self.assertEqual({t: x.get("selectedBase") for t, x in week_extras.items()},
                         {"product_summary.week": 1, "product_stats.week": 1})
        kw = next(x for p in pages["pages"] for x in (p.get("extra") or []) if x["tag"] == "traffic_keywords.week")
        self.assertEqual(kw.get("selectedBase"), 1)
        month_extras = {x["tag"]: x for x in page["extra"] if x.get("perMonth")}
        self.assertEqual({t: x.get("selectedBase") for t, x in month_extras.items()},
                         {"product_summary.month": 1, "product_stats.month": 1})

    def test_month_outside_list_window_is_unavailable_but_summary_counts_stay_and_exit_3(self):
        d = write_dump({"analytics-product": [
            self.stats("month", "2026-07", 4, []),          # outside: list API gives no rows
            self.summary("month", "2026-07", "2026-07-01", 256, 137, 1),
            self.stats("month", "2026-08", 3, [advisor_product(1, 100, 10, 8, 1)]),
            self.summary("month", "2026-08", "2026-08-01", 307, 222, 1),
        ]}, start="2026-07-01", end="2026-08-31")
        got = tables("analytics-products", [d], granularity="month")
        rows = {r["period"]: r for r in got["analytics_periods"]}
        self.assertEqual((rows["2026-07"]["available"], rows["2026-07"]["reason"], rows["2026-07"]["selected"]),
                         (False, "product_list_api_window", "4"))
        self.assertEqual((rows["2026-07"]["summary_products"], rows["2026-07"]["summary_visit_products"],
                          rows["2026-07"]["summary_inquiry_products"], rows["2026-07"]["products"]), (256, 137, 1, 0))
        self.assertEqual((rows["2026-08"]["available"], rows["2026-08"]["reason"], rows["2026-08"]["summary_products"]),
                         (True, "", 307))
        self.assertIn("2026-07：无按产品列出（列表 API 每月仅限 3 个，每周 12 个）。在analytics_periods中汇总产品数以万计",
                      got["analytics_summary"][0]["note"])
        self.assertEqual(got["_exit"], 3)

    def test_week_outside_list_window_and_label_mismatch_note_and_exit_3(self):
        d = write_dump({"analytics-product": [
            self.stats("week", "2026-08-16", 13, []),       # week 13 is past the 12-week list window (live total 304)
            self.summary("week", "2026-08-16", "2026-08-23", 0, 0, 0),   # statDate 08-23 != week start 08-16
        ]}, start="2026-08-16", end="2026-08-22")
        got = tables("analytics-products", [d], granularity="week")
        row = got["analytics_periods"][0]
        self.assertEqual((row["period"], row["available"], row["statDate_matches"]), ("2026-08-16", False, False))
        note = got["analytics_summary"][0]["note"]
        self.assertIn("期间标签不匹配：2026-08-16", note)
        self.assertIn("汇总产品数以万计", note)
        self.assertEqual(got["_exit"], 3)

    def test_all_periods_inside_list_window_and_labels_matching_exit_0(self):
        d = write_dump({"analytics-product": [
            self.stats("week", "2026-11-01", 2, [advisor_product(1, 10, 1, 1, 0)]),
            self.summary("week", "2026-11-01", "2026-11-01", 1, 1, 0),
            self.stats("week", "2026-11-08", 1, [advisor_product(1, 5, 0, 0, 0)]),
            self.summary("week", "2026-11-08", "2026-11-08", 1, 0, 0),
        ]}, start="2026-11-01", end="2026-11-14")
        got = tables("analytics-products", [d], granularity="week")
        self.assertEqual([(r["period"], r["available"], r["statDate_matches"]) for r in got["analytics_periods"]],
                         [("2026-11-01", True, True), ("2026-11-08", True, True)])
        self.assertNotIn("note", got["analytics_summary"][0])
        self.assertNotIn("_exit", got)
        self.assertEqual(run("analytics-products", [d], start="2026-11-01", end="2026-11-14", granularity="week")["analytics_periods"][0]["selected"], "2")


class AdvisorMonthCheck(unittest.TestCase):
    def test_period_label_checked_against_summary_visit_count_and_empty_period_listed(self):
        def summ(month, visit):
            return {"url": "https://mydata.alibaba.com/self/.json", "replay": {"kind": "extra", "tag": "product_summary.month." + month},
                    "json": {"code": 0, "data": {"statDate": {"value": month + "-01"}, "totalVisitProductCount": {"value": visit}}}}
        def stats(month, visitors):
            return {"url": "https://mydata.alibaba.com/self/.json", "replay": {"kind": "extra", "tag": "product_stats.month." + month},
                    "json": {"value": {"products": {"data": [{"id": str(i), "subject": "p", "sumProdVisitorCnt": str(v)} for i, v in enumerate(visitors)]}}}}
        d = write_dump({"analytics-product": [summ("2026-08", 2), stats("2026-08", [3, 1, 0]), summ("2026-09", 5), stats("2026-09", [])]},
                       start="2026-08-01", end="2026-09-30")
        rows = {r["period"]: r for r in run("analytics-products", [d], granularity="month")["analytics_periods"]}
        self.assertEqual((rows["2026-08"]["products_with_visitors"], rows["2026-08"]["visit_products_match"]), (2, True))
        self.assertEqual((rows["2026-09"]["products"], rows["2026-09"]["visit_products_match"]), (0, False))


class InquiryListColumns(unittest.TestCase):
    def test_three_columns_first_and_tm_inquiry_has_no_viewed_product(self):
        items = [{"id": 1, "createTime": T_0701, "feedbackType": 1, "targetIds": ["100"], "buyerCountry": "US", "spam": False, "inquiryCount": 2},
                 {"id": 2, "createTime": T_0701 + 1000, "feedbackType": 6, "targetIds": ["4350522996442"], "buyerCountry": "PK", "spam": True}]
        d = write_dump({"inquiries": [{"replay": {"kind": "inquiry"}, "json": {"list": items}}]})
        rows = run("inquiry-list", [d])["inquiries"]
        self.assertEqual(list(rows[0].keys())[4:7], ["viewed_products", "buyer_country", "risk"])
        by = {r["inquiry_id"]: r for r in rows}
        self.assertEqual(by["1"]["viewed_products"], "")
        self.assertEqual(by["1"]["product_id"], "100")
        self.assertNotIn("targetIds", by["1"]["viewed_products_source"])
        self.assertEqual(by["2"]["viewed_products"], "")
        self.assertIn("垃圾邮件", by["2"]["risk"])
        self.assertIn("inquiryCount 2", by["1"]["risk"])


class ActualFields(unittest.TestCase):
    def test_extra_level_join_preserves_unknown_spam(self):
        d = write_dump({'inquiries': [
            {'replay': {'kind': 'inquiry'}, 'json': {'list': [
                {'id': 1, 'tradeId': 11, 'createTime': T_0701, 'feedbackType': 1, 'targetIds': ['100']},
                {'id': 2, 'tradeId': 22, 'createTime': T_0701, 'spam': False}]}},
            {'replay': {'kind': 'inquiry-extra'}, 'json': {'list': [{'tradeId': '11', 'userNewLevel': 'L0'}]}}
        ]})
        rows = {r['inquiry_id']: r for r in run('inquiry-list', [d])['inquiries']}
        self.assertEqual(rows['1']['buyer_level'], 'L0')
        self.assertIsNone(rows['1']['spam'])
        self.assertIs(rows['2']['spam'], False)
        self.assertEqual(rows['2']['buyer_level'], '')
        self.assertEqual(run('inquiry-by-product', [d])['inquiry_by_product'][0]['buyer_level'], 'L0')

    def test_keyword_unknown_metrics_and_other_product_bid_stay_blank(self):
        idx = kwindex('serum', [('serum', 50, 10)])
        ads = range_record('component_ggs_offline_keyword', [
            {'keyword': m('serum'), 'productId': m('100'), 'timeUs': m('2026-07-01'), 'impsCnt': m(100), 'clickCnt': m(4)},
            {'keyword': m('serum'), 'productId': m('200'), 'timeUs': m('2026-07-01'), 'bidPrice': m(9)}])
        d = write_dump({'keyword-index':[idx], 'analytics-product':[pa_month('2026-07',[('100','Serum',[])])], 'ads-report':[ads]})
        r = run('keywords-recommend',[d],product='100')['keyword_recommendations'][0]
        self.assertEqual((r["曝光"],r["单击"],r['CTR %']), (100,4,4))
        self.assertIsNone(r["出价 USD"])
        self.assertIsNone(r["询问"])
        self.assertIsNone(r['L1+ %'])
        keys=list(r); n=keys.index('CTR %')
        self.assertEqual(keys[n+1:n+3], ['CTR %_numerator','CTR %_denominator'])
        self.assertEqual((r[keys[n+1]],r[keys[n+2]]),(4,100))

    def test_empty_period_commands_have_notice(self):
        d=report.Dump([write_dump({})])
        for cmd in ('inquiry-list','inquiry-stats','inquiry-by-product','keywords','analytics-products','bids'):
            self.assertTrue(report.zero_notices(d,cmd),cmd)

    def test_zero_denominator_is_unknown_not_zero(self):
        r=report.inquiry_economics(None,0,None,'cost','inquiries')
        self.assertIsNone(r['conversion_rate'])
        self.assertIsNone(r['cpc_usd'])
        self.assertIsNone(r['cost_per_inquiry_usd'])

class ProfileRows(unittest.TestCase):
    def test_tm_uses_actual_visit_ids_and_keeps_activity_window(self):
        d=write_dump({'inquiries':[
            {'replay':{'kind':'inquiry'},'json':{'list':[{'id':1,'tradeId':11,'createTime':T_0701,'feedbackType':6,'targetIds':['999']}]}},
            {'replay':{'kind':'inquiry-profile'},'json':{'capturedAt':'2026-11-17T00:00:00Z','activityWindow':'90d','list':[{
                'tradeId':'11','growthLevel':'L2','country':'US','spamInquiryMarkedBySupplierCount':0,'addedToBlacklistCount':1,
                'productVisitHistory':[{'productId':'100','productName':'Fixture'}]}]}}
        ]})
        r=run('inquiry-list',[d])['inquiries'][0]
        self.assertEqual(r['viewed_products'],'100')
        self.assertNotIn('999',r['viewed_products'])
        self.assertEqual(r['buyer_level'],'L2')
        self.assertEqual(r['buyer_country'],'US')
        self.assertEqual(r['spam_inquiry_count_90d'],0)
        self.assertEqual(r['blacklist_count_90d'],1)
        self.assertIn("90 天",r['buyer_activity_source'])
        self.assertIn('2026-11-17',r['buyer_activity_captured_at'])

    def test_partial_profile_leaves_missing_activity_blank_with_reason(self):
        d=write_dump({'inquiries':[
            {'replay':{'kind':'inquiry'},'json':{'list':[{'id':1,'tradeId':11,'createTime':T_0701,'feedbackType':6}]}},
            {'replay':{'kind':'inquiry-profile'},'json':{'list':[{'tradeId':'11','available':True,'growthLevel':'L1','spamInquiryMarkedBySupplierCount':None}]}}
        ]})
        row=run('inquiry-list',[d])['inquiries'][0]
        self.assertIsNone(row['spam_inquiry_count_90d'])
        self.assertIsNone(row['blacklist_count_90d'])
        self.assertIn("spamInquiryMarkedBySupplierCount raw None",row['buyer_activity_reason'])
        self.assertEqual(row['buyer_level'],'L1')


class RawMetricGaps(unittest.TestCase):
    def test_keyword_product_summary_preserves_partial_missing_counts(self):
        rows = [{'productId': m('100'), 'timeUs': m('2026-07-01'), 'impsCnt': m(40), 'clickCnt': m(3)},
                {'productId': m('100'), 'timeUs': m('2026-07-02'), 'impsCnt': m(20), 'clickCnt': m(2), 'cvr3': m(1)}]
        d = report.Dump([write_dump({'ads-report': [range_record(report.PRODUCT_TABLES[0], rows)]})])
        self.assertEqual(report.product_ad_numbers(d)['100'],
                         {'impressions': 60, 'clicks': 5, 'inquiries': None, 'l1plus_clicks': None})
        line = report.product_line(d, '100', report.keyword_numbers(d))
        self.assertIn("询价", line)
        self.assertIn("L1+ %", line)
        self.assertIn("缺少广告产品标签原始数字", line)

    def test_missing_product_counts_are_not_reported_as_zero(self):
        d=write_dump({'ads-report':[range_record(report.PRODUCT_TABLES[0],[{'productId':m('100'),'timeUs':m('2026-07-01'),'impsCnt':m(40),'clickCnt':m(3)}])]})
        r=run('ads-products',[d])['product_ad_performance'][0]
        self.assertIsNone(r['inquiries_cvr3'])
        self.assertIsNone(r['l1plus_click_pct'])
        self.assertIsNone(r['conversion_rate'])
        self.assertIn('cvr3',r['missing_metrics_reason'])
        self.assertEqual(r['ctr_pct'],7.5)
        self.assertEqual(r['ctr_clicks'],3)
        self.assertEqual(r['ctr_impressions'],40)

    def test_keyword_and_search_terms_are_alternative_sources_not_additive(self):
        base={'keyword':m('serum'),'productId':m('100'),'timeUs':m('2026-07-01'),'impsCnt':m(20),'clickCnt':m(2),'cvr3':m(0)}
        d=write_dump({'analytics-product':[pa_month('2026-07',[('100','Serum',[])])], 'ads-report':[
            range_record('component_ggs_offline_keyword',[base]),
            range_record('component_ggs_offline_searchword',[{**base,'cvr3':m(5)}])]})
        r=run('keywords-recommend',[d],product='100')['keyword_recommendations'][0]
        self.assertEqual((r["曝光"],r["单击"],r["询问"]),(20,2,0))
        self.assertIsNone(r['L1+ %'])


if __name__ == "__main__":
    unittest.main()


class AdsTables(unittest.TestCase):
    def test_every_table_in_full_with_completeness_and_short_exit(self):
        full = range_record("component_ggs_offline_product", [product_row("p1", "2026-07-02", 3, 1)])
        short = range_record("component_ggs_offline_keyword", [{"keyword": m("filter"), "timeUs": m("2026-07-02"), "clickCnt": m(2)}], total=5)
        d = write_dump({"ads-report": [full, short], "ads-campaigns": [CAMPAIGNS]})
        got = tables("ads-tables", [d])
        self.assertEqual(len(got["table_component_ggs_offline_product"]), 1)
        self.assertEqual(got["table_component_ggs_offline_keyword"][0]["keyword"], "filter")
        self.assertEqual(got["campaigns"][0]["campaign_id"], "9001")
        comp = {c["table"]: c["complete"] for c in got["completeness"]}
        self.assertEqual(comp["component_ggs_offline_product"], "yes")
        self.assertEqual(comp["component_ggs_offline_keyword"], "NO (4 short)")
        self.assertEqual(got["_exit"], 3)

    def test_all_complete_exits_zero(self):
        d = write_dump({"ads-report": [range_record("component_ggs_offline_product", [product_row("p1", "2026-07-02", 3, 1)])]})
        got = tables("ads-tables", [d])
        self.assertNotIn("_exit", got)
        self.assertIn("全部收到最多totalRows", got["_head"])


    def test_rows_sharing_identity_but_differing_are_kept_and_repeats_are_short(self):
        """Search-term rows can share searchWord+day yet differ (e.g. per match type): keep both.
        A page that repeats an earlier row leaves a row unfetched: completeness counts distinct rows."""
        a = {"searchWord": m("w"), "timeUs": m("2026-07-02"), "matchType": m("broad"), "clickCnt": m(1)}
        b = {**a, "matchType": m("exact"), "clickCnt": m(2)}
        rec = range_record("component_ggs_offline_searchword", [a, b, a], total=3)
        got = tables("ads-tables", [write_dump({"ads-report": [rec]})])
        self.assertEqual(len(got["table_component_ggs_offline_searchword"]), 2)
        c = got["completeness"][0]
        self.assertEqual((c["rows_got"], c["repeated_rows"], c["complete"]), (2, 1, "NO (1 short)"))


    def test_per_day_refetch_completes_a_window_whose_pages_repeated(self):
        """Fixture values only: the whole-window pages repeat row a and miss c; the day queries bring c."""
        def rec(rows, total, start, end, split=False):
            r = range_record("component_ggs_offline_searchword", rows, total=total)
            r["replay"].update({"start": start, "end": end, "tag": "manual.searchword", **({"split": True} if split else {})})
            return r
        a = {"searchWord": m("a"), "timeUs": m("2026-07-01")}
        b = {"searchWord": m("b"), "timeUs": m("2026-07-01")}
        c = {"searchWord": m("c"), "timeUs": m("2026-07-02")}
        recs = [rec([a, b, a], 3, "2026-07-01", "2026-07-02"),
                rec([a, b], 2, "2026-07-01", "2026-07-01", split=True), rec([c], 1, "2026-07-02", "2026-07-02", split=True)]
        got = tables("ads-tables", [write_dump({"ads-report": recs})])
        self.assertEqual(len(got["completeness"]), 1)
        row = got["completeness"][0]
        self.assertEqual((row["rows_got"], row["split_days"], row["complete"]), (3, "2/2", "yes"))
        self.assertEqual(len(got["table_component_ggs_offline_searchword"]), 3)
        self.assertNotIn("_exit", got)


class L1PlusMissing(unittest.TestCase):
    def test_table_without_l1_count_is_unknown_not_zero(self):
        """Live 2026-11-17: the Manual product table gives fiGrowthClickRate but no fiGrowthClickCnt."""
        with_l1 = {**product_row("p2", "2026-07-02", 10, 1), "fiGrowthClickCnt": m(4)}
        no_l1 = {**product_row("p1", "2026-07-02", 20, 1), "fiGrowthClickRate": m("0.3")}
        d = write_dump({"ads-report": [range_record("component_ggs_offline_product", [no_l1]),
                                       range_record("component_ggs_whole_site_offline_product", [with_l1])]})
        totals = {r["table"]: r for r in run("ads-quality", [d])["buyer_quality"] if r["level"] == "total"}
        manual = totals["component_ggs_offline_product"]
        self.assertIsNone(manual["l1plus_click_pct"])
        self.assertIn("表中没有", manual["l1plus_source"])
        self.assertEqual(totals["component_ggs_whole_site_offline_product"]["l1plus_click_pct"], 40.0)
        prod = {r["product_id"]: r for r in run("ads-products", [d])["product_ad_performance"]}
        self.assertIsNone(prod["p1"]["l1plus_click_pct"])
        self.assertEqual(prod["p2"]["l1plus_click_pct"], 40.0)


class CampaignKind(unittest.TestCase):
    def test_manual_type_rows_in_whole_site_campaign_table_count_as_manual_spend(self):
        """Live shape 2026-11-17: the whole-site campaign table holds a Manual (type 2) and an AI (type 51) campaign."""
        camp = "component_ggs_whole_site_offline_campaign"
        manual = {**campaign_row("9101", "2026-07-02", 1000.0, 800, 3), "campaignType": m(2)}
        ai = {**campaign_row("9102", "2026-07-02", 500.0, 200, 5), "campaignType": m(51)}
        d = write_dump({"ads-report": [
            range_record(camp, [manual, ai]),
            range_record("component_ggs_offline_product", [product_row("p1", "2026-07-02", 800, 3)]),
            # whole-site product table = every campaign: p1 Manual clicks again + p2 AI clicks
            range_record("component_ggs_whole_site_offline_product", [product_row("p1", "2026-07-02", 800, 3),
                                                                       product_row("p2", "2026-07-02", 200, 5)])]})
        rows = run("ads-quality", [d])["buyer_quality"]
        by_campaign = {r["key"]: (r["campaign_kind"], r["spend_usd"]) for r in rows if r["level"] == "campaign"}
        self.assertEqual(by_campaign["9101"], ("Manual", 1000.0))
        self.assertEqual(by_campaign["9102"], ("AI Smart", 500.0))
        kinds = {r["campaign_kind"]: (r["spend_usd"], r["clicks"], r["cpc_usd"]) for r in rows if r["level"] == "kind_total"}
        self.assertEqual(kinds, {"Manual": (1000.0, 800, 1.25), "AI Smart": (500.0, 200, 2.5)})
        totals = {r["campaign_kind"]: (r["spend_usd"], r["clicks"]) for r in rows if r["level"] == "total"}
        self.assertEqual(totals, {"Manual": (None, 800), "全部（AI+Manual）": (None, 1000)})  # product tables have no cost; campaign totals stay in kind_total
        prod = {r["product_id"]: r["clicks"] for r in run("ads-products", [d])["product_ad_performance"]}
        self.assertEqual(prod, {"p1": 800, "p2": 200})  # Manual product-day not counted twice
