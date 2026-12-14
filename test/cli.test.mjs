//文件仅供测试使用 — 不用于运行 CLI。 ID、金额和点击次数是检查操作的示例值，不是实际的卖家或客户数据。
process.env.ALIBABA_SELLER_PYTHON = "python3"; // same launcher name on every OS in these offline tests
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { resolveRange, splitRange, parseDate } from "../lib/dates.mjs";
import { main, parseArgs, cachedPages, incompletePages, freshBoundsTimestamp, authReasons, validateWeeklyRange } from "../lib/cli.mjs";
import { latestReportDay } from "../lib/dates.mjs";

const today = new Date(Date.UTC(2026, 10, 17));

test("Node reads the shared thirteen-code auth reason registry", () => {
  const reasons = authReasons();
  assert.equal(Object.keys(reasons).length, 13);
  assert.equal(reasons.login_selector_unsupported.exit, 3);
  assert.match(reasons.session_expired.next, /验证码/);
});

test("alibaba-data auth check entry point accepts --all and --account", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "seller-auth-check-"));
  const config = path.join(dir, "accounts.json");
  writeFileSync(config, JSON.stringify({ fixture: { credentialSource: "browser_session" } }));
  const entry = fileURLToPath(new URL("../bin/alibaba-data.mjs", import.meta.url));
  const env = { ...process.env, ALIBABA_SELLER_COOKIE_DIR: dir };
  for (const args of [["--all"], ["--account", "fixture"]]) {
    const result = spawnSync(process.execPath, [entry, "auth", "check", ...args, "--json", "--config", config], { encoding: "utf8", env });
    assert.equal(result.status, 3, result.stderr);
    const value = JSON.parse(result.stdout);
    const row = Array.isArray(value) ? value[0] : value;
    assert.equal(row.account, "fixture");
    assert.equal(row.auth_reason, "no_browser_session");
  }
});

test("start/end pass through unchanged", () => {
  assert.deepEqual(resolveRange({ start: "2026-06-01", end: "2026-11-15" }, today), { start: "2026-06-01", end: "2026-11-15", warnings: [] });
});

test("invalid dates, reversed range and mixed presets are rejected", () => {
  assert.throws(() => parseDate("2026-02-30"), /YYYY-MM-DD/);
  assert.throws(() => resolveRange({ start: "2026/06/01", end: "2026-06-02" }, today), /格式/);
  assert.throws(() => resolveRange({ start: "2026-06-10", end: "2026-06-01" }, today), /晚于/);
  assert.throws(() => resolveRange({ start: "2026-06-10", end: "2026-06-11", days: "3" }, today), /之一/);
  assert.throws(() => resolveRange({ days: "0" }, today), /整数/);
  assert.deepEqual(resolveRange({}, today), { start: "2026-10-19", end: "2026-11-17", warnings: [] });
  assert.throws(() => resolveRange({ max: true, days: 2 }, today), /之一/);
});

test("future end is clipped to today with a warning", () => {
  const r = resolveRange({ start: "2026-11-01", end: "2027-01-01" }, today);
  assert.equal(r.end, "2026-11-17");
  assert.match(r.warnings[0], /尚未统计/);
});

test("--days and --all become start/end", () => {
  assert.deepEqual(resolveRange({ days: "7" }, today), { start: "2026-11-11", end: "2026-11-17", warnings: [] });
  const all = resolveRange({ all: true, earliestDate: "2026-05-21" }, today);
  assert.equal(all.end, "2026-11-17");
  assert.equal(all.start, "2026-05-21");
});

test("ranges longer than 91 days split into contiguous windows", () => {
  assert.deepEqual(splitRange("2026-06-01", "2026-06-05"), [{ start: "2026-06-01", end: "2026-06-05" }]);
  const w = splitRange("2026-06-01", "2026-11-15", 91);
  assert.deepEqual(w, [
    { start: "2026-06-01", end: "2026-08-30" },
    { start: "2026-08-31", end: "2026-11-15" },
  ]);
  const days = w.reduce((n, x) => n + (Date.parse(x.end) - Date.parse(x.start)) / 864e5 + 1, 0);
  assert.equal(days, 168);
  assert.equal(splitRange("2026-01-01", "2026-12-31", 91).length, 5);
});

test("args parse values, repeats --from, and booleans", () => {
  const { pos, opt } = parseArgs(["ads", "analyze", "--from", "a", "--from=b", "--json", "--start", "2026-06-01"]);
  assert.deepEqual(pos, ["ads", "analyze"]);
  assert.deepEqual(opt.from, ["a", "b"]);
  assert.equal(opt.json, true);
  assert.equal(opt.start, "2026-06-01");
});

function fakeDumpDir() {
  const d = mkdtempSync(path.join(tmpdir(), "asc-"));
  mkdirSync(path.join(d, "raw"));
  return d;
}

test("offline --from runs only the report, with the queried range", () => {
  const calls = [];
  const d = fakeDumpDir();
  const code = main(["ads", "products", "--from", d, "--start", "2026-06-01", "--end", "2026-06-30", "--csv"], { run: (c, a) => { calls.push([c, a]); return 0; }, log() {}, err() {} });
  assert.equal(code, 0);
  assert.equal(calls.length, 1);
  const [cmd, args] = calls[0];
  assert.equal(cmd, "python3");
  assert.match(args[0], /report\.py$/);
  assert.deepEqual(args.slice(1, 4), ["ads-products", "--from", d]);
  assert.ok(args.join(" ").includes("--start 2026-06-01 --end 2026-06-30"));
  assert.ok(!calls.some(([c]) => c === "aside"));
});

test("removed commands are unknown: exit 64, no engine call", () => {
  const removed = ["inquiries fields", "ads conversion-fields", "coverage", "ads analyze", "store trends",
    "store country-rules", "store benefits", "ads campaign-type-count", "ads premium-industry",
    "ads guaranteed-performance", "ads brand-accounts", "ads brand-report-categories", "ads product-groups",
    "analytics visitor-pinned-groups", "analytics market-categories", "rfq saved-searches",
    "knowledge storage", "content status"];
  for (const name of removed) {
    const calls = [], errs = [];
    const code = main(name.split(" "), { run: (c, a) => { calls.push(a); return 0; }, log() {}, err: (m) => errs.push(String(m)), gatewayRead() { throw new Error("off"); } });
    assert.equal(code, 64, name);
    assert.ok(errs.join("\n").includes(`Commands you don't know: ${name}`), name);
    assert.equal(calls.length, 0, name);
  }
});

test("live run splits unknown ads limits at 31 days and preserves period-selector pages", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "asc-cfg-"));
  const cfg = path.join(dir, "accounts.json");
  writeFileSync(cfg, JSON.stringify({ fixture: { loginId: "fixture-login", outDir: dir } }));
  const calls = [];
  const code = main(["ads", "quality", "--account", "fixture", "--config", cfg, "--start", "2026-06-01", "--end", "2026-11-15"],
    { run: (c, a) => { calls.push(a); return 0; }, log() {}, err() {}, gatewayRead() { throw new Error("off"); } });
  assert.equal(code, 0);
  const dumps = calls.filter((a) => a[0].endsWith("seller_central_raw.py"));
  assert.ok(dumps.length >= 7);
  assert.ok(dumps[0].join(" ").includes("--start 2026-06-01 --end 2026-11-15"));
  assert.equal(dumps.filter(a => a.includes("ads-report")).length, 6);
  assert.ok(dumps.every((a) => a.includes("--pages")));
  const report = calls.at(-1);
  assert.match(report[0], /report\.py$/);
  assert.equal(report.filter((x) => x === "--from").length, dumps.length);
});

test("engine failure stops before the report and keeps the exit code", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "asc-cfg-"));
  const cfg = path.join(dir, "accounts.json");
  writeFileSync(cfg, JSON.stringify({ fixture: { loginId: "fixture-login", outDir: dir } }));
  const calls = [];
  const code = main(["inquiry", "list", "--account", "fixture", "--config", cfg, "--days", "3"], { run: (c, a) => { calls.push(a); return 2; }, log() {}, err() {} });
  assert.equal(code, 2);
  assert.equal(calls.length, 1);
});

test("account config errors: unknown key, blank loginId, bad aside profile", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "asc-cfg-"));
  const cfg = path.join(dir, "accounts.json");
  const run = () => 0;
  for (const acc of [{ loginId: "" }, { loginId: "x", asideAccount: "../u1" }]) {
    writeFileSync(cfg, JSON.stringify({ fixture: acc }));
    assert.throws(() => main(["bids", "--account", "fixture", "--config", cfg, "--days", "3"], { run, log() {}, err() {} }));
  }
  assert.throws(() => main(["bids", "--account", "nope", "--config", cfg, "--days", "3"], { run, log() {}, err() {} }), /没有以下键/);
});

test("--weeks N covers the last N complete PST weeks (Sunday..Saturday)", async () => {
  const { latestCompleteWeek } = await import("../lib/dates.mjs");
  const tue = new Date("2026-11-17T09:00:00+09:00"); // Monday 2026-11-16 in PST
  const w = latestCompleteWeek(tue);
  assert.deepEqual([w.start.toISOString().slice(0, 10), w.end.toISOString().slice(0, 10)], ["2026-11-08", "2026-11-14"]);
  assert.deepEqual(resolveRange({ weeks: "2" }, today, tue).start, "2026-11-01");
  assert.deepEqual(resolveRange({ weeks: "2" }, today, tue).end, "2026-11-14");
  const sat = new Date("2026-11-14T12:00:00-08:00");
  assert.equal(latestCompleteWeek(sat).end.toISOString().slice(0, 10), "2026-11-07");
});

test("ads report accepts and preserves a Monday-to-Sunday seven-day range", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "ads-seven-days-"));
  const cfg = path.join(dir, "accounts.json");
  writeFileSync(cfg, JSON.stringify({ fixture: { loginId: "fixture-login", outDir: dir } }));
  const calls = [];
  const code = main(["ads", "report", "--account", "fixture", "--config", cfg,
    "--start", "2026-11-30", "--end", "2026-12-06"],
  { run: (c, a) => { calls.push(a); return 0; }, log() {}, err() {}, gatewayRead() { throw new Error("off"); } });
  assert.equal(code, 0);
  assert.ok(calls.length > 0);
  assert.ok(calls.every(args => args.includes("2026-11-30") && args.includes("2026-12-06")));
});

test("weekly requires explicit seven days and reuses the standard dump/report path", () => {
  validateWeeklyRange({ start: "2026-11-30", end: "2026-12-06" });
  assert.throws(() => validateWeeklyRange({ days: 7 }), /--start/);
  assert.throws(() => validateWeeklyRange({ start: "2026-11-30", end: "2026-12-05" }), /正好 7 天/);
  const dir = mkdtempSync(path.join(tmpdir(), "weekly-cli-"));
  const cfg = path.join(dir, "accounts.json");
  writeFileSync(cfg, JSON.stringify({ fixture: { loginId: "fixture-login", outDir: dir } }));
  const calls = [];
  const code = main(["weekly", "--account", "fixture", "--config", cfg, "--transport", "api",
    "--start", "2026-11-30", "--end", "2026-12-06", "--json"],
  { run: (command, args) => { calls.push(args); return 0; }, log() {}, err() {} });
  assert.equal(code, 0);
  const collectedPages = calls.filter(args => args[0].endsWith("seller_central_raw.py"))
    .flatMap(args => args[args.indexOf("--pages") + 1].split(","));
  assert.deepEqual(new Set(collectedPages), new Set(["store-summary", "inquiries", "misc-orders-list", "ads-report"]));
  assert.deepEqual(calls.at(-1).slice(1, 2), ["weekly"]);
});

test("complete Pacific week honors daylight saving time near UTC midnight", async () => {
  const { latestCompleteWeek } = await import("../lib/dates.mjs");
  // 07:30 UTC is Sunday in PDT (UTC-7), but Saturday under a fixed UTC-8 offset.
  const dstBoundary = new Date("2026-07-12T07:30:00Z");
  const w = latestCompleteWeek(dstBoundary);
  assert.deepEqual([w.start.toISOString().slice(0, 10), w.end.toISOString().slice(0, 10)],
                   ["2026-07-05", "2026-07-11"]);
});

test("analytics products dumps with week granularity and passes it to the report", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "asc-cfg-"));
  const cfg = path.join(dir, "accounts.json");
  writeFileSync(cfg, JSON.stringify({ fixture: { loginId: "fixture-login", outDir: dir } }));
  const calls = [];
  main(["analytics", "products", "--account", "fixture", "--config", cfg, "--start", "2026-10-01", "--end", "2026-10-31"], { run: (c, a) => { calls.push(a); return 0; }, log() {}, err() {}, gatewayRead() { throw new Error("off"); } });
  assert.ok(calls.filter(a => a[0].endsWith("seller_central_raw.py")).every(a => a.includes("analytics-product") && a.includes("week")));
  assert.ok(calls.at(-1).join(" ").includes("analytics-products"));
  assert.ok(calls.at(-1).join(" ").includes("--granularity week"));
});

test("two CLIs: alibaba-inquiry = OneTalk actions only, alibaba-data = all data incl. inquiries", () => {
  const out = [], errs = [];
  const deps = (scope) => ({ scope, log: (m) => out.push(m), err: (m) => errs.push(m), run: () => { throw new Error("no run"); } });
  assert.equal(main(["ads", "report", "--account", "x"], deps("inquiry")), 64);
  assert.match(errs.pop(), /alibaba-data ads report/);
  assert.equal(main(["inquiries", "stats", "--account", "x"], deps("inquiry")), 64);
  assert.match(errs.pop(), /alibaba-data inquiries stats/);
  assert.equal(main(["reply"], deps("data")), 64);
  assert.equal(main(["--help"], deps("inquiry")), 0);
  const ih = out.pop();
  assert.match(ih, /^alibaba-inquiry \(询价回复\)[\s\S]*\n  send-card /);
  assert.doesNotMatch(ih, /\n  inquiries list /);
  assert.equal(main(["--help"], deps("data")), 0);
  const help = out.pop();
  assert.match(help, /ads quality/);
  assert.doesNotMatch(help, /send-card/);
  assert.match(help, /\n  inquiries list /);
});

test("old inquiry data names still run (from either CLI) as alibaba-data inquiries …", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "asc-cfg-"));
  const cfg = path.join(dir, "accounts.json");
  writeFileSync(cfg, JSON.stringify({ fixture: { loginId: "fixture-login", outDir: dir } }));
  for (const [scope, argv] of [["inquiry", ["list"]], ["inquiry", ["inquiry", "stats"]], ["data", ["inquiry", "list"]], ["data", ["inquiries", "list"]]]) {
    const calls = [], errs = [];
    const code = main([...argv, "--account", "fixture", "--config", cfg, "--days", "3"],
      { scope, run: (c, a) => { calls.push(a); return 2; }, log() {}, err: (m) => errs.push(m), gatewayRead() { throw new Error("off"); } });
    assert.equal(code, 2, argv.join(" "));
    // The 网关存根拒绝：一根引导线在命令本身的错误之前着陆，而不是代替它。
    assert.match(errs.join("\n"), /alibaba-data查询（列表|统计）|转储失败/);
    assert.ok(calls[0].join(" ").includes("--pages inquiries"));
    const others = errs.filter((m) => !m.startsWith("说明：通过网关失败"));
    assert.ok(others.length >= 1 && others.every((m) => /^翻译：/.test(m) || /^转储失败/.test(m)), argv.join(" "));
  }
});

test("keywords recommend --product: seeds from that product, then the keyword-index page into the last window", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "kw-"));
  const cfg = path.join(dir, "accounts.json");
  writeFileSync(cfg, JSON.stringify({ acc: { loginId: "x", outDir: dir } }));
  const calls = [];
  const run = (cmd, args) => { calls.push(args); const o = args[args.indexOf("--out") + 1]; if (args[0].endsWith("seller_central_raw.py")) mkdirSync(path.join(o, "raw"), { recursive: true }); return 0; };
  const capture = (cmd, args) => { calls.push(args); return { code: 0, stdout: JSON.stringify({ keyword_seeds: [{ seed: "serum", basis: "b" }, { seed: "face cream", basis: "b" }] }) }; };
  const code = main(["keywords", "recommend", "--account", "acc", "--config", cfg, "--start", "2026-07-01", "--end", "2026-07-31", "--top", "5", "--product", "serum"],
    { run, capture, log: () => {}, err: () => {}, scope: "data" });
  assert.equal(code, 0);
  const seedCall = calls.find((a) => a.includes("keyword-seeds"));
  assert.equal(seedCall[seedCall.indexOf("--product") + 1], "serum");
  const idx = calls.find((a) => a.includes("keyword-index"));
  assert.equal(idx[idx.indexOf("--seeds") + 1], "serum|face cream");
  assert.equal(idx[idx.indexOf("--kw-nd") + 1], "30d");
  const word = calls.find(a => a.includes("ai.keyword,ai.searchword,manual.keyword,manual.searchword"));
  assert.equal(word[word.indexOf("--seeds") + 1], "serum|face cream");
  assert.ok(word[word.indexOf("--out") + 1].includes("keyword-ad-seeds"));
  assert.ok(word.includes("--skip-requests"));
  const rep = calls.at(-1);
  assert.equal(rep[1], "keywords-recommend");
  assert.equal(rep[rep.indexOf("--top") + 1], "5");
  assert.equal(rep[rep.indexOf("--product") + 1], "serum");
  // no --product: product list only, no Keyword Index fetch
  const pick = [];
  main(["keywords", "recommend", "--account", "acc", "--config", cfg, "--start", "2026-07-01", "--end", "2026-07-31"],
    { run: (c, a) => { pick.push(a); const o = a[a.indexOf("--out") + 1]; if (a[0].endsWith("seller_central_raw.py")) mkdirSync(path.join(o, "raw"), { recursive: true }); return 0; },
      capture: () => { throw new Error("no seed lookup without --product"); }, log: () => {}, err: () => {}, scope: "data" });
  assert.ok(!pick.some((a) => a.includes("keyword-index")));
  assert.ok(!pick.at(-1).includes("--product") && !pick.at(-1).includes("--all-products"));
  const own = [];
  main(["keywords", "--account", "acc", "--config", cfg, "--start", "2026-07-01", "--end", "2026-07-31", "--seed", "toner", "--nd", "7d"],
    { run: (c, a) => { own.push(a); const o = a[a.indexOf("--out") + 1]; if (a[0].endsWith("seller_central_raw.py")) mkdirSync(path.join(o, "raw"), { recursive: true }); return 0; },
      capture: () => { throw new Error("no seed lookup when --seed is given"); }, log: () => {}, err: () => {} });
  const idx2 = own.find((a) => a.includes("keyword-index"));
  assert.equal(idx2[idx2.indexOf("--seeds") + 1], "toner");
  assert.equal(idx2[idx2.indexOf("--kw-nd") + 1], "7d");
});

test("login --browser and session status pass through to the engine; plain login stays the Aside login", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "asc-cfg-"));
  const cfg = path.join(dir, "accounts.json");
  writeFileSync(cfg, JSON.stringify({ fixture: { loginId: "fixture-login" } }));
  const calls = [];
  const deps = { scope: "data", run: (c, a) => { calls.push(a.slice(a.findIndex((x) => x.endsWith("seller_central_raw.py")) + 1)); return 0; }, log() {}, err() {}, gatewayRead() { throw new Error("off"); } };
  const base = ["--account", "fixture", "--config", cfg];
  assert.equal(main(["login", ...base, "--browser", "chrome", "--profile", "Profile 1", "--via-cdp"], deps), 0);
  assert.deepEqual(calls.pop(), [...base, "--browser-login", "chrome", "--profile", "Profile 1", "--via-cdp"]);
  assert.equal(main(["login", ...base, "--browser", "edge"], deps), 0);
  assert.deepEqual(calls.pop(), [...base, "--browser-login", "edge"]);
  assert.equal(main(["login", ...base, "--browser", "chrome", "--user-data-dir", "/tmp/other chrome"], deps), 0);
  assert.deepEqual(calls.pop(), [...base, "--browser-login", "chrome", "--user-data-dir", "/tmp/other chrome"]);
  assert.equal(main(["login", ...base, "--browser", "chrome", "--sign-in"], deps), 0);
  assert.deepEqual(calls.pop(), [...base, "--browser-login", "chrome", "--sign-in"]);
  assert.equal(main(["login", ...base], deps), 0);
  assert.deepEqual(calls.pop(), [...base, "--login"]);
  assert.equal(main(["session", "status", ...base], { ...deps, scope: "inquiry" }), 0);
  assert.deepEqual(calls.pop(), [...base, "--session-status"]);
  assert.equal(main(["session", "nope", ...base], deps), 64);
  assert.equal(calls.length, 0);
});

test("dump cache: a page fetched today (or settled after the window) is reused; filtered tables and other seeds are not", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "cache-"));
  mkdirSync(path.join(dir, "raw"));
  for (const k of ["ads-report", "analytics-product", "keyword-index"]) writeFileSync(path.join(dir, "raw", k + ".jsonl"), "");
  const now = new Date("2026-11-17T10:00:00");
  const today = new Date("2026-11-17T09:00:00").toISOString();
  writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({ pages: [
    { key: "ads-report", status: "ok", fetchedAt: today, rangeTables: ["ai.product", "ai.keyword"], rangeTablesFiltered: true },
    { key: "analytics-product", status: "ok", fetchedAt: new Date("2026-11-01T09:00:00").toISOString(), granularity: "month" },
    { key: "keyword-index", status: "ok", fetchedAt: today, seeds: ["serum"], nd: "30d" }] }));
  const w = { start: "2026-10-01", end: "2026-10-20" };
  assert.deepEqual(cachedPages(dir, w, ["ads-report", "analytics-product"], { tables: ["ai.product"], now }), ["ads-report", "analytics-product"]);
  assert.deepEqual(cachedPages(dir, w, ["ads-report"], { now }), []); // full table set wanted
  assert.deepEqual(cachedPages(dir, { start: "2026-10-20", end: "2026-10-31" }, ["analytics-product"], { now }), []); // fetched before settled
  assert.deepEqual(cachedPages(dir, w, ["keyword-index"], { seeds: ["serum"], nd: "30d", now }), ["keyword-index"]);
  assert.deepEqual(cachedPages(dir, w, ["keyword-index"], { seeds: ["toner"], nd: "30d", now }), []);
});

test("dump cache: ads report short of totalRows is fetched again and continued", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "cache-short-"));
  mkdirSync(path.join(dir, "raw"));
  writeFileSync(path.join(dir, "raw", "ads-report.jsonl"), "");
  const now = new Date("2026-11-17T10:00:00");
  writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({ pages: [
    { key: "ads-report", status: "ok", fetchedAt: new Date("2026-11-17T09:00:00").toISOString(), rangeIncomplete: 2 }] }));
  const w = { start: "2026-10-01", end: "2026-10-20" };
  assert.deepEqual(cachedPages(dir, w, ["ads-report"], { now }), []);
  assert.deepEqual(incompletePages(dir, ["ads-report", "inquiries"]), ["ads-report"]);
});

test("--days ends on yesterday in US Pacific time, like the seller center 'Last 7 days'", () => {
  // 2026-11-17 14:00 KST = 2026-11-16 21:00 PST -> latest report day 2026-11-15 (owner screen: 11-09..11-15)
  const day = latestReportDay(new Date("2026-11-17T05:00:00Z"));
  assert.equal(day.toISOString().slice(0, 10), "2026-11-15");
  assert.deepEqual(resolveRange({ days: "7" }, day), { start: "2026-11-09", end: "2026-11-15", warnings: [] });
  assert.equal(resolveRange({ days: "30" }, day).start, "2026-10-17");
});
test("latest report day honors Pacific daylight saving boundary", () => {
  // 07:30 UTC is already July 12 in PDT (but July 11 at a fixed UTC-8 offset).
  assert.equal(latestReportDay(new Date("2026-07-12T07:30:00Z")).toISOString().slice(0, 10), "2026-07-11");
});
test('--max uses a freshly fetched server lower bound even when available data ends before today', () => {
  const d = fakeDumpDir();
  const now = new Date();
  const today = new Date(now.getTime()-now.getTimezoneOffset()*60000).toISOString().slice(0,10);
  writeFileSync(path.join(d,'manifest.json'), JSON.stringify({ generatedAt: now.toISOString(), pages:[] }));
  writeFileSync(path.join(d,'raw','ads-report.jsonl'), JSON.stringify({url:'https://fixture/api/data/dynamic/filter/data',json:{data:{queryResult:[{sceneType:'offline_effect_report',beginDateTime:'2020-01-01 00:00:00',endDateTime:'2020-06-01 00:00:00'}]}}}));
  const calls=[];
  main(['ads','tables','--from',d,'--max'], { run:(c,a)=>{calls.push(a);return 0;},log(){},err(){} });
  assert.ok(calls[0].join(' ').includes('--start 2020-01-01 --end 2020-06-01'));
  assert.throws(()=>main(['ads','tables','--from',d,'--max','--days','7'],{run(){throw Error('must not fetch');},log(){},err(){}}),/仅使用 --max/);
});

test('reuse complete tables from a partially received legacy window and pass table selection to report', () => {
  const base = mkdtempSync(path.join(tmpdir(), 'partial-period-'));
  const dir = path.join(base,'sellercentral-raw-2026-07-01_2026-07-31');
  mkdirSync(path.join(dir,'raw'),{recursive:true});
  writeFileSync(path.join(dir,'manifest.json'), JSON.stringify({start:'2026-07-01',end:'2026-07-31',generatedAt:new Date().toISOString(),pages:[{key:'ads-report',status:'ok',rangeIncomplete:1}]}));
  const table='component_ggs_whole_site_offline_account';
  writeFileSync(path.join(dir,'raw','ads-report.jsonl'), JSON.stringify({body:new URLSearchParams({data:JSON.stringify({tableName:table,filters:[]})}).toString(),replay:{kind:'range',table,start:'2026-07-01',end:'2026-07-31',page:1},json:{data:{queryResult:{totalRows:0,detailList:[]}}}})+'\n');
  const config=path.join(base,'accounts.json');writeFileSync(config,JSON.stringify({fixture:{loginId:'fixture',outDir:base}}));
  const calls=[];
  main(['ads','report','--account','fixture','--config',config,'--start','2026-07-01','--end','2026-07-31'],{run:(c,a)=>{calls.push(a);return 0;},log(){},err(){},gatewayRead(){ throw new Error('off'); }});
  const fetches=calls.filter(a=>a[0].endsWith('seller_central_raw.py'));
  assert.ok(fetches.every(a=>!a[a.indexOf('--tables')+1].split(',').includes('ai.account_daily')));
  const report=calls.at(-1);
  const selection=JSON.parse(report[report.indexOf('--selection')+1]);
  assert.ok(selection.some(s=>s.dir===dir && s.tables.includes('ai.account_daily')));
});

test("ads daily passes level through; new ads readers stay offline with --from", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "ads-readers-"));
  mkdirSync(path.join(dir, "raw"));
  for (const command of ["daily", "campaigns", "history", "product-inquiries"]) {
    const calls = [];
    const args = ["ads", command, "--from", dir, "--start", "2026-07-01", "--end", "2026-07-31", "--json"];
    if (command === "daily") args.push("--level", "keyword");
    assert.equal(main(args, { run: (c, a) => { calls.push(a); return 0; }, log: () => {}, err: () => {}, scope: "data", gatewayRead() { throw new Error("off"); } }), 0);
    assert.equal(calls.length, 1);
    assert.ok(calls[0][0].endsWith("report.py"));
    assert.ok(calls[0].includes("ads-" + command));
    if (command === "daily") assert.equal(calls[0][calls[0].indexOf("--level") + 1], "keyword");
  }
});

test("every bin/*.mjs is executable in git (npm link fails with EACCES otherwise)", (t) => {
  const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
  const r = spawnSync("git", ["ls-files", "-s", "bin"], { cwd: root, encoding: "utf8" });
  if (r.status !== 0 || !r.stdout.trim()) return t.skip("not a git checkout");
  const rows = r.stdout.trim().split("\n").map((l) => l.split(/\s+/)).filter((c) => c[3].endsWith(".mjs"));
  assert.ok(rows.length >= 4);
  assert.deepEqual(rows.filter((c) => c[0] !== "100755").map((c) => c[3]), []);
  const pkg = JSON.parse(readFileSync(path.join(root, "package.json"), "utf8"));
  for (const f of Object.values(pkg.bin)) assert.ok(rows.some((c) => c[3] === f.replace(/^\.\//, "")), f);
});

test('--max bootstrap fetches date filter only, without querying an unfinished day', () => {
  const base=mkdtempSync(path.join(tmpdir(),'bounds-only-'));
  const config=path.join(base,'accounts.json');
  writeFileSync(config,JSON.stringify({fixture:{loginId:'fixture',outDir:base}}));
  const calls=[];
  main(['ads','report','--account','fixture','--config',config,'--max','--fresh'],{
    run:(c,a)=>{
      calls.push(a);
      if(a.includes('--skip-tables')){
        const dir=a[a.indexOf('--out')+1];mkdirSync(path.join(dir,'raw'),{recursive:true});
        writeFileSync(path.join(dir,'manifest.json'),JSON.stringify({generatedAt:new Date().toISOString(),pages:[]}));
        writeFileSync(path.join(dir,'raw','ads-report.jsonl'),JSON.stringify({url:'https://www2.alibaba.com/api/data/dynamic/filter/data',json:{data:{queryResult:[{sceneType:'offline_effect_report',beginDateTime:'2020-01-01',endDateTime:'2020-01-03'}]}}}));
      }
      return 0;
    },log(){},err(){},gatewayRead(){ throw new Error('off'); }
  });
  assert.ok(calls[0].includes('--skip-tables'));
  assert.ok(calls[0].includes('--requests'));
  assert.ok(!calls[0].includes('--tables'));
});

test('server bound cache expires when the Pacific report day changes within the same local day',()=>{
 assert.equal(freshBoundsTimestamp('2026-11-17T07:59:00Z',new Date('2026-11-17T08:01:00Z')),false);
 assert.equal(freshBoundsTimestamp('2026-11-17T08:00:00Z',new Date('2026-11-17T08:01:00Z')),true);
});

test('transport is validated and passed through both bounds discovery and data windows', () => {
  assert.throws(()=>parseArgs(['--transport','invalid']),/transport/);
  const dir=mkdtempSync(path.join(tmpdir(),'api-transport-'));
  const cfg=path.join(dir,'accounts.json');
  writeFileSync(cfg,JSON.stringify({fixture:{loginId:'fixture',outDir:dir}}));
  const calls=[];
  main(['ads','tables','--account','fixture','--config',cfg,'--transport','api','--max','--fresh'],{
    run:(c,a)=>{
      calls.push(a);
      if(a.includes('--skip-tables')){
        const root=a[a.indexOf('--out')+1];mkdirSync(path.join(root,'raw'),{recursive:true});
        writeFileSync(path.join(root,'manifest.json'),JSON.stringify({generatedAt:new Date().toISOString(),pages:[]}));
        writeFileSync(path.join(root,'raw','ads-report.jsonl'),JSON.stringify({url:'https://www2.alibaba.com/api/data/dynamic/filter/data',json:{data:{queryResult:[{sceneType:'offline_effect_report',beginDateTime:'2020-01-01',endDateTime:'2020-01-02'}]}}}));
      }
      return 0;
    },log(){},err(){},gatewayRead(){ throw new Error('off'); }
  });
  const collections=calls.filter(a=>a[0].endsWith('seller_central_raw.py'));
  assert(collections.length>1);
  assert(collections.every(a=>a[a.indexOf('--transport')+1]==='api'));
});

test("alibaba-data 不再具有“Accio 不适用于现成工具”的阻止表", async () => {
  const { READ_COMMANDS, GATEWAY_READS, gatewayEligible, parseArgs } = await import("../lib/cli.mjs");
  // The old ACCIO_UNSUPPORTED table is gone: data reads take the seller-gw server (readPath), so a
  // read is either eligible for the gateway or quietly uses the direct api path.
  const mod = await import("../lib/cli.mjs");
  assert.equal(mod.ACCIO_UNSUPPORTED, undefined);
  for (const c of GATEWAY_READS) assert.ok(READ_COMMANDS[c], c);
  assert.equal(gatewayEligible("ads report", {}), true);
  assert.equal(gatewayEligible("ads report", { seed: ["x"] }), false); // an option the gateway cannot carry
  assert.equal(gatewayEligible("store summary", {}), false);
  assert.throws(() => parseArgs(["--transport", "accioo"]), /api\|repl\|auto\|accio/);
});

test("a missing option value cannot consume the next flag", () => {
  assert.throws(() => parseArgs(["log", "--days", "--json"]), /--days/);
  assert.equal(parseArgs(["--text=--中文"]).opt.text, "--中文");
});
