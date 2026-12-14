# Test-only synthetic fixtures. No real seller, inquiry, order or advertising data.
import csv
import datetime as dt
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stderr, redirect_stdout
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import report


START, END = "2026-11-30", "2026-12-06"
DAYS = ["2026-11-30"] + [f"2026-12-{day:02d}" for day in range(1, 7)]


def main(value):
    return {"main": value}


def rangeRecord(table, rows):
    body = urlencode({"data": json.dumps({"tableName": table})})
    return {"url": "https://fixture.invalid/api/data/dynamic/component/data", "body": body,
            "replay": {"kind": "range", "table": table, "page": 1},
            "json": {"data": {"queryResult": {"detailList": rows, "totalRows": len(rows)}}}}


def weeklyDump(*, missingStoreDay=False, inquiryComplete=True, mixedCurrency=False,
               account="fixture", missingInquiryIdentity=False, allZero=False, missingOrderIdentity=False):
    directory = tempfile.mkdtemp()
    raw = Path(directory) / "raw"
    raw.mkdir()
    timestamp = int(dt.datetime(2026, 12, 1, 20, tzinfo=dt.timezone.utc).timestamp() * 1000)
    inquiries = [{"id": 1, "createTime": timestamp, "feedbackType": 1, "targetIds": [100],
                  "source": "main_en_detail", "appFrom": "web"},
                 {"id": 2, "createTime": timestamp, "feedbackType": 6,
                  "source": "CONTACT_MKT_IMOpportunity", "appFrom": "web"}]
    if allZero:
        inquiries = []
    if missingInquiryIdentity:
        inquiries[0].pop("id")
    inquiryRecord = {"replay": {"kind": "inquiry"},
                     "json": {"list": inquiries, "pagination": {"totalCount": len(inquiries)}}}
    (raw / "inquiries.jsonl").write_text(json.dumps(inquiryRecord) + "\n")

    storeDays = DAYS[:-1] if missingStoreDay else DAYS
    storeRecords = [{"replay": {"query_day": day}, "json": {"code": 0, "data": [
        {"statDate": {"value": day}, "uvLong": {"value": 0 if allZero else index + 1}}]}}
        for index, day in enumerate(storeDays)]
    (raw / "store-summary.jsonl").write_text("\n".join(map(json.dumps, storeRecords)) + "\n")

    orders = [{"baseInfo": {"id": "weekly-order", "createTime": "2026-12-02"}},
              {"baseInfo": {"id": "old-order", "createTime": "2026-11-01"}}]
    if allZero:
        orders = orders[1:]
    if missingOrderIdentity:
        orders = [{"baseInfo": {"createTime": "2026-12-02"}},
                  {"baseInfo": {"id": "", "createTime": "2026-12-03"}}, *orders[1:]]
    orderRecord = {"replay": {"tag": "orders-list"}, "json": {"code": 0, "data": {
        "pagination": {"totalRecord": len(orders)}, "data": orders}}}
    (raw / "misc-orders-list.jsonl").write_text(json.dumps(orderRecord) + "\n")

    accountRows = []
    for index, day in enumerate(DAYS):
        cost = "CNY 2" if mixedCurrency and index == 6 else 0 if allZero else 1
        accountRows.append({"timeUs": main(day), "cost": main(cost), "clickCnt": main(0),
                            "impsCnt": main(0), "cvr3": main(0)})
    campaigns = [{"campaignId": main(1), "timeUs": main(day), "cost": main(0 if allZero else 99),
                  "clickCnt": main(1), "impsCnt": main(1), "cvr3": main(0)} for day in DAYS[:2]]
    adRecords = [rangeRecord("component_ggs_whole_site_offline_account", accountRows),
                 rangeRecord("component_ggs_whole_site_offline_campaign", campaigns)]
    (raw / "ads-report.jsonl").write_text("\n".join(map(json.dumps, adRecords)) + "\n")

    pages = []
    for key in ("inquiries", "store-summary", "misc-orders-list", "ads-report"):
        complete = inquiryComplete if key == "inquiries" else True
        pages.append({"key": key, "status": "ok", "coverage": [{"complete": complete}]})
    (Path(directory) / "manifest.json").write_text(json.dumps({
        "account": account, "start": START, "end": END, "pages": pages}))
    return directory


def runWeekly(directory, fmt="json", start=START, end=END, expectedAccount=None):
    directories = directory if isinstance(directory, list) else [directory]
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        argv = ["weekly", *sum((["--from", item] for item in directories), []),
                "--start", start, "--end", end, "--format", fmt]
        if expectedAccount:
            argv += ["--account", expectedAccount]
        code = report.main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class WeeklyReport(unittest.TestCase):
    def test_one_row_uses_complete_account_daily_source_and_preserves_zero(self):
        code, output, _ = runWeekly(weeklyDump())
        row = json.loads(output)["weekly"][0]
        self.assertEqual(code, 0)
        self.assertEqual((row["account"], row["new_inquiries"], row["tm_chats"]), ("fixture", 1, 1))
        self.assertEqual((row["orders"], row["visitor_daily_sum_upper_bound"]), (1, 28.0))
        self.assertEqual((row["ad_spend"], row["ad_spend_currency"], row["ad_spend_usd"]), (7.0, "USD", 7.0))
        self.assertIn("whole_site", row["ad_spend_basis"])

    def test_weekly_spend_checks_raw_pagination_of_selected_account(self):
        for index in (0, 1):
            with self.subTest(incomplete_table=index):
                directory = weeklyDump()
                raw = Path(directory) / "raw" / "ads-report.jsonl"
                records = [json.loads(line) for line in raw.read_text().splitlines()]
                records[index]["json"]["data"]["queryResult"]["totalRows"] += 1
                raw.write_text("\n".join(map(json.dumps, records)) + "\n")
                _, output, _ = runWeekly(directory)
                row = json.loads(output)["weekly"][0]
                if index == 0:
                    self.assertIsNone(row["ad_spend"])
                    self.assertIsNone(row["ad_spend_currency"])
                    self.assertIsNone(row["ad_spend_usd"])
                    self.assertEqual(row["ad_spend_by_currency"], {})
                    self.assertEqual(row["ad_spend_reason"], "account_raw_pagination_incomplete")
                else:
                    self.assertEqual(row["ad_spend"], 7.0)
                    self.assertEqual(row["ad_spend_reason"], "")

    def test_zero_account_conflicting_with_detail_spend_is_unknown(self):
        for level in ("campaign", "product", "keyword"):
            with self.subTest(level=level):
                directory = weeklyDump(allZero=True)
                raw = Path(directory) / "raw" / "ads-report.jsonl"
                detail = {"timeUs": main(DAYS[0]), "cost": main(99)}
                record = rangeRecord("component_ggs_offline_" + level, [detail])
                with raw.open("a") as stream:
                    stream.write(json.dumps(record) + "\n")
                _, output, _ = runWeekly(directory)
                row = json.loads(output)["weekly"][0]
                self.assertIsNone(row["ad_spend"])
                self.assertIsNone(row["ad_spend_usd"])
                self.assertIsNone(row["ad_spend_currency"])
                self.assertEqual(row["ad_spend_by_currency"], {})
                self.assertEqual(row["ad_spend_reason"], "account_zero_conflicts_with_detail_spend")

    def test_manual_or_filtered_seven_days_cannot_replace_missing_shop_wide_day(self):
        for table in ("component_ggs_offline_account", "component_ggs_whole_site_offline_account"):
            with self.subTest(table=table):
                directory = weeklyDump()
                raw = Path(directory) / "raw" / "ads-report.jsonl"
                records = [json.loads(line) for line in raw.read_text().splitlines()]
                query = records[0]["json"]["data"]["queryResult"]
                filtered = rangeRecord(table, list(query["detailList"]))
                filtered["body"] = urlencode({"data": json.dumps({
                    "tableName": table, "filters": [{"field": "campaignType", "value": "1,2"}]})})
                query["detailList"].pop()
                query["totalRows"] = 6
                raw.write_text("\n".join(map(json.dumps, [*records, filtered])) + "\n")
                _, output, _ = runWeekly(directory)
                row = json.loads(output)["weekly"][0]
                self.assertIsNone(row["ad_spend"])
                self.assertEqual(row["ad_spend_by_currency"], {})
                self.assertEqual(row["ad_spend_reason"], "account_daily_period_incomplete")

    def test_csv_is_exactly_one_data_row(self):
        code, output, _ = runWeekly(weeklyDump(), "csv")
        rows = list(csv.DictReader(io.StringIO(output)))
        self.assertEqual(code, 0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["period_days"], "7")

    def test_verified_empty_and_zero_sources_are_zero_not_null(self):
        _, output, _ = runWeekly(weeklyDump(allZero=True))
        row = json.loads(output)["weekly"][0]
        self.assertEqual([row[key] for key in ("new_inquiries", "tm_chats", "orders",
                                               "visitor_daily_sum_upper_bound", "ad_spend")],
                         [0, 0, 0, 0.0, 0.0])
        self.assertEqual([row[key] for key in ("new_inquiries_reason", "tm_chats_reason", "orders_reason",
                                               "visitor_daily_sum_reason", "ad_spend_reason")], [""] * 5)

    def test_missing_day_incomplete_capture_and_mixed_currency_stay_null(self):
        _, output, _ = runWeekly(weeklyDump(missingStoreDay=True, inquiryComplete=False, mixedCurrency=True))
        row = json.loads(output)["weekly"][0]
        self.assertIsNone(row["visitor_daily_sum_upper_bound"])
        self.assertEqual(row["visitor_daily_sum_reason"], "daily_visitor_missing_or_duplicate")
        self.assertIsNone(row["new_inquiries"])
        self.assertEqual(row["new_inquiries_reason"], "capture_incomplete")
        self.assertIsNone(row["ad_spend"])
        self.assertEqual(row["ad_spend_reason"], "mixed_currency")

    def test_invalid_period_fails_without_a_summary_row(self):
        code, output, _ = runWeekly(weeklyDump(), start=START, end="2026-12-05")
        self.assertEqual(code, 64)
        self.assertEqual(json.loads(output)["weekly"], [])

    def test_mixed_accounts_or_wrong_expected_account_never_mix_metrics(self):
        for source, expected in [([weeklyDump(), weeklyDump(account="other")], None),
                                 (weeklyDump(), "other")]:
            _, output, _ = runWeekly(source, expectedAccount=expected)
            row = json.loads(output)["weekly"][0]
            self.assertIsNone(row["account"])
            self.assertIsNone(row["new_inquiries"])
            self.assertIsNone(row["ad_spend"])
            self.assertEqual(row["ad_spend_reason"], "account_mismatch")

    def test_inquiry_without_id_or_created_date_is_unknown_not_zero(self):
        _, output, _ = runWeekly(weeklyDump(missingInquiryIdentity=True))
        row = json.loads(output)["weekly"][0]
        self.assertIsNone(row["new_inquiries"])
        self.assertEqual(row["new_inquiries_reason"], "inquiry_identity_or_date_missing")

    def test_orders_without_id_are_unknown_not_one_order(self):
        # Two in-range orders without an ID (missing and empty) must not collapse into one "None" order.
        _, output, _ = runWeekly(weeklyDump(missingOrderIdentity=True))
        row = json.loads(output)["weekly"][0]
        self.assertIsNone(row["orders"])
        self.assertEqual(row["orders_reason"], "order_identity_missing")

    def test_weekly_order_count_guard_rejects_rows_without_id(self):
        # Defense in depth: even if the order report hands over complete rows without IDs, weekly stays unknown.
        rows = [{"baseInfo.id": None, "baseInfo.createTime": "2026-12-02"},
                {"baseInfo.id": "", "baseInfo.createTime": "2026-12-03"}]
        fake = {"orders-list": rows, "completeness": [{"complete": True}]}
        with mock.patch.object(report.misc_data, "report", return_value=fake):
            _, output, _ = runWeekly(weeklyDump())
        row = json.loads(output)["weekly"][0]
        self.assertIsNone(row["orders"])
        self.assertEqual(row["orders_reason"], "order_identity_missing")


if __name__ == "__main__":
    unittest.main()
