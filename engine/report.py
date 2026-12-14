#!/usr/bin/env python3
"""Read-only queries over one or more seller_central_raw.py dump folders.

  python3 report.py <command> --from DIR [--from DIR ...] [--start D --end D] [--format table|json|csv] [--out DIR]

Commands: inquiry-list inquiry-stats inquiry-by-product ads-report ads-products
          ads-conversions keywords bids analytics-products ads-quality

Several --from folders (date windows of one long range) are merged: rows are de-duplicated by
their identity (table, product, campaign, keyword, day; inquiry id). Rows dated outside
--start..--end are dropped. Every output row carries query_start / query_end.
No buyer name, subject, message text, email or phone exists in a dump (http_collect.py allowlist),
so none can reach these outputs.
"""
import argparse
import collections
import csv
import datetime as dt
import functools
import io
import json
import os
import re
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import inquiry_attribution as ia  # noqa: E402
import ads_facts as ar
from ads_constants import CAMPAIGN_STATUS_LABEL
from ad_capture_status import response_error
from store_metrics import report_store

PRODUCT_TABLES = ("component_ggs_whole_site_offline_product", "component_ggs_offline_product")
CAMPAIGN_TABLES = ("component_ggs_whole_site_offline_campaign",)
ACCOUNT_TABLES = ("component_ggs_whole_site_offline_account", "component_ggs_offline_account")
IDENTITY = ("productId", "campaignId", "campaignType", "channelType", "keyword", "searchWord", "adGroupId", "timeUs")
CONV_TABLE = "component_ggs_ad_shop_conv_detail"  # one row per AI conversion (shop-wide, campaignType 51)
POSITIONAL = {CONV_TABLE}  # rows have no stored id: identity = window + page + position
DATE_KEYS = ("timeUs", "date", "statDate", "day", "dt")
LEVEL_RANK = {"L0": 0, "L1": 1, "L2": 2, "L3": 3, "L4": 4}


def query_filters(r):
    """The filters of an ads component/data request (rows from different filters are different queries)."""
    from urllib.parse import parse_qs
    try:
        d = json.loads(parse_qs(r.get("body") or "").get("data", ["{}"])[0])
    except ValueError:
        return ""
    return json.dumps(d.get("filters") or [], sort_keys=True, ensure_ascii=False)


def fnum(v):
    v = ia.main_val(v)
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def r2(x):
    return None if x is None else round(x, 2)


def div(a, b):
    return a / b if a is not None and b else None


def raw_num(value):
    value = ia.main_val(value)
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def raw_sum(values):
    values = [n for value in values if (n := raw_num(value)) is not None]
    return sum(values) if values else None


def inquiry_economics(spend, clicks, inquiries, spend_source, inquiries_source):
    cpc = div(spend, clicks) if spend is not None else None
    rate = div(inquiries, clicks) if inquiries is not None else None
    cost = div(spend, inquiries) if spend is not None else None
    return {"cpc_usd": r2(cpc), "cpc_usd_numerator": spend, "cpc_usd_denominator": clicks,
            "cpc_source": spend_source + " ÷ clicks",
            "conversion_rate": round(rate, 4) if rate is not None else None,
            "conversion_rate_numerator": inquiries, "conversion_rate_denominator": clicks,
            "conversion_rate_source": inquiries_source + " ÷ clicks",
            "cost_per_inquiry_usd": r2(cost), "cost_per_inquiry_usd_numerator": spend,
            "cost_per_inquiry_usd_denominator": inquiries,
            "cost_per_inquiry_by_cpc_usd": r2(cost) if clicks else None,
            "cost_per_inquiry_by_cpc_usd_numerator": cpc,
            "cost_per_inquiry_by_cpc_usd_denominator": rate,
            "cost_per_inquiry_source": "no_inquiry" if inquiries == 0 else
                "无广告费" if spend is None else spend_source + " ÷ " + inquiries_source}


class Dump:
    """One merged view over dump folders, limited to start..end (inclusive ISO dates)."""

    def __init__(self, dirs, start=None, end=None, selection=None):
        self.dirs = dirs
        self.selection = selection
        manifests = [self._manifest(d) for d in dirs]
        self.start = start or min((m.get("start") for m in manifests if m.get("start")), default="")
        self.end = end or max((m.get("end") for m in manifests if m.get("end")), default="")

    @staticmethod
    def _manifest(d):
        try:
            with open(os.path.join(d, "manifest.json"), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    def in_range(self, day):
        day = (day or "")[:10]
        return not day or ((not self.start or day >= self.start) and (not self.end or day <= self.end))

    def selected(self, directory, page):
        if self.selection is None:
            return None
        return [s for s in self.selection if s["dir"] == directory and page in s["pages"]]

    def records(self, page):
        for _directory, _observed_at, record in self.located_records(page):
            yield record

    def located_records(self, page):
        from urllib.parse import parse_qs
        for d in self.dirs:
            selected = self.selected(d, page)
            if selected == [] and page != 'keyword-index':
                continue
            manifest = self._manifest(d)
            pages = manifest.get("pages") or []
            meta = next((p for p in pages if isinstance(p, dict) and p.get("key") == page), {})
            observed = meta.get("fetchedAt") or manifest.get("generatedAt")
            for record in ia.rows(os.path.join(d, "raw", page + ".jsonl")):
                rp = record.get('replay') or {}
                if selected and page == 'ads-report' and '/component/data' in record.get('url', ''):
                    allowed = {t for item in selected for t in item.get('tables', [])}
                    if allowed and rp.get('tag') not in allowed:
                        continue
                if selected and rp.get('kind') in ('extra', 'page'):
                    field = 'extras' if rp['kind'] == 'extra' else 'requests'
                    allowed = {t for item in selected for t in item.get(field, [])}
                    if allowed and not any(rp.get('tag', '') == t or rp.get('tag', '').startswith(t + '.') for t in allowed):
                        continue
                yield d, observed, record

    def pages(self):
        names = set()
        for d in self.dirs:
            raw = os.path.join(d, "raw")
            if os.path.isdir(raw):
                names |= {f[:-6] for f in os.listdir(raw) if f.endswith(".jsonl")}
        return sorted(names)

    # -- ads report tables ------------------------------------------------------------
    @functools.cached_property
    def ad_tables(self):
        """{table: [row with plain values]} from ads-report range replays and page loads."""
        out, seen, meta = collections.defaultdict(list), set(), collections.defaultdict(lambda: {"reported_total": 0, "responses": 0})
        owners = {}
        records = sorted(self.records("ads-report"), key=lambda r: (
            not bool((r.get("replay") or {}).get("tag")),
            (r.get("replay") or {}).get("kind") != "range"))
        for r in records:
            if "dynamic/component/data" not in (r.get("url") or ""):
                continue
            if response_error(r):
                continue
            q = (((r.get("json") or {}).get("data") or {}).get("queryResult")) or {}
            rp = r.get("replay") or {}
            table = rp.get("table") or self._table_of(r)
            if not table:
                continue
            from urllib.parse import parse_qs
            try:
                request = json.loads(parse_qs(r.get("body") or "").get("data", ["{}"])[0])
            except ValueError:
                request = {}
            scope = json.dumps(request.get("filters") or [], sort_keys=True, separators=(",", ":"))
            meta[table]["responses"] += 1
            meta[table]["reported_total"] = max(meta[table]["reported_total"], int(fnum(q.get("totalRows"))))
            query = query_filters(r)
            for pos, d in enumerate(q.get("detailList") or []):
                row = {k: ia.main_val(v) for k, v in d.items()}
                row["_query_filters"] = scope
                row["_query_tag"] = rp.get("tag") or ""
                row["_query_granularity"] = (request.get("time") or {}).get("granularity", "DAY")
                if table in POSITIONAL:
                    key = (table, rp.get("start"), rp.get("end"), rp.get("page"), pos)
                    if key in seen or not self.in_range(conv_day(row)):
                        continue
                    seen.add(key)
                    out[table].append(row)
                    continue
                if not self.in_range(row.get("timeUs")):
                    continue
                # Same query: only a byte-identical row is a duplicate (rows sharing productId/keyword/day can
                # differ in other columns, e.g. search terms per campaign). Another query on the same table
                # (overlapping filters): skip rows whose identity an earlier query already gave.
                full = (table, query, json.dumps(row, sort_keys=True))
                ident = tuple(str(row.get(k, "")) for k in IDENTITY)
                ident = (table, scope) + (ident if any(ident) else (full[2],))
                owner = owners.setdefault(ident, query)
                if full in seen or owner != query:
                    continue
                seen.add(full)
                out[table].append(row)
        self.ad_table_meta = meta
        return out

    @staticmethod
    def _table_of(r):
        from urllib.parse import parse_qs
        try:
            return json.loads(parse_qs(r.get("body") or "").get("data", ["{}"])[0]).get("tableName")
        except ValueError:
            return None

    def rows_of(self, tables):
        return [(t, row) for t in tables for row in self.ad_tables.get(t, [])]

    @functools.cached_property
    def product_rows(self):
        """Product x day ad rows counted once: the whole-site product table already holds Manual clicks,
        so a Manual product-table row is used only for a product-day the whole-site table lacks."""
        whole, manual = PRODUCT_TABLES
        have = {(str(r.get("productId") or ""), str(r.get("timeUs") or "")[:10]) for r in self.ad_tables.get(whole, [])}
        return self.rows_of((whole,)) + [(manual, r) for r in self.ad_tables.get(manual, [])
                                          if (str(r.get("productId") or ""), str(r.get("timeUs") or "")[:10]) not in have]

    @property
    def operation_days(self):
        # An event does not establish the entire day's state. Only join an explicit
        # campaign identity, never guess it from HTML log descriptions.
        out = {}
        for event in ar.history(self):
            raw = event["raw"]
            cid = raw.get("campaignId")
            if cid is None:
                continue
            item = out.setdefault((str(cid), event["date"]), {
                "changes": [], "operations_reason": "仅存在当日原始变化；没有每日状态快照"})
            item["changes"].append(raw)
        return out

    # -- campaigns ------------------------------------------------------------------------
    @functools.cached_property
    def campaigns(self):
        """{campaign id: config} from campaign list responses (ads-campaigns, ads-home)."""
        out = {}
        for page in ("ads-campaigns", "ads-home"):
            for _directory, observed, r in self.located_records(page):
                if "/campaign/type/allList" not in r.get("url", ""):
                    continue
                data = (r.get("json") or {}).get("data")
                if not isinstance(data, dict):
                    continue
                for ctype, items in data.items():
                    for c in items if isinstance(items, list) else []:
                        if not isinstance(c, dict) or "id" not in c or "properties" not in c:
                            continue
                        p = c.get("properties") or {}
                        previous = out.get(str(c["id"]))
                        if previous and (previous.get("observed_at") or "") > (observed or ""):
                            continue
                        bc = p.get("bidConfig") or {}
                        target = str(p.get("optimizeTarget") or bc.get("targetBidEffectType") or "")
                        out[str(c["id"])] = {
                            "campaign_id": str(c["id"]), "campaign_type": ctype, "title": c.get("title"),
                            "sub_type": c.get("subType"), "online_status": c.get("onlineStatus"),
                            "online_status_label": CAMPAIGN_STATUS_LABEL.get(fnum(c.get("onlineStatus")), "unknown"),
                            "settle_status": c.get("settleStatus"),
                            "week_budget_status": c.get("weekBudgetStatus"),
                            "bid_type": p.get("bidType"), "optimize_target": target,
                            "bid_usd": p.get("maxPrice") if p.get("maxPrice") is not None else c.get("bidRate"),
                            "bid_field": "properties.maxPrice" if p.get("maxPrice") is not None else "bidRate",
                            "bid_unit": "1 个转化目标" if target.endswith("fb") else "每次点击",
                            "budget_usd": p.get("budget"), "start": c.get("startTime"), "end": c.get("endTime"),
                            "daily_budget": p.get("dailyBudget"), "bid": p.get("maxPrice"),
                            "budget_cycle_days": p.get("cycle") or c.get("cycle"),
                            "budget_reason": "dailyBudget 原始无；预算可以是活动周期预算" if p.get("dailyBudget") is None else "",
                            "products": c.get("productList"), "keywords": c.get("keywordList"),
                            "raw": c, "note": "设置查询时间；不是过去的日常状态",
                            "observed_at": observed,
                        }
        return out

    @functools.cached_property
    def campaign_targets(self):
        out = {}
        for _, observed, record in self.located_records("ads-campaigns"):
            rp = record.get("replay") or {}
            if rp.get("kind") != "campaign-targets":
                continue
            key = (str(rp.get("campaignId")), rp.get("path"))
            previous = out.get(key)
            if previous and (previous["observed_at"] or "") > (observed or ""):
                continue
            payload = record.get("json") or {}
            out[key] = {"campaign_id": key[0], "source_path": key[1], "observed_at": observed,
                        "ok": payload.get("ok"), "raw": payload.get("data")}
        return list(out.values())

    # -- inquiries --------------------------------------------------------------------------
    @functools.cached_property
    def inquiries_all(self):
        out = {}
        for r in self.records("inquiries"):
            if (r.get("replay") or {}).get("kind") == "inquiry":
                for it in (r.get("json") or {}).get("list") or []:
                    out[str(it.get("id"))] = it
        return list(out.values())

    @functools.cached_property
    def inquiry_extra(self):
        out = {}
        for r in self.records("inquiries"):
            if (r.get("replay") or {}).get("kind") == "inquiry-extra":
                for item in (r.get("json") or {}).get("list", []):
                    out[str(item.get("tradeId"))] = item
        return out

    @functools.cached_property
    def inquiry_profiles(self):
        out = {}
        for r in self.records("inquiries"):
            if (r.get("replay") or {}).get("kind") == "inquiry-profile":
                j = r.get("json") or {}
                for item in j.get("list", []):
                    out[str(item.get("tradeId"))] = {**item, "captured_at": j.get("capturedAt", ""), "activity_window": j.get("activityWindow", "")}
        return out

    @functools.cached_property
    def ad_days(self):
        days, titles = collections.defaultdict(collections.Counter), {}
        for fact in ar.daily(self, "product"):
            row = fact["raw"]
            pid, day = str(row.get("productId") or ""), str(row.get("timeUs") or "")[:10]
            if not pid or not day:
                continue
            c = days[(pid, day)]
            for col, name in (("impsCnt", "ad_impressions"), ("clickCnt", "ad_clicks"), ("mcCnt", "ad_inquiries"),
                              ("atmSessionCnt", "ad_tm_chats"), ("orderCnt", "ad_orders")):
                value = ar.number(row.get(col))
                c[name] = None if value is None or name in c and c[name] is None else c.get(name, 0) + value
            if row.get("subject"):
                titles[pid] = row["subject"]
        return days, titles

    @functools.cached_property
    def titles(self):
        titles = dict(self.ad_days[1])
        for r in self.records("analytics-product"):
            if ((r.get("replay") or {}).get("tag") or "").startswith("product_stats"):
                for p in ((((r.get("json") or {}).get("value") or {}).get("products") or {}).get("data")) or []:
                    if p.get("subject"):
                        titles.setdefault(str(p.get("id")), p["subject"])
        return titles

    @functools.cached_property
    def inquiries(self):
        """Allowlisted inquiry rows in range; only explicit product IDs establish a product link."""
        by_day = ia.ad_days_by_day(self.ad_days[0])
        out = []
        for it in sorted(self.inquiries_all, key=lambda x: x.get("createTime") or 0):
            t, day, direct, match, prods = ia.match_inquiry(it, by_day)
            if not self.in_range(day):
                continue
            lead_type, entry, device, ad = ia.lead_source(it, match)
            profile = self.inquiry_profiles.get(str(it.get("tradeId")), {})
            out.append({
                "inquiry_id": str(it.get("id")), "trade_id": str(it.get("tradeId") or ""),
                "created_us_pacific": t.isoformat(timespec="minutes") if t else "", "us_date": day,
                "lead_type": lead_type, "type_code": it.get("feedbackType"), "lead_entry": entry, "source_code": it.get("source"),
                "device": device, "product_id": direct, "product_id_reason": ia.product_id_reason(it, direct), "inflow": ia.inflow_of(it, direct),
                "buyer_country": it.get("buyerCountry") or profile.get("country") or "", "buyer_level": level_code(profile.get("growthLevel")) or level_code(self.inquiry_extra.get(str(it.get("tradeId")), {}).get("userNewLevel")) or buyer_level(it),
                "buyer_level_source": "queryCustomerInfo.buyerInfo.growthLevelInfo.growthLevel" if level_code(profile.get("growthLevel")) else "subjectListExtraInfo.sender.userNewLevel / subjectList buyerAttrs",
                "buyer_level_reason": "" if level_code(profile.get("growthLevel")) or level_code(self.inquiry_extra.get(str(it.get("tradeId")), {}).get("userNewLevel")) or buyer_level(it) else "买家评级 无回应",
                "viewed_product_ids": [str(p["productId"]) for p in profile.get("productVisitHistory") or [] if p.get("productId")],
                "viewed_products_reason": profile.get("viewedProductsReason") or profile.get("reason") or ("" if profile.get("productVisitHistory") else "未收集客户面板"),
                "spam_inquiry_count_90d": profile.get("spamInquiryMarkedBySupplierCount"),
                "blacklist_count_90d": profile.get("addedToBlacklistCount"),
                "product_views_90d": profile.get("productViewCount"),
                "buyer_activity_captured_at": profile.get("captured_at", ""),
                "buyer_activity_source": "queryCustomerInfo 过去 90 天内的客户活动（不包括查询期）",
                "reply_status": it.get("replyStatus"), "unread": bool(it.get("hasUnread") or fnum(it.get("unreadCount")) > 0),
                "spam": it.get("spam"), "spam_reason": "" if it.get("spam") is not None else "subjectList 无垃圾邮件场",
        "buyer_activity_reason": "; ".join(k + " raw None" for k in ("spamInquiryMarkedBySupplierCount", "addedToBlacklistCount", "productViewCount") if profile.get(k) is None) if profile.get("available") else profile.get("reason", "未收集客户面板"), "match": match, "ad": ad, "matched_products": " ".join(prods),
                "target_ids": [str(x) for x in (it.get("targetIds") if isinstance(it.get("targetIds"), list) else
                                                 str(it.get("targetIds") or "").replace(";", ",").split(",")) if str(x).strip()],
                "inquiry_count": it.get("inquiryCount"), "history_inquiry": it.get("historyInquiry"),
            })
        return out

    # -- keywords -----------------------------------------------------------------------------
    def months_in_range(self):
        if not self.start or not self.end:
            return None
        s, e = self.start[:7], self.end[:7]
        return lambda m: s <= m <= e

    @functools.cached_property
    def keyword_effect(self):
        """Per product x keyword search views/clicks from data advisor product stats, per month in range."""
        want = self.months_in_range()
        rows, seen = [], set()
        for r in self.records("analytics-product"):
            tag = (r.get("replay") or {}).get("tag") or ""
            if not tag.startswith("product_stats.month."):
                continue
            month = tag.rsplit(".", 1)[1]
            if want and not want(month):
                continue
            for p in ((((r.get("json") or {}).get("value") or {}).get("products") or {}).get("data")) or []:
                for k in p.get("keywordEffect") or []:
                    key = (month, str(p.get("id")), k.get("keyword"))
                    if key in seen or not k.get("keyword"):
                        continue
                    seen.add(key)
                    rows.append({"month": month, "product_id": str(p.get("id")), "keyword": k.get("keyword"),
                                 "views": fnum(k.get("views")), "clicks": fnum(k.get("clicks")),
                                 "ad_views": fnum(k.get("p4pViews")), "ad_clicks": fnum(k.get("p4pClicks")),
                                 "is_ad_keyword": bool(k.get("isP4pKeyword")), "ad_campaign_status": k.get("p4pCampaignStatus")})
        return rows

    @functools.cached_property
    def analytics_keywords(self):
        rows = []
        for r in self.records("analytics-keyword"):
            if "getKeywords" not in (r.get("url") or ""):
                continue
            for k in ((((r.get("json") or {}).get("data") or {}).get("keywords") or {}).get("data")) or []:
                if isinstance(k, dict):
                    rows.append({kk: ia.main_val(v) for kk, v in k.items()})
        return rows

    # -- product cost tables anywhere in the dump ----------------------------------------------
    @functools.cached_property
    def product_cost_tables(self):
        """Every array of objects that has a product id and a cost field: {(page, endpoint): info}."""
        found = {}
        for page in self.pages():
            for r in self.records(page):
                j = r.get("json")
                if j is None:
                    continue
                for path, arr in _object_arrays(j):
                    first = {k: ia.main_val(v) for k, v in arr[0].items()}
                    if "productId" not in first or not {"cost", "costStr"}.intersection(first):
                        continue
                    date_key = next((k for k in DATE_KEYS if re.match(r"^\d{4}-\d{2}-\d{2}", str(first.get(k) or ""))), None)
                    key = (page, (r.get("url") or "").split("?")[0] + " " + path)
                    info = found.setdefault(key, {"page": page, "endpoint": key[1], "date_key": date_key, "rows": [], "seen": set()})
                    for row in arr:
                        row = {k: ia.main_val(v) for k, v in row.items()}
                        ident = (str(row.get("productId")), str(row.get(date_key) if date_key else ""), str(row.get("campaignId", "")))
                        if ident in info["seen"]:
                            continue
                        info["seen"].add(ident)
                        info["rows"].append(row)
        return found


def _object_arrays(o, path="$", depth=0):
    if depth > 8:
        return
    if isinstance(o, list):
        if o and all(isinstance(x, dict) for x in o):
            yield path, o
        for x in o[:1]:
            yield from _object_arrays(x, path + "[]", depth + 1)
    elif isinstance(o, dict):
        for k, v in o.items():
            yield from _object_arrays(v, path + "." + k, depth + 1)


def level_code(v):
    s = str(v if v is not None else "").strip().upper()
    if s in LEVEL_RANK:
        return s
    return "L" + s if s.isdigit() and int(s) <= 4 else ""


def conv_day(row):
    """Date of one conversion. chatTime is the event time; timeUs is the query range ("start~end")
    when the table is read with granularity ALL, so it is used only when it is a single date."""
    for k in ("chatTime", "timeUs"):
        s = str(row.get(k) or "")
        if re.match(r"^\d{4}-\d{2}-\d{2}", s) and "~" not in s:
            return s[:10]
    return ""


def real_value(v):
    """The API writes "0" for an id or name it does not fill."""
    s = str(v if v is not None else "").strip()
    return "" if s in ("", "0") else s


def is_true(v):
    return str(v).strip().lower() in ("1", "true", "y")


def conversions(dump):
    """AI conversion detail rows in range (allowlisted fields only).
    growth_level (senderMbrGrowthLevel) is the level the screen's detail card shows; buyer_level is buyerLevel."""
    days = dump.ad_days[0]
    out = []
    for row in dump.ad_tables.get(CONV_TABLE, []):
        day = conv_day(row)
        ad_pid, conv_pid = real_value(row.get("productId")), real_value(row.get("fbProdId"))
        out.append({"query_start": dump.start, "query_end": dump.end,
                    "conversion_time": str(row.get("chatTime") or ""), "conversion_date": day,
                    "ad_product_id": ad_pid, "ad_product_name": real_value(row.get("productName")) or dump.titles.get(ad_pid, ""),
                    "ad_product_clicks_on_date": days[(ad_pid, day)].get("ad_clicks") if (ad_pid, day) in days else None,
                    "ad_product_clicks_reason": "" if (ad_pid, day) in days and days[(ad_pid, day)].get("ad_clicks") is not None else "无产品/日期点击原始",
                    "converted_scope": "product" if conv_pid else "",
                    "converted_product_id_reason": "" if conv_pid else ("fbProdId无原值；无法识别转换产品" if "fbProdId" in row else "fbProdId 无原配钥匙；无法识别转换产品"),
                    "converted_product_id": conv_pid,
                    "converted_product_name": (real_value(row.get("fbProductName")) or dump.titles.get(conv_pid, "")) if conv_pid else "",
                    "buyer_country": row.get("countryId") or "",
                    "buyer_level": level_code(row.get("buyerLevel")), "growth_level": level_code(row.get("senderMbrGrowthLevel")),
                    "channel": row.get("channelDisplay") or "",
                    "channel_reason": "" if real_value(row.get("channelDisplay")) else ("channelDisplay 无原值" if "channelDisplay" in row else "保存响应中没有 channelDisplay 键"), "conversion_type": row.get("fbType") or "",
                    "is_repeat": row.get("isRepeat"), "is_low_quality": row.get("isLowQuality"), "is_punish": row.get("isPunish"),
                    "source": "基本事实：%s（商店范围内的转换 AI、campaignType 51）。日期 = chatTime 前 10 个字符（无时区符号）。 "
                              "名称“0”/空白→产品列表标题。没有fbProdId就无法确定转换范围" % CONV_TABLE})
    return out


def l3plus(level):
    return LEVEL_RANK.get(level, -1) >= 3


def buyer_level(it):
    if level_code(it.get("buyerLevel")):
        return level_code(it["buyerLevel"])
    for k, v in sorted((it.get("buyerAttrs") or {}).items()):
        s = str(v).upper()
        if s in LEVEL_RANK:
            return s
        if s.isdigit() and int(s) <= 4:
            return "L" + s
    return ""


def count_str(counter):
    return " ".join("%s:%d" % (k or "?", n) for k, n in counter.most_common())


# -- ad spend and conversions per product ------------------------------------------------------
L1_SOURCE = "广告表fiGrowthClickCnt(L1+Clicks)总和÷clickCnt总和×100(屏L1+Buyer Click Percentage)"


L1_MISSING = "表中没有 L1+ 点击次数 (fiGrowthClickCnt) 列 — 不是 0%"


def l1plus(l1_clicks, clicks, seen=True):
    """L1+ Buyer Click Percentage recomputed from summed counts (never an average of daily rates).
    seen=False: no source row carried fiGrowthClickCnt, so the share is unknown, not 0."""
    if not seen or l1_clicks is None:
        return {"l1plus_click_pct": None, "l1plus_click_numerator": None, "l1plus_click_denominator": clicks, "l1plus_clicks": None, "l1plus_source": L1_MISSING}
    return {"l1plus_click_pct": r2(div(l1_clicks * 100, clicks)), "l1plus_click_numerator": l1_clicks, "l1plus_click_denominator": clicks, "l1plus_clicks": int(l1_clicks),
            "l1plus_source": L1_SOURCE if clicks else "没有点击"}


# whole_site tables cover every campaign (the whole-site campaign table holds Manual type 2 too, and the
# whole-site product clicks = AI + Manual campaign clicks, seen 2026-11-17), so a row there without a
# campaignType is the account total, not AI.
ALL_KIND = "全部（AI+Manual）"
MANUAL_CAMPAIGN_TYPES = {"1", "2"}  # ads report filters: Manual = campaignType 1,2 (AI = 4,10 keyword, 47 whole site, 51 shop)


def campaign_kind(table, row=None):
    """Manual / AI Smart by the row's campaignType when it has one (the whole-site campaign table also
    carries Manual type-2 campaigns, seen 2026-11-17), else by the table name."""
    ctype = str((row or {}).get("campaignType") or "").strip()
    if ctype:
        return "Manual" if ctype in MANUAL_CAMPAIGN_TYPES else "AI Smart"
    return ALL_KIND if "whole_site" in table else "Manual"


def buyer_quality(dump):
    out = []
    # Campaign aggregates use the same dated facts as ads daily --level campaign.
    # Keep account observations separate: account and campaign are overlapping scopes.
    for scope in ("campaign", "account", "product"):
        daily = ar.daily(dump, scope, deduplicate_products=False)
        for row in daily:
            row["month"] = row["date"][:7]
            row["campaign_kind"] = campaign_kind(row["source_table"], row["raw"])
        levels = [("month", ("source_table", "month", "campaign_kind")), ("total", ("source_table", "campaign_kind"))]
        if scope == "campaign":
            levels = [("campaign", ("source_table", "campaign_id", "campaign_kind")), ("kind_total", ("campaign_kind",))]
        for level, keys in levels:
            for key, rows in ar.groups(daily, keys):
                m = ar.metrics(rows)
                out.append({"query_start": dump.start, "query_end": dump.end, "level": level,
                    "scope": scope, "key": key.get("campaign_id") or key.get("month") or "",
                    "campaign_kind": key["campaign_kind"], **m,
                    "spend_usd": m["spend"] if m["spend_currency"] == "USD" else None,
                    "spend_usd_reason": m["usd_reason"], "inquiries_cvr3": m["conversions"],
                    "table": key.get("source_table", ""), "daily_rows": len(rows)})
    return out


def product_performance(dump):
    conv_by = collections.defaultdict(list)
    for c in conversions(dump):
        conv_by[c["ad_product_id"]].append(c)
    out = []
    for key, rows in ar.groups(ar.daily(dump, "product"), ("product_id",)):
        pid = key["product_id"]
        if not pid:
            continue
        m = ar.metrics(rows)
        cv = conv_by[pid]
        out.append({"query_start": dump.start, "query_end": dump.end, **key,
            "product_title": dump.titles.get(pid, ""), **m,
            "spend_actual_usd": m["spend"] if m["spend_currency"] == "USD" else None,
            "spend_actual_usd_reason": m["usd_reason"],
            "spend_actual_source": "每日产品原料cost/costStr总和" if m["spend"] is not None else "日常产品原料中缺少 cost/costStr",
            "ad_inquiries_mcCnt": m["inquiries"], "ad_tm_chats_atmSessionCnt": m["tm_chats"],
            "inquiries_cvr3": m["conversions"],
            "inquiries_source": "mcCnt = 广告查询； cvr3 = 转换（包括查询、TM等）",
            "cost_per_inquiry_source": "no_inquiry" if m["inquiries"] == 0 else "实际成本总和 ÷ mcCnt 总和",
            "cost_basis": "实测" if m["spend"] is not None else "",
            "conv_detail_count": len(cv),
            "conv_detail_growth_levels": count_str(collections.Counter(c["growth_level"] or "?" for c in cv)),
            "conv_detail_countries": count_str(collections.Counter(c["buyer_country"] or "?" for c in cv)),
            **ar.ratio("conv_detail_l3plus_share_pct", "conv_detail_l3plus_count", "conv_detail_denominator",
                       sum(1 for c in cv if l3plus(c["growth_level"])), len(cv), 100),
            "conv_detail_source": "基本事实： " + CONV_TABLE if cv else "",
            "bid_usd": None, "bid_source": "每个产品没有原始出价",
            "daily_rows": len(rows), "cost_filled_rows": sum(r["spend"] is not None for r in rows)})
    out.sort(key=lambda r: (-(r["inquiries_cvr3"] or 0), -(r["clicks"] or 0)))
    return out, []


# -- commands ------------------------------------------------------------------------------------
def q_rows(dump, rows):
    return [{"query_start": dump.start, "query_end": dump.end, **r} for r in rows]


def cmd_inquiry_list(dump, a):
    rows = dump.inquiries
    if a.unread:
        rows = [r for r in rows if r["unread"]]
    if a.type:
        code = {"product": "1", "company": "2", "tm": "6"}[a.type]
        rows = [r for r in rows if str(r["type_code"]) == code]
    if a.country:
        rows = [r for r in rows if r["buyer_country"].upper() == a.country.upper()]
    if a.status is not None:
        rows = [r for r in rows if str(r["reply_status"]) == a.status]
    rows = list(reversed(rows))
    rows = rows[: a.limit] if a.limit else rows
    out = []
    for r in rows:
        # An inquiry's product_id is distinct from the customer's actual visit history.
        ids = r["viewed_product_ids"]
        risk = ["标记为垃圾邮件" if is_true(r["spam"]) else ""]
        if r["buyer_level"]:
            risk.append("等级 " + r["buyer_level"])
        if r["inquiry_count"] not in (None, ""):
            risk.append("inquiryCount %s" % r["inquiry_count"])
        out.append({
            "inquiry_id": r["inquiry_id"], "created_us_pacific": r["created_us_pacific"],
            # three columns first: what the buyer looked at, where from, spam/risk (screen values only)
            "viewed_products": "; ".join("%s %s" % (i, (dump.titles.get(i) or "")[:60]) for i in ids).strip(),
            "buyer_country": r["buyer_country"],
            "risk": " · ".join(x for x in risk if x),
            "spam": r["spam"], "buyer_level": r["buyer_level"], "inquiry_count": r["inquiry_count"], "history_inquiry": r["history_inquiry"],
            "viewed_products_source": "queryCustomerInfo.buyerShopBehaviorInfo.productVisitHistory" if ids else r["viewed_products_reason"],
            "risk_source": "列出垃圾邮件；客户面板spamInquiryMarkedBySupplierCount·addedToBlacklistCount（最近90天）",
            **{k: v for k, v in r.items() if k not in ("inquiry_id", "created_us_pacific", "buyer_country", "spam", "buyer_level",
                                                        "inquiry_count", "history_inquiry", "target_ids")},
        })
    return {"inquiries": q_rows(dump, out)}


def cmd_inquiry_stats(dump, a):
    rows = []
    for dim in ("lead_type", "lead_entry", "device", "buyer_country", "reply_status", "us_date", "buyer_level", "spam"):
        for v, n in collections.Counter(str(q[dim]) for q in dump.inquiries).most_common():
            rows.append({"dimension": dim, "value": v, "inquiries": n})
    return {"inquiry_stats": q_rows(dump, rows)}


def cmd_inquiry_by_product(dump, a):
    counts = collections.Counter(q["inflow"] for q in dump.inquiries)
    rows = [{"inflow": k, "product_title": dump.titles.get(k, ""), "inquiries": n} for k, n in counts.most_common()]
    detail = [{k: q[k] for k in ("inflow", "inquiry_id", "created_us_pacific", "lead_type", "lead_entry", "device", "buyer_country", "buyer_level", "reply_status", "match", "matched_products", "spam", "spam_inquiry_count_90d", "blacklist_count_90d", "viewed_product_ids", "viewed_products_reason")} for q in dump.inquiries]
    return {"inquiry_by_product_counts": q_rows(dump, rows), "inquiry_by_product": q_rows(dump, detail)}




def daily_output(dump, level):
    result = []
    for row in ar.daily(dump, level):
        if level == "campaign":
            campaign = dump.campaigns.get(row["campaign_id"])
            row["campaign_title"] = campaign.get("title") if campaign else ""
            row["campaign_title_reason"] = "" if campaign else "campaign_not_found"
        calculated = ar.metrics([row])
        calculated["spend_usd"] = calculated["spend"] if calculated["spend_currency"] == "USD" else None
        calculated["spend_usd_reason"] = calculated["usd_reason"]
        result.append({**{k: v for k, v in row.items() if k not in calculated}, **calculated})
    return q_rows(dump, result)


def cmd_ads_daily(dump, a):
    rows = daily_output(dump, a.level)
    return {"ad_daily": rows, "daily_coverage": [{
        "level": a.level, "rows": len(rows),
        "cost_filled_rows": sum(r["spend"] is not None for r in rows),
        "inquiries_filled_rows": sum(r["inquiries"] is not None for r in rows),
        "l1plus_filled_rows": sum(r["l1plus_clicks"] is not None for r in rows),
        "operations_filled_rows": sum(r["online_status"] is not None for r in rows),
    }]}


def cmd_ads_campaigns(dump, a):
    return {"campaigns": list(dump.campaigns.values()), "campaign_targets": dump.campaign_targets,
            **({"_exit": 3} if any(r["ok"] is not True for r in dump.campaign_targets) else {})}


def cmd_ads_history(dump, a):
    coverage = ar.history_coverage(dump)
    return {"history": ar.history(dump), "history_coverage": coverage,
            **({"_exit": 3} if any(not r["complete"] for r in coverage) else {})}


def cmd_ads_product_inquiries(dump, a):
    linked = collections.defaultdict(list)
    for inquiry in dump.inquiries:
        # Product identity only. Date coincidences do not prove ad attribution.
        if inquiry["product_id"]:
            linked[inquiry["product_id"]].append(inquiry)
    out = []
    for product in product_performance(dump)[0]:
        matches = linked[product["product_id"]]
        for inquiry in matches or [{}]:
            out.append({**product, "linked_inquiry_count": len(matches),
                "inquiry_id": inquiry.get("inquiry_id"), "inquiry_date": inquiry.get("us_date"),
                "buyer_country": inquiry.get("buyer_country"), "buyer_level": inquiry.get("buyer_level"),
                "link_basis": "联系我们获取原材料ID配套；未确认是否投放广告" if inquiry else "没有具有匹配产品 ID 的原始查询"})
    return {"product_inquiries": out}


def cmd_ads_report(dump, a):
    tables = {level + "_day": daily_output(dump, level)
              for level in ("account", "campaign", "product", "keyword")}
    coverage = ads_period_coverage(dump, tables)
    # Account tables overlap (whole-site and manual scopes). Campaign rows are
    # the established, non-overlapping authority. Old captures without that
    # table fall back to exactly one account source (whole-site preferred).
    total_rows = tables["campaign_day"]
    basis = "campaign_day sum (account tables overlap by source_table)"
    using_campaign = bool(total_rows)
    if not total_rows:
        sources = sorted({row.get("source_table") for row in tables["account_day"]},
                         key=lambda name: ("whole_site" not in (name or ""), name or ""))
        chosen = sources[0] if sources else None
        total_rows = [row for row in tables["account_day"] if row.get("source_table") == chosen]
        basis = "single account_day source_table: " + chosen if chosen else "no_rows"
    account_totals = period_metrics(total_rows)
    authority = "campaign_day" if using_campaign else "account_day"
    requested = coverage["requested_dates"]
    actual = sorted({row.get("date") for row in total_rows if row.get("date")})
    missing = [day for day in requested if day not in actual]
    total_coverage = {**coverage["table_coverage"].get(authority, {}),
                      "rows": len(total_rows), "covered_dates": actual, "missing_dates": missing,
                      "first_date": actual[0] if actual else None,
                      "last_date": actual[-1] if actual else None,
                      "missing_date_reasons": [{"date": day, "reason":
                          ("after_server_range" if coverage.get("server_available_until") and
                           day > coverage["server_available_until"] else
                           "no_raw_rows" if coverage.get("server_available_until") else "unknown")}
                          for day in missing]}
    coverage["table_coverage"][authority] = total_coverage
    coverage.update(covered_dates=actual, missing_dates=missing,
                    missing_date_reasons=total_coverage["missing_date_reasons"])
    if missing:
        coverage.update(incomplete=True, reason="partial_period")
    else:
        coverage.pop("incomplete", None)
        coverage.pop("reason", None)
    return {**tables, **coverage,
            "account_spend_basis": basis,
            "period_totals": account_totals,
            "period_total_basis": ("no_rows" if not total_rows else
                                   "covered_dates_only" if total_coverage["missing_dates"] else "requested_period"),
            # A seven-day value is deliberately unknown when even one requested date has no raw row.
            "seven_day_totals": None if total_coverage["missing_dates"] else account_totals}


def _iso_dates(start, end):
    if not start or not end:
        return []
    first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    return [(first + dt.timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]


def _server_available_until(dump):
    """Latest endDateTime advertised by ads filter metadata (not the request body)."""
    found = []

    def visit(value, in_query=False):
        if isinstance(value, dict):
            query = in_query or "queryResult" in value
            for key, child in value.items():
                if query and key == "endDateTime" and isinstance(child, str) and re.match(r"^\d{4}-\d{2}-\d{2}", child):
                    found.append(child[:10])
                visit(child, query or key == "queryResult")
        elif isinstance(value, list):
            for child in value:
                visit(child, in_query)

    for record in dump.records("ads-report"):
        # Filter metadata is a response. Request payload times must not be mistaken for availability.
        visit((record.get("json") or {}).get("data"))
    return max(found) if found else None


def period_metrics(rows):
    """Account-period metrics with currency-safe spend aggregation."""
    if not rows:
        result = ar.metrics([])
        result["spend_usd"] = None
        return result
    result = ar.metrics(rows)
    # Keep the historical aliases consumed by report clients.
    result["spend_usd"] = result["spend"] if result.get("spend_currency") == "USD" else None
    return result


def ads_period_coverage(dump, tables):
    requested = _iso_dates(dump.start, dump.end)
    available_until = _server_available_until(dump)
    by_table = {}
    for name, rows in tables.items():
        actual = sorted({str(row.get("date") or "")[:10] for row in rows if row.get("date")})
        missing = [day for day in requested if day not in actual]
        missing_reasons = [{"date": day, "reason": ("after_server_range" if available_until and day > available_until
                                                       else "no_raw_rows" if available_until else "unknown")}
                           for day in missing]
        by_table[name] = {"rows": len(rows), "first_date": actual[0] if actual else None,
                          "last_date": actual[-1] if actual else None, "covered_dates": actual,
                          "missing_dates": missing, "missing_date_reasons": missing_reasons,
                          **({"reason": "no_raw_rows"} if not rows else {})}
    # Account rows are the only account-total authority; campaign/product/keyword tables may be sparse by nature.
    covered = by_table["account_day"]["covered_dates"]
    missing = by_table["account_day"]["missing_dates"]
    reasons = [{"date": day, "reason": ("after_server_range" if available_until and day > available_until
                                                   else "no_raw_rows" if available_until else "unknown")}
               for day in missing]
    return {"report_timezone": "America/Los_Angeles",
            "server_timezone_note": "服务器元中没有时区",
            "requested_dates": requested, "covered_dates": covered, "missing_dates": missing,
            "missing_date_reasons": reasons, "table_coverage": by_table,
            "server_available_until": available_until,
            **({"incomplete": True, "reason": "partial_period"} if missing else {})}


def range_completeness(dump):
    """Per ads report table and query window: rows got vs totalRows the API reported."""
    from urllib.parse import parse_qs
    seen = {}
    errors = {}
    for r in dump.records("ads-report"):
        rp = r.get("replay") or {}
        if rp.get("kind") != "range":
            continue
        try:
            d = json.loads(parse_qs(r.get("body") or "").get("data", ["{}"])[0])
        except ValueError:
            continue
        request_key = (rp.get("table") or d.get("tableName", ""), json.dumps(d.get("filters") or [], sort_keys=True), rp.get("start"), rp.get("end"), rp.get("page", 1), (d.get("time") or {}).get("granularity", "DAY"))
        error = response_error(r)
        if error:
            errors[request_key] = {"table": rp.get("table") or d.get("tableName", ""), "range_table_key": rp.get("tag") or "",
                           "window_start": rp.get("start"), "window_end": rp.get("end"), "rows_got": None, "rows_total_api": None,
                           "complete": "NO (capture failed)", "reason": error}
            continue
        errors.pop(request_key, None)
        q = r["json"]["data"]["queryResult"]
        key = (d.get("tableName", ""), json.dumps(d.get("filters") or [], ensure_ascii=False), rp.get("start"), rp.get("end"), (d.get("time") or {}).get("granularity", "DAY"))
        size = int((d.get("page") or {}).get("size") or len(q["detailList"]) or 1)
        if rp.get("split"):  # per-day refetch of a table whose pages repeated rows: folded into its window below
            key = ("split",) + key
        e = seen.setdefault(key, {"tag": rp.get("tag") or "", "covered": 0, "total": 0, "pages": 0, "rows": 0, "distinct": set()})
        e["covered"] = max(e["covered"], (int(rp.get("page") or 1) - 1) * size + len(q["detailList"]))
        e["rows"] += len(q["detailList"])
        e["distinct"] |= {json.dumps(row, sort_keys=True) for row in q["detailList"]}
        e["total"] = max(e["total"], int(fnum(q.get("totalRows"))))
        e["pages"] += 1
    split = collections.defaultdict(dict)
    for key in [k for k in seen if k[0] == "split"]:
        _, table, filters, day, _end, granularity = key
        split[(table, filters, granularity)][day] = seen.pop(key)
    out = []
    for (table, filters, start, end, granularity), e in sorted(seen.items()):
        # distinct rows, not last page x size: pages that repeat rows (unstable API order) leave rows unfetched
        distinct, days = set(e["distinct"]), split.get((table, filters, granularity), {})
        inside = {day: x for day, x in days.items() if start <= day <= end}
        for x in inside.values():
            distinct |= x["distinct"]
        span = (dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days + 1 if start and end else 0
        days_ok = sum(1 for x in inside.values() if len(x["distinct"]) >= x["total"])
        got = len(distinct)
        ok = got == e["total"] and (days_ok == span if inside else e["rows"] == got)
        out.append({"table": table, "range_table_key": e["tag"], "filters": filters, "window_start": start, "window_end": end, "granularity": granularity,
                    "rows_got": got, "rows_total_api": e["total"], "pages": e["pages"] + sum(x["pages"] for x in inside.values()),
                    "repeated_rows": e["rows"] - len(e["distinct"]), "last_page_reach": e["covered"],
                    "split_days": "%d/%d" % (days_ok, span) if inside else "",
                    "complete": "yes" if ok else "NO (%d short)" % max(e["total"] - got, 0) if got < e["total"] else
                                "NO（每日回忆%d/%d天）" % (days_ok, span) if inside else "NO (count or duplicate mismatch)"})
    for directory in dump.dirs:
        for meta in dump._manifest(directory).get("pages", []):
            if not isinstance(meta, dict) or meta.get("key") != "ads-report":
                continue
            tags = {(r.get("replay") or {}).get("tag") for r in ia.rows(os.path.join(directory, "raw", "ads-report.jsonl"))}
            missing = set(meta.get("rangeTables") or []) - tags
            if meta.get("status") != "ok" or meta.get("rangeIncomplete") or missing:
                errors[(directory, "manifest")] = {"table": "", "range_table_key": ",".join(sorted(missing)), "rows_got": None, "rows_total_api": None,
                               "complete": "NO (capture incomplete)", "reason": "清单：广告票采集失败/不完整；需要再次收集"}
    if not out and not errors and "ads-report" in dump.pages():
        errors["missing"] = {"table": "", "range_table_key": "", "rows_got": None, "rows_total_api": None,
                             "complete": "NO (no range response)", "reason": "未收集广告期请求响应；无法确认第 0 行"}
    return out + list(errors.values())




def cmd_ads_tables(dump, a):
    """Every ads table in full: all columns as the API returns them, one CSV per table, plus a
    completeness table (rows got vs API totalRows per window) and the campaign list."""
    out = {}
    for table, rows in sorted(dump.ad_tables.items()):
        out["table_" + table] = q_rows(dump, rows)
    camps = list(dump.campaigns.values())
    if camps:
        out["campaigns"] = q_rows(dump, camps)
    for (page, endpoint), info in sorted(dump.product_cost_tables.items()):
        name = "product_cost_%s_%s" % (page, re.sub(r"[^A-Za-z0-9]+", "_", endpoint.split("/")[-1])[:40])
        out[name] = q_rows(dump, [{"source": "%s %s" % (page, endpoint), **r} for r in info["rows"]])
    comp = range_completeness(dump)
    out["completeness"] = comp
    short = [c for c in comp if c["complete"] != "yes"]
    head = "广告表%d，行和%d。 " % (len(dump.ad_tables), sum(len(r) for r in dump.ad_tables.values()))
    head += ("全部收到最多totalRows。\n" if comp and not short else
             ("%d 少收到的选票（完整性表） — 如果再次运行相同的命令，它们将被继承。\n" % len(short)) if short else
             "广告报告范围 0 响应 — 登录·帐户·Aside 验证。\n")
    out["_head"] = head
    if short or not comp:
        out["_exit"] = 3
    return out


def cmd_ads_products(dump, a):
    return {"product_ad_performance": product_performance(dump)[0]}


def conversion_summary(dump, rows):
    camp = [r for r in ar.daily(dump, "campaign") if str(r["raw"].get("campaignType") or "") == "51"]
    camp_metrics = ar.metrics(camp)
    camp_cost = camp_metrics["spend"] if camp_metrics["spend_currency"] == "USD" else None
    camp_conv = ar.total(camp, "conversions")
    kept = [c for c in rows if not is_true(c["is_repeat"]) and not is_true(c["is_punish"])]
    has_channel = any("channelDisplay" in r for r in dump.ad_tables.get(CONV_TABLE, []))
    return {"query_start": dump.start, "query_end": dump.end,
            "campaign_table_conversions": camp_conv, "campaign_table_l3plus": ar.total(camp, "l3plus_inquiries"),
            "campaign_table_source": "实测：%s cvr3·l3PlusCvr3每日总和（与屏幕Conversions·L3+同表）" % CAMPAIGN_TABLES[0],
            "campaign_spend_usd": r2(camp_cost),
            "campaign_spend_by_currency": camp_metrics["spend_by_currency"],
            "campaign_spend_usd_reason": camp_metrics["usd_reason"],
            **ar.ratio("spend_per_conversion_usd", "conversion_cost_sum", "conversion_count", camp_cost, camp_conv),
            "detail_rows": len(rows),
            "detail_l3plus_buyer_level": sum(1 for c in rows if l3plus(c["buyer_level"])),
            "detail_l3plus_growth_level": sum(1 for c in rows if l3plus(c["growth_level"])),
            "detail_valid_conversions": len(kept),
            "detail_l3plus": sum(1 for c in rows if l3plus(c["growth_level"])),
            "detail_count_source": "规范原始行聚合：事例数=除isRepeat·isPunish以外的行，L3+=senderMbrGrowthLevel L3或更多（所有行）。 "
                                      "屏幕规格卡显示senderMbrGrowthLevel",
            "by_type": count_str(collections.Counter(c["conversion_type"] for c in rows)),
            "by_scope": count_str(collections.Counter(c["converted_scope"] or "?" for c in rows)),
            "by_growth_level": count_str(collections.Counter(c["growth_level"] or "?" for c in rows)),
            "by_buyer_level": count_str(collections.Counter(c["buyer_level"] or "?" for c in rows)),
            "channel_source": "channelDisplay" if has_channel else "无：响应行中没有 channelDisplay 键（屏幕设置名称）",
            "source": "广告系列广告支出或原始转化 无或转化 0" if div(camp_cost, camp_conv) is None else "规格=%s，广告费用=%s费用总和÷cvr3总和" % (CONV_TABLE, CAMPAIGN_TABLES[0])}


def cmd_ads_conversions(dump, a):
    rows = conversions(dump)
    return {"conversion_summary": [conversion_summary(dump, rows)], "conversions": rows}




def cmd_keywords(dump, a):
    rows = []
    for t, r in dump.rows_of(tuple(t for t in dump.ad_tables if "keyword" in t or "searchword" in t)):
        rows.append({"source": "ads " + t, "keyword": r.get("keyword") or r.get("searchWord"), "product_id": r.get("productId", ""), "period": r.get("timeUs", ""),
                     "impressions": r.get("impsCnt"), "clicks": r.get("clickCnt"), "ad_impressions": "", "ad_clicks": "",
                     "cpc_usd": r.get("cpc"), "cost_usd": r.get("cost"), "bid_usd": next((r[k] for k in r if "bid" in k.lower()), "")})
    for r in dump.analytics_keywords:
        rows.append({"source": "analytics-keyword getKeywords", "keyword": r.get("keyword") or r.get("kw"), "product_id": "", "period": "",
                     "impressions": r.get("pv") or r.get("views"), "clicks": r.get("clk") or r.get("clicks"), "ad_impressions": "", "ad_clicks": "",
                     "cpc_usd": "", "cost_usd": "", "bid_usd": ""})
    for k in dump.keyword_effect:
        rows.append({"source": "analytics-product keywordEffect", "keyword": k["keyword"], "product_id": k["product_id"], "period": k["month"],
                     "impressions": int(k["views"]), "clicks": int(k["clicks"]), "ad_impressions": int(k["ad_views"]), "ad_clicks": int(k["ad_clicks"]),
                     "cpc_usd": "", "cost_usd": "", "bid_usd": ""})
    rows.sort(key=lambda r: -(fnum(r["clicks"]) * 1000 + fnum(r["impressions"])))
    idx = keyword_index_rows(dump)
    result = {"keywords": q_rows(dump, rows), "keyword_index": idx}
    coverage = [row for row in collection_coverage(dump) if row['page'] == 'keyword-index']
    if coverage:
        result['keyword_index_coverage'] = coverage
        if any(not row['complete'] for row in coverage):
            result['_exit'] = 5
    return result


def cmd_bids(dump, a):
    rows = [{"level": "campaign", **c} for c in dump.campaigns.values()]
    for r in ad_keyword_rows(dump):
        if r["bid"] is not None:
            rows.append({"level": "keyword", "keyword": r["keyword"], "product_id": r["product_id"],
                         "bid_field": r["table"] + "." + r["bid_field"], "bid_usd": r["bid"]})
    if not any(r["level"] == "keyword" for r in rows):
        rows.append({"level": "keyword", "bid_field": "", "bid_usd": "", "note": "无关键字出价字段：广告关键字表的 %d 行" % sum(len(v) for t, v in dump.ad_tables.items() if "keyword" in t)})
    return {"bids": q_rows(dump, rows)}




def cmd_ads_quality(dump, a):
    return {"buyer_quality": buyer_quality(dump)}


def collection_coverage(dump):
    """Expose observed counts and failure reasons without turning missing rows into zero."""
    rows = []
    for directory in dump.dirs:
        for page in dump._manifest(directory).get('pages', []):
            if dump.selected(directory, page['key']) == []:
                continue
            for coverage in page.get('coverage', []):
                complete = coverage.get('complete') is True
                reason = coverage.get('reason') or ('' if complete else '; '.join(page.get('notes', [])))
                count = coverage.get('rowsGot')
                if count is None and not reason:
                    reason = "响应不提供行数组"
                rows.append({'page': page['key'], 'request': coverage.get('table'),
                             'status': 'ok' if complete else page.get('status', 'incomplete'),
                             'rows': count if count is not None else '',
                             'api_total': coverage.get('totalRows') if coverage.get('totalRows') is not None else '',
                             'complete': complete, 'reason': reason})
    return rows


# -- data advisor product analyzer -----------------------------------------------------------------
PRODUCT_METRICS = (("views", "sumProdShowNum"), ("clicks", "sumProdClickNum"), ("visitors", "sumProdVisitorCnt"),
                   ("add_to_favorite", "fav"), ("shared", "share"), ("add_to_compare", "cmp"), ("inquiries", "sumProdFbNum"),
                   ("inquiry_buyers", "mcFbUv"))


def period_bounds(granularity, key):
    """Tag suffix -> (first day, last day) of that data advisor period."""
    if granularity == "week":
        s = dt.date.fromisoformat(key)
        return s, s + dt.timedelta(days=6)
    s = dt.date.fromisoformat(key + "-01")
    return s, (s.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)


LIST_API_SELECTED_MAX = {"month": 3, "week": 12}  # getVipEffectiveProductsAndStats gives a product list only here
LIST_API_WINDOW_REASON = "product_list_api_window"


def replay_selected(record):
    """The data advisor period index a record was fetched with: replay.selected (new dumps), else the request
    URL query, else the body. Blank when none of them carries it — never derived from tag or today's date."""
    from urllib.parse import parse_qs, urlsplit
    rp = record.get("replay") or {}
    if rp.get("selected") not in (None, ""):
        return str(rp["selected"])
    q = parse_qs(urlsplit(record.get("url") or "").query)
    if q.get("selected"):
        return q["selected"][0]
    body = record.get("body")
    if isinstance(body, dict) and body.get("selected") not in (None, ""):
        return str(body["selected"])
    if isinstance(body, str) and body:
        b = parse_qs(body)
        if b.get("selected"):
            return b["selected"][0]
    return ""


def advisor_periods(dump, granularity):
    """{period key: {product id: product dict}} for product_stats.<granularity>.<key> replays touching start..end.

    Side tables (advisor_periods.last): per period `visit_counts` (summary totalVisitProductCount),
    `summary` (raw summary counts), and `selected` (replay params selected, the data advisor period index)."""
    prefix = "product_stats.%s." % granularity
    out = collections.defaultdict(dict)
    summaries, visit_counts, summary, selected, stats_dates, queried = {}, {}, {}, {}, collections.defaultdict(list), set()
    for r in dump.records("analytics-product"):
        rp = r.get("replay") or {}
        tag = rp.get("tag") or ""
        if tag.startswith("product_summary.%s." % granularity):
            data = ((r.get("json") or {}).get("data")) or {}
            k = tag.rsplit(".", 1)[1] if granularity == "month" else tag[len("product_summary.week."):]
            summaries[k] = (data.get("statDate") or {}).get("value")
            if summaries[k] and summaries[k] not in stats_dates[k]:
                stats_dates[k].append(summaries[k])
            visit_counts[k] = (data.get("totalVisitProductCount") or {}).get("value")
            summary[k] = {name: (data.get(name) or {}).get("value")
                          for name in ("totalProductCount", "totalVisitProductCount", "totalFbProductCount")}
        if tag.startswith(prefix) and replay_selected(r) not in (None, ""):
            selected.setdefault(tag[len(prefix):], replay_selected(r))
        if not tag.startswith(prefix):
            continue
        key = tag[len(prefix):]
        first, last = period_bounds(granularity, key)
        if (dump.end and first.isoformat() > dump.end) or (dump.start and last.isoformat() < dump.start):
            continue
        queried.add(key)
        for p in ((((r.get("json") or {}).get("value") or {}).get("products") or {}).get("data")) or []:
            out[key].setdefault(str(p.get("id")), p)
    advisor_periods.last = {"visit_counts": visit_counts, "summary": summary, "selected": selected,
                            "statDates": stats_dates, "queried": queried}
    return out, summaries


def cmd_analytics_products(dump, a):
    gran = a.granularity or "week"
    periods, summaries = advisor_periods(dump, gran)
    keys = sorted(periods)
    covered = (period_bounds(gran, keys[0])[0].isoformat(), period_bounds(gran, keys[-1])[1].isoformat()) if keys else ("", "")
    head = {"query_start": dump.start, "query_end": dump.end, "covered_start": covered[0], "covered_end": covered[1],
            "granularity": gran, "periods": len(keys)}
    agg = collections.defaultdict(lambda: collections.defaultdict(float))
    info, kw_rows = {}, []
    for key in keys:
        for pid, p in periods[key].items():
            a_ = agg[pid]
            for name, field in PRODUCT_METRICS:
                a_[name] += fnum(p.get(field))
            a_["periods_listed"] += 1
            info[pid] = p
            for k in p.get("keywordEffect") or []:
                kw_rows.append({**head, "period": key, "product_id": pid, "keyword": k.get("keyword"), "views": int(fnum(k.get("views"))),
                                "clicks": int(fnum(k.get("clicks"))), "p4p_views": int(fnum(k.get("p4pViews"))),
                                "p4p_clicks": int(fnum(k.get("p4pClicks"))), "p4p_campaign_status": k.get("p4pCampaignStatus"),
                                "is_p4p_keyword": k.get("isP4pKeyword")})
    rows = []
    for pid, m_ in agg.items():
        p = info[pid]
        owner = (p.get("fullName") or "").strip() or " ".join(x for x in (p.get("firstName"), p.get("lastName")) if x and x.strip())
        rows.append({**head, "product_id": pid, "product_title": p.get("subject") or dump.titles.get(pid, ""), "owner": owner,
                     **{name: int(m_[name]) for name, _f in PRODUCT_METRICS},
                     "ctr_pct": r2(div(m_["clicks"] * 100, m_["views"])),
                     "inquiry_rate_pct": r2(div(m_["inquiries"] * 100, m_["visitors"])),
                     "visitors_note": "按时段划分的访客人数总和（多个时段的相同访客重叠）" if len(keys) > 1 else "",
                     "is_p4p_product": p.get("isP4pProd"), "is_p4p": p.get("isP4p"), "is_kwa_search": p.get("isKwSearch"),
                     "periods_listed": int(m_["periods_listed"]),
                     "source": "mydata getVipEffectiveProductsAndStats statisticsType=%s（选择=按期间）" % gran})
    rows.sort(key=lambda r: (-r["views"], -r["clicks"]))
    totals = {**head, **{name: sum(r[name] for r in rows) for name, _f in PRODUCT_METRICS}, "products": len(rows)}
    totals["ctr_pct"] = r2(div(totals["clicks"] * 100, totals["views"]))
    totals["inquiry_rate_pct"] = r2(div(totals["inquiries"] * 100, totals["visitors"]))
    if not keys:
        totals["note"] = "此转储中没有单位产品记录 %s：需要使用分析产品 --granularity %s 进行实时转储" % (gran, gran)
    vc, queried = advisor_periods.last["visit_counts"], advisor_periods.last["queried"]
    summ, sel = advisor_periods.last["summary"], advisor_periods.last["selected"]
    max_selected = LIST_API_SELECTED_MAX.get(gran)
    checks, out_of_window, mismatched = [], [], []
    for k in sorted(queried | set(keys)):
        with_visitors = sum(1 for p in periods.get(k, {}).values() if fnum(p.get("sumProdVisitorCnt")) > 0)
        raw_sel = sel.get(k, "")
        try:
            n_sel = int(raw_sel) if raw_sel not in (None, "") else None
        except (TypeError, ValueError):
            n_sel = None
        available = (n_sel <= max_selected) if n_sel is not None else ""
        if available is False:
            out_of_window.append(k)
        first, last = period_bounds(gran, k)
        sd = (summaries.get(k, "") or "")[:10]
        matches = (sd in (first.isoformat(), last.isoformat())) if sd else ""
        if matches is False:
            mismatched.append(k)
        s_ = summ.get(k) or {}
        checks.append({**head, "period": k, "products": len(periods.get(k, {})), "products_with_visitors": with_visitors,
                       "selected": raw_sel,
                       "available": available,
                       "reason": LIST_API_WINDOW_REASON if available is False else "",
                       "summary_products": s_.get("totalProductCount", ""),
                       "summary_statDate": summaries.get(k, ""),
                       "summary_statDate_all": ", ".join(x for x in (advisor_periods.last["statDates"].get(k) or []) if x),
                       "statDate_matches": matches,
                       "summary_visit_products": vc.get(k, ""),
                       "summary_inquiry_products": s_.get("totalFbProductCount", ""),
                       "visit_products_match": (with_visitors == int(fnum(vc[k]))) if vc.get(k) not in (None, "") else "",
                       "check_rule": "摘要 如果 statDate 是该期间的开始或最后一天（周按比例缩小到最后一天），则 statDate 是正确的标签； "
                                     "最新的列表是每月 12 万、每周 12 万（其他为产品数量汇总）。"})
    notes = []
    if out_of_window:
        notes.append("%s：无按产品列出（列表 API 每月仅限 3 个，每周 12 个）。在analytics_periods中汇总产品数以万计" % ", ".join(out_of_window))
    if mismatched:
        notes.append("期间标签不匹配：%s" % ", ".join(mismatched))
    if notes:
        totals["note"] = "; ".join(x for x in [totals.get("note")] if x) + ("; " if totals.get("note") else "") + "; ".join(notes)
    cmd_analytics_products.partial = {"out_of_window": out_of_window, "mismatched": mismatched}
    kw_rows.sort(key=lambda r: (-r["views"], r["product_id"]))
    return {"analytics_summary": [totals], "analytics_periods": checks, "analytics_products": rows, "analytics_product_keywords": kw_rows}


# -- keyword index + keyword recommendation --------------------------------------------------------
KW_STOP = {"the", "and", "for", "with", "from", "made", "korea", "korean", "new", "best", "top", "hot", "sale", "pcs", "set",
           "ml", "oem", "odm", "private", "label", "wholesale", "factory", "supplier", "price", "free", "sample", "custom"}
KW_TOKEN = re.compile(r"[a-z][a-z0-9\-]+")


def kw_norm(s):
    return " ".join(str(s or "").lower().split())


def kw_tokens(s):
    return [t for t in KW_TOKEN.findall(kw_norm(s)) if len(t) >= 3 and t not in KW_STOP]


def keyword_index_rows(dump):
    """Keyword Index (Analytics > Keyword Index, vip/kwIndex/searchWords) rows: search index = pv,
    seller scale (competition) = resultCnt. Window = nd (e.g. 30d), not --start/--end."""
    out, seen = [], set()
    for r in dump.records("keyword-index"):
        rp = r.get("replay") or {}
        tag = rp.get("tag") or ""
        if not tag.startswith("kwindex."):
            continue
        seed = tag[len("kwindex."):]
        from urllib.parse import urlparse, parse_qs
        nd = (parse_qs(urlparse(r.get("url") or "").query).get("nd") or [""])[0]
        data = (r.get("json") or {}).get("data")
        for k in data if isinstance(data, list) else []:
            kw = k.get("queryRaw") or k.get("query")
            if not kw or (seed, kw_norm(kw)) in seen:
                continue
            seen.add((seed, kw_norm(kw)))
            pct = lambda v: None if v is None else r2(fnum(v) * 100)
            out.append({"seed": seed, "nd": nd, "keyword": kw, "search_index": k.get("pv"), "seller_scale": k.get("resultCnt"),
                        "click_rate_pct": pct(k.get("clickRate")), "click_rate_raw": k.get("clickRate"),
                        "click_rate_pct_numerator": None, "click_rate_pct_denominator": None,
                        "search_index_change_pct": pct(k.get("pvCrc")), "search_index_change_raw": k.get("pvCrc"),
                        "seller_scale_change_pct": pct(k.get("resultCntCrc")), "seller_scale_change_raw": k.get("resultCntCrc"),
                        "seller_scale_change_pct_numerator": None, "seller_scale_change_pct_denominator": None,
                        "search_index_change_pct_numerator": None, "search_index_change_pct_denominator": None,
                        "ratio_source": "Keyword 指数仅返回比率。没有原始分子或分母", "in_our_product_name": k.get("isInProdName"),
                        "is_our_product_keyword": k.get("isProdKeyword"), "is_ad_keyword": k.get("isP4pKeyword"),
                        "ad_campaign_status": k.get("p4pCampaignStatus"),
                        "trend": " ".join(str(x) for x in (k.get("trends") or []))})
    return out


AD_KW_TABLES = ("component_ggs_offline_keyword", "component_ggs_offline_searchword")


def ad_keyword_rows(dump):
    """Ad report Word Report rows (Optional Keywords + Search Terms), per keyword x day."""
    rows = []
    for t, r in dump.rows_of(AD_KW_TABLES):
        kw = r.get("keyword") or r.get("searchWord") or r.get("word")
        if not kw:
            continue
        bid_key = next((k for k in ("bidPrice", "bid", "maxPrice", "bidRate") if r.get(k) not in (None, "")), None)
        value = lambda *keys: next((fnum(r[k]) for k in keys if r.get(k) not in (None, "")), None)
        rows.append({"table": t, "kind": "搜索词" if "searchword" in t else "关键词", "keyword": kw, "product_id": str(r.get("productId") or ""),
                     "day": r.get("timeUs") or "", "impressions": value("impsCnt"), "clicks": value("clickCnt"),
                     "cost": value("cost"), "inquiries": value("cvr3", "businessLeadsCnt"),
                     "l1plus_clicks": value("fiGrowthClickCnt"), "bid": r.get(bid_key) if bid_key else None, "bid_field": bid_key or ""})
    return rows


def kw_grams(s):
    toks = kw_tokens(s)
    return set(toks) | {" ".join(toks[i:i + 2]) for i in range(len(toks) - 1)}


def brand_tokens(titles):
    """Words in >= 90% of >= 3 titles: the shop's brand, not a product feature."""
    if len(titles) < 3:
        return set()
    c = collections.Counter(t for title in titles.values() for t in set(kw_tokens(title)))
    return {t for t, n in c.items() if n >= 0.9 * len(titles)}


def keyword_seeds(dump, max_seeds=5, product=None):
    """Seed head terms for Keyword Index, each with its basis. Only from our own data.
    With product: its top 2 own buyer search terms, then its title words (its features): in its search
    terms first, then shared by more of our titles (category words over one-off names), then title order. Without: terms in >= 2 distinct buyer search terms of our products that
    also appear in a product title; without search terms, title words in >= 2 titles but not brand-like."""
    titles = {pid: kw_norm(t) for pid, t in dump.titles.items() if t}
    brand = brand_tokens(titles)
    if product:
        own = collections.defaultdict(lambda: [0, 0])
        for k in dump.keyword_effect:
            if k["product_id"] == product and (k["views"] or k["clicks"]):
                own[kw_norm(k["keyword"])][0] += k["clicks"]
                own[kw_norm(k["keyword"])][1] += k["views"]
        terms = [kw_tokens(q) for q in own]
        seeds = [{"seed": q, "basis": "产品%s流入搜索词（点击%d·印象%d）" % (product, c, v)}
                 for q, (c, v) in sorted(own.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))[:2]]
        common = collections.Counter(t for title in titles.values() for t in set(kw_tokens(title)))
        order = [t for t in dict.fromkeys(kw_tokens(titles.get(product, ""))) if t not in brand]
        hits = {t: sum(1 for q in terms if t in q) for t in order}
        ranked = sorted(order, key=lambda t: (-hits[t], -common[t], order.index(t)))
        for t in ranked:
            if len(seeds) >= max_seeds:
                break
            if t not in {x["seed"] for x in seeds}:
                seeds.append({"seed": t, "basis": "产品%s标题词（在产品标题%d%s中）" % (
                    product, common[t], "，该产品包含在 %d 传入搜索词中。" % hits[t] if hits[t] else "")})
        return seeds
    in_titles = lambda term: sum(1 for t in titles.values() if re.search(r"\b%s\b" % re.escape(term), t))
    cand = collections.Counter()
    for q in {kw_norm(k["keyword"]) for k in dump.keyword_effect if k["views"] or k["clicks"]}:
        cand.update(kw_grams(q))
    seeds = []
    for g, n in sorted(cand.items(), key=lambda kv: (-kv[1], len(kv[0].split()), kv[0])):
        if n < 2:
            break
        m = in_titles(g)
        if m:
            seeds.append({"seed": g, "basis": "包含在我们传入的搜索词 %d 和产品标题 %d (Product Analyzer keywordEffect) 中" % (n, m)})
        if len(seeds) >= max_seeds:
            break
    if not seeds and titles:
        c = collections.Counter(t for title in titles.values() for t in set(kw_tokens(title)))
        for g, n in c.most_common():
            if n < 2:
                break
            if g in brand:
                continue
            seeds.append({"seed": g, "basis": "包含在产品标题 %d 中（无传入搜索词）" % n})
            if len(seeds) >= max_seeds:
                break
    return seeds


def kw_products(dump):
    """Products to pick from: id, title, search views/clicks (Product Analyzer keywordEffect sum), inquiries."""
    agg = collections.defaultdict(lambda: [0, 0])
    for k in dump.keyword_effect:
        agg[k["product_id"]][0] += k["views"]
        agg[k["product_id"]][1] += k["clicks"]
    ad = product_ad_numbers(dump)
    rows = [{"产品编号": pid, "标题": dump.titles.get(pid, ""), "搜索展示次数": int(agg[pid][0]), "点击搜索": int(agg[pid][1]),
             "点击广告": ad[pid]["clicks"] if pid in ad else None, "广告查询": ad[pid]["inquiries"] if pid in ad else None}
            for pid in sorted(set(dump.titles) | set(agg))]
    rows.sort(key=lambda r: (-r["点击搜索"], -(r["点击广告"] or 0), -r["搜索展示次数"], r["产品编号"]))
    return rows


def product_ad_numbers(dump):
    """{product id: ad impressions, clicks, inquiries (cvr3), L1+ clicks} summed over the period (ad product tables)."""
    out = {}
    for _, r in dump.product_rows:
        pid = str(r.get("productId") or "")
        if not pid:
            continue
        o = out.setdefault(pid, {"impressions": 0, "clicks": 0, "inquiries": 0, "l1plus_clicks": 0})
        for col, raw in (("impressions", "impsCnt"), ("clicks", "clickCnt"),
                         ("inquiries", "cvr3"), ("l1plus_clicks", "fiGrowthClickCnt")):
            o[col] = None if o[col] is None or r.get(raw) in (None, "") else o[col] + int(fnum(r[raw]))
    return out


def product_line(dump, pid, nums):
    """One line of this product's own period numbers (product level, not per keyword) and why keyword cells are blank."""
    _, ad_kw, _, own = nums
    a = product_ad_numbers(dump).get(pid)
    parts = []
    if a:
        show = lambda v: "" if v is None else str(v)
        pct = lambda n, d: show(r2(div(n * 100, d))) if n is not None else ""
        parts.append("广告曝光 %s·点击 %s·CTR %s%%·询价 %s·L1+ %s%%(L1+点击 %s)" % (
            show(a["impressions"]), show(a["clicks"]), pct(a["clicks"], a["impressions"]),
            show(a["inquiries"]), pct(a["l1plus_clicks"], a["clicks"]), show(a["l1plus_clicks"])))
        if any(v is None for v in a.values()):
            parts.append("空白：缺少广告产品标签原始数字")
    else:
        parts.append("该产品不在广告产品列表中")
    v = sum(o["views"] for o in own[pid].values())
    c = sum(o["clicks"] for o in own[pid].values())
    parts.append("搜索流入量（Product Analyzer），曝光量%d，点击量%d，搜索词%d" % (v, c, len(own[pid])))
    kw_rows = len(ad_kw.get(pid, {}))
    parts.append("广告关键字/搜索词表中的该产品行 %d%s" % (kw_rows, "" if kw_rows else " → 每个关键字（出价、询价、L1+）的广告位为空白。"))
    return "该产品的总期限（产品单位）： " + " · ".join(parts) + "\n"


def resolve_product(dump, query):
    """--product value -> matching product ids (exact id, else case-insensitive part of the title)."""
    q = str(query or "").strip()
    ids = {r["产品编号"] for r in kw_products(dump)}
    if q in ids:
        return [q]
    low = q.lower()
    return [pid for pid in sorted(ids) if low and low in (dump.titles.get(pid) or "").lower()]


KW_SCORE_FORMULA = ("得分 = 搜索量² ÷ 竞争度 "
                    "（搜索量² ÷ 竞争度 = KEI，搜索量越大，卖家越少）")
KW_COLS = ("关键词", "分数", "搜索量", "竞争（卖家数量）", "出价 USD", "曝光", "单击", "CTR %", "询问", "L1+ %")


def keyword_numbers(dump):
    """Numbers per keyword: Keyword Index (search volume, sellers), ad Word Report per product
    (inquiries, L1+ clicks, bid), Product Analyzer per product (views, clicks)."""
    idx = {}
    for k in keyword_index_rows(dump):
        if k["search_index"] not in (None, "") and k["seller_scale"] not in (None, ""):
            idx.setdefault(kw_norm(k["keyword"]), k)
    ad = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(float)))
    bid = {}
    ad_rows = ad_keyword_rows(dump)
    sources = {}
    for r in ad_rows:
        k = (r["product_id"], kw_norm(r["keyword"]))
        if k not in sources or r["table"].endswith("_keyword"):
            sources[k] = r["table"]
    for r in ad_rows:
        key = kw_norm(r["keyword"])
        if r["table"] != sources[(r["product_id"], key)]:
            continue
        if r["product_id"]:
            for c in ("impressions", "clicks", "inquiries", "l1plus_clicks"):
                o = ad[r["product_id"]][key]
                if r[c] is None or c in o and o[c] is None:
                    o[c] = None
                else:
                    o[c] += r[c]
        if r["bid"] not in (None, ""):
            bid[(r["product_id"], key)] = r["bid"]
    own = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(float)))
    for k in dump.keyword_effect:
        o = own[k["product_id"]][kw_norm(k["keyword"])]
        o["views"] += k["views"]
        o["clicks"] += k["clicks"]
    return idx, ad, bid, own


def recommend_for(dump, pid, nums, top):
    """Up to `top` keywords for one product. Candidates come from the product itself (its title words,
    its own buyer search terms, its own ad keywords; a Keyword Index query only when every word of it is
    in the title). Measured terms without index volume keep blank volume and score."""
    idx, ad, bid, own = nums
    ttoks = set(kw_tokens(dump.titles.get(pid, "")))
    cands = set(own[pid]) | set(ad[pid])
    for key in idx:
        toks = set(kw_tokens(key))
        if toks and toks <= ttoks:
            cands.add(key)
    rows = []
    for key in cands:
        k = idx.get(key)
        if not k:
            # Keep measured product keywords reviewable even if Keyword Index has no volume for them.
            k = {"keyword": key, "search_index": None, "seller_scale": None}
        o, a = own[pid].get(key), ad[pid].get(key)
        views = int(o["views"]) if o else int(a["impressions"]) if a and a.get("impressions") is not None else None
        clicks = int(o["clicks"]) if o else int(a["clicks"]) if a and a.get("clicks") is not None else None
        inq = int(a["inquiries"]) if a and a.get("inquiries") is not None else None
        l1 = r2(div(a["l1plus_clicks"] * 100, a["clicks"])) if a and a.get("clicks") and a.get("l1plus_clicks") is not None else None
        b = fnum(bid[(pid, key)]) if (pid, key) in bid else None
        sv, comp = k["search_index"], k["seller_scale"]
        sv = fnum(sv) if sv not in (None, "") else None
        comp = fnum(comp) if comp not in (None, "") else None
        score_numerator = sv * sv * (1 + clicks) * (1 + inq) * (1 + l1 / 100) if all(v is not None for v in (sv, clicks, inq, l1)) else None
        score_denominator = comp * (1 + b) if comp is not None and b is not None else None
        score = div(score_numerator, score_denominator)
        ctr = r2(div(clicks * 100, views)) if views and clicks is not None else None
        num = lambda v: int(fnum(v)) if fnum(v) == int(fnum(v)) else fnum(v)
        row = dict(zip(KW_COLS, (k["keyword"], int(round(score)) if score is not None else None, num(sv) if sv is not None else None, num(comp) if comp is not None else None, b, views, clicks, ctr, inq, l1)))
        row.update({"分数分子": score_numerator, "分数_分母": score_denominator,
                    "CTR %_numerator": clicks, "CTR %_denominator": views,
                    "L1+ %_numerator": a.get("l1plus_clicks") if a else None, "L1+ %_denominator": a.get("clicks") if a else None,
                    "展示次数/点击来源": "产品keywordEffect" if o else "产品广告 Word Report" if a else "",
                    "空白原因": "; ".join(reason for missing, reason in [
                        (score is None, "计算分数不需要原始数字或分母 0"), (sv is None, "Keyword Index 无搜索量"), (b is None, "产品×关键词出价 无响应"), (views is None or clicks is None, "产品×关键词曝光/点击无反应"),
                        (inq is None, "未回复产品×关键词查询"), (l1 is None, "产品×关键字L1+点击或无分母")] if missing)})
        rows.append(row)
    rows.sort(key=lambda r: (r["分数"] is None, -fnum(r["分数"]), -fnum(r["搜索量"]), r["关键词"]))
    return rows[:top]


def cmd_keyword_seeds(dump, a):
    if not a.product:
        return {"keyword_seeds": keyword_seeds(dump, a.max_seeds or 5)}
    ids = resolve_product(dump, a.product)
    if len(ids) != 1:
        return {"keyword_seeds": [], "_exit": 64}
    return {"keyword_seeds": keyword_seeds(dump, a.max_seeds or 5, ids[0])}


def cmd_keywords_recommend(dump, a):
    idx_rows = keyword_index_rows(dump)
    window = ", ".join(sorted({k["nd"] for k in idx_rows})) or "无"
    foot = "\n%s\n- 期间（曝光、点击、查询、L1+）：%s ~ %s · 搜索量 · 竞争 = Keyword Index（%s 窗口） · 空白 = 无原始数字\n" % (
        KW_SCORE_FORMULA, dump.start, dump.end, window)
    products = kw_products(dump)
    if a.all_products:
        nums, out = keyword_numbers(dump), []
        for p in products:
            for i, r in enumerate(recommend_for(dump, p["产品编号"], nums, a.top or 10), 1):
                out.append({"产品编号": p["产品编号"], "排名": i, **r})
        return {"keyword_recommendations": out, "_keyword_recommend.md": foot}
    ids = resolve_product(dump, a.product) if a.product else []
    if len(ids) != 1:
        if a.product and not ids:
            head, shown = "没有产品“%s”。请在下面选择。" % a.product, products
        elif a.product:
            head, shown = "产品“%s”匹配到 %d 个。请按产品 ID 选择一项。" % (a.product, len(ids)), [p for p in products if p["产品编号"] in ids]
        else:
            head, shown = "请选择一种产品。", products
        guide = ("\n%s\n  alibaba-data 关键词推荐 --account <账户密钥> --start … --end … --product <产品 ID 或部分名称>\n"
                 "  （所有散装产品：--all-products）\n") % head
        return {"products": shown, "_keyword_recommend.md": guide, "_exit": 64 if a.product else 0}
    pid = ids[0]
    nums = keyword_numbers(dump)
    rows = recommend_for(dump, pid, nums, a.top or 10)
    head = "产品%s %s — %d推荐关键词（按得分排序）\n" % (pid, dump.titles.get(pid, ""), len(rows))
    head += product_line(dump, pid, nums)
    return {"_head": head, "keyword_recommendations": rows, "_keyword_recommend.md": foot}


COMMANDS = {
    "store-summary": report_store,
    "store-visitors": report_store,
    "store-today": report_store,
    "store-rating": report_store,
    "store-health": report_store,
    "store-indicators": report_store,
    "store-thresholds": report_store,

    "inquiry-list": cmd_inquiry_list, "inquiry-stats": cmd_inquiry_stats, "inquiry-by-product": cmd_inquiry_by_product,
    "ads-daily": cmd_ads_daily, "ads-campaigns": cmd_ads_campaigns, "ads-history": cmd_ads_history,
    "ads-product-inquiries": cmd_ads_product_inquiries, "ads-report": cmd_ads_report, "ads-tables": cmd_ads_tables, "ads-products": cmd_ads_products,
    "keywords": cmd_keywords, "bids": cmd_bids, "analytics-products": cmd_analytics_products, "ads-conversions": cmd_ads_conversions, "ads-quality": cmd_ads_quality,
    "keyword-seeds": cmd_keyword_seeds, "keywords-recommend": cmd_keywords_recommend,
}
import misc_data
COMMANDS.update({name: misc_data.report for name in misc_data.COMMANDS})


WEEKLY_PAGES = ("store-summary", "inquiries", "misc-orders-list", "ads-report")


def _weekly_account_state(dump, expected=None):
    accounts = set()
    for directory in dump.dirs:
        if not any(os.path.isfile(os.path.join(directory, "raw", page + ".jsonl")) for page in WEEKLY_PAGES):
            continue
        account = dump._manifest(directory).get("account")
        if not account:
            return None, "account_missing"
        accounts.add(str(account))
    if len(accounts) != 1:
        return None, "account_mismatch" if accounts else "account_missing"
    account = next(iter(accounts))
    if expected and account != expected:
        return None, "account_mismatch"
    return account, ""


def _weekly_page_state(dump, page):
    _, account_reason = _weekly_account_state(dump)
    if account_reason:
        return False, account_reason
    records = list(dump.records(page))
    requested = set(_iso_dates(dump.start, dump.end))
    covered, accounts, found = set(), set(), False
    for directory in dump.dirs:
        manifest = dump._manifest(directory)
        entries = [entry for entry in manifest.get("pages", [])
                   if isinstance(entry, dict) and entry.get("key") == page]
        raw_exists = os.path.isfile(os.path.join(directory, "raw", page + ".jsonl"))
        if not entries and not raw_exists:
            continue
        found = True
        if not entries:
            return False, "manifest_page_missing"
        if manifest.get("account"):
            accounts.add(str(manifest["account"]))
        try:
            covered.update(_iso_dates(manifest.get("start"), manifest.get("end")))
        except ValueError:
            return False, "manifest_period_invalid"
        for entry in entries:
            coverage = entry.get("coverage") or []
            if entry.get("status") != "ok" or entry.get("rangeIncomplete") or any(
                    item.get("complete") is False for item in coverage if isinstance(item, dict)):
                return False, "capture_incomplete"
    if len(accounts) != 1:
        return False, "account_mismatch" if accounts else "account_missing"
    if not found:
        return False, "source_missing"
    if not requested.issubset(covered):
        return False, "manifest_period_mismatch"
    if not records:
        return False, "response_missing"
    return True, ""


def _weekly_inquiries(dump):
    ok, reason = _weekly_page_state(dump, "inquiries")
    if not ok:
        return None, None, reason
    totals, raw_inquiries = [], []
    for record in dump.records("inquiries"):
        if (record.get("replay") or {}).get("kind") != "inquiry":
            continue
        value = record.get("json") or {}
        rows = value.get("list")
        total = (value.get("pagination") or {}).get("totalCount")
        if not isinstance(rows, list) or isinstance(total, bool) or not str(total).isdigit():
            return None, None, "inquiry_total_missing"
        raw_inquiries.extend(rows)
        totals.append(int(total))
    seen = set()
    for item in raw_inquiries:
        identifier = item.get("id") if isinstance(item, dict) else None
        _time, day, _direct, _match, _products = ia.match_inquiry(item if isinstance(item, dict) else {}, {})
        if identifier in (None, "") or not day:
            return None, None, "inquiry_identity_or_date_missing"
        seen.add(str(identifier))
    if not totals or len(seen) != max(totals):
        return None, None, "inquiry_capture_incomplete"
    tm_chats = sum(row.get("lead_type") == "TM/IM对话" for row in dump.inquiries)
    return len(dump.inquiries) - tm_chats, tm_chats, ""


def _weekly_metric(value, reason=""):
    return value, reason if value is None else ""


def cmd_weekly(dump, a):
    """One validated seven-day row. Missing evidence stays null; observed empty sets stay zero."""
    try:
        requested = _iso_dates(dump.start, dump.end)
    except ValueError:
        requested = []
    if len(requested) != 7:
        return {"weekly": [], "errors": [{"reason": "weekly_requires_exactly_seven_days"}], "_exit": 64}

    account, account_reason = _weekly_account_state(dump, getattr(a, "account", None))

    new_inquiries, tm_chats, inquiry_reason = _weekly_inquiries(dump)

    order_ok, order_reason = _weekly_page_state(dump, "misc-orders-list")
    orders = None
    if order_ok:
        order_args = argparse.Namespace(command="orders-list")
        order_report = misc_data.report(dump, order_args)
        if any(item.get("reason") == "row_identifier_missing" for item in order_report.get("errors", [])):
            order_reason = "order_identity_missing"
        elif order_report.get("_exit") or any(not item.get("complete") for item in order_report.get("completeness", [])):
            order_reason = "capture_incomplete"
        else:
            dated, invalid, anonymous = set(), False, False
            for order in order_report.get("orders-list", []):
                day = str(order.get("baseInfo.createTime") or "")[:10]
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                    invalid = True
                    continue
                if dump.in_range(day):
                    # Without an order ID, distinct orders cannot be told apart (all would collapse
                    # into one "None" key), so the count is unknown, not a smaller number.
                    order_id = order.get("baseInfo.id")
                    if order_id is None or str(order_id).strip() == "":
                        anonymous = True
                        continue
                    dated.add(str(order_id))
            if invalid:
                order_reason = "order_date_missing"
            elif anonymous:
                order_reason = "order_identity_missing"
            else:
                orders = len(dated)

    visitor_total, visitor_reason = None, ""
    store_ok, visitor_reason = _weekly_page_state(dump, "store-summary")
    store_args = argparse.Namespace(command="store-summary")
    store_report = report_store(dump, store_args)
    if store_ok and store_report.get("_exit"):
        visitor_reason = "capture_incomplete"
    elif store_ok:
        by_day = collections.defaultdict(list)
        for row in store_report.get("store_summary", []):
            day = str(row.get("statDate.value") or row.get("_query_day") or "")[:10]
            if day in requested and (row.get("_query_day") in (None, day)):
                by_day[day].append(raw_num(row.get("uvLong.value")))
        values = []
        for day in requested:
            candidates = by_day.get(day, [])
            if len(candidates) != 1 or candidates[0] is None:
                visitor_reason = "daily_visitor_missing_or_duplicate"
                break
            values.append(candidates[0])
        else:
            visitor_total = sum(values)

    ads_ok, ad_reason = _weekly_page_state(dump, "ads-report")
    ads_report = cmd_ads_report(dump, a)
    ad_spend = ad_currency = None
    ad_source = "component_ggs_whole_site_offline_account"
    ad_rows = [row for row in ads_report["account_day"]
               if row["source_table"] == ad_source and row["source_filters"] == "[]"]
    complete_days = len(ad_rows) == 7 and {row["date"] for row in ad_rows} == set(requested)
    ad_totals = period_metrics(ad_rows) if complete_days else None
    source_checks = [check for check in range_completeness(dump)
                     if not check["table"] or check["table"] == ad_source] if ads_ok and ad_rows else []
    if not ads_ok:
        ad_totals = None
    elif ad_totals is None:
        ad_reason = "account_daily_period_incomplete"
    elif not source_checks or any(check["complete"] != "yes" for check in source_checks):
        ad_totals = None
        ad_reason = "account_raw_pagination_incomplete"
    elif ad_totals.get("spend") is None:
        ad_reason = ad_totals.get("usd_reason") or "currency_unverified"
    elif ad_totals["spend"] == 0 and any(
            (row.get("spend") or 0) > 0
            for table in ("campaign_day", "product_day", "keyword_day") for row in ads_report[table]):
        ad_totals = None
        ad_reason = "account_zero_conflicts_with_detail_spend"
    elif not ad_totals.get("spend_currency"):
        ad_reason = "currency_unverified"
    else:
        ad_spend = ad_totals["spend"]
        ad_currency = ad_totals["spend_currency"]

    new_inquiries, new_inquiries_reason = _weekly_metric(new_inquiries, inquiry_reason)
    tm_chats, tm_chats_reason = _weekly_metric(tm_chats, inquiry_reason)
    orders, orders_reason = _weekly_metric(orders, order_reason)
    visitor_total, visitor_reason = _weekly_metric(visitor_total, visitor_reason)
    ad_spend, ad_reason = _weekly_metric(ad_spend, ad_reason)
    if account_reason:
        new_inquiries = tm_chats = orders = visitor_total = ad_spend = ad_currency = None
        new_inquiries_reason = tm_chats_reason = orders_reason = visitor_reason = ad_reason = account_reason
    row = {
        "account": account,
        "period_start": dump.start,
        "period_end": dump.end,
        "period_days": 7,
        "new_inquiries": new_inquiries,
        "new_inquiries_reason": new_inquiries_reason,
        "tm_chats": tm_chats,
        "tm_chats_reason": tm_chats_reason,
        "orders": orders,
        "orders_reason": orders_reason,
        "visitor_daily_sum_upper_bound": visitor_total,
        "visitor_daily_sum_reason": visitor_reason,
        "visitor_metric_basis": "sum(uvLong.value); cross-day duplicates make this an upper bound",
        "ad_spend": ad_spend,
        "ad_spend_currency": ad_currency,
        "ad_spend_usd": ad_spend if ad_currency == "USD" else None,
        "ad_spend_by_currency": {} if account_reason else (ad_totals or {}).get("spend_by_currency", {}),
        "ad_spend_reason": ad_reason,
        "ad_spend_basis": ("account identity unverified" if account_reason else
                           "single account_day source_table 7/7: " + ad_source if complete_days else
                           "single account_day source_table 7/7 unavailable"),
        "report_timezone": ads_report.get("report_timezone"),
    }
    return {"weekly": [row]}


COMMANDS["weekly"] = cmd_weekly


def cmd_discovery(dump, a, page):
    from discovery import business_error, raw_tables, with_missing_reasons
    from http_collect import get_path
    from urllib.parse import parse_qs, urlsplit
    tables, errors, contexts = {}, [], []
    found = False
    for directory in dump.dirs:
        meta = next((p for p in dump._manifest(directory).get("pages", []) if p.get("key") == page["key"]), {})
        if meta and meta.get("status") != "ok":
            errors.append({"status": meta.get("status"), "message": "; ".join(meta.get("notes", []))})
    for record in dump.records(page["key"]):
        if (record.get("replay") or {}).get("kind") == "binding":
            continue
        found = True
        value = record.get("json")
        error = business_error(value)
        if record.get("status") != 200 or error:
            errors.append({"http": record.get("status"), "message": error or "HTTP error"})
            continue
        query = {k: v[0] for k, v in parse_qs(urlsplit(record.get("url", "")).query).items()
                 if k in ("nd", "queryRaw", "cateId", "cateLv3Id", "byrGroup", "dimName", "kwType")}
        if query and query not in contexts:
            contexts.append(query)
        data = get_path(value, page["report"]["path"])
        if not isinstance(data, (list, dict)):
            errors.append({"message": "response path missing: " + page["report"]["path"]})
            continue
        for key, rows in raw_tables(data, page["key"].replace("-", "_"), page["report"].get("modules")).items():
            tables.setdefault(key, []).extend(rows)
    if not found:
        errors.append({"message": "requested response not collected: " + page["key"]})
    for key, rows in tables.items():
        tables[key] = with_missing_reasons(rows)
        if not rows:
            print("说明： %s 第 0 行 — API 响应数组为空" % key, file=sys.stderr)
    if contexts:
        tables["request_context"] = with_missing_reasons(contexts)
    if errors:
        tables["errors"] = errors
        tables["_exit"] = 5
    return tables


# Each command shares the fixed request/report schema from pages.json.
with open(os.path.join(os.path.dirname(__file__), "pages.json"), encoding="utf-8") as _catalog_file:
    for _page in json.load(_catalog_file)["pages"]:
        if _page.get("menuRead"):
            from menu_reads import report_menu
            COMMANDS[_page["menuRead"]["command"]] = functools.partial(report_menu, page=_page)
        if _page.get("discovery"):
            COMMANDS[_page["report"]["command"]] = functools.partial(cmd_discovery, page=_page)


# -- zero-period notices ----------------------------------------------------------------------------
# Separate raw endpoints: no report-table aggregation or inferred metrics.
import ads_extra
ADS_EXTRA_COMMANDS = {p["key"] for p in ads_extra.catalog()["pages"] if p.get("adsExtra")}
COMMANDS.update({key: ads_extra.report for key in ADS_EXTRA_COMMANDS})
# Screen tabs the CLI lacked; the request bodies (and their own time windows) live in ads_segments.
import ads_segments
COMMANDS["ads-segments"] = ads_segments.report
COMMANDS["ads-industry"] = ads_segments.report


AD_COMMANDS = {"ads-tables", "ads-daily", "ads-campaigns", "ads-history", "ads-product-inquiries", "ads-report", "ads-products", "ads-conversions", "ads-quality", "bids", "keywords-recommend"}
INQUIRY_COMMANDS = {"inquiry-list", "inquiry-stats", "inquiry-by-product"}


def zero_notices(dump, command):
    """One line each when the period itself is empty, so a 0-row table is not read as a failure."""
    period = "%s~%s" % (dump.start or "", dump.end or "")
    out = []
    if command == "ads-history":
        coverage = ar.history_coverage(dump)
        out.append("注：操作记录在卖家中心仅保存2个月；无法恢复之前的日常设置" if coverage else
                   "信息：未收集操作记录请求 - 需要实际查询广告历史记录（在卖家中心保留 2 个月）")
    if command in AD_COMMANDS and command not in ("ads-campaigns", "ads-history"):
        # The AI (GGS whole-site) account table reads 0 even on spending days: count campaign and product rows too.
        rows = dump.rows_of(ACCOUNT_TABLES + CAMPAIGN_TABLES + PRODUCT_TABLES)
        cost = [ar.number(r.get("cost", r.get("costStr"))) for _, r in rows]
        clicks = [ar.number(r.get("clickCnt")) for _, r in rows]
        if not rows:
            out.append("说明：本期广告日表第0行（%s）——无广告记录" % period)
        elif all(v == 0 for v in cost) and all(v == 0 for v in clicks):
            account = daily_output(dump, "account")
            requested = _iso_dates(dump.start, dump.end)
            covered = sorted({r["date"] for r in account})
            missing = [day for day in requested if day not in covered]
            suffix = ("涵盖 %d 天 0、%s 不计算在内" % (len(covered), ",".join(missing))) if missing else "%d 全部 0" % len(covered)
            out.append("信息：此期间的广告费用和点击次数（%s）%s（运营状态需要单独原始）-帐户、活动和产品日表行 %d" %
                       (period, suffix, len(rows)))
    if command in INQUIRY_COMMANDS and not dump.inquiries:
        times = [fnum(it.get("createTime")) for it in dump.inquiries_all if it.get("createTime")]
        if times:
            last = dt.datetime.fromtimestamp(max(times) / 1000, ia.US).date().isoformat()
            out.append("信息：期内0条询价（最后询价%s，收到列表%d）" % (last, len(times)))
        else:
            out.append("信息：期内 0 条询价 (收到 0 条询价)")
    if command == "analytics-products" and not any(advisor_periods(dump, g)[0] for g in ("week", "month")):
        out.append("说明：本期产品记录0行（%s）Product Analyzer（无响应或未采集）" % period)
    if command == "keywords" and not dump.keyword_effect and not ad_keyword_rows(dump) and not dump.analytics_keywords:
        out.append("说明：本期关键词效果0行（无响应或未采集）（%s）； Keyword 索引位于单独的 nd 窗口中" % period)
    if command == "bids" and not dump.rows_of(ACCOUNT_TABLES + CAMPAIGN_TABLES + PRODUCT_TABLES) and not out:
        out.append("说明：本期广告效果0行（%s）；出价设置为当前值" % period)
    return out


# -- output ---------------------------------------------------------------------------------------
def columns(rows):
    cols = []
    for r in rows:
        for c in r:
            if c not in cols:
                cols.append(c)
    return cols


def to_csv(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=columns(rows))
    w.writeheader()
    def cell(value):
        if isinstance(value, list):
            return '; '.join(str(item) for item in value)
        if isinstance(value, dict):
            return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        return value
    w.writerows({key: cell(value) for key, value in row.items()} for row in rows)
    return buf.getvalue()


def to_table(name, rows, limit=30):
    if not rows:
        return "== %s（第0行）\n" % name
    cols = columns(rows)
    shown = rows[:limit]
    cell = lambda v: ("" if v is None else
                      '; '.join(str(item) for item in v)[:60] if isinstance(v, list) else
                      json.dumps(v, ensure_ascii=False, separators=(',', ':'))[:60] if isinstance(v, dict) else
                      str(v)[:60])
    width = {c: max(len(c), *(len(cell(r.get(c))) for r in shown)) for c in cols}
    lines = ["== %s (%d行%s)" % (name, len(rows), ",前排%d" % limit if len(rows) > limit else ""),
             "  ".join(c.ljust(width[c]) for c in cols)]
    lines += ["  ".join(cell(r.get(c)).ljust(width[c]) for c in cols) for r in shown]
    return "\n".join(lines) + "\n"


def ratio_evidence(row):
    pairs = {"ctr_pct": ("clicks", "impressions" if "impressions" in row else "views"),
             "inquiry_rate_pct": ("inquiries", "visitors"), "l3plus_share_pct": ("l3plus_inquiries", "inquiries_cvr3"),
             "conversion_rate": ("inquiries_cvr3", "clicks"), "cpc_usd": ("spend_usd", "clicks"),
             "cost_per_inquiry_usd": ("spend_usd", "inquiries_cvr3")}
    if "ctr_clicks" in row or "l3plus_numerator" in row:
        return row
    out = {}
    for key, value in row.items():
        if key.endswith("_numerator") or key.endswith("_denominator") and key[:-12] + "_numerator" in row:
            continue
        out[key] = value
        if key in pairs or key + "_numerator" in row:
            n, d = pairs.get(key, ("", ""))
            out[key + "_numerator"] = row.get(key + "_numerator", row.get(n))
            out[key + "_denominator"] = row.get(key + "_denominator", row.get(d))
    return out


def emit(tables, a, *, raw=False):
    metadata = {"missing_dates", "missing_date_reasons", "covered_dates", "requested_dates",
                "period_totals", "table_coverage", "report_timezone", "server_timezone_note",
                "server_available_until", "incomplete", "reason", "period_total_basis",
                "seven_day_totals", "account_spend_basis"}
    if not raw and getattr(a, "command", None) not in ADS_EXTRA_COMMANDS:
        tables = {k: [ratio_evidence(r) for r in v] if isinstance(v, list) and all(isinstance(r, dict) for r in v) else v
                  for k, v in tables.items()}
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        for name, rows in tables.items():
            if name in ("_head", "_exit") or name in metadata:
                continue
            if not (isinstance(rows, list) and all(isinstance(row, dict) for row in rows)) and not (name.startswith("_") and isinstance(rows, str)):
                continue  # JSON metadata is not a CSV table.
            path = os.path.join(a.out, name[1:] if name.startswith("_") else name + ".csv")
            with open(path, "w", newline="", encoding="utf-8") as fh:
                fh.write(rows if isinstance(rows, str) else to_csv(rows) if rows else "")
    if "_head" in tables and a.format == "table":
        sys.stdout.write(tables["_head"])
    data = {k: v for k, v in tables.items() if not k.startswith("_")}
    if a.format == "json":
        print(json.dumps(data, ensure_ascii=False, indent=1, default=str))
    elif a.format == "csv":
        for name, rows in data.items():
            if name in metadata:
                continue
            if not (isinstance(rows, list) and all(isinstance(row, dict) for row in rows)):
                continue
            if len(data) > 1:
                print("# " + name)
            sys.stdout.write(to_csv(rows) if rows else "")
    else:
        for name, rows in data.items():
            if name in metadata:
                continue
            if not (isinstance(rows, list) and all(isinstance(row, dict) for row in rows)):
                continue
            sys.stdout.write(to_table(name, rows, a.limit or 30))
        for name, text in tables.items():
            if name.startswith("_") and name not in ("_head", "_exit"):
                sys.stdout.write("\n" + text)
        if a.out:
            print("written: " + a.out)


def main(argv=None):
    if hasattr(signal, "SIGPIPE"):  # not on Windows
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("command", choices=sorted(COMMANDS))
    p.add_argument("--from", dest="dirs", action="append", required=True, help="dump folder (repeat for date windows)")
    p.add_argument("--selection", help="JSON request/window selection from CLI")
    p.add_argument("--excluded", help="JSON list of requested windows with no closed period (not fetched)")
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--account", help="weekly: expected manifest account key")
    p.add_argument("--format", choices=("table", "json", "csv"), default="table")
    p.add_argument("--out")
    p.add_argument("--limit", type=int)
    p.add_argument("--unread", action="store_true")
    p.add_argument("--type", choices=("product", "company", "tm"))
    p.add_argument("--country")
    p.add_argument("--status")
    p.add_argument("--level", choices=("campaign", "product", "keyword"), default="campaign")
    p.add_argument("--granularity", choices=("week", "month"))
    p.add_argument("--top", type=int, help="keywords-recommend: keywords per product (default 10)")
    p.add_argument("--product", help="keywords-recommend / keyword-seeds: product id or part of its title")
    p.add_argument("--all-products", action="store_true", help="keywords-recommend: every product")
    p.add_argument("--max-seeds", type=int, help="keyword-seeds: how many seeds (default 5)")
    p.add_argument("--category-id", type=int, help="ads-industry：行业比较类别（默认：账户主类别）")
    a = p.parse_args(argv)
    for d in a.dirs:
        if not os.path.isdir(os.path.join(d, "raw")):
            raise SystemExit("not a dump folder (no raw/): " + d)
    dump = Dump(a.dirs, a.start, a.end, json.loads(a.selection) if a.selection else None)
    tables = COMMANDS[a.command](dump, a)
    excluded = json.loads(a.excluded) if a.excluded else []
    if excluded:
        # The CLI skipped windows whose week/month is not closed yet; keep that visible in the
        # period table (analytics_summary / analytics_periods) and in coverage rows, never as 0 rows.
        tables["excluded_periods"] = excluded
        note = "; ".join("%s~%s %s（仅计算闭合的%s~%s）" % (e.get("start"), e.get("end"), e.get("reason"),
                                                          e.get("coverage_start"), e.get("coverage_end")) for e in excluded)
        for name in ("analytics_summary", "analytics_periods"):
            rows = tables.get(name)
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict):
                        row["excluded_periods"] = note
    if a.command == "analytics-products":
        partial = getattr(cmd_analytics_products, "partial", None) or {}
        reasons = []
        if partial.get("out_of_window"):
            reasons.append("%s：无按产品列出（列出最近一个月的 API 限制为 3/周）— 仅接受汇总产品计数" % ", ".join(partial["out_of_window"]))
        if partial.get("mismatched"):
            reasons.append("期间标签不匹配：%s" % ", ".join(partial["mismatched"]))
        if reasons:
            tables["_exit"] = 3
            print("说明： " + "; ".join(reasons), file=sys.stderr)
    if a.command in misc_data.COMMANDS:
        print("说明：当前快照； --start/--end/--days 不改变服务器查询周期", file=sys.stderr)
        kind = misc_data.COMMANDS[a.command]
        if not tables[kind] and not tables.get('_exit'):
            print("说明：%s 第 0 行 — 服务器响应中没有条目（缺失值不解释为 0）" % kind, file=sys.stderr)
    if a.command.startswith("ads-") and a.command not in ADS_EXTRA_COMMANDS and a.command not in ("ads-tables", "ads-campaigns", "ads-history", "ads-segments", "ads-industry"):
        incomplete = [r for r in range_completeness(dump) if r["complete"] != "yes"]
        if incomplete:
            tables["completeness"] = incomplete
            tables["_exit"] = 3
            print("说明：%d 广告表小于 API 总行数 — 期间总计无法验证；继续广告表" % len(incomplete), file=sys.stderr)
    for line in ([] if tables.get("_exit") == 3 else zero_notices(dump, a.command)):
        print(line, file=sys.stderr)
    if a.command in ADS_EXTRA_COMMANDS:
        if not tables.get("data") and not tables.get("_exit"):
            print("说明：%s 第 0 行 — 查看空响应/无目的地原因的请求" % a.command, file=sys.stderr)
    elif a.command.startswith("ads-"):
        for name, rows in tables.items():
            if not name.startswith("_") and isinstance(rows, list) and not rows:
                print("说明： %s 周期 %s~%s 0 行 — 无原始等效项" % (name, dump.start, dump.end), file=sys.stderr)
    emit(tables, a)
    return tables.get("_exit", 0)


if __name__ == "__main__":
    sys.exit(main())
