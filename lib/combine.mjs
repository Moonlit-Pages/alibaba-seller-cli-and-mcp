import { constants, copyFileSync, linkSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, unlinkSync, writeFileSync } from "node:fs";
import path from "node:path";

const SCHEMA = "alibaba-seller-combine/1";
const KINDS = ["products", "keywords", "daily"];
const BUNDLE = "捆绑持续时间", CLOSED = "截止日期周/月", SNAPSHOT = "快照";
const RATE = "比率（0~1）", CHANGE = "比率（1=100%变化）";
const TEXT = "文本", ID = "ID", DATE = "日期(PST)";
const USD = "USD", TIMES = "生鱼片", PEOPLE = "人", COUNT = "枪";
const nonnumeric = new Set([TEXT, ID, DATE]);
const cmp = (a, b) => a < b ? -1 : a > b ? 1 : 0;
const text = (value) => typeof value === "string" && value.trim() ? value : null;
const id = (value) => {
  if (typeof value === "number" && !Number.isSafeInteger(value)) return null;
  const raw = typeof value === "number" ? String(value) : text(value)?.trim();
  return raw && /^\d+$/.test(raw) ? raw : null;
};
const keyword = (value) => text(value)?.trim().toLowerCase() ?? null;
function date(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const time = new Date(value + "T00:00:00Z");
  return Number.isFinite(+time) && time.toISOString().slice(0, 10) === value ? value : null;
}
function number(value) {
  if (typeof value === "string") {
    value = value.trim().replace(/^(?:US\$|USD\s*|\$)/, "").trim();
    if (!/^[+-]?(?:(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(value)) return null;
    value = Number(value.replaceAll(",", ""));
  }
  return Number.isFinite(value) ? value : null;
}

// Match the report engine's decimal summing of reported numbers, including USD cents.
function add(values) {
  const parts = values.map(value => {
    const [decimal, exponent = "0"] = String(value).split("e");
    const fraction = (decimal.split(".")[1] || "").length;
    return [BigInt(decimal.replace(".", "")), Number(exponent) - fraction];
  });
  const exp = parts.reduce((min, [, exponent]) => Math.min(min, exponent), 0);
  const integer = parts.reduce((sum, [digits, exponent]) => sum + digits * 10n ** BigInt(exponent - exp), 0n);
  return number(Number(`${integer}e${exp}`));
}
function sum(rows, select) {
  const values = rows.map(row => number(select(row)));
  return values.length && values.every(value => value !== null) ? add(values) : null;
}

const compareUsage = "combine compare --from A --from-b B [--json|--csv]";

export function compareHelp(program) {
  return [
    program + " " + compareUsage,
    "Choose two local bundle folders containing manifest.json. Changes are B - A.",
    "Writes A/combine/compare.json and A/combine/compare.csv. Stdout defaults to JSON.",
  ].join("\n");
}

function readManifest(dir, flag) {
  let manifest;
  try {
    manifest = JSON.parse(readFileSync(path.join(dir, "manifest.json"), "utf8"));
  } catch (error) {
    const reason = error instanceof SyntaxError ? "contains invalid JSON"
      : error.code === "ENOENT" || error.code === "ENOTDIR" ? "not found" : "could not be read";
    throw new Error(`${flag}: manifest.json ${reason}. Select a readable bundle folder.`);
  }
  if (manifest?.schema !== "alibaba-seller-bundle/1" || !Array.isArray(manifest.commands) ||
      manifest.commands.some(entry => typeof entry?.command !== "string") ||
      !date(manifest.period?.start) || !date(manifest.period?.end) || manifest.period.start > manifest.period.end) {
    throw new Error(`${flag}: Select a bundle folder with a valid alibaba-seller-bundle/1 manifest.json.`);
  }
  return manifest;
}

class Bundle {
  constructor(dir, flag = "--from") {
    this.dir = path.resolve(dir);
    const manifest = readManifest(this.dir, flag);
    this.period = manifest.period;
    this.commands = new Map(manifest.commands.map(entry => [entry.command, entry]));
    this.results = new Map();
    this.notes = new Set();
    this.sources = new Map();
  }
  table(command, table) {
    if (!this.results.has(command)) {
      const entry = this.commands.get(command);
      const slug = command.replaceAll(" ", "_");
      let result = null;
      if (!entry || entry.status === "skipped") this.notes.add(`${command} 无`);
      else if (entry.rc !== 0 || entry.status !== "ok") this.notes.add(`${command} 失败`);
      else if (entry.slug !== slug) this.notes.add(`${command} 失败：明显 slug 不匹配`);
      else {
        try {
          result = JSON.parse(readFileSync(path.join(this.dir, slug, "result.json"), "utf8"));
          if (!result || typeof result !== "object" || Array.isArray(result)) {
            this.notes.add(`${command} 失败：result.json格式错误`);
            result = null;
          }
        } catch (error) {
          this.notes.add(`${command} ${error.code === "ENOENT" ? "缺失: result.json" : "失败: 读取 result.json"}`);
        }
      }
      this.results.set(command, result);
    }
    const result = this.results.get(command);
    if (result == null) return null;
    const rows = result[table];
    if (!Array.isArray(rows) || rows.some(row => !row || typeof row !== "object" || Array.isArray(row))) {
      this.notes.add(`${command} / ${table} 表缺失或格式错误`);
      return null;
    }
    this.sources.set(`${command}/${table}`, { command, table, rows: rows.length });
    if (!rows.length) this.notes.add(`${command} / ${table} 第 0 行：不将每个键解释为 0`);
    return rows;
  }
  inRange(day) { return day && this.period.start <= day && day <= this.period.end; }
  excluded(count, reason) { if (count) this.notes.add(`${reason}: ${count}行`); }
}

function group(bundle, rows, keyOf, reason) {
  const result = new Map();
  let excluded = 0;
  for (const row of rows || []) {
    const key = keyOf(row);
    if (key === null) { excluded++; continue; }
    if (!result.has(key)) result.set(key, []);
    result.get(key).push(row);
  }
  bundle.excluded(excluded, reason);
  return result;
}

const adMetrics = [
  ["impressions", "曝光", TIMES, "impressions", "impsCnt", "曝光比例比较"],
  ["clicks", "单击", TIMES, "clicks", "clickCnt", "点击流入规模对比"],
  ["spend_usd", "广告费", USD, "spend", "cost/costStr", "广告费用规模对比"],
  ["inquiries", "询问", COUNT, "inquiries", "mcCnt", "《广告报告》编制的询盘量对比"],
];
const analyzerMetrics = [
  ["impressions", "曝光", TIMES, "views", "按产品搜索曝光量比较"],
  ["clicks", "单击", TIMES, "clicks", "按产品比较点击量"],
  ["visitors", "访客", PEOPLE, "visitors", "每周和每月的访客人数总和；来自多个时期的相同访客是重复的"],
  ["inquiries", "询问", COUNT, "inquiries", "分析器编制的查询规模比较"],
  ["favorites", "清蒸", TIMES, "add_to_favorite", "利息节省频率比较"],
  ["shares", "分享", TIMES, "shared", "比较分享频率"],
  ["compares", "添加比较", TIMES, "add_to_compare", "比较中添加了频率比较"],
  ["inquiry_buyers", "联系买家", PEOPLE, "inquiry_buyers", "每周和每月的买家数量总和；期间之间可能存在重叠"],
];

class Combined {
  constructor(bundle, kind) {
    this.bundle = bundle;
    this.kind = kind;
    this.fields = {};
    this.rows = [];
    this.key = [];
  }
  field(name, ko, unit, source, period, judge) {
    this.fields[name] = { ko, unit, source, period, judge };
  }
  identity(name, ...info) { this.key.push(name); this.field(name, ...info); }
  ratio(name, ko, unit, num, den, judge) {
    const n = this.fields[num], d = this.fields[den];
    this.field(name, ko, unit, `${num} / ${den}`, n.period, judge);
    this.field(name + "_num", ko + " 分子", n.unit, n.source, n.period, n.judge);
    this.field(name + "_den", ko + " 分母", d.unit, d.source, d.period, d.judge);
    this.field(name + "_reason", ko + " 未计算原因", TEXT, `${num} / ${den}`, n.period, "区分空值和实际0");
    (this.ratios ??= []).push([name, num, den]);
  }
  row(values) {
    for (const [name, num, den] of this.ratios || []) {
      const n = values[num] ?? null, d = values[den] ?? null;
      const reason = d === null ? "无分母值" : d === 0 ? "分母 0" : n === null ? "无分子值" : null;
      values[name] = reason ? null : number(n / d);
      values[name + "_num"] = n;
      values[name + "_den"] = d;
      values[name + "_reason"] = reason ?? (values[name] === null ? "超出计算范围" : null);
    }
    this.rows.push(Object.fromEntries(Object.keys(this.fields).map(k => [k, values[k] ?? null])));
  }
  result() {
    const { bundle, kind, key, fields, rows } = this;
    const missing = Object.keys(fields).filter(k => !k.endsWith("_reason")).map(k =>
      [k, rows.reduce((count, row) => count + (row[k] === null), 0)]).filter(([, n]) => n);
    for (const [field, count] of missing) {
      bundle.notes.add(`${field}: ${count}无行值（键不匹配/原点丢失/无法计算；不要用0替换）`);
    }
    return { schema: SCHEMA, kind, bundle: bundle.dir, period: bundle.period, key, fields, rows,
      notes: [...bundle.notes], sources: [...bundle.sources.values()] };
  }
}

function declareAds(out, prefix, table, rawWord = false) {
  for (const [name, ko, unit, field, raw, judge] of adMetrics) {
    const columns = rawWord && name === "inquiries" ? "cvr3/businessLeadsCnt" : raw;
    const wordProjection = name === "inquiries" ? "" : `或keywords/keywords/${name === "spend_usd" ? "cost_usd" : field}`;
    const label = rawWord && name === "inquiries" ? "换算（查询、TM等）" : ko;
    out.field(prefix + name, (prefix === "search_term_" ? "广告搜索词 " : rawWord ? "广告关键词 " : "广告 ") + label, unit,
      rawWord ? `ads tables/${table}/${columns}${wordProjection}`
        : `ads report/${table}/${field} (${raw})`, BUNDLE,
      rawWord && name === "inquiries" ? "Word Report 转换计数；不与其他质询票计算在内" : judge);
  }
}
function economics(out, prefix, ratioPrefix = "", wordReport = false) {
  out.ratio(ratioPrefix + "cpc", "每次点击广告费用", USD, prefix + "spend_usd", prefix + "clicks", "比较获得一键点击的成本");
  const basis = wordReport ? "Word Report换算（查询、TM等）" : "广告票查询";
  out.ratio(ratioPrefix + "cost_per_inquiry", (wordReport ? "皈依党" : "根据询问") + " 广告费", USD,
    prefix + "spend_usd", prefix + "inquiries", basis + " 每个案例的成本比较");
}
function adValues(rows, prefix) {
  return Object.fromEntries(adMetrics.map(([name, , , field]) => [prefix + name, sum(rows, r => r[field])]));
}
function declareProductID(out) {
  out.identity("product_id", "卖家中心产品ID", ID, "来源product_id/productId或询价流入", BUNDLE, "仅组合数字字符串；不要从标题中假设");
}

function products(bundle) {
  const out = new Combined(bundle, "products");
  declareProductID(out);
  out.field("product_title", "产品标题", TEXT, "analytics products/analytics_products/product_title → ads report/product_day/raw.subject → inquiries by-product/inquiry_by_product_counts/product_title", BUNDLE,
    "来源处的标题指示；不是连接键");
  declareAds(out, "ad_", "product_day");
  for (const [name, ko, unit, field, judge] of analyzerMetrics) {
    out.field("analyzer_" + name, "Product Analyzer " + ko, unit, `analytics products/analytics_products/${field}`, CLOSED, judge);
  }
  for (const [name, ko, unit] of [["covered_start", "计算开始日期", DATE], ["covered_end", "计数结束日期", DATE], ["granularity", "循环", TEXT]]) {
    out.field("analyzer_" + name, "Product Analyzer " + ko, unit, "analytics products/analytics_products/" + name, CLOSED, "区分捆绑请求周期和实际聚合范围");
  }
  out.field("inquiry_count", "带产品 ID 的查询数量", COUNT, "询价list/inquiries/product_id 或 询价by-product/inquiry_by_product_counts/inflow,询价", BUNDLE, "仅计算整个查询列表中的直接链接；并不暗示广告归属");
  out.field("order_count", "与产品关联的唯一订单数", COUNT, "orders list/orders-list/product_id|productId|productInfo.productId, baseInfo.id", SNAPSHOT, "仅计算具有产品 ID 的订单；不是期间订单数");
  out.field("order_count_reason", "空单数原因", TEXT, "orders list/orders-list", SNAPSHOT, "区分非采集和非连接");
  economics(out, "ad_");
  out.ratio("ad_ctr", "广告点击率", RATE, "ad_clicks", "ad_impressions", "广告展示与点击比较");
  out.ratio("analyzer_inquiry_rate", "Product Analyzer 询价率", RATE, "analyzer_inquiries", "analyzer_visitors", "Analyzer 询价与访客的比较");

  const ads = group(bundle, bundle.table("ads report", "product_day"), r =>
    bundle.inRange(date(r.date)) ? id(r.product_id) : null, "Product_day 无日期或产品 ID/排除超出范围");
  const analyzer = group(bundle, bundle.table("analytics products", "analytics_products"), r => id(r.product_id), "Analytics_products 由于产品 ID 丢失或无效而被排除");
  if (analyzer.size) bundle.notes.add("Product 分析仪按原样使用现有的计数表值：无法在捆绑包中验证现有报告中的原始空白值是否已转换为 0。");
  const list = bundle.table("inquiries list", "inquiries");
  const inquiries = list === null
    ? group(bundle, bundle.table("inquiries by-product", "inquiry_by_product_counts"), r => id(r.inflow), "从特定产品的查询中排除非产品流入")
    : group(bundle, list, r => bundle.inRange(date(r.us_date)) ? id(r.product_id) : null, "询价清单 无日期或直接产品 ID/排除超出范围");
  const orders = bundle.table("orders list", "orders-list");
  const orderProduct = (r) => id(r.product_id) ?? id(r.productId) ?? id(r["productInfo.productId"]);
  const orderID = (r) => text(r["baseInfo.id"]) ?? id(r["baseInfo.id"]);
  const hasOrderProduct = orders?.some(r => orderProduct(r));
  const ordersByProduct = group(bundle, orders, orderProduct, "从订单列表中排除没有有效产品 ID 的行");
  if (orders && !hasOrderProduct) bundle.notes.add("订单列表中没有产品 ID");
  for (const pid of union(ads, analyzer, inquiries, ordersByProduct)) {
    const a = ads.get(pid) || [], p = analyzer.get(pid) || [], q = inquiries.get(pid) || [], o = ordersByProduct.get(pid) || [];
    const stats = single(bundle, p, "Analytics_products 排除重复的产品线");
    const orderIds = o.map(orderID);
    out.row({ product_id: pid,
      product_title: text(stats.product_title) ?? a.map(r => text(r.raw?.subject)).find(Boolean) ?? q.map(r => text(r.product_title)).find(Boolean),
      ...adValues(a, "ad_"),
      ...Object.fromEntries(analyzerMetrics.map(([name, , , field]) => ["analyzer_" + name, number(stats[field])])),
      analyzer_covered_start: date(stats.covered_start), analyzer_covered_end: date(stats.covered_end), analyzer_granularity: text(stats.granularity),
      inquiry_count: list === null ? sum(q, r => r.inquiries) : q.length || null,
      order_count: orderIds.length && orderIds.every(Boolean) ? new Set(orderIds).size : null,
      order_count_reason: orders === null ? "订单列表失败/无" : !hasOrderProduct ? "订单列表中没有产品 ID"
        : !o.length ? "没有与产品 ID 匹配的订单行" : orderIds.some(value => !value) ? "缺少订单 ID" : null,
    });
  }
  return out.result();
}

const union = (...maps) => [...new Set(maps.flatMap(m => [...m.keys()]))].sort(cmp);
function single(bundle, rows, reason) {
  if (rows.length === 1) return rows[0];
  bundle.excluded(rows.length, reason);
  return {};
}

const WORD_TABLE = "component_ggs_offline_keyword";
const TERM_TABLE = "component_ggs_offline_searchword";
function adsWords(bundle, table, fallback) {
  const raw = bundle.table("ads tables", "table_" + table);
  if (raw?.length) {
    // Range replays can coexist with the UI's default tab in ads tables.
    const seeded = r => typeof r._query_tag === "string" && r._query_tag.includes(".seed.");
    const tagged = raw.some(r => r._query_tag && !seeded(r) && (r._query_granularity ?? "DAY") === "DAY" && date(r.timeUs));
    return raw.map(r => ({
      keyword: text(r[table === TERM_TABLE ? "searchWord" : "keyword"]) ?? text(r.word) ??
        text(r[table === TERM_TABLE ? "keyword" : "searchWord"]),
      product_id: r.productId, day: date(r.timeUs),
      impressions: r.impsCnt, clicks: r.clickCnt, spend: number(r.cost) ?? number(r.costStr),
      inquiries: number(r.cvr3) ?? number(r.businessLeadsCnt),
      eligible: (r._query_granularity ?? "DAY") === "DAY" && !seeded(r) && (!tagged || Boolean(r._query_tag)),
    }));
  }
  const projected = (fallback || []).filter(r => r.source === "ads " + table);
  if (projected.length) bundle.notes.add(`keywords/keywords (ads ${table})：没有查询字段；无法计算每次广告查询的费用`);
  // The projection drops campaign/filter identities, so same-key daily rows cannot be safely added.
  const identity = r => JSON.stringify([keyword(r.keyword), id(r.product_id), date(r.period)]);
  const counts = new Map();
  for (const r of projected) counts.set(identity(r), (counts.get(identity(r)) ?? 0) + 1);
  return projected.map(r => {
    const ambiguous = counts.get(identity(r)) > 1;
    if (ambiguous) bundle.notes.add(`keywords/keywords (ads ${table})：具有相同键/日期的多行，无法区分营销活动和过滤器；总归零`);
    return { ...r, day: date(r.period), inquiries: null, eligible: true, impressions: ambiguous ? null : r.impressions,
      clicks: ambiguous ? null : r.clicks, spend: ambiguous ? null : r.cost_usd };
  });
}

function keywords(bundle) {
  const out = new Combined(bundle, "keywords");
  out.identity("keyword", "标准化关键词", TEXT, "广告 Word Report·Product Analyzer·Keyword Index 关键字", BUNDLE, "仅当小写字母以及前导和尾随空格完全匹配时，才会删除并组合它们。");
  declareProductID(out);
  out.field("keyword_raw", "源关键字表示法", TEXT, "广告 Word Report·Product Analyzer·Keyword Index 关键字", BUNDLE, "标准化前的一个观察符号；没有写成键");
  declareAds(out, "ad_", "table_" + WORD_TABLE, true);
  declareAds(out, "search_term_", "table_" + TERM_TABLE, true);
  economics(out, "ad_", "", true);
  economics(out, "search_term_", "search_term_", true);
  const effectPath = "keywords/keywords (analytics-product keywordEffect) 或分析 products/analytics_product_keywords";
  for (const [name, ko, field] of [["impressions", "曝光", "impressions|views"], ["clicks", "单击", "clicks"]]) {
    out.field("analyzer_" + name, "Product Analyzer 传入搜索词 " + ko, TIMES, effectPath + "/" + field, CLOSED, "商品关联搜索词流入规模对比");
  }
  out.field("analyzer_periods", "Product Analyzer 流入搜索词聚合周期列表", TEXT, effectPath + "/period", CLOSED, "实际组合周开始日期或月份；逗号分隔");
  out.field("search_index", "Keyword Index 搜索索引", "指数", "keywords/keyword_index/search_index (pv)", SNAPSHOT, "比较同一nd内的搜索需求；不是实际搜索次数");
  out.field("seller_scale", "Keyword Index 卖家尺寸", "卖家数量", "keywords/keyword_index/seller_scale (resultCnt)", SNAPSHOT, "比较同一领域的竞争规模");
  out.field("keyword_index_nd", "Keyword Index 相对周期", TEXT, "keywords/keyword_index/nd", SNAPSHOT, "独立于捆绑条款；相同nds之间的比较");
  out.field("keyword_index_observed_at", "捆绑关键字命令结束时间", TEXT, "manifest/keywords/finished_at", SNAPSHOT, "捆绑包创建时间的基础；它不是缓存收集时间或索引聚合结束日期。");

  const fallback = bundle.table("keywords", "keywords");
  const index = bundle.table("keywords", "keyword_index");
  const keyOf = r => {
    const k = keyword(r.keyword), pid = id(r.product_id);
    return k && (r.product_id == null || r.product_id === "" || pid)
      ? JSON.stringify([k, pid]) : null;
  };
  const byAds = [WORD_TABLE, TERM_TABLE].map(table => group(bundle, adsWords(bundle, table, fallback), r =>
    r.eligible && bundle.inRange(r.day) ? keyOf(r) : null, `${table} 排除与范围/键或查找过滤器不匹配的行`));
  const keywordEffect = (fallback || []).filter(r => r.source === "analytics-product keywordEffect");
  const effect = keywordEffect.length ? keywordEffect : bundle.table("analytics products", "analytics_product_keywords");
  const byAnalyzer = group(bundle, effect, r => id(r.product_id) ? keyOf(r) : null, "Product Analyzer 流入搜索词关键未确认排除");
  if (byAnalyzer.size) bundle.notes.add("流入搜索词数字与现有Product Analyzer统计表相同；无法验证现有报告中原始空白值是否已转换为 0。");
  bundle.excluded((fallback || []).filter(r => r.source === "analytics-keyword getKeywords").length, "Keyword Analyzer getKeywords：排除无产品ID的单独账户统计");
  const byIndex = group(bundle, index, r => keyword(r.keyword), "Keyword Index 不排除关键字");
  const keys = new Set(union(...byAds, byAnalyzer));
  const words = new Set([...keys].map(key => JSON.parse(key)[0]));
  for (const k of byIndex.keys()) if (!words.has(k)) keys.add(JSON.stringify([k, null]));
  if (keys.size) bundle.notes.add("无产品ID的广告·Index单行product_id=null。该索引基于关键字，因此不允许组合产品。 Optional关键字和Search Terms广告人物也禁止组合。");
  for (const key of [...keys].sort(cmp)) {
    const [k, pid] = JSON.parse(key);
    const [wordRows, termRows] = byAds.map(map => map.get(key) || []);
    const effectRows = byAnalyzer.get(key) || [], indexRows = byIndex.get(k) || [];
    const periods = [...new Set(effectRows.map(r => text(r.period)).filter(Boolean))].sort(cmp);
    const indexValue = (values, column) => {
      const distinct = new Set(values.filter(value => value !== null));
      if (distinct.size > 1) bundle.notes.add(`Keyword Index ${column}：排除规范化关键字之间的值冲突的情况`);
      return distinct.size === 1 ? [...distinct][0] : null;
    };
    const nd = indexValue(indexRows.map(r => text(r.nd)), "nd");
    const sameWindow = nd && indexRows.every(r => r.nd === nd);
    out.row({ keyword: k, product_id: pid, keyword_raw: (wordRows[0] ?? termRows[0] ?? effectRows[0] ?? indexRows[0]).keyword,
      ...adValues(wordRows, "ad_"), ...adValues(termRows, "search_term_"),
      analyzer_impressions: sum(effectRows, r => r.impressions ?? r.views), analyzer_clicks: sum(effectRows, r => r.clicks),
      analyzer_periods: periods.length ? periods.join(",") : null,
      search_index: sameWindow ? indexValue(indexRows.map(r => number(r.search_index)), "search_index") : null,
      seller_scale: sameWindow ? indexValue(indexRows.map(r => number(r.seller_scale)), "seller_scale") : null,
      keyword_index_nd: nd, keyword_index_observed_at: indexRows.length ? text(bundle.commands.get("keywords")?.finished_at) : null,
    });
  }
  return out.result();
}

const storeMetrics = [
  ["page_views", "全页视图", TIMES, "pvLong.value", "汇总表 总浏览量大小对比"],
  ["visitors", "总访客数", PEOPLE, "uvLong.value", "汇总表 每日总访客量对比"],
  ["minisite_page_views", "迷你网站页面视图", TIMES, "minisitePv.value", "与总浏览量分开检查迷你网站流量"],
  ["minisite_visitors", "迷你网站访客", PEOPLE, "minisiteUv.value", "与总访问者分开检查迷你网站流入量"],
];

function daily(bundle) {
  const out = new Combined(bundle, "daily");
  out.identity("date", "美国太平洋地区计数日期", DATE, "ads report/account_day/date · inquiries list/us_date · store summary/statDate.value", BUNDLE,
    "广告/查询 Pacific 日期；商店与服务器日期相结合（未提供时区）");
  declareAds(out, "ad_", "account_day");
  for (const [name, ko, unit, field, judge] of storeMetrics) out.field("store_" + name, "商店 " + ko, unit, "store summary/store_summary/" + field, BUNDLE, judge);
  out.field("inquiry_count", "每日查询数量", COUNT, "查询list/inquiries/us_date或查询stats/inquiry_stats/us_date", BUNDLE, "该日期的列表查询行数；可能与广告查询重叠");
  economics(out, "ad_");
  out.ratio("ad_ctr", "广告点击率", RATE, "ad_clicks", "ad_impressions", "广告展示与点击比较");
  const dayKey = (value) => bundle.inRange(date(value)) ? value : null;
  const ads = group(bundle, bundle.table("ads report", "account_day"), r => dayKey(r.date), "account_day 日期未确认/超出范围已排除");
  const store = group(bundle, bundle.table("store summary", "store_summary"), r => {
    const stat = dayKey(r["statDate.value"]);
    return stat && (r._query_day == null || stat === r._query_day) ? stat : null;
  }, "store_summary 日期未确认/与搜索日期不匹配/排除在范围之外");
  const list = bundle.table("inquiries list", "inquiries");
  const inquiries = list === null ? group(bundle, bundle.table("inquiries stats", "inquiry_stats")?.filter(r => r.dimension === "us_date"),
    r => dayKey(r.value), "查询统计日期未确认/超出范围排除")
    : group(bundle, list, r => dayKey(r.us_date), "询价清单日期未确认/超出范围排除");
  if (store.size) bundle.notes.add("商店的每日 statDate 中没有时区，因此仅与服务器日期显示相匹配。");
  if (ads.size) bundle.notes.add("这是广告帐户每日行的总和，不会被产品每日总和替换。");
  for (const day of union(ads, store, inquiries)) {
    const storeRow = single(bundle, store.get(day) || [], "store_summary 排除具有相同日期的重复行");
    const q = inquiries.get(day) || [];
    out.row({ date: day, ...adValues(ads.get(day) || [], "ad_"),
      ...Object.fromEntries(storeMetrics.map(([name, , , field]) => ["store_" + name, number(storeRow[field])])),
      inquiry_count: list === null ? sum(q, r => r.inquiries) : q.length || null,
    });
  }
  return out.result();
}

const builders = { products, keywords, daily };
function compare(dirA, dirB) {
  const key = ["table_kind", "product_id", "keyword", "date"];
  const fields = { table_kind: { ko: "组合表类型", unit: TEXT, source: "combine kind", period: "A·B捆绑期", judge: "按类型使用原钥匙；其余键为空" } };
  const rows = [], notes = new Set(), sources = new Map();
  let a, b;
  for (const kind of KINDS) {
    a = builders[kind](dirA());
    b = builders[kind](dirB());
    for (const k of a.key) fields[k] = a.fields[k];
    const values = Object.entries(a.fields).filter(([k]) => !a.key.includes(k));
    for (const [k, spec] of values) {
      for (const side of ["a", "b"]) fields[`${kind}_${k}_${side}`] = { ...spec, ko: spec.ko + " " + side.toUpperCase(), period: side.toUpperCase() + ": " + spec.period };
      if (nonnumeric.has(spec.unit)) continue;
      const base = `${kind}_${k}`;
      const operands = `${base}_b, ${base}_a`;
      fields[base + "_delta"] = { ...spec, ko: spec.ko + " 差异", source: operands, period: "A·B: " + spec.period, judge: "B-A；仅当两个值都存在时才进行比较" };
      fields[base + "_change_rate"] = { ...fields[base + "_delta"], ko: spec.ko + " 变化率", unit: CHANGE, judge: "(B − A) / A; A=0，如果没有值则为 null" };
      fields[base + "_reason"] = { ...fields[base + "_delta"], ko: spec.ko + " 不具有可比性的原因", unit: TEXT, judge: "区分缺失参考值和零参考值" };
    }
    for (const [side, table] of [["a", a], ["b", b]]) {
      table.notes.forEach(note => notes.add(`${side.toUpperCase()} ${kind}: ${note}`));
      table.sources.forEach(source => sources.set(`${side}/${source.command}/${source.table}`, { ...source, side }));
    }
    const index = (table) => new Map(table.rows.map(row => [JSON.stringify(table.key.map(k => row[k])), row]));
    const aa = index(a), bb = index(b);
    for (const id of union(aa, bb)) {
      const x = aa.get(id), y = bb.get(id);
      const row = { table_kind: kind, ...Object.fromEntries(a.key.map(k => [k, (x ?? y)[k]])) };
      for (const [k, spec] of values) {
        const base = `${kind}_${k}`;
        const av = row[base + "_a"] = x?.[k] ?? null;
        const bv = row[base + "_b"] = y?.[k] ?? null;
        if (nonnumeric.has(spec.unit)) continue;
        const comparable = !["search_index", "seller_scale"].includes(k) || x?.keyword_index_nd === y?.keyword_index_nd;
        const delta = row[base + "_delta"] = av !== null && bv !== null && comparable ? add([bv, -av]) : null;
        row[base + "_change_rate"] = delta !== null && av !== 0 ? number(delta / av) : null;
        row[base + "_reason"] = av === null || bv === null ? "无 A 或 B 值"
          : !comparable ? "Keyword Index nd 不匹配" : av === 0 ? "分母A=0"
            : row[base + "_change_rate"] === null ? "超出计算范围" : null;
      }
      rows.push(row);
    }
  }
  return { schema: SCHEMA, kind: "compare", bundle: a.bundle, bundle_b: b.bundle, period: { a: a.period, b: b.period },
    key, fields, rows: rows.map(r => Object.fromEntries(Object.keys(fields).map(k => [k, r[k] ?? null]))),
    notes: [...notes], sources: [...sources.values()] };
}

function csv({ fields, rows }) {
  const escape = value => {
    const s = String(value ?? "");
    return /[",\r\n]/.test(s) ? '"' + s.replaceAll('"', '""') + '"' : s;
  };
  const header = Object.keys(fields);
  return [header.join(","), ...rows.map(r => header.map(k => escape(r[k])).join(","))].join("\r\n") + "\r\n";
}

function outputStat(file) {
  const stat = lstatSync(file, { throwIfNoEntry: false, bigint: true });
  if (stat && !stat.isFile()) throw new Error("Expected a regular output file.");
  return stat;
}

function checkOutput(file, expected) {
  const current = outputStat(file);
  if (current?.dev !== expected?.dev || current?.ino !== expected?.ino) {
    throw new Error("Output changed during save.");
  }
}

class RecoveryRequired extends Error {
  constructor(message, keepBackup = false) {
    super(message);
    this.keepBackup = keepBackup;
  }
}

function rollbackJson(jsonPath, published, backup, staging) {
  if (!backup) {
    try {
      checkOutput(jsonPath, published);
      try {
        return unlinkSync(jsonPath);
      } catch {
        if (!outputStat(jsonPath)) return;
        // Reserve a private destination on the same filesystem before moving the new output.
        const quarantine = mkdtempSync(path.join(staging, "rollback-"));
        checkOutput(jsonPath, published);
        return renameSync(jsonPath, path.join(quarantine, "uncommitted.json"));
      }
    } catch {
      throw new RecoveryRequired("Cannot save compare results. Recovery required: inspect combine/compare.json " +
        "in the first bundle before use. No previous JSON existed and the CSV was not replaced.");
    }
  }
  try {
    checkOutput(jsonPath, published);
    try {
      renameSync(backup, jsonPath);
    } catch {
      // Recheck before removing the published file and refuse to copy over a new file.
      checkOutput(jsonPath, published);
      unlinkSync(jsonPath);
      copyFileSync(backup, jsonPath, constants.COPYFILE_EXCL);
    }
  } catch {
    const folder = path.basename(path.dirname(backup));
    throw new RecoveryRequired("Cannot save compare results. Restore compare.json from " +
      `combine/${folder}/previous.json in the first bundle.`, true);
  }
}

function saveCompare(dir, staging, json, csvText) {
  const jsonPath = path.join(dir, "compare.json");
  const csvPath = path.join(dir, "compare.csv");
  const previousJson = outputStat(jsonPath);
  const previousCsv = outputStat(csvPath);
  const stagedJson = path.join(staging, "compare.json");
  const stagedCsv = path.join(staging, "compare.csv");
  const backup = path.join(staging, "previous.json");
  writeFileSync(stagedJson, json, { mode: 0o600, flag: "wx" });
  writeFileSync(stagedCsv, csvText, { mode: 0o600, flag: "wx" });

  // The original CSV stays in place until the last rename succeeds.
  const published = outputStat(stagedJson);
  if (previousJson) linkSync(jsonPath, backup);
  checkOutput(jsonPath, previousJson);
  renameSync(stagedJson, jsonPath);
  try {
    checkOutput(csvPath, previousCsv);
    renameSync(stagedCsv, csvPath);
  } catch (error) {
    rollbackJson(jsonPath, published, previousJson ? backup : null, staging);
    throw error;
  }
}

function save(result, json, csvText) {
  const dir = path.join(result.bundle, "combine");
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  if (!lstatSync(dir).isDirectory()) throw new Error("组合/路径必须是常规目录");
  const staging = mkdtempSync(path.join(dir, ".tmp-"));
  let recovery;
  try {
    if (result.kind === "compare") return saveCompare(dir, staging, json, csvText);
    for (const [ext, contents] of [["json", json], ["csv", csvText]]) {
      const file = result.kind + "." + ext;
      writeFileSync(path.join(staging, file), contents, { mode: 0o600 });
      renameSync(path.join(staging, file), path.join(dir, file));
    }
  } catch (error) {
    if (error instanceof RecoveryRequired) recovery = error;
    throw error;
  } finally {
    if (!recovery?.keepBackup) {
      try {
        rmSync(staging, { recursive: true, force: true });
      } catch (error) {
        throw recovery ?? error;
      }
    }
  }
}

export function combineMain(args, opt, log) {
  const [kind] = args;
  if (args.length !== 1 || ![...KINDS, "compare"].includes(kind)) throw new Error("组合产品|关键词|每日|比较必填");
  if (kind === "compare" && (opt.from.length !== 1 || !opt.from[0] || !opt["from-b"])) {
    throw new Error("Specify both bundle folders: " + compareUsage);
  }
  if (opt.from.length !== 1 || !opt.from[0]) throw new Error("合并 --from 需要一个<捆绑文件夹>");
  if (kind !== "compare" && opt["from-b"] != null) throw new Error("--from-b <Bundle 2> 仅用于组合比较");
  if (opt.json && opt.csv) throw new Error("--json和--csv不能一起使用");
  const result = kind === "compare" ? compare(() => new Bundle(opt.from[0]), () => new Bundle(opt["from-b"], "--from-b"))
    : builders[kind](new Bundle(opt.from[0]));
  const json = JSON.stringify(result, null, 2) + "\n", csvText = csv(result);
  try {
    save(result, json, csvText);
  } catch (error) {
    if (kind !== "compare" || error instanceof RecoveryRequired) throw error;
    throw new Error("Cannot save compare results. Check write access to the first bundle's output folder.");
  }
  log((opt.csv ? csvText : json).trimEnd());
  return 0;
}
