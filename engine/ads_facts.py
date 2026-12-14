"""Dated projections of ads tables, with raw operands. No separate collector or parser."""
import collections
import datetime as dt
import json
import math
import re
from decimal import Decimal


MONEY_MARKERS = (("US$", "USD"), ("HK$", "HKD"), ("USD", "USD"), ("$", "USD"),
                 ("CN¥", "CNY"), ("CNY", "CNY"), ("RMB", "CNY"),
                 ("KRW", "KRW"), ("₩", "KRW"))
ISO_CURRENCIES = {"USD", "CNY", "HKD", "EUR", "GBP", "JPY", "KRW", "AUD", "CAD", "SGD"}


def money(value):
    """Parse an amount without conversion, preserving its explicit currency."""
    if isinstance(value, dict):
        value = value.get("main")
    if value is None or isinstance(value, bool):
        return None, ""
    text = str(value).strip().replace(",", "")
    currency = "USD" if isinstance(value, (int, float, Decimal)) else ""
    upper = text.upper()
    for marker, code in MONEY_MARKERS:
        if upper.startswith(marker.upper()):
            text, currency = text[len(marker):].strip(), code
            break
    if not currency:
        suffix = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*([A-Za-z]{3})", text)
        if suffix and suffix.group(2).upper() in ISO_CURRENCIES:
            text, currency = suffix.group(1), suffix.group(2).upper()
    # Ads API costs historically use USD: "$" and a bare numeric value therefore
    # mean USD.  We never apply this convention to an explicit different symbol.
    if not currency and re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", text):
        currency = "USD"
    try:
        result = float(text)
        return (result, currency) if math.isfinite(result) else (None, currency)
    except (ValueError, TypeError):
        return None, currency


def number(value):
    return money(value)[0]


def day(value):
    value = str(value or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return ""
    try:
        return dt.date.fromisoformat(value).isoformat()
    except ValueError:
        return ""


def total(rows, field):
    values = [number(r.get(field)) for r in rows]
    if not values or any(v is None for v in values):
        return None
    return float(sum((Decimal(str(v)) for v in values), Decimal(0)))


def ratio(value, numerator, denominator, n, d, scale=1, digits=2):
    return {value: round(n / d * scale, digits) if n is not None and d else None,
            numerator: n, denominator: d}


def metrics(rows):
    sums = {k: total(rows, k) for k in ("spend", "impressions", "clicks", "inquiries", "conversions", "l1plus_clicks", "l3plus_inquiries", "l1plus_inquiries", "tm_chats", "orders")}
    missing = [raw for col, raw in (("conversions", "cvr3"), ("clicks", "clickCnt"), ("impressions", "impsCnt"), ("l1plus_clicks", "fiGrowthClickCnt"), ("spend", "cost/costStr")) if sums[col] is None]
    spend_rows = [r for r in rows if r.get("spend") is not None]
    unparsed_rows = sum(1 for r in rows if r.get("spend") is None and
                        str(r.get("cost_reason") or "").startswith("currency_unparsed"))
    unknown_currency_rows = sum(1 for r in spend_rows if not r.get("spend_currency")) + unparsed_rows
    currencies = {r.get("spend_currency") or "" for r in spend_rows}
    currency_rows = collections.defaultdict(list)
    for row in spend_rows:
        currency_rows[row.get("spend_currency") or ""].append(row)
    spend_by_currency = {code: total(values, "spend")
                         for code, values in sorted(currency_rows.items())}
    currency = next(iter(currencies)) if len(currencies) == 1 and "" not in currencies else ""
    if unparsed_rows:
        usd_reason = "currency_unparsed"
        sums["spend"] = None
    elif not currencies:
        usd_reason = "no_spend_rows"
    elif "" in currencies:
        usd_reason = "unknown_currency"
    elif len(currencies) > 1:
        usd_reason = "mixed_currency"
        sums["spend"] = None
    else:
        usd_reason = "" if currency == "USD" else "non_usd_currency"
    usd_spend = sums["spend"] if currency == "USD" else None
    if "" in currencies:
        sums["spend"] = None
    return {**ratio("l1plus_click_pct", "l1plus_clicks", "l1plus_click_denominator", sums["l1plus_clicks"], sums["clicks"], 100),
            **ratio("ctr_pct", "ctr_clicks", "ctr_impressions", sums["clicks"], sums["impressions"], 100),
            **ratio("cpc_usd", "cpc_cost_sum", "cpc_clicks", usd_spend, sums["clicks"]),
            **ratio("conversion_rate", "conversion_numerator", "conversion_clicks", sums["conversions"], sums["clicks"], digits=4),
            **ratio("cost_per_inquiry_usd", "cost_sum", "cost_inquiries", usd_spend, sums["inquiries"]),
            **ratio("l3plus_share_pct", "l3plus_numerator", "l3plus_conversions", sums["l3plus_inquiries"], sums["conversions"], 100),
            **{k: v for k, v in sums.items() if k not in ("l1plus_clicks",)},
            "spend_currency": currency, "spend_by_currency": spend_by_currency,
            "spend_unknown_currency_rows": unknown_currency_rows,
            "spend_partial": bool(unknown_currency_rows), "usd_reason": usd_reason,
            "l1plus_source": "fiGrowthClickCnt ÷ clickCnt" if sums["l1plus_clicks"] is not None else "表中没有 L1+ 点击次数 (fiGrowthClickCnt) 的值",
            "missing_metrics_reason": "缺少原始字段：" + ", ".join(missing) if missing else ""}


def daily(dump, level, deduplicate_products=True):
    out, campaign_days = [], {}
    whole_days = {(str(r.get("productId") or ""), day(r.get("timeUs"))) for t, rs in dump.ad_tables.items() if t.endswith("whole_site_offline_product") for r in rs}
    table_items = dump.ad_tables.items()
    if level == "campaign":
        table_items = sorted(table_items, key=lambda item: ("whole_site" not in item[0], item[0]))
    for table, rows in table_items:
        if level == "keyword":
            selected = table.endswith("_keyword")
        else:
            selected = table.endswith("_" + level) and "offline" in table
        if not selected:
            continue
        # Prefer the explicitly requested rangeTables over the default UI tab.
        # They can share table+date while covering different campaign types.
        # ads tables retains both variants with their request filters.
        configured = [r for r in rows if r.get("_query_tag") and r.get("_query_granularity", "DAY") == "DAY" and day(r.get("timeUs"))]
        if configured:
            rows = configured
        for raw in rows:
            date = day(raw.get("timeUs"))
            if raw.get("_query_granularity", "DAY") != "DAY" or not date or not dump.in_range(date):
                continue
            if deduplicate_products and level == "product" and "whole_site" not in table and (str(raw.get("productId") or ""), date) in whole_days:
                continue
            # The whole-site campaign table includes manual campaigns too.  If a
            # manual campaign table is also captured, campaign id + date overlap;
            # prefer whole-site (the table order above makes that deterministic) and count once.
            campaign_id = str(raw.get("campaignId") or "")
            campaign_day = (campaign_id, date)
            # Collapse overlap between whole-site and manual sources, but retain
            # separate requested-filter rows from the same source table. Empty
            # IDs have no safe campaign identity and are never deduplicated.
            if (level == "campaign" and campaign_id and campaign_day in campaign_days and
                    campaign_days[campaign_day] != table):
                continue
            if level == "campaign" and campaign_id:
                campaign_days.setdefault(campaign_day, table)
            candidates = [k for k in ("cost", "costStr") if raw.get(k) not in (None, "")]
            cost_key = next((k for k in candidates if money(raw.get(k))[0] is not None),
                            candidates[0] if candidates else "")
            spend, spend_currency = money(raw.get(cost_key)) if cost_key else (None, "")
            inquiry_key = "mcCnt" if "mcCnt" in raw else ""
            conversion_key = "cvr3" if "cvr3" in raw else "businessLeadsCnt"
            tm_key = "atmSessionCnt" if "atmSessionCnt" in raw else "atmSessioncCnt"
            fact = {"date": date, "level": level, "source_table": table,
                    "source_query": raw.get("_query_tag", ""),
                    "source_filters": raw.get("_query_filters", ""),
                    "campaign_id": campaign_id,
                    "product_id": str(raw.get("productId") or ""), "keyword": raw.get("keyword", ""),
                    "spend": spend, "spend_currency": spend_currency, "cost_field": cost_key,
                    "impressions": number(raw.get("impsCnt")), "clicks": number(raw.get("clickCnt")),
                    "inquiries": number(raw.get(inquiry_key)), "inquiries_field": inquiry_key,
                    "conversions": number(raw.get(conversion_key)), "conversions_field": conversion_key,
                    "l1plus_clicks": number(raw.get("fiGrowthClickCnt")),
                    "l3plus_inquiries": number(raw.get("l3PlusCvr3")),
                    "l1plus_inquiries": number(raw.get("l1PlusCvr3")),
                    "tm_chats": number(raw.get(tm_key)), "orders": number(raw.get("orderCnt")),
                    "online_status": None, "daily_budget": None, "bid": None, "changes": None,
                    "operations_reason": "当日经营状况：无原料；不要将当前设置应用到过去",
                    "cost_reason": ("currency_unparsed: cost/costStr" if cost_key and spend is None else
                                    "non_usd_currency" if cost_key and spend_currency != "USD" else
                                    "" if cost_key else "missing_cost"),
                    "raw": raw}
            # Only an explicit dated operational snapshot may populate the same date.
            operation = dump.operation_days.get((fact["campaign_id"], date)) if fact["campaign_id"] else None
            if operation:
                fact.update(operation)
            out.append(fact)
    return sorted(out, key=lambda r: (r["date"], r["source_table"], r["campaign_id"], r["product_id"], str(r["keyword"])))


def groups(rows, keys):
    buckets = collections.defaultdict(list)
    for row in rows:
        buckets[tuple(row.get(k, "") for k in keys)].append(row)
    for key, values in sorted(buckets.items()):
        yield dict(zip(keys, key)), values


def history(dump):
    result, seen = [], set()
    for record in dump.records("ads-history"):
        # Capture definitions mark the exact observed history list response.
        if (record.get("replay") or {}).get("kind") != "ads-history":
            continue
        payload = record.get("json") or {}
        if payload.get("ok") is not True or not isinstance(payload.get("data"), list):
            continue
        rp = record["replay"]
        for row in payload["data"]:
            date = day(str(row.get("gmtCreate") or "")[:10])
            scope = {k: rp.get(k) for k in ("productLineId", "logMajor")}
            key = json.dumps([scope, row], sort_keys=True)
            if date and dump.in_range(date) and key not in seen:
                result.append({"date": date, **scope, "raw": row})
                seen.add(key)
    return sorted(result, key=lambda r: (r["date"], str(r["raw"].get("gmtCreate"))))


def history_coverage(dump):
    scopes = {}
    for record in dump.records("ads-history"):
        rp = record.get("replay") or {}
        if rp.get("kind") != "ads-history":
            continue
        key = tuple(rp.get(k) for k in ("start", "end", "productLineId", "logMajor"))
        scope = scopes.setdefault(key, {k: rp.get(k) for k in
            ("start", "end", "productLineId", "logMajor", "retentionStart", "maxDate")})
        payload = record.get("json") or {}
        scope.setdefault("pages", {})[rp.get("page", 1)] = payload
    out = []
    for scope in scopes.values():
        pages = scope.pop("pages")
        valid = all(p.get("ok") is True and isinstance(p.get("data"), list) for p in pages.values())
        count = sum(len(p.get("data", [])) for p in pages.values() if isinstance(p.get("data"), list))
        totals = [number(p.get("totalCount")) for p in pages.values()]
        expected = max(totals) if totals and all(t is not None for t in totals) else None
        out.append({**scope, "received_rows": count, "total_rows": expected,
                    "complete": valid and expected is not None and count >= expected,
                    "reason": "卖家中心操作记录保留2个月；无法恢复之前的日常状态"})
    return out
