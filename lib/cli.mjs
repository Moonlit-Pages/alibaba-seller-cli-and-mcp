// Command registry and runner. Read commands = (seller-center pages to dump) + (report over the dump).
// With --from <dump folder> nothing is fetched; otherwise the engine dumps those pages for the
// requested range (split into windows of at most MAX_WINDOW_DAYS) and the report merges the windows.
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { readFileSync, existsSync, statSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseDate, resolveRange, splitRange } from "./dates.mjs";
import { ONETALK, onetalkMain } from "./onetalk.mjs";
import { formatSends, readSends, unblockSend } from "./sendlog.mjs";
import { flowMain } from "./flow.mjs";
import { loadBundles as bundlesLoad, pickBundles } from "./bundles.mjs";
import { runBundles as bundleRun, formatList as bundleList, bundleSpecs } from "./bundle.mjs";
import { periodGroups, resolveQuery, planWindows, excludeOpenTail, cacheDirs, readAdsBounds, completeAdsCache, CATALOG } from "./periods.mjs";
import { combineMain, compareHelp } from "./combine.mjs";
import { pythonCmd, asideCmd } from "./platform.mjs";
import { read as gatewayRead, RUN_LIMIT_MS } from "./accio_data.mjs";
import { latestReportDay, iso } from "./dates.mjs";
import { FEATURE_HELP, authCommand, featureReadCommand } from "./seller_features.mjs";

const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
export const ENGINE = path.join(ROOT, "engine");
export const DEFAULT_CONFIG = path.join(homedir(), ".aliops-ops/seller-report/accounts.json");

// Keep Node consumers on the exact Python-owned registry rather than duplicating codes.
export function authReasons() {
  const source = readFileSync(path.join(ENGINE, "auth_reasons.py"), "utf8");
  const block = source.match(/# AUTH_REASONS_JSON_BEGIN\s*\nAUTH_REASONS = (\{[\s\S]*?\})\s*\n# AUTH_REASONS_JSON_END/);
  if (!block) throw new Error("auth reason registry is malformed");
  return JSON.parse(block[1]);
}

const INQ = ["inquiries"];
const ADS = ["ads-report", "ads-campaigns"];

export const READ_COMMANDS = {
  weekly: { pages: ["store-summary", "inquiries", "misc-orders-list", "ads-report"], report: "weekly",
    help: "连续7天新增询价，TM，订单，每日总访客量（最大），广告费1行【需--start D --end D】" },
  "ads adgroups": { liveRead: "ads-adgroups", help: "用于按展示广告组查看曝光度、点击次数、费用和订单。" },
  "ads showcase": { liveRead: "ads-showcase", help: "用于查看展示订单状态、操作槽位以及期间表现（曝光和点击趋势）。" },
  "ads brand": { liveRead: "ads-brand", help: "用于查看品牌活动、材料、排除设置和关键字效果。" },
  "ads creatives": { liveRead: "ads-creatives", help: "用于查看广告素材的审核和发布状态。" },
  "products effect": { liveRead: "products-effect", help: "所有产品的月度效果、锁定状态和雷达汇总（--days/--start/--end 不适用于服务器请求）" },
  "products growth": { liveRead: "products-growth", help: "在查看要培育的产品列表时使用。" },
  "funds balance": { liveRead: "funds-balance", help: "用它来查看费用状态、钱包、余额和未连接的外币。" },
  "promotions events": { liveRead: "promotions-events", help: "用它来查看可用的促销活动和您的参与历史记录。" },
  "store tasks": { liveRead: "store-tasks", help: "用于查看成长/星级任务进度和制裁分数。" },
  "knowledge files": { liveRead: "knowledge-files", help: "用于查看知识库文件夹和文件的元数据。" },

  "funds invoice-bills": { pages: ["funds-invoice-bills"], report: "funds-invoice-bills", menuRead: true, help: "未开票原始发票清单；未应用当前视图/日期选项" },
  "funds invoice-history": { pages: ["funds-invoice-history"], report: "funds-invoice-history", menuRead: true, help: "原始发票历史记录；未应用当前视图/日期选项" },
  "certifications suggestions": { pages: ["certifications-suggestions"], report: "certifications-suggestions", menuRead: true, help: "推荐认证列表原始；未应用当前视图/日期选项" },

  "reviews counts": { pages: ["reviews-counts"], report: "reviews-counts", menuRead: true, help: "每个选项卡的原始评论数量（不包括评论正文和评级）；未应用当前视图/日期选项" },
  "orders refunds": { pages: ["orders-refunds"], report: "orders-refunds", menuRead: true, help: "原始退款案例列表（不包括买家信息）；未应用当前视图/日期选项" },
  "orders chargebacks": { pages: ["orders-chargebacks"], report: "orders-chargebacks", menuRead: true, help: "原始退款争议清单；未应用当前视图/日期选项" },
  "promotions discounts": { pages: ["promotions-discounts"], report: "promotions-discounts", menuRead: true, help: "产品折扣活动原始清单；未应用当前视图/日期选项" },
  "promotions coupons": { pages: ["promotions-coupons"], report: "promotions-coupons", menuRead: true, help: "原始促销优惠券列表；未应用当前视图/日期选项" },
  "logistics orders": { pages: ["logistics-orders"], report: "logistics-orders", menuRead: true, help: "原始物流订单清单（不含地址和联系方式）；未应用当前视图/日期选项" },
  "funds collected": { pages: ["funds-collected"], report: "funds-collected", menuRead: true, help: "原始存款详细信息（不包括银行和付款识别信息）；未应用当前视图/日期选项" },
  "funds fees": { pages: ["funds-fees"], report: "funds-fees", menuRead: true, help: "原始费用详情；未应用当前视图/日期选项" },
  "funds withdrawals": { pages: ["funds-withdrawals"], report: "funds-withdrawals", menuRead: true, help: "原始提款详细信息（无提款执行）；未应用当前视图/日期选项" },
  "funds settlements": { pages: ["funds-settlements"], report: "funds-settlements", menuRead: true, help: "检查结算详情（原文/服务器错误导致失败终止）；未应用当前视图/日期选项" },
  "certifications list": { pages: ["certifications-list"], report: "certifications-list", menuRead: true, help: "认证列表查询（正文为空，服务器错误时终止失败）；未应用当前视图/日期选项" },

  "keywords index-detail": { pages: ["keyword-index-detail"], report: "keywords-index-detail", discovery: true, required: { flag: "keyword" }, help: "搜索词前后、相关词、国家、趋势原始 --keyword '...' [--days 7|30]" },
  "keywords category-top": { pages: ["keyword-category-top"], report: "keywords-category-top", discovery: true, help: "分类 热门搜索词 raw [--category-id N] [--days 7|30]" },
  "keywords breakout": { pages: ["keyword-breakout"], report: "keywords-breakout", discovery: true, help: "快速上升的原始搜索词 [--category-id N] [--days 90|180]" },
  "analytics visitor-keywords": { pages: ["visitor-keywords"], report: "visitor-keywords", discovery: true, help: "访问买家搜索词原始 [--days 7|30|90]" },
  "analytics visitor-products": { pages: ["visitor-products"], report: "visitor-products", discovery: true, help: "访问原始感兴趣的项目 [--days 7|30|90]" },
  "analytics visitor-categories": { pages: ["visitor-categories"], report: "visitor-categories", discovery: true, help: "来访买家类别偏好原始 [--days 7|30|90]" },
  "analytics visitor-market-products": { pages: ["visitor-market-products"], report: "visitor-market-products", discovery: true, help: "来访买家感兴趣的所有产品均未加工 [--days 7|30|90]" },
  "analytics visitor-groups": { pages: ["visitor-groups"], report: "visitor-groups", discovery: true, help: "原始买家组" },
  "analytics market-keywords": { pages: ["market-keywords"], report: "market-keywords", discovery: true, help: "市场搜索词排名原始 [--category-id N] [--days 30]" },
  "analytics market-countries": { pages: ["market-countries"], report: "market-countries", discovery: true, help: "市场国家排名原始[--category-id N][--days 30]" },
  "analytics market-summary": { pages: ["market-summary"], report: "market-summary", discovery: true, help: "市场概要原始[--category-id N]" },
  "analytics market-trend": { pages: ["market-trend"], report: "market-trend", discovery: true, help: "市场走势原始[--category-id N]" },
  "analytics seller-benchmark": { pages: ["seller-benchmark"], report: "seller-benchmark", discovery: true, help: "卖家比较原始 [--category-id N]" },
  "analytics market-products": { pages: ["market-products"], report: "market-products", discovery: true, help: "市场顶级产品原料 [--category-id N] [--days 30]" },
  "store summary": { pages: ["store-summary"], report: "store-summary", help: "商店流量汇总原始数据（选择每日时段）" },
  "store visitors": { pages: ["store-visitors"], report: "store-visitors", help: "按商店页面类型划分的原始访问详细信息（选择每日时段）" },
  "store today": { pages: ["store-today"], report: "store-today", help: "商店管理今日指标原始（当前快照）" },
  "store rating": { pages: ["store-rating"], report: "store-rating", help: "Star Rating 级原始（当前快照）" },
  "store health": { pages: ["store-health"], report: "store-health", help: "Star Rating 健康状况原始（当前快照）" },
  "store indicators": { pages: ["store-indicators"], report: "store-indicators", help: "Star Rating 指标原始（当前快照）" },
  "store thresholds": { pages: ["store-thresholds"], report: "store-thresholds", help: "Star Rating 原始等级（当前快照）" },

  "ads competition-keywords": { pages: ["ads-competition-keywords"], report: "ads-competition-keywords", help: "竞争性关键词原始" },
  "ads industry-compare": { pages: ["ads-industry-compare"], report: "ads-industry-compare", help: "将一项营销活动与行业平均水平进行比较时（营销活动详细信息屏幕）。全账户行业比较/产品诊断是广告行业" },
  "ads product-benchmark": { pages: ["ads-product-benchmark"], report: "ads-product-benchmark", help: "与活动中每种产品的行业平均水平进行比较（活动详细信息屏幕）。行业报告选项卡为广告行业" },
  "ads campaign-countries": { pages: ["ads-campaign-countries"], report: "ads-campaign-countries", help: "按国家/地区查看一项营销活动的效果时（营销活动详细信息屏幕）。账户范围内的广告区域细分" },
  "ads campaign-advice": { pages: ["ads-campaign-advice"], report: "ads-campaign-advice", help: "原始营销活动推荐（仅查看）" },
  "ads recommended-products": { pages: ["ads-recommended-products"], report: "ads-recommended-products", help: "推荐产品原料（最多 20 个）" },
  "ads brand-groups": { pages: ["ads-brand-groups"], report: "ads-brand-groups", help: "品牌产品组原料" },
  "inquiries folders": { pages: ["misc-inquiry-folders"], report: "inquiry-folders", help: "查询文件夹/类型名称/号码原始（如果未返回号码则为空）" },
  "products risk-counts": { pages: ["misc-product-negative"], report: "products-risk-counts", help: "产品违规/改进需要聚合原料" },
  "products power-score": { pages: ["misc-product-power"], report: "products-power-score", help: "产品增长分数原始完整列表；服务器数量比较" },
  "products risk-tasks": { pages: ["misc-product-risk-tasks"], report: "products-risk-tasks", help: "通过查询整个产品 ID 原始信息来聚合有风险的任务" },
  "orders list": { pages: ["misc-orders-list"], report: "orders-list", help: "完整的原始订单列表（不包括买家个人信息）；总对比度； --days/--start/--end 不适用于服务器请求" },
  "knowledge metrics": { pages: ["misc-knowledge-metrics"], report: "knowledge-metrics", help: "AI知识库调用/文件索引原始" },
  "inquiries list": { pages: INQ, report: "inquiry-list", help: "联系人列表（仅限允许的字段） [--unread] [--type 产品|公司|tm] [--country XX] [--status N] [--limit N]" },
  "inquiries stats": { pages: INQ, report: "inquiry-stats", help: "按类型、入口点、设备、国家/地区、回复状态和日期划分的查询数量" },
  "inquiries by-product": { pages: ["inquiries", "ads-report", "analytics-product"], report: "inquiry-by-product", help: "产品ID → 询价（TM 为“TM 流入”）" },
  "ads daily": { pages: [...ADS, "ads-history"], report: "ads-daily", help: "日期原始广告费用·曝光·点击·查询·L1+ [--level广告|产品|关键词]" },
  "ads campaigns": { pages: ["ads-campaigns"], report: "ads-campaigns", help: "营销活动当前设置原始：状态、期间、预算、出价、产品、关键字" },
  "ads history": { pages: ["ads-history"], report: "ads-history", help: "期间原始广告变更历史（卖家中心保存2个月；无法恢复之前状态）" },
  "ads product-inquiries": { pages: ["ads-report", "inquiries"], report: "ads-product-inquiries", help: "产品广告日金额 → 匹配产品ID ID·国家·买家级别查询" },
  "ads report": { pages: ["ads-report"], report: "ads-report", help: "广告报表表：产品×天、活动×天、账户×天" },
  "ads segments": { pages: ["ads-segments"], report: "ads-segments", generated: "segments",
    help: "它用于按地区、时区和目标条件细分广告效果。表区域（店铺·产品·手册）·小时·目标（区域13/潜在客户14/配送终端15/配送场景16/组合标签17）。在请求正文时间中指定时间段，并将实际响应时间段（period_start/period_end）添加到每个表中。" },
  "ads industry": { pages: ["ads-industry"], report: "ads-industry", generated: "industry",
    help: "我们用它来将我们的广告和产品表现与行业平均水平和最高水平进行比较。表industry_compare（内部/行业平均值/顶部，服务器最近1/7/仅30天）·product_diagnosis（我们的产品high/low）·category_products（同一类别中其他公司的排名）。连续写入响应周期，如果服务器给出 0 行/错误，则原因文本 + 退出 3/5 [--category-id N]" },
  "ads tables": { pages: ADS, report: "ads-tables", help: "所有广告表均按原样：AI·Manual 帐户/营销活动/产品/关键字/搜索词/转化规范表 所有列 + 营销活动列表 + 按产品列出的广告费用表，每个表收到的行数与 API totalRows（完整性）。如果收到的少，则退出3，再次转向接管。" },
  "ads products": { pages: [...ADS, "analytics-product"], report: "ads-products", help: "按产品日期 原始广告费用、曝光量、点击量、CPC、转化率、询盘费用 1" },
  "ads conversions": { pages: ["ads-report", "analytics-product"], report: "ads-conversions", help: "AI广告活动转化规范（全店、类型51）：视觉·广告/转化产品·国家·买家级别2类型·类型+屏值·广告费用÷转化（产品名称为Product Analyzer标题）" },
  "ads quality": { pages: ADS, report: "ads-quality", help: "买家质量：L1+ 买家点击率（第一）·询价·L3+·CPC·转化率·1次询价成本，按活动、月份、期间合计（Manual·AI）" },
  keywords: { pages: ["ads-report", "analytics-keyword", "analytics-product"], report: "keywords", kwIndex: true,
    help: "关键词原：广告Word Report（关键词·搜索词）·Product Analyzer 流入搜索词·Keyword Index（搜索索引·卖家规模）[--seed ‘血清’…] [--nd 30d] [--no-index]" },
  "keywords recommend": { pages: ["ads-report", "analytics-product"], report: "keywords-recommend", kwIndex: true,
    tables: ["ai.product", "ai.keyword", "ai.searchword", "manual.product", "manual.keyword", "manual.searchword"],
    help: "一款产品10个推荐关键词，仅数字（搜索量、竞争、出价、曝光、点击、CTR、查询、L1+ → 得分） --product <部分产品ID或名称>（如果缺少，产品列表，所有产品= --all-products） [--top 10] [--seed … ] [--nd 30d]" },
  bids: { pages: ADS, report: "bids", help: "广告系列出价（目标转化价格）/关键字出价字段" },
  "analytics products": { pages: ["analytics-product"], report: "analytics-products", granularity: "week",
    help: "Product Analyzer：按产品Views·Clicks·CTR·Visitors·保存·分享·比较·询价·询价率·负责人·P4P/KWA + 流入搜索词【--granularity周|月】" },
};

// Reads alibaba-data sends through the gateway's seller-gw server. The server's commands.json
// allowlist is this same set (test/gateway-server.test.mjs fails if the two drift); every other read —
// a menu/store snapshot, a discovery page, or a read with its own --limit/--seed/--product options —
// keeps the direct cookie api path, because the gateway call carries only command/account/dates.
export const GATEWAY_READS = new Set([
  "ads report", "ads products", "bids", "keywords", "analytics products", "inquiries stats",
]);

// A gateway call carries only command/account/dates/format; an option that changes the answer makes
// 读取采用直接 api 路径（没有指导线：没有失败，网关只是不能
// carry the option).
const GATEWAY_OPTS = new Set(["limit", "type", "country", "status", "top", "max-seeds", "product", "level",
  "all-products", "unread", "seed", "seeds", "nd", "no-index", "pages", "max-pages", "fresh", "keyword",
  "category-id", "granularity"]);
const given = (v) => (Array.isArray(v) ? v.length > 0 : v !== undefined && v !== null && v !== false);
export function gatewayEligible(cmd, opt = {}) {
  return GATEWAY_READS.has(cmd) && ![...GATEWAY_OPTS].some((k) => given(opt[k]));
}

export function validateWeeklyRange(opt = {}) {
  if (!opt.start || !opt.end || opt.days != null || opt.weeks != null || opt.max || opt.all) {
    throw new Error("每周需要连续 7 天 --start YYYY-MM-DD --end YYYY-MM-DD");
  }
  const start = parseDate(opt.start, "--start");
  const end = parseDate(opt.end, "--end");
  if ((end.getTime() - start.getTime()) / 864e5 !== 6) {
    throw new Error("每周必须正好 7 天，包括开始日期和结束日期");
  }
}

// Old names of the inquiry data commands (they lived in alibaba-inquiry before 2026-11-17).
// Still accepted by every CLI; they run the alibaba-data command and say so on stderr.
export const LEGACY = {
  "inquiry list": "inquiries list", "inquiry stats": "inquiries stats",
  "inquiry by-product": "inquiries by-product",
};

export const FLAGS_WITH_VALUE = new Set(JSON.parse(
  readFileSync(path.join(ROOT, "lib", "flags-with-value.json"), "utf8")));

export function parseArgs(argv) {
  let compareError;
  const pos = [], opt = { from: [], seed: [], transport: "accio" };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (!a.startsWith("--")) { pos.push(a); continue; }
    const [k, inline] = a.slice(2).split(/=(.*)/s, 2);
    if (["runner", "shot", "button"].includes(k)) throw new Error(`删除了 UI 选项：--${k}`);
    if (FLAGS_WITH_VALUE.has(k)) {
      const v = inline ?? argv[++i];
      if (k === "from-b" && Object.hasOwn(opt, k)) {
        compareError = "Specify --from-b only once.";
      }
      if (inline == null && v?.startsWith("--")) {
        if (k === "from" || k === "from-b") throw new Error(`--${k} requires a folder before the next option.`);
        throw new Error(`--${k} 没有价值`);
      }
      if (v === undefined) throw new Error(`--${k} 没有价值`);
      if (k === "from" || k === "seed") opt[k].push(v); else opt[k] = v;
    } else opt[k] = true;
  }
  if (compareError && pos[0] === "combine" && pos[1] === "compare") throw new Error(compareError);
  if (opt.transport && !["api", "repl", "auto", "accio"].includes(opt.transport)) throw new Error("--transport 是 api|repl|auto|accio");
  return { pos, opt };
}

export function loadAccount(configPath, name) {
  if (!name) throw new Error("--account <帐户密钥> 为必填项（accounts.json 的密钥）");
  if (!existsSync(configPath)) throw new Error(`无帐户设置： ${configPath} （README 的 accounts.json 子句）`);
  const all = JSON.parse(readFileSync(configPath, "utf8"));
  const acc = all[name];
  if (!acc) throw new Error(`帐户 ${name} 这个 ${configPath} 没有以下键： ${Object.keys(all).sort().join(", ")})`);
  if (typeof acc.loginId !== "string" || !acc.loginId.trim()) throw new Error("loginId 为空");
  const asideAccount = acc.asideAccount ?? "u0";
  if (!/^u\d+$/.test(asideAccount)) throw new Error("asideAccount 是 u0、u1... 格式");
  return { ...acc, asideAccount, name };
}

const python = (args, run, stdio = "inherit") => { const [exe, ...pre] = pythonCmd(); return run(exe, [...pre, ...args], { stdio }); };
// Collection progress and summaries belong on stderr; stdout is the final report only.
const pythonDump = (args, run) => python(args, run, ["inherit", 2, "inherit"]);

export function defaultCapture(cmd, args) {
  const r = spawnSync(cmd, args, { encoding: "utf8", stdio: ["ignore", "pipe", "inherit"] });
  if (r.error) throw r.error;
  return { code: r.status ?? 1, stdout: r.stdout || "" };
}

// Keyword Index needs seeds: --seed values, else head terms from our own dump (report.py keyword-seeds).
// The index page is dumped into the last window folder so the report reads it with the rest.
export function dumpKeywordIndex({ account, configPath, dirs, range, opt, run, capture, err }) {
  let seeds = opt.seed.map((x) => x.trim()).filter(Boolean);
  if (!seeds.length) {
    const [exe, ...pre] = pythonCmd();
    const r = capture(exe, [...pre, path.join(ENGINE, "report.py"), "keyword-seeds", ...dirs.flatMap((d) => ["--from", d]),
      "--format", "json", ...(opt["max-seeds"] ? ["--max-seeds", String(opt["max-seeds"])] : []),
      ...(opt.product ? ["--product", String(opt.product)] : [])]);
    if (r.code !== 0) return r.code === 64 ? 0 : r.code; // product not resolved: the report prints the product list
    const rows = (JSON.parse(r.stdout || "{}").keyword_seeds) || [];
    rows.forEach((x) => err(`种子： ${x.seed} — ${x.basis}`));
    seeds = rows.map((x) => x.seed);
  }
  if (!seeds.length) { err("跳过 Keyword Index：无种子（指定为 --seed）"); return 0; }
  if (seeds.some((x) => x.includes("|"))) throw new Error("至 --seed |我写不了");
  // Keep seeded Word Report scopes in separate manifests, alongside the full-range dump.
  const seedRoot = path.join(dirs[0], "keyword-ad-seeds");
  for (const window of splitRange(range.start, range.end)) {
    const directory = path.join(seedRoot, `w-${window.start}_${window.end}`);
    const code = pythonDump([path.join(ENGINE, "seller_central_raw.py"), "--account", account.name, "--config", configPath,
      "--start", window.start, "--end", window.end, "--out", directory, "--pages", "ads-report",
      "--tables", "ai.keyword,ai.searchword,manual.keyword,manual.searchword", "--skip-requests", "--seeds", seeds.join("|"),
      ...(opt.transport ? ["--transport", opt.transport] : [])], run);
    if (code !== 0) return code;
    dirs.push(directory);
  }
  const last = path.join(dirs[0], "keyword-index");
  dirs.push(last);
  const w = range;
  const args = [path.join(ENGINE, "seller_central_raw.py"), "--account", account.name, "--config", configPath,
    "--start", w.start, "--end", w.end, "--out", last, "--pages", "keyword-index", "--seeds", seeds.join("|"),
    "--kw-nd", opt.nd || "30d"];
  if (opt["kw-pages"]) args.push("--kw-pages", String(opt["kw-pages"]));
  if (opt.transport) args.push("--transport", opt.transport);
  if (!opt.fresh && cachedPages(last, w, ["keyword-index"], { seeds, nd: opt.nd || "30d" }).length) {
    err("使用缓存：keyword-index（相同种子）- --fresh 获取新的");
    return 0;
  }
  return pythonDump(args, run);
}

export function defaultRun(cmd, args, opts) {
  const r = spawnSync(cmd, args, opts);
  if (r.error) throw r.error;
  return r.status ?? 1;
}

const localDay = (d) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
export const freshBoundsTimestamp = (fetched, now=new Date()) => {
  const date = new Date(fetched);
  return Number.isFinite(date.getTime()) && localDay(date)===localDay(now) && iso(latestReportDay(date))===iso(latestReportDay(now));
};

// Pages of an earlier dump in `dir` that answer this request again: same page, status ok, same
// granularity / range tables / keyword seeds, and fetched today or >= 3 days after the window end
// (Alibaba stats settle in 1-2 days). --fresh turns it off.
export function cachedPages(dir, w, pages, { granularity, tables, extras, requests, seeds, nd, now = new Date() } = {}) {
  const mp = path.join(dir, "manifest.json");
  if (!existsSync(mp)) return [];
  let man;
  try { man = JSON.parse(readFileSync(mp, "utf8")); } catch (e) { return []; }
  const today = localDay(now);
  const settled = new Date(w.end + "T00:00:00Z");
  settled.setUTCDate(settled.getUTCDate() + 3);
  return (pages || []).filter((key) => {
    const e = (man.pages || []).find((x) => x.key === key);
    if (!e || e.status !== "ok" || !(e.fetchedAt || man.generatedAt) || !existsSync(path.join(dir, "raw", key + ".jsonl"))) return false;
    if (man.start && man.end && (man.start !== w.start || man.end !== w.end)) return false;
    if (key === "ads-report" && man.start && !completeAdsCache(dir, tables, w.start, w.end)) return false;
    if (e.rangeIncomplete && !(key === "ads-report" && tables && man.start)) return false;  // ads tables short of totalRows: fetch again (continues them)
    const day = localDay(new Date(e.fetchedAt || man.generatedAt));
    const page = CATALOG.pages.find(p => p.key === key);
    if ((page?.storeContract || page?.menuRead) && day !== today) return false;
    if (day !== today && day < settled.toISOString().slice(0, 10)) return false;
    if (key === "analytics-product" && (e.granularity || "month") !== (granularity || "month")) return false;
    if (e.rangeTablesFiltered && !(tables && tables.every((t) => (e.rangeTables || []).includes(t)))) return false;
    if (requests && e.requestsFiltered && !requests.every(t => (e.requests || []).includes(t))) return false;
    if (extras && e.extrasFiltered && !extras.every(t => (e.extras || []).includes(t))) return false;
    if (key === "keyword-index" && (JSON.stringify(e.seeds || []) !== JSON.stringify(seeds || []) || e.nd !== nd)) return false;
    return true;
  });
}

// Pages whose last dump in `dir` stopped short of the API totalRows (continued with --resume).
export function incompletePages(dir, pages) {
  const mp = path.join(dir, "manifest.json");
  if (!existsSync(mp)) return [];
  try {
    const man = JSON.parse(readFileSync(mp, "utf8"));
    return (pages || []).filter((key) => (man.pages || []).some((x) => x.key === key && x.rangeIncomplete));
  } catch (e) { return []; }
}

// Live dump of `pages` over the range, one engine run per window. -> list of dump folders.
// Pages already in the window folder (cachedPages) are not fetched again unless --fresh.
export function dumpWindows({ account, configPath, pages, range, root, opt, run, granularity, tables, err = () => {}, today = latestReportDay() }) {
  const dirs = [], selection = [], excluded = [];
  const announced = new Set();
  const available = opt.fresh ? [] : cacheDirs(root);
  const candidatesFor = group => available.flatMap(dir => {
      const selected = group.pages, selectedTables = group.tables.length ? group.tables : undefined;
      const extras = group.extras.length ? group.extras : undefined;
      const requests = group.requests?.length ? group.requests : undefined;
      try {
        const m = JSON.parse(readFileSync(path.join(dir, 'manifest.json'), 'utf8'));
        const w = { start: m.start, end: m.end };
        if (!w.start || !w.end || cachedPages(dir, w, selected, { granularity, tables: selectedTables, extras, requests }).length !== selected.length) return [];
        return [{ ...w, dir }];
      } catch { return []; }
    });
  const groups = periodGroups(pages, tables)
    .filter(g => !["week", "month"].includes(g.period.mode) || g.period.mode === (granularity || "month"))
    .flatMap(group => {
      if (!group.tables.length) return [{ ...group, candidates: candidatesFor(group) }];
      // A complete table in an otherwise incomplete legacy dump remains reusable.
      // Tables sharing the same cached intervals can still be fetched in one engine call.
      const partitions = new Map();
      for (const table of group.tables) {
        const candidates = candidatesFor({ ...group, tables: [table] });
        const key = JSON.stringify(candidates);
        if (!partitions.has(key)) partitions.set(key, { ...group, tables: [], candidates });
        partitions.get(key).tables.push(table);
      }
      return [...partitions.values()];
    });
  for (const group of groups) {
    const selected = group.pages, selectedTables = group.tables.length ? group.tables : undefined;
    const extras = group.extras.length ? group.extras : undefined;
      const requests = group.requests?.length ? group.requests : undefined;
    const windows = planWindows(range, group.period, group.candidates);
    const planned = excludeOpenTail(windows, group.period, today);
    for (const w of planned.excluded) {
      const key = `${w.start}~${w.end}`;
      if (announced.has(key)) continue;
      announced.add(key);
      excluded.push(w);
      err(`说明： ${w.start}~${w.end} 尚未关闭，因此未提供 Product Analyzer → 排除（关闭 ${w.coverage_start}~${w.coverage_end} 只计算）`);
    }
    for (const w of planned.windows) {
      const dir = w.dir || (groups.length === 1 && windows.length === 1 ? root : path.join(root, `w-${w.start}_${w.end}${groups.length > 1 ? "--" + (selectedTables?.[0] || extras?.[0] || requests?.[0] || selected[0]) : ""}`));
      selection.push({ dir, pages: selected, tables: selectedTables, extras, requests });
      const pages = selected, tables = selectedTables;
      const cached = opt.fresh ? [] : cachedPages(dir, w, pages, { granularity, tables, extras, requests });
      if (cached.length) err(`使用缓存（${w.start}~${w.end}): ${cached.join(", ")} — --fresh 获得一个新的`);
      const todo = (pages || []).filter((k) => !cached.includes(k));
      if (pages && !todo.length) { dirs.push(dir); continue; }
      const args = [path.join(ENGINE, "seller_central_raw.py"), "--account", account.name, "--config", configPath,
        "--start", w.start, "--end", w.end, "--out", dir];
      if (pages) args.push("--pages", todo.join(","));
      if (opt.generated) args.push("--generated", opt.generated);
      if (opt["category-id"] != null) args.push("--category-id", String(opt["category-id"]));
      if (tables) args.push("--tables", tables.join(","));
      if (extras) args.push("--extras", extras.join(","));
      if (requests) {
        args.push("--requests", requests.join(","));
        if (!extras) args.push("--skip-extras");
      }
      else if (extras) args.push("--skip-requests");
      if (granularity) args.push("--granularity", granularity);
      if (opt.resume || (!opt.fresh && incompletePages(dir, todo).length)) args.push("--resume");
      if (opt.transport) args.push("--transport", opt.transport);
      if (opt["max-pages"]) args.push("--max-pages", String(opt["max-pages"]));
      const code = pythonDump(args, run);
      if (code !== 0) return { dirs, code, failedWindow: w, excluded };
      dirs.push(dir);
    }
  }
  return { dirs: [...new Set(dirs)], selection, code: 0, excluded };
}

// Inquiry list rows (report.py inquiry-list) for flows: --from dumps, else a fresh inquiries dump
// for --days N (default 30) / --start --end / --all.
export function listInquiryRows({ account, configPath, opt, run, capture, err }) {
  let dirs = opt.from || [];
  const range = resolveRange(opt.start || opt.end || opt.days || opt.weeks || opt.all ? opt : { ...opt, days: "30" });
  if (!dirs.length) {
    const res = dumpWindows({ account, configPath, pages: INQ, range, root: dumpRoot(account, range, opt), opt, run, err });
    if (res.code !== 0) throw new Error(`查询列表转储失败（退出代码 ${res.code})`);
    dirs = res.dirs;
  }
  const [exe, ...pre] = pythonCmd();
  const r = capture(exe, [...pre, path.join(ENGINE, "report.py"), "inquiry-list", ...dirs.flatMap((d) => ["--from", d]),
    "--start", range.start, "--end", range.end, "--format", "json"]);
  if (r.code !== 0) throw new Error(`读取查询列表失败（退出代码 ${r.code})`);
  return JSON.parse(r.stdout || "{}").inquiries || [];
}

function dumpRoot(account, range, opt) {
  if (opt["dump-dir"]) return opt["dump-dir"];
  const base = account.outDir || path.join(homedir(), "30_Assets", account.name, "seller-report");
  return path.join(base, `sellercentral-raw-${range.start}_${range.end}`);
}

// `ads segments` / `ads industry` build their request bodies in engine/ads_segments.py from the
// requested period. The planner only needs the page's window cap, so one `all` table stands in for
// every sub-tab the generated contract covers (the engine ignores the key and sends all of them).
export const GENERATED_PAGES = {
  segments: { key: "ads-segments", maxDays: 31 },
  industry: { key: "ads-industry", maxDays: 31 },
};
export function ensureGeneratedPage(kind) {
  const page = GENERATED_PAGES[kind];
  if (!page || CATALOG.pages.some((p) => p.key === page.key)) return null;
  CATALOG.pages.push({ key: page.key, url: "https://www2.alibaba.com/ads/report.htm",
    rangeTables: [{ key: "all", table: page.key, paged: true,
      period: { mode: "range", maxDays: page.maxDays, status: "verified" } }] });
  return page.key;
}

// Two CLIs 共享此转轮。 alibaba-inquiry（查询响应）= 仅 OneTalk 对话操作
// （回复、卡片、文件、产品卡、模板、标签）。 alibaba-data（数据分析）=每次读取和
// analysis command, inquiry data included (inquiries list|stats|by-product).
// alibaba-seller (scope "all") keeps every command for old scripts.
export const SCOPES = {
  inquiry: { prog: "alibaba-inquiry", title: "询价回复", shorthand: ["list", "stats", "by-product"] },
  data: { prog: "alibaba-data", title: "数据分析", shorthand: [] },
  all: { prog: "alibaba-seller", title: "全部", shorthand: [] },
};
const DATA_ONLY = ["dump", "pages", "combine"];

export function commandScope(cmd) {
  if (FEATURE_HELP[cmd]) return "both";
  if (cmd === "login" || cmd === "session" || cmd === "help") return "both";
  if (ONETALK[cmd] || cmd === "log" || cmd === "flow" || cmd === "unblock" || cmd === "inquiry unblock") return "inquiry";
  if (cmd === "bundle") return "both";
  if (READ_COMMANDS[cmd] || DATA_ONLY.includes(cmd)) return "data";
  return null;
}

// deps.gatewayRead replaces the gateway I/O (fixtures and unit tests stay offline); the CLI passes the
// real client when deps do not name one.
// alibaba-data reads: the Accio Work gateway first (--transport accio, the default), the direct
// cookie api when the gateway cannot serve the read. A command that ran and failed is not retried:
// the same engine answers the same way. gatewayRead undefined (no gateway reachable) -> straight api.
// The gateway client is async (the real one is); a sync stand-in in tests is fine, so the return value
// is a number for a sync gatewayRead and a Promise for the real one. bin/ awaits both.
// api(transport) runs the existing path. -> exit code (or a Promise of it).
export function readPath({ transport, cmd, account, start, end, out, format, err, api, gatewayRead, write = (s) => process.stdout.write(s) }) {
  // Only the reads gatewayEligible names run through the gateway; menu/store snapshots, discovery
  // pages and reads with their own options take the direct api path.
  if (transport !== "accio" || !gatewayRead || !account?.name) return api(transport === "accio" ? "api" : transport);
  const finish = (got) => {
    if (got.stderr) err(String(got.stderr).replace(/\n+$/, "")); // the CLI's own stderr, as is
    if (got.stdout) write(got.stdout.endsWith("\n") ? got.stdout : got.stdout + "\n");
    else if (got.data != null) write(JSON.stringify(got.data, null, 1) + "\n");
    return got.rc ?? 1;
  };
  const failed = (e) => {
    if (e?.code === 77) { err(`拒绝： ${e.message}`); return 77; } // the server refused the account: no retry
    err(`说明：通过网关失败（${String(e?.message || e).replace(/\s+/g, " ").slice(0, 200)}) → 直接接收(API)`);
    return api("api");
  };
  let got;
  try {
    got = gatewayRead({ command: cmd, account: account.name, start, end, out, format });
  } catch (e) {
    return failed(e);
  }
  if (got && typeof got.then === "function") return got.then(finish, failed);
  return finish(got);
}

export function main(argv, deps = {}) {
  const { run = defaultRun, log = console.log, err = console.error, scope = "all", capture = defaultCapture } = deps;
  const { pos, opt } = parseArgs(argv);
  if (SCOPES[scope].shorthand.includes(pos[0])) pos.unshift("inquiry");
  const configPath = opt.config || DEFAULT_CONFIG;
  let name2 = pos.slice(0, 2).join(" ");
  const legacy = LEGACY[name2];
  if (legacy) {
    err(`翻译：'${name2}' → alibaba-data ${legacy} （旧名称仍然有效）`);
    name2 = legacy;
  }
  const cmd = name2 === "inquiry unblock" ? name2 : READ_COMMANDS[name2] || ONETALK[name2] || FEATURE_HELP[name2] ? name2 : pos[0];
  // alibaba-data defaults to the gateway (accio); inquiry actions keep their direct api default
  // (a send/reply through accio is a different contract). An explicit --transport always wins.
  if (opt.transport === "accio" && commandScope(cmd) === "inquiry"
      && !argv.includes("--transport") && !argv.some((a) => String(a).startsWith("--transport="))) opt.transport = "api";

  if (!cmd || opt.help || cmd === "help" || (cmd === "bundle" && pos.length === 1)) {
    const helpCommand = cmd === "help" ? pos.slice(1, 3).join(" ") : cmd;
    const spec = scope !== "inquiry" && READ_COMMANDS[helpCommand];
    if (scope !== "inquiry" && (helpCommand === "combine compare" || (cmd === "combine" && pos[1] === "compare"))) {
      log(compareHelp(SCOPES[scope].prog));
    } else if (FEATURE_HELP[helpCommand]) {
      log(`${SCOPES[scope].prog} ${helpCommand} --account <帐户密钥>${helpCommand.startsWith("auth ") ? "" : " [--json]"}\n${FEATURE_HELP[helpCommand]}`);
    } else if (spec?.liveRead) {
      log(spec.help + "\n" + SCOPES[scope].prog + " " + helpCommand +
        " --account <账户密钥> [--transport api] [--json|--csv] [--out DIR]" +
        (spec.liveRead === "ads-brand" || spec.liveRead === "ads-showcase" ? " [--start YYYY-MM-DD --end YYYY-MM-DD | --days N]" : ""));
    } else log(usage(scope));
    return 0;
  }
  const owner = commandScope(cmd);
  if (!legacy && scope !== "all" && owner && owner !== "both" && owner !== scope) {
    err(`'${pos.join(" ")}' 是 ${SCOPES[owner].prog}(${SCOPES[owner].title}) 是命令： ${SCOPES[owner].prog} ${pos.join(" ")} …`);
    return 64;
  }
  if (cmd === "combine") return combineMain(pos.slice(1), opt, log);
  if (cmd === "auth" && pos[1] === "check") {
    authReasons(); // validate/read the shared registry in the Node entry point.
    if (!opt.all && !opt.account) { err("对于身份验证检查，需要 --account <帐户密钥> 或 --all。"); return 64; }
    return python([path.join(ENGINE, "auth_check.py"), "--config", configPath,
      ...(opt.all ? ["--all"] : ["--account", opt.account]), ...(opt.json ? ["--json"] : [])], run);
  }
  if (cmd.startsWith("auth ")) {
    const account = loadAccount(configPath, opt.account);
    return authCommand(pos[1], { account, configPath, log, oauthRequest: deps.oauthRequest, now: deps.now });
  }
  if (cmd === "logistics coverage" || cmd === "logistics ems" || cmd === "minisite pages") {
    const account = loadAccount(configPath, opt.account);
    if (deps.featureRead) return Promise.resolve(deps.featureRead(cmd, { account, configPath })).then((data) => featureReadCommand(cmd, data, log));
    return python([path.join(ENGINE, "seller_features.py"), cmd, "--account", account.name, "--config", configPath], run);
  }
  if (!READ_COMMANDS[cmd]?.liveRead && !deps.run && (["auto", "repl"].includes(opt.transport) || (cmd === "login" && (!opt.browser || opt.browser === "aside")))) {
    process.env.ALIBABA_SELLER_ASIDE ||= asideCmd();
  }
  if (cmd === "pages") return python([path.join(ENGINE, "seller_central_raw.py"), "--list-pages"], run);
  if (cmd === "login" || cmd === "session") {
    loadAccount(configPath, opt.account);
    const base = [path.join(ENGINE, "seller_central_raw.py"), "--account", opt.account, "--config", configPath];
    if (cmd === "session") {
      if (pos[1] !== "status") { err("唯一的会话子命令是 status：session status --account <account key>"); return 64; }
      return python([...base, "--session-status"], run);
    }
    if (!opt.browser) return python([...base, "--login"], run);
    return python([...base, "--browser-login", String(opt.browser), ...(opt.profile ? ["--profile", String(opt.profile)] : []),
      ...(opt["user-data-dir"] ? ["--user-data-dir", String(opt["user-data-dir"])] : []),
      ...(opt["via-cdp"] ? ["--via-cdp"] : []), ...(opt["sign-in"] ? ["--sign-in"] : [])], run);
  }
  const queryRange = (pages, tables) => {
    if (!opt.max && !opt.all) return resolveQuery(opt, pages, tables);
    if (opt.start || opt.end || opt.days != null || opt.weeks != null) throw new Error("仅使用 --max 和其他期间选项之一");
    const wanted = pages || CATALOG.pages.map(p => p.key);
    const unsupported = wanted.filter(k => !["ads-report", "ads-campaigns", "inquiries", "analytics-product", "analytics-keyword", "ads-segments", "ads-industry"].includes(k));
    if (unsupported.length) return resolveQuery(opt, wanted, tables); // unknown earliest dates stay explicit
    const today = new Date();
    const day = localDay(today);
    const currentBounds = dir => {
      try {
        const manifest = JSON.parse(readFileSync(path.join(dir, "manifest.json"), "utf8"));
        const fetched = manifest.pages?.find(p => p.key === "ads-report")?.fetchedAt || manifest.generatedAt;
        return fetched && freshBoundsTimestamp(fetched, today) ? readAdsBounds(dir) : null;
      } catch { return null; }
    };
    let bound;
    if (opt.from.length) {
      for (const dir of opt.from) {
        const candidate = currentBounds(dir);
        if (candidate) bound = candidate;
      }
    } else {
      const account = loadAccount(configPath, opt.account);
      const base = account.outDir || path.join(homedir(), "30_Assets", account.name, "seller-report");
      const dir = path.join(base, `sellercentral-bounds-${day}`);
      bound = currentBounds(dir);
      if (opt.fresh || !bound) {
        const code = pythonDump([path.join(ENGINE, "seller_central_raw.py"), "--account", account.name, "--config", configPath,
          "--start", day, "--end", day, "--out", dir, "--pages", "ads-report", "--skip-tables", "--requests", "api.data.dynamic.filter.data.efcec3b1", "--transport", "api"], run);
        if (code) throw new Error(`--max 日期过滤器查询失败：退出 ${code}`);
        bound = readAdsBounds(dir);
      }
    }
    if (!bound) throw new Error('--max：今日卖家中心日期过滤器无响应；第一次约会未知');
    const range = resolveQuery({ ...opt, max: false, all: false, start: bound.start, end: day }, wanted, tables);
    if (bound.end < range.end) range.end = bound.end;
    return range;
  };
  if (cmd === "dump") {
    const account = loadAccount(configPath, opt.account);
    const pages = opt.pages && opt.pages !== "all" ? opt.pages.split(",").map((s) => s.trim()).filter(Boolean)
      : CATALOG.pages.filter(p => !p.discovery).map(p => p.key);
    if (pages.some(key => CATALOG.pages.find(p => p.key === key)?.discovery))
      throw new Error("搜索词、访问者和市场页面使用接收搜索条件的 keywords/analytics 专用命令。");
    const range = queryRange(pages);
    range.warnings.forEach((w) => err("注意： " + w));
    const res = dumpWindows({ account, configPath, pages, range, root: opt.out || dumpRoot(account, range, opt), opt, run, granularity: opt.granularity, err });
    log(JSON.stringify({ query_start: range.start, query_end: range.end, windows: res.dirs, ...(res.excluded?.length ? { excluded: res.excluded } : {}) }));
    return res.code;
  }
  if (cmd === "log") {
    const rows = readSends(loadAccount(configPath, opt.account), { days: opt.days ? Number(opt.days) : null });
    log(opt.json ? JSON.stringify(rows, null, 1) : formatSends(rows));
    return 0;
  }
  if (cmd === "unblock" || cmd === "inquiry unblock") {
    const account = loadAccount(configPath, opt.account);
    if (!opt.key || !opt.reason) { err("查询解锁 --key <idempotencyKey> --reason <原因> [--allow-resend]"); return 64; }
    try {
      if (!unblockSend(account, String(opt.key), String(opt.reason), { env: deps.env || process.env,
        allowResend: Boolean(opt["allow-resend"]), actor: deps.actor || process.env.USER || "cli-user",
        ...(deps.now ? { now: deps.now } : {}) })) { err("没有该 idempotencyKey 的交付记录"); return 1; }
    } catch (error) { err(error.message); return 77; }
    log("手动解除重复发送拦截，并留下审核记录。");
    return 0;
  }
  if (cmd === "flow") {
    const account = loadAccount(configPath, opt.account);
    const listInquiries = (o) => listInquiryRows({ account, configPath, opt: o, run, capture, err });
    return flowMain(pos.slice(1), opt, { account, configPath, enginePath: path.join(ENGINE, "seller_central_raw.py"), log, err, run, listInquiries, ...(deps.spawn ? { spawn: deps.spawn } : {}), ...(deps.flowDeps || {}) });
  }
  if (cmd === "bundle") {
    // 业务单位捆绑：只有一个定义是lib/bundles.json。作为子进程按顺序执行每个命令。
    const def = bundlesLoad();
    const chosen = pos.slice(1).filter((x) => x !== "list");
    if (pos[1] === "list") return bundleList(def, { json: !!opt.json, log });
    if (opt.resume && chosen.length) { err("--resume 在该文件夹中写入清单命令列表：不带捆绑包名称运行"); return 64; }
    const picked = pickBundles(def, chosen);
    if (picked.unknown.length) {
      err(`捆绑包名称： ${def.bundles.map((b) => b.name).join(", ")}，全部（未知名称： ${picked.unknown.join(", ")})`);
      return 64;
    }
    const account = loadAccount(configPath, opt.account);
    const bundlesOpt = Object.fromEntries([["days", opt.days], ["start", opt.start], ["end", opt.end],
      ["max", opt.max || opt.all], ["fresh", opt.fresh], ["out", opt.out], ["resume", opt.resume],
      ...Object.values(READ_COMMANDS).flatMap((s) => (s.required?.flag ? [[s.required.flag, opt[s.required.flag]]] : []))]
      .filter(([, value]) => value != null && value !== false));
    return bundleRun({
      def, selected: picked.selected, specs: bundleSpecs(READ_COMMANDS, CATALOG.pages), opt: bundlesOpt, account, configPath, log, err,
      ...(deps.bundle ? { deps: deps.bundle } : {}),
    }).then((res) => res.code);
  }
  if (ONETALK[cmd]) {
    if (cmd === "inquiries" && pos.length !== 1) { err(`Commands you don't know: ${pos.join(" ")}\n` + usage(scope)); return 64; }
    const account = loadAccount(configPath, opt.account);
    return onetalkMain(ONETALK[cmd], opt, { account, configPath, enginePath: path.join(ENGINE, "seller_central_raw.py"), run, log, err, env: deps.env || process.env, ...(deps.spawn ? { spawn: deps.spawn } : {}) });
  }
  const spec = READ_COMMANDS[cmd];
  if (!spec) { err(`Commands you don't know: ${pos.join(" ")}\n` + usage(scope)); return 64; }

  if (cmd === "weekly") validateWeeklyRange(opt);

  if (spec.liveRead) return liveRead(spec, opt, { configPath, run, err });
  if (spec.discovery) return discoveryRead(spec, opt, { configPath, run, err });

  if (cmd.startsWith("store ") || spec.menuRead) {
    if (opt.transport && !["api", "auto", "accio"].includes(opt.transport)) { err("该命令仅适用于--transport API"); return 64; }
    opt.transport = "api";
  }
  const granularity = spec.granularity ? (opt.granularity || spec.granularity) : null;
  if (granularity && !["week", "month"].includes(granularity)) throw new Error("--granularity 是周或月");
  let dirs = opt.from, range = null, selection = null, excluded = null;
  if (spec.generated) ensureGeneratedPage(spec.generated);
  {
    range = queryRange(spec.pages, spec.tables);
    range.warnings.forEach((w) => err("注意： " + w));
  }
  let account;
  if (!dirs.length) {
    account = loadAccount(configPath, opt.account);
    if (!range) range = queryRange(spec.pages, spec.tables);
  } else {
    for (const d of dirs) if (!existsSync(path.join(d, "raw")) || !statSync(path.join(d, "raw")).isDirectory()) throw new Error(`不是转储文件夹（没有 raw/）： ${d}`);
  }
  const args = [path.join(ENGINE, "report.py"), spec.report, ...dirs.flatMap((d) => ["--from", d])];
  if (cmd === "weekly" && (account?.name || opt.account)) args.push("--account", account?.name || opt.account);
  if (range) args.push("--start", range.start, "--end", range.end);
  if (selection) args.push("--selection", JSON.stringify(selection));
  if (excluded) args.push("--excluded", JSON.stringify(excluded));
  args.push("--format", opt.json ? "json" : opt.csv ? "csv" : "table");
  if (spec.generated === "industry" && opt["category-id"] != null) args.push("--category-id", String(opt["category-id"]));
  let out = opt.out;
  if (out) args.push("--out", out);
  for (const k of ["limit", "type", "country", "status", "top", "max-seeds", "product", "level"]) if (opt[k] != null) args.push("--" + k, String(opt[k]));
  if (opt["all-products"]) args.push("--all-products");
  if (opt.unread) args.push("--unread");
  if (granularity) args.push("--granularity", granularity);
  // the direct path: dump the pages for the range, then report over them (or over --from folders)
  const api = (transport) => {
    if (dirs.length) return python(args, run);
    const res = dumpWindows({ account, configPath, pages: spec.pages, range, root: dumpRoot(account, range, opt), opt: { ...opt, transport, ...(spec.generated ? { generated: spec.generated } : {}) }, run, granularity, tables: spec.tables, err });
    if (res.code !== 0) { err(`转储失败（退出代码 ${res.code}, 窗口 ${res.failedWindow.start}~${res.failedWindow.end})`); return res.code; }
    args.splice(4, 0, ...res.dirs.flatMap((d) => ["--from", d])); // after `report.py <report> --from`
    if (selection === null && res.selection) args.push("--selection", JSON.stringify(res.selection));
    if (res.excluded?.length) args.push("--excluded", JSON.stringify(res.excluded));
    // keywords recommend without --product only lists products: no Keyword Index fetch.
    const pickOnly = spec.report === "keywords-recommend" && !opt.product && !opt["all-products"];
    if (spec.kwIndex && !opt["no-index"] && !pickOnly) {
      const code = dumpKeywordIndex({ account, configPath, dirs: res.dirs, range, opt: { ...opt, transport }, run, capture, err });
      if (code !== 0) { err(`Keyword Index 转储失败（退出代码 ${code})`); return code; }
    }
    return python(args, run);
  };
  return readPath({ transport: opt.transport, cmd, account: opt.from.length ? null : account, start: range?.start, end: range?.end,
    out: opt.out || null, format: opt.json ? "json" : opt.csv ? "csv" : "table", err,
    // Only plain page dumps and reports over them go through the gateway; see readPath.
    api, gatewayRead: opt.from.length || !gatewayEligible(cmd, opt) ? undefined : (deps.gatewayRead || gatewayRead) });
}

function liveRead(spec, opt, { configPath, run, err }) {
  if (!["api", "auto", "accio"].includes(opt.transport) || opt.from.length || opt["dump-dir"]) {
    err("该命令仅用于存储cookie API实际搜索（不支持--from/--dump-dir）");
    return 64;
  }
  const account = loadAccount(configPath, opt.account);
  const args = [path.join(ENGINE, "extra_reads.py"), spec.liveRead, "--config", configPath,
    "--account", account.name, "--format", opt.json ? "json" : opt.csv ? "csv" : "table"];
  if (spec.liveRead === "ads-brand" || spec.liveRead === "ads-showcase") {
    if (opt.max || opt.all) { err("不支持 --max/--all：指定 --start/--end 或 --days"); return 64; }
    const range = resolveRange({ ...opt, days: opt.days ?? (opt.start || opt.end || opt.weeks ? undefined : 7) });
    range.warnings.forEach(w => err("注意： " + w));
    args.push("--start", range.start, "--end", range.end);
  } else if (["start", "end", "days", "weeks", "max", "all"].some(k => opt[k] != null)) {
    err("说明：查看当前状态；持续时间选项不适用于服务器请求");
  }
  for (const flag of ["out", "limit", "max-pages"]) if (opt[flag] != null) args.push("--" + flag, String(opt[flag]));
  if (opt["max-pages"] != null && !/^[1-9]\d*$/.test(opt["max-pages"])) {
    err("--max-pages：需要整数 1 或更高");
    return 64;
  }
  return python(args, run);
}

// These APIs select rolling windows (nd) or server snapshots, never historical date ranges, so they
// always take the direct api path (the gateway carries date-range reads).
function discoveryRead(spec, opt, { configPath, run, err }) {
  const page = CATALOG.pages.find(p => p.key === spec.pages[0]);
  const schema = page.discovery;
  for (const flag of ["start", "end", "weeks", "max", "all", "nd", "granularity"])
    if (opt[flag] != null) throw new Error(`--${flag} 不支持：该API使用--days相对周期或服务器快照。`);
  let dirs = opt.from;
  if (dirs.length) {
    for (const flag of ["keyword", "category-id", "days"])
      if (opt[flag] != null) throw new Error(`因为--from复用了保存的查询条件——${flag}不能与以下一起使用`);
    for (const d of dirs) if (!existsSync(path.join(d, "raw"))) throw new Error(`不是转储文件夹（没有 raw/）：${d}`);
  } else {
    // the dump always asks the saved-cookie api; accio (the default) only means "not repl"
    if (opt.transport && !["api", "auto", "accio"].includes(opt.transport)) throw new Error("该命令仅支持--transport API");
    const query = {};
    if (opt.days != null || schema.defaultDays != null) {
      query.days = Number(opt.days ?? schema.defaultDays);
      if (!schema.days.includes(query.days)) throw new Error(`--days 支持： ${schema.days.join(", ") || "无（服务器快照）"}`);
    }
    if (schema.keyword) {
      if (typeof opt.keyword !== "string" || !opt.keyword.trim()) throw new Error("需要 --keyword");
      query.keyword = opt.keyword;
    } else if (opt.keyword != null) throw new Error("不支持--keyword");
    if (opt["category-id"] != null) {
      if (!schema.category || !/^[1-9][0-9]*$/.test(opt["category-id"])) throw new Error("--category-id 需要数字类别节点 ID");
      query.categoryId = opt["category-id"];
    }
    const account = loadAccount(configPath, opt.account);
    // Hash the full query so different keyword/category/nd requests never share cache files.
    const signature = createHash("sha256").update(JSON.stringify(query)).digest("hex").slice(0, 16);
    const range = resolveRange({ days: 1 });
    const dir = path.join(dumpRoot(account, range, opt), `${page.key}-${signature}`);
    if (opt.fresh || !cachedPages(dir, range, spec.pages).length) {
      const args = [path.join(ENGINE, "seller_central_raw.py"), "--account", account.name, "--config", configPath,
        "--transport", "api", "--start", range.start, "--end", range.end, "--out", dir,
        "--pages", page.key, "--discovery-options", JSON.stringify(query)];
      if (opt["max-pages"]) args.push("--max-pages", String(opt["max-pages"]));
      const code = pythonDump(args, run);
      if (code !== 0) return code;
    } else err(`缓存使用情况： ${page.key} — --fresh 获得一个新的`);
    dirs = [dir];
  }
  const args = [path.join(ENGINE, "report.py"), spec.report, ...dirs.flatMap(d => ["--from", d]),
    "--format", opt.json ? "json" : opt.csv ? "csv" : "table"];
  for (const flag of ["out", "limit"]) if (opt[flag] != null) args.push("--"+flag, String(opt[flag]));
  return python(args, run);
}

export function usage(scope = "all") {
  const { prog, title } = SCOPES[scope];
  const inq = scope !== "data", data = scope !== "inquiry";
  const rows = data ? Object.entries(READ_COMMANDS).map(([k, v]) => `  ${k.padEnd(20)} ${v.help}`) : [];
  return [
    ...(data ? [
      `${prog} (${title}) <命令> --account <帐户密钥> --start YYYY-MM-DD --end YYYY-MM-DD [--json|--csv] [--out DIR]`,
      "                       （默认上个月（30天），--days N | --weeks N | --max（--all别名），如果有转储，--from <转储文件夹>而不是--account多次）",
      "                       （每张表自动划分上限；--max初始日期未确认的表需要指定期间）",
      "                       （如果转储文件夹中有今天收到的页面，则不会再收到。新收到的 = --fresh）",
      "  捆绑 <广告|产品|买家|订单|商店|市场|全部> --account <帐户密钥> [期间] [--fresh] [--out DIR]",
      "                       按顺序执行任务bundle命令并收集到一个文件夹中(bundle-<account>-<period>-<time>/) = manifest.json",
      "                       （捆绑包定义 lib/bundles.json·捆绑包列表·命令·排除原因 = 捆绑包列表 [--json] · 后续中断 = --resume <文件夹>）",
    ] : [`${prog} (${title}) <命令> --account <帐户密钥> (--inquiry-id N | --trade-id N) [--dry-run]`]),
    scope === "all" ? "  同一命令分为两种：alibaba-inquiry（查询响应）·alibaba-data（数据分析）"
      : `  另一面： ${scope === "inquiry" ? "alibaba-data（数据分析：询盘数据、广告、关键词、出价、Product Analyzer）" : "alibaba-inquiry（询盘响应：OneTalk 回复、名片、PDF/文件、商品卡片、模板、标签）"}`,
    ...(data ? ["", "Bundle组合（无网络读取并存储JSON·CSV到<bundle>/combine/）：",
      "  组合产品|关键词|每日 --from <捆绑> [--json|--csv]",
      "  组合比较 --from <捆绑包 A> --from-b <捆绑包 B> [--json|--csv]",
      "", "读取/分析命令（查询数据=查询...）：", ...rows] : []),
    ...(scope !== "inquiry" ? ["", "阅读认证/物流/迷你网站：",
      ...Object.entries(FEATURE_HELP).map(([k, v]) => `  ${k.padEnd(20)} ${v}`)] : []),
    ...(scope === "inquiry" ? ["", "  询价列表/统计/产品询价移至alibaba-data询价列表|统计|by-product",
      "  （旧名称alibaba-inquiry list|stats|by-product也同样作用）"] : []),
    ...(inq ? [
      "",
      "查询窗口（OneTalk）操作：回复、名片、文件、产品名片、模板、标签、对话列表、对话读取、读取处理=OneTalk内部API用保存的登录cookie直接调用。",
      "（无浏览器/点击）。检验 = 查询客户面板产品/消息 HTTP。",
      "  执行命令 = 立即发送并将对话读回 API 以检查新消息。仅预览 = --dry-run（不发送任何内容）。",
      "  发送的回复必须记录在日志中：<账户outDir>/inquiry-replies.jsonl（不包括买家姓名和联系信息）。对话框 = --inquiry-id N | --trade-id N | --buyer-ali-id N（对话中的buyerAliId）",
      ...Object.entries(ONETALK).map(([k, v]) => `  ${k.padEnd(20)} ${v.help}`),
      `  ${"log".padEnd(20)} 查看发送历史记录 [--days N] [--json]`,
      `  ${"unblock".padEnd(20)} --key <idempotencyKey> --reason <原因> 手动禁用重复阻止（审核记录）`,
      `  ${"flow list".padEnd(20)} 查询响应流列表（flows/*.json）`,
      `  ${"flow run".padEnd(20)} <名称> (--inquiry-id N | --unanswered [--days N]) [--dry-run] [--include-spam]：如果满足条件，则按步骤顺序立即发送，相同流程相同查询仅发送一次`,
    ] : []),
    "",
    "转储/帐户：",
    ...(data ? [
      "  转储卖家中心页面原始转储 [--pages a,b] [--resume] [--max-pages N]",
      "  可以转储的页面键列表",
      "  捆绑列表 业务捆绑（广告|产品|买家|订单|商店|市场） 名称、何时使用、订单、排除原因表 [--json]",
      "  捆绑包 <名称... |全部> --account <帐户密钥> [--days N|--start D --end D|--max] [--fresh] [--out DIR] [--resume <文件夹>]",
    ] : []),
    "  使用钥匙串密码登录Aside（密码仅为stdin）",
    "  login --browser chrome|edge|aside [--profile \"Profile 1\"] [--user-data-dir DIR] [--via-cdp]",
    "                       将您常用浏览器登录的卖家中心cookie保存在OS秘密存储中（该值不记录）",
    "  login --browser chrome|edge --sign-in",
    "                       使用钥匙串密码登录专用配置文件 Chrome（离屏窗口）→ 保存该配置文件 cookie，过期后再次登录",
    "  1 个使用会话状态存储 cookie 的读取请求：valid|expired|wrong_account|none",
    "",
    "收集--transport api|repl|auto（alibaba-data读取默认accio：先网关，后一行引导api，以防失败）",
    "  当cookie过期时：alibaba-data登录--account <帐户密钥> --browser chrome|edge",
    "  auto·repl是一个选择选项：cookie发生错误时auto为Aside REPL，repl从一开始就是Aside REPL",
    "  登录 --browser chrome|edge|aside 选择从中检索登录 cookie 的浏览器",
    "",
    "可选：Accio Work 集成（基本/后备/安装不需要）",
    "  alibaba-accio 将寄存器 seller-gw 连接到网关：存储库 HEAD + 服务器的副本，/测试已连接·toolCount 2",
    "  alibaba-accio 分离注册为enabled:false（记得离开注册）",
    "--transport accio Accio Work网关（alibaba-accio登录·附加）：alibaba-data先读 +",
    "                      alibaba-inquiry 对话|消息|买家。如果连接失败，则会提供一行指导，然后建立直接连接 (API)。",
  ].join("\n");
}
