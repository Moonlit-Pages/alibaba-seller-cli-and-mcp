//捆绑包执行器：作为子进程“按顺序”运行卖家中心读取命令的捆绑包，并将它们收集在一个文件夹中。
//   <root>/bundle-<account>-<start>_<end>-<YYYYMMDDHHMMSS>/
//     manifest.json, <slug>/result.json|<slug>/*.csv|<slug>/stderr.txt
// The command code is reused as `node bin/alibaba-data.mjs <命令> --account A --json --out …` without modification.
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { resolveRange } from "./dates.mjs";
import { loadBundles, pickBundles, commandsOf } from "./bundles.mjs";

const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
export const BIN = path.join(ROOT, "bin", "alibaba-data.mjs");
export const BUNDLE_SCHEMA = "alibaba-seller-bundle/1";
export const DEFAULT_TIMEOUT_MS = 900_000; // 一个命令
const PERIOD_NOTE_DEFAULT = "仅支持屏幕选择%s→屏幕默认";
const DISCOVERY_RANGE_NOTE = "选择周期非 API（服务器相对周期/快照）→ 周期参数未传递";

export const cliVersion = () => {
  try { return JSON.parse(readFileSync(path.join(ROOT, "package.json"), "utf8")).version || null; } catch { return null; }
};

const pad = (n) => String(n).padStart(2, "0");
// YYYYMMDDHHMMSS — 文件夹名称从年份开始按时间顺序排序。
export const stampOf = (now = new Date()) => `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}` +
  `${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
export const bundleDirName = (account, period, now = new Date()) =>
  `bundle-${account}-${period.start}_${period.end}-${stampOf(now)}`;

// engine/http_session.py SECRET 与正则表达式相同的规则：如果找到键名，则删除值，输入字符串
// csrf/xsrf/token/sign=……与***。 stderr 只留下最后几行。
const SECRET = /csrf|xsrf|token|sign|cookie|authorization|_m_h5_tk|^ua$|^bx-|^x5sec$/i;
const secretKey = (k) => SECRET.test(String(k ?? "").replace(/^["']|["']$/g, ""));
export function redactText(text) {
  let out = String(text ?? "");
  if (!out) return "";
  // 转义的JSON(\\")用同样的规则返回可见，删除，再次转义。
  const escaped = /\\"/.test(out);
  if (escaped) out = out.replace(/\\"/g, '"').replace(/\\n/g, "\n");
  out = out.replace(/([\w-]*(?:csrf|xsrf|token|sign)[\w-]*=)[^&\s;"\\]+/gi, "$1***");
  out = out.replace(/(["'])([\w.-]+)\1\s*:\s*(["'])([^"'\\]*)\3/g, (m, q1, k, q2, v) => SECRET.test(String(k)) ? `${q1}${k}${q1}: ${q2}***${q2}` : m);
  // 与 `Authorization: Bearer …` 一样，键和值之间带有分隔符（=、:、空格）而不是“=”的标头也会被删除。
  out = out.replace(/\b(Bearer|Basic|Token)\s+[A-Za-z0-9._~+/=-]+/gi, "$1 ***");
  out = out.replace(/(^|[\s{,;&=])((?:authorization|cookie|x5sec)|[\w-]*(?:csrf|xsrf|token|sign|_m_h5_tk)[\w-]*)(\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^,}\]&;\s]+)/gi, "$1$2$3***");
  return out;
}
export const tailOf = (text, n = 5) => redactText(String(text || "").split(/\r?\n/).filter((l) => l.trim()).slice(-n).join("\n"));

// 周期参数：--days/--start --end/--max 按原样传递。具有设置允许值的发现命令是
// 如果它不是可接受的值，则不会通过并保留 period_note。
export function periodArgs(spec, opt) {
  const days = opt.days != null ? Number(opt.days) : null;
  const args = opt.start || opt.end ? ["--start", opt.start, "--end", opt.end]
    : days != null ? ["--days", String(days)] : opt.max || opt.all ? ["--max"] : [];
  if (spec?.discovery && (opt.start || opt.end || opt.max || opt.all)) return { args: [], note: DISCOVERY_RANGE_NOTE };
  if (spec?.discovery && days != null) {
    const allowed = Array.isArray(spec.discovery.days) ? spec.discovery.days : [];
    if (!allowed.length) return { args: [], note: DISCOVERY_RANGE_NOTE };
    if (!allowed.includes(days)) return { args: [], note: PERIOD_NOTE_DEFAULT.replace("%s", allowed.join("/")) };
  }
  return { args, note: null };
}

// READ_COMMANDS的发现只有true/period提示，允许的天数在engine/pages.json的page.discovery.days中。
// 捆绑包执行规范 = 命令规范 + 该页面的发现架构（允许的天数）。
export function bundleSpecs(specs, pages = []) {
  const out = {};
  for (const [name, spec] of Object.entries(specs)) {
    const page = (spec.pages || []).map((key) => pages.find((p) => p.key === key)).find((p) => p?.discovery);
    out[name] = spec.discovery && page ? { ...spec, discovery: page.discovery } : spec;
  }
  return out;
}

// manifest.period = 命令 stdout(JSON) 中周期表的第一行。如果不是，则为空。
export const firstPeriodRow = (stdout) => {
  try {
    const json = JSON.parse(stdout || "");
    if (!json || typeof json !== "object" || Array.isArray(json)) return null;
    for (const rows of Object.values(json)) {
      if (Array.isArray(rows) && rows.length && rows[0] && typeof rows[0] === "object" && "period" in rows[0]) return rows[0].period ?? null;
    }
    return null;
  } catch { return null; }
};

// 一个命令执行参数。如果所需参数不存在，则会抛出它们（→ 跳过）。
//   <命令... > --account A --json --out <捆绑包>/<slug> <句点参数> [--fresh] [--keyword ... ]
export function buildArgs(command, { spec, period2, opt, account, configPath, folder, slug }) {
  if (spec.required?.flag) {
    const v = opt[spec.required.flag];
    if (typeof v !== "string" || !v.trim()) throw new Error(`--${spec.required.flag}需要`);
  }
  const args = [...command.split(" ").filter(Boolean), "--account", account.name, "--json", "--out", path.join(folder, slug), ...period2.args];
  if (configPath) args.push("--config", configPath);
  if (opt.fresh) args.push("--fresh");
  if (spec.required?.flag) args.push(`--${spec.required.flag}`, String(opt[spec.required.flag]));
  return args;
}

// 一个产卵。如果超过超时，SIGTERM，10秒后，SIGKILL。 -> {rc, 标准输出, 标准错误, timedOut}
export function runChild(command, { bin = BIN, env = process.env, timeout = DEFAULT_TIMEOUT_MS } = {}) {
  const isNodeScript = /\.(?:mjs|cjs|js)$/.test(bin);
  const child = spawn(process.execPath, [...(isNodeScript ? [bin] : []), ...command], { env, stdio: ["ignore", "pipe", "pipe"] });
  let stdout = "", stderr = "", timedOut = false;
  child.stdout.setEncoding("utf8").on("data", (d) => { stdout += d; });
  child.stderr.setEncoding("utf8").on("data", (d) => { stderr += d; });
  return new Promise((resolve) => {
    let kill;
    const timer = setTimeout(() => {
      timedOut = true;
      child.kill("SIGTERM");
      kill = setTimeout(() => child.kill("SIGKILL"), 10_000);
    }, timeout);
    let settled = false;
    const done = (rc) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer); clearTimeout(kill);
      resolve({ rc, stdout, stderr, timedOut });
    };
    child.on("error", (e) => { stderr += `\n${e.message}`; done(1); });
    // 当孩子返回一个承诺（测试注入）时，它被解码为一个数字。
    if (typeof child?.then === "function") child.then((v) => done(Number.isInteger(v) ? v : 0), (e) => { stderr += `\n${e?.message ?? e}`; done(1); });
    child.on("close", (code, signal) => done(code ?? (signal ? 1 : 0)));
  });
}

const readJson = (file) => { try { return JSON.parse(readFileSync(file, "utf8")); } catch { return null; } };
// 捆绑命令名称包含空格（“ads industry-compare”）。从以相同前缀开头的长名称开始。
export function commandOfArgs(args, specs) {
  const words = args.slice(0, 3).map(String);
  return Object.keys(specs).sort((a, b) => b.length - a.length)
    .find((n) => n.split(" ").every((w, i) => words[i] === w)) || null;
}

// 发射器。 deps = {bin、env、timeoutMs、运行、现在、日志、错误、规格}
// -> {code, manifest, folder}
export async function runBundles({ def = loadBundles(), selected, specs, opt = {}, account, configPath, deps = {} }) {
  const env = deps.env || process.env;
  const bin = deps.bin || env.ALIBABA_SELLER_BUNDLE_BIN || BIN;
  const timeoutMs = deps.timeoutMs ?? (Number(env.ALIBABA_SELLER_BUNDLE_TIMEOUT_MS) || DEFAULT_TIMEOUT_MS);
  const run = deps.run || ((command) => runChild(command, { bin, env, timeout: timeoutMs }));
  const now = deps.now || (() => new Date());
  const log = deps.log || console.log, errOut = deps.err || console.error;
  const explicit = opt.start || opt.end || opt.weeks || opt.max || opt.all;
  const clock = now();
  const settled = new Date(clock.getTime() - 864e5);
  const ranges = resolveRange({ days: opt.days ?? (explicit ? undefined : 30), weeks: opt.weeks, start: opt.start, end: opt.end, max: opt.max || opt.all }, settled, clock);
  const period = {
    start: ranges.start, end: ranges.end,
    days: Math.round((Date.parse(ranges.end) - Date.parse(ranges.start)) / 864e5) + 1,
    mode: opt.max || opt.all ? "max" : opt.start || opt.end ? "range" : "days",
  };

  // --resume <bundle 文件夹>：读取现有清单并仅重新执行状态不正常的命令。
  const folder = opt.resume ? path.resolve(String(opt.resume))
    : path.join(opt.out || path.join(account.outDir || path.join(homedir(), "30_Assets", account.name, "seller-report"), "bundles"),
      bundleDirName(account.name, period, clock));
  const manifestFile = path.join(folder, "manifest.json");
  let manifest = null;
  if (opt.resume) {
    manifest = readJson(manifestFile);
    if (!manifest) throw new Error(`--resume： manifest.json 缺失： ${manifestFile}`);
  }
  mkdirSync(folder, { recursive: true });
  const slugs = Object.fromEntries([...(manifest?.commands || []).map((c) => [c.command, c.slug]),
    ...commandsOf(def, selected).map((c) => [c.command, c.slug])]);
  const plans = manifest ? manifest.commands.map((c) => ({ bundle: c.bundle, command: c.command, slug: c.slug || slugs[c.command] }))
    : commandsOf(def, selected);
  if (!manifest) {
    manifest = {
      schema: BUNDLE_SCHEMA, account: account.name, period, started_at: now().toISOString(), finished_at: null,
      cli_version: cliVersion(), bundles: [...selected], commands: [], totals: { ok: 0, failed: 0, skipped: 0 },
    };
  }
  if (ranges.warnings?.length) manifest.period_note = ranges.warnings.join("; ");
  const entries = new Map((manifest.commands || []).map((c) => [c.command, c]));
  // 恢复：保留之前留下的命令记录（rc·files…），并将顺序调整为定义文件顺序。
  manifest.commands = plans.map((p) => entries.get(p.command) || {
    bundle: p.bundle, command: p.command, slug: p.slug, rc: null, status: "pending", started_at: null, finished_at: null,
    tables: {}, files: [], error: null, period: null,
  });
  const write = () => {
    manifest.totals = { ok: 0, failed: 0, skipped: 0 };
    for (const c of manifest.commands) if (c.status in manifest.totals) manifest.totals[c.status]++;
    const tmp = manifestFile + ".tmp";
    writeFileSync(tmp, JSON.stringify(manifest, null, 1));
    renameSync(tmp, manifestFile);
  };

  for (const entry of manifest.commands) {
    if (opt.resume && entry.status === "ok") continue;
    const dir = path.join(folder, entry.slug);
    mkdirSync(dir, { recursive: true });
    const spec = specs[entry.command];
    const skip = (error, period2 = {}) => {
      Object.assign(entry, { rc: null, status: "skipped", started_at: null, finished_at: now().toISOString(), tables: {}, files: [], error, period: null });
      if (period2.note) entry.period_note = period2.note;
      errOut(`跳过： ${entry.command} — ${error}`);
      write();
    };
    if (!spec) { skip("不在捆绑包中的命令（未知命令）"); continue; }
    const period2 = periodArgs(spec, opt);
    if (period2.note) entry.period_note = period2.note;
    let args;
    try { args = buildArgs(entry.command, { spec, period2, opt, account, configPath, folder, slug: entry.slug }); }
    catch (e) { skip(e.message, period2); continue; }
    entry.started_at = now().toISOString();
    entry.period_arg = period2.args.join(" ") || null;
    errOut(`[${entry.bundle}] ${entry.command} …`);
    const res = await run(args);
    writeFileSync(path.join(dir, "stderr.txt"), redactText(res.stderr || ""));
    const result = res.rc === 0 ? readJsonText(res.stdout) : null;
    const resultFile = path.join(dir, "result.json");
    if (result && typeof result === "object" && !Array.isArray(result)) writeFileSync(resultFile, JSON.stringify(result, null, 1));
    const files = [];
    if (existsSync(resultFile)) files.push(`${entry.slug}/result.json`);
    for (const f of readdirSync(dir).sort()) if (f.endsWith(".csv")) files.push(`${entry.slug}/${f}`);
    files.push(`${entry.slug}/stderr.txt`);
    Object.assign(entry, {
      rc: res.rc, status: res.rc === 0 ? "ok" : "failed", finished_at: now().toISOString(),
      tables: result ? Object.fromEntries(Object.entries(result).filter(([, v]) => Array.isArray(v)).map(([k, v]) => [k, v.length])) : {},
      files,
      error: res.rc === 0 ? null : res.timedOut ? `超时（${Math.round(timeoutMs / 1000)}秒）` : tailOf(res.stderr) || `退出代码 ${res.rc}`,
      period: result ? firstPeriodRow(res.stdout) : null,
    });
    write();
  }

  manifest.finished_at = now().toISOString();
  write();
  const { ok, failed, skipped } = manifest.totals;
  const code = failed + skipped === 0 ? 0 : ok > 0 ? 3 : 5;
  log(JSON.stringify({
    folder, account: manifest.account, period, bundles: manifest.bundles, totals: manifest.totals,
    manifest: manifestFile, exit: code,
  }));
  return { code, manifest, folder };
}

const readJsonText = (text) => { try { return JSON.parse(String(text || "").trim()); } catch { return null; } };
// 捆绑列表：捆绑名称·ko·when·命令列表+排除列表（原因）。 --json = 具有相同内容的对象。
export function formatList(def, { json = false, log = console.log } = {}) {
  if (json) {
    log(JSON.stringify({ schema: def.schema, bundles: def.bundles.map((b) => ({ ...b, commands: [...b.commands] })), excluded: def.excluded }));
    return 0;
  }
  const lines = [];
  for (const b of def.bundles) {
    lines.push(`${b.name.padEnd(10)} ${b.ko}\n 当： ${b.when}\n命令 ${b.commands.length}狗： ${b.commands.join(", ")}`);
  }
  lines.push("", `排除 ${def.excluded.length}狗：`);
  for (const e of def.excluded) lines.push(`  ${e.command.padEnd(30)} ${e.reason}`);
  log(lines.join("\n"));
  return 0;
}
