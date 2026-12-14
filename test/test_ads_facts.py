import contextlib
import io
import json
import unittest
from urllib.parse import urlencode

from test_report import run, write_dump, range_record, product_row, campaign_row, m, CAMPAIGNS, T_0701
import ads_facts as ar
import report


class DailyFacts(unittest.TestCase):
    def test_metrics_mixed_usd_and_cny_keeps_currency_totals(self):
        got = ar.metrics([
            {"spend": 10, "spend_currency": "USD"},
            {"spend": 20, "spend_currency": "CNY"},
        ])
        self.assertIsNone(got["spend"])
        self.assertEqual(got["spend_currency"], "")
        self.assertEqual(got["usd_reason"], "mixed_currency")
        self.assertEqual(got["spend_by_currency"], {"CNY": 20, "USD": 10})

    def test_metrics_usd_and_unknown_currency_is_unknown(self):
        got = ar.metrics([
            {"spend": 10, "spend_currency": "USD"},
            {"spend": 20, "spend_currency": ""},
        ])
        self.assertIsNone(got["spend"])
        self.assertEqual(got["usd_reason"], "unknown_currency")
        self.assertEqual(got["spend_by_currency"], {"": 20, "USD": 10})

    def test_metrics_single_usd_preserves_existing_output(self):
        got = ar.metrics([{"spend": 12.5, "spend_currency": "USD"}])
        self.assertEqual((got["spend"], got["spend_currency"], got["usd_reason"]),
                         (12.5, "USD", ""))
        self.assertEqual(got["spend_by_currency"], {"USD": 12.5})

    def test_metrics_empty_rows_has_no_currency_total(self):
        got = ar.metrics([])
        self.assertIsNone(got["spend"])
        self.assertEqual(got["usd_reason"], "no_spend_rows")
        self.assertEqual(got["spend_by_currency"], {})

    def test_money_accepts_symbols_and_suffix_and_reports_unparsed_currency(self):
        self.assertEqual(ar.money("¥88"), (None, ""))
        self.assertEqual(ar.money("￥88"), (None, ""))
        self.assertEqual(ar.money("HK$88"), (88.0, "HKD"))
        self.assertEqual(ar.money("88 USD"), (88.0, "USD"))
        self.assertEqual(ar.money("88 pcs"), (None, ""))
        d = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_campaign", [
            {"campaignId": m("1"), "timeUs": m("2026-07-01"), "cost": m("EUR ?")}
        ])]})
        row = run("ads-report", [d])["campaign_day"][0]
        self.assertIsNone(row["spend"])
        self.assertIn("currency_unparsed", row["cost_reason"])

    def test_unparsed_spend_makes_total_partial_but_keeps_currency_subtotal(self):
        got = ar.metrics([
            {"spend": 10, "spend_currency": "USD", "cost_reason": ""},
            {"spend": None, "spend_currency": "", "cost_reason": "currency_unparsed: cost/costStr"},
        ])
        self.assertIsNone(got["spend"])
        self.assertIsNone(report.period_metrics([
            {"spend": 10, "spend_currency": "USD", "cost_reason": ""},
            {"spend": None, "spend_currency": "", "cost_reason": "currency_unparsed: cost/costStr"},
        ])["spend_usd"])
        self.assertEqual(got["spend_by_currency"], {"USD": 10})
        self.assertEqual(got["spend_unknown_currency_rows"], 1)
        self.assertEqual(got["usd_reason"], "currency_unparsed")

    def test_cost_str_wins_when_cost_is_not_parseable(self):
        row = campaign_row(1, "2026-07-01", "not money", 1, 0)
        row["costStr"] = m("US$10")
        d = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_campaign", [row])]})
        fact = run("ads-report", [d])["campaign_day"][0]
        self.assertEqual((fact["cost_field"], fact["spend"]), ("costStr", 10))

    def test_campaign_dedup_skips_empty_ids_and_only_collapses_cross_table_overlap(self):
        whole = "component_ggs_whole_site_offline_campaign"
        manual = "component_manual_offline_campaign"
        empty_dump = write_dump({"ads-report": [range_record(whole, [
            campaign_row("", "2026-07-01", 1, 1, 0),
            campaign_row("", "2026-07-01", 2, 1, 0)])]})
        empty_facts = run("ads-report", [empty_dump])["campaign_day"]
        self.assertEqual(len([row for row in empty_facts if not row["campaign_id"]]), 2)
        rows = [campaign_row("7", "2026-07-01", 3, 1, 0)]
        first_filter = range_record(whole, rows)
        first_filter["replay"]["tag"] = "ai.campaign"
        same_table_other_filter = range_record(whole, [campaign_row("7", "2026-07-01", 4, 1, 0)])
        same_table_other_filter["replay"]["tag"] = "ai.campaign.other_filter"
        same_table_other_filter["body"] = urlencode({"data": json.dumps({"tableName": whole,
            "filters": [{"field": "campaignType", "value": "other"}]})})
        dump = write_dump({"ads-report": [first_filter, same_table_other_filter,
                                           range_record(manual, [campaign_row("7", "2026-07-01", 5, 1, 0)])]})
        facts = run("ads-report", [dump])["campaign_day"]
        self.assertEqual(len([row for row in facts if row["campaign_id"] == "7"]), 2)
        self.assertEqual({row["source_table"] for row in facts if row["campaign_id"] == "7"}, {whole})

    def test_campaign_targets_keep_empty_raw_and_failure_distinct(self):
        record = {"replay": {"kind": "campaign-targets", "campaignId": "9001", "path": "/api/campaign/{campaignId}/adgroup/batch"},
                  "json": {"ok": True, "data": []}}
        d = write_dump({"ads-campaigns": [CAMPAIGNS, record]})
        data = run("ads-campaigns", [d])
        self.assertEqual(data["campaign_targets"][0]["raw"], [])
        self.assertTrue(data["campaign_targets"][0]["ok"])
        self.assertIsNone(data["campaigns"][0]["products"])
        record["json"] = {"ok": False, "data": None}
        d = write_dump({"ads-campaigns": [CAMPAIGNS, record]})
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(report.main(["ads-campaigns", "--from", d, "--format", "json"]), 3)

    def test_history_actual_schema_filters_dates_and_does_not_invent_state(self):
        event = {"gmtCreate": "2026-07-01 12:00:00", "campaignId": 9001,
                 "logDetail": "fixture change", "operatorType": "fixture"}
        record = {"replay": {"kind": "ads-history", "page": 1, "start": "2026-07-01",
                  "end": "2026-07-31", "productLineId": 1, "logMajor": "campaign"},
                  "json": {"ok": True, "data": [event, {"gmtCreate": "2026-08-01 12:00:00"}], "totalCount": 2}}
        d = write_dump({"ads-history": [record, record], "ads-report": [range_record(
            "component_ggs_whole_site_offline_campaign", [campaign_row(9001, "2026-07-01", 3, 10, 2)])]})
        result = run("ads-history", [d])
        self.assertEqual(len(result["history"]), 1)
        self.assertTrue(result["history_coverage"][0]["complete"])
        daily = run("ads-daily", [d])["ad_daily"][0]
        self.assertEqual(daily["changes"], [event])
        self.assertIsNone(daily["online_status"])
        self.assertIsNone(daily["daily_budget"])

    def test_history_failed_response_is_not_complete_empty(self):
        d = write_dump({"ads-history": [{"replay": {"kind": "ads-history", "page": 1},
                        "json": {"ok": False, "data": [], "totalCount": 0}}]})
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(report.main(["ads-history", "--from", d, "--format", "json"]), 3)

    def test_default_ui_scope_does_not_hide_requested_account_cost(self):
        table = "component_ggs_whole_site_offline_account"
        default = range_record(table, [{"timeUs": m("2026-07-01"), "cost": m(0), "clickCnt": m(0)}])
        default["body"] = urlencode({"data": json.dumps({"tableName": table,
            "filters": [{"field": "campaignType", "value": "47"}]})})
        requested = range_record(table, [{"timeUs": m("2026-07-01"), "cost": m(12.34), "clickCnt": m(10)}])
        requested["replay"]["tag"] = "ai.account_daily"
        d = write_dump({"ads-report": [default, requested]})
        data = run("ads-report", [d])
        self.assertEqual(len(data["account_day"]), 1)
        self.assertEqual(data["account_day"][0]["spend"], 12.34)
        raw = run("ads-tables", [d])["table_" + table]
        self.assertEqual(len(raw), 2)
        self.assertEqual({r["cost"] for r in raw}, {"0", "12.34"})
        self.assertNotEqual(raw[0]["_query_filters"], raw[1]["_query_filters"])

    def test_tagged_range_replaces_page_load_of_same_scope(self):
        table = "component_ggs_whole_site_offline_product"
        old = range_record(table, [product_row("100", "2026-07-01", 0, 0)])
        old["replay"] = None
        fresh = range_record(table, [product_row("100", "2026-07-01", 12, 2)])
        fresh["replay"]["tag"] = "ai.product"
        d = write_dump({"ads-report": [old, fresh]})
        self.assertEqual(run("ads-daily", [d], level="product")["ad_daily"][0]["clicks"], 12)

    def test_tables_keep_period_raw_but_daily_does_not_sum_it(self):
        records = [product_row("100", "2026-07-01", 10, 2),
                   product_row("100", "2026-07-01~2026-07-31", 800, 99)]
        records[0]["cost"] = m(3)
        records[1]["cost"] = m(400)
        d = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_product", records)]})
        tables = run("ads-tables", [d])
        self.assertEqual(len(tables["table_component_ggs_whole_site_offline_product"]), 2)
        self.assertEqual(run("ads-products", [d])["product_ad_performance"][0]["spend"], 3)

    def test_all_calculation_operands_are_adjacent(self):
        row = product_row("100", "2026-07-01", 10, 2, mc=1)
        row.update(cost=m(3), fiGrowthClickCnt=m(4))
        d = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_product", [row])]})
        for command, table, kw in (("ads-daily", "ad_daily", {"level": "product"}),
                                    ("ads-products", "product_ad_performance", {})):
            cols = list(run(command, [d], **kw)[table][0])
            for metric, operands in (("l1plus_click_pct", ["l1plus_clicks", "l1plus_click_denominator"]),
                                     ("cpc_usd", ["cpc_cost_sum", "cpc_clicks"]),
                                     ("cost_per_inquiry_usd", ["cost_sum", "cost_inquiries"])):
                at = cols.index(metric)
                self.assertEqual(cols[at + 1:at + 3], operands)

    def test_incomplete_range_is_reported_on_daily_and_products(self):
        d = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_product",
                         [product_row("100", "2026-07-01", 10, 2)], total=100)]})
        for command in ("ads-products", "ads-daily", "ads-quality"):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                rc = report.main([command, "--from", d, "--format", "json"])
            self.assertEqual(rc, 3)
            self.assertIn("总行数", err.getvalue())

    def test_missing_metric_is_not_announced_as_zero(self):
        d = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_product",
                         [product_row("100", "2026-07-01", 0, 0)])]})
        with contextlib.redirect_stderr(io.StringIO()) as err:
            run("ads-products", [d])
        self.assertNotIn("全部 0", err.getvalue())

    def test_sum_dated_raw_only_with_cost_string_zero_and_missing(self):
        rows = []
        for date, cost in (("2026-07-01", "US$ 1,234.56"), ("2026-07-02", "0.00"),
                           ("2026-07-01~2026-07-31", "9999"), ("2026-08-01", "99")):
            row = product_row("100", date, 10, 3, mc=2)
            row.update(costStr=m(cost), fiGrowthClickCnt=m(4))
            rows.append(row)
        d = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_product", rows)]})
        daily = run("ads-daily", [d, d], level="product")["ad_daily"]
        self.assertEqual(len(daily), 2)
        self.assertEqual([r["spend"] for r in daily], [1234.56, 0])
        p = run("ads-products", [d])["product_ad_performance"][0]
        self.assertEqual(p["spend_actual_usd"], 1234.56)
        self.assertEqual(p["cost_per_inquiry_usd"], 308.64)
        self.assertEqual((p["cost_sum"], p["cost_inquiries"]), (1234.56, 4))
        self.assertEqual((p["l1plus_click_pct"], p["l1plus_clicks"], p["l1plus_click_denominator"]), (40, 8, 20))
        self.assertEqual(p["inquiries_cvr3"], 6)

    def test_missing_day_metric_does_not_become_zero_or_partial_total(self):
        first = product_row("100", "2026-07-01", 10, 1)
        first.update(cost=m(5), fiGrowthClickCnt=m(2))
        second = product_row("100", "2026-07-02", 20, 0)
        d = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_product", [first, second])]})
        p = run("ads-products", [d])["product_ad_performance"][0]
        self.assertIsNone(p["spend"])
        self.assertIsNone(p["l1plus_click_pct"])
        self.assertEqual(p["cost_filled_rows"], 1)
        self.assertEqual(p["daily_rows"], 2)

    def test_campaign_configuration_is_not_backdated(self):
        d = write_dump({"ads-campaigns": [CAMPAIGNS], "ads-report": [range_record(
            "component_ggs_whole_site_offline_campaign", [campaign_row(9001, "2026-07-01", 0, 0, 0)])]})
        daily = run("ads-daily", [d])["ad_daily"][0]
        self.assertEqual(daily["spend"], 0)
        self.assertIsNone(daily["daily_budget"])
        self.assertIsNone(daily["online_status"])
        campaign = run("ads-campaigns", [d])["campaigns"][0]
        self.assertEqual(campaign["bid"], 19.84)
        self.assertIsNone(campaign["daily_budget"])
        self.assertEqual(campaign["budget_usd"], 600)
        self.assertEqual(campaign["raw"]["id"], 9001)

    def test_keyword_daily_and_campaign_identity_do_not_collapse(self):
        rows = []
        for cid in (1, 2):
            row = campaign_row(cid, "2026-07-01", 3, 10, 2)
            row.update(productId=m(100), keyword=m("fixture"), fiGrowthClickCnt=m(3))
            rows.append(row)
        d = write_dump({"ads-report": [range_record("component_ggs_offline_keyword", rows)]})
        data = run("ads-daily", [d], level="keyword")["ad_daily"]
        self.assertEqual(len(data), 2)
        self.assertEqual(sum(r["spend"] for r in data), 6)

    def test_product_inquiries_only_matches_actual_product_id(self):
        d = write_dump({"ads-report": [range_record("component_ggs_whole_site_offline_product", [
            product_row("100", "2026-07-01", 10, 1), product_row("200", "2026-07-01", 5, 0)])],
            "inquiries": [{"replay": {"kind": "inquiry"}, "json": {"list": [
                {"id": 1, "createTime": T_0701, "feedbackType": 1, "targetIds": [100], "buyerCountry": "US"},
                {"id": 2, "createTime": T_0701, "feedbackType": 6, "targetIds": []}]}}]})
        rows = run("ads-product-inquiries", [d])["product_inquiries"]
        self.assertEqual(len(rows), 2)
        by = {r["product_id"]: r for r in rows}
        self.assertEqual(by["100"]["inquiry_id"], "1")
        self.assertIsNone(by["200"]["inquiry_id"])

    def test_every_empty_ads_command_has_notice(self):
        d = write_dump({})
        for command in ("daily", "products", "report", "quality", "conversions", "campaigns", "history", "product-inquiries"):
            with self.subTest(command=command), contextlib.redirect_stderr(io.StringIO()) as stderr:
                run("ads-" + command, [d])
                self.assertIn("说明：", stderr.getvalue())

    def test_numeric_absence_and_dates(self):
        for value in (None, "--", "NaN", "Infinity", True):
            self.assertIsNone(ar.number(value))
        self.assertEqual(ar.number("$0.00"), 0)
        self.assertEqual(ar.day("2026-02-30"), "")


if __name__ == "__main__":
    unittest.main()
