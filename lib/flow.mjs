// Inquiry-handling flows: flows/<name>.json = conditions + ordered steps, run through the OneTalk commands.
//   when:  country / notCountry (ISO-2 lists), viewedProduct ("any" | "none" | [ids]), spam (false = skip spam,
//          the default), buyerLevel (list of level codes), firstInquiry (true | false). Missing key = any.
//   steps: check (read customer-panel products through HTTP), reply {text}, card, product {productId}, file {path}. Text and ids take {product_id},
//          {product_title}, {country}; a step whose placeholder has no value, or whose file is missing, is skipped
//          and reported. Each send is logged (sendlog.mjs); an inquiry that already got this flow is skipped.
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { createHash } from "node:crypto";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { ONETALK, onetalkMain, runApi } from "./onetalk.mjs";
import { readSends } from "./sendlog.mjs";

export const FLOWS_DIR = path.join(path.dirname(path.dirname(fileURLToPath(import.meta.url))), "flows");
const STEP_COMMAND = { reply: "reply", card: "send-card", product: "send-product", file: "send-file" };
const PANEL_UNKNOWN = "客户小组访问产品字段缺失（API 响应中缺失 productVisitHistory）";

export function loadFlows(dir = FLOWS_DIR) {
  if (!existsSync(dir)) return [];
  return readdirSync(dir).filter((f) => f.endsWith(".json")).sort()
    .map((f) => ({ ...JSON.parse(readFileSync(path.join(dir, f), "utf8")), name: f.replace(/\.json$/, ""), file: path.join(dir, f) }));
}

// row = one inquiries-list row (report.py inquiry-list); facts.products = product ids seen after check.
// -> null when it matches, else the reason it does not.
export function whyNot(flow, row, facts = {}, { includeSpam = false } = {}) {
  const w = flow.when || {};
  const up = (xs) => (xs || []).map((x) => String(x).toUpperCase());
  const country = String(row.buyer_country || "").toUpperCase();
  const spam = row.spam === true || row.spam === "True" || row.spam === "true";
  if (spam && !includeSpam && w.spam !== true) return "标记为垃圾邮件（默认跳过，--include-spam）";
  if (w.spam === true && !spam) return "不是垃圾邮件";
  if (w.country?.length && !up(w.country).includes(country)) return `国家 ${country || "-"} 条件之外`;
  if (w.notCountry?.length && up(w.notCountry).includes(country)) return `国家 ${country} 排除`;
  if (w.buyerLevel?.length && !w.buyerLevel.map(String).includes(String(row.buyer_level || ""))) return `买家评级 ${row.buyer_level || "-"} 条件之外`;
  if (w.firstInquiry != null) {
    const first = !(row.history_inquiry === true || row.history_inquiry === "True" || Number(row.inquiry_count) > 1);
    if (w.firstInquiry !== first) return w.firstInquiry ? "这不是您第一次询问" : "第一次询价";
  }
  if (!facts.products) return null;
  const products = facts.products;
  // A row product can prove a match (or disprove "none"); absent panel facts cannot prove absence.
  if (facts.panelKnown === false && (
    (["any", "none"].includes(w.viewedProduct) && !products.length) ||
    (Array.isArray(w.viewedProduct) && !products.some((p) => w.viewedProduct.map(String).includes(String(p.id))))
  )) return PANEL_UNKNOWN;
  if (w.viewedProduct === "any" && !products.length) return "没有看到任何产品";
  if (w.viewedProduct === "none" && products.length) return "该产品有货";
  if (Array.isArray(w.viewedProduct) && !products.some((p) => w.viewedProduct.map(String).includes(String(p.id)))) return "除这些产品条件外";
  return null;
}

export function fill(template, vars) {
  let missing = null;
  const out = String(template).replace(/\{(\w+)\}/g, (_, k) => { if (vars[k] == null || vars[k] === "") missing = k; return vars[k] ?? ""; });
  return { value: out, missing };
}

export function remainingFlowSteps(runnable, previews, journalRows) {
  const latest = new Map();
  for (const entry of journalRows) latest.set(entry.idempotencyKey, entry);
  return runnable.map((item, i) => ({ item, preview: previews[i], i }))
    .filter(({ preview }) => latest.get(preview.idempotencyKey)?.result !== "success");
}

const needsCheck = (flow) => (flow.steps || []).some((s) => s.do === "check") || flow.when?.viewedProduct != null ||
  JSON.stringify(flow.steps || []).includes("{product_");

// Product ids the list row knows (product inquiries) + customer-panel API products.
function productsOf(row, panel) {
  const out = [];
  if (row.product_id) out.push({ id: String(row.product_id), title: String(row.viewed_products || "").replace(/^\d+\s*/, "") });
  for (const p of panel || []) if (!out.some((o) => o.id === p.id)) out.push({ id: p.id, title: p.title });
  return out;
}

export function runFlowOn(flow, row, opt, ctx) {
  const { account, log, spawn } = ctx;
  const inquiryId = String(row.inquiry_id);
  const report = { inquiryId, flow: flow.name, steps: [] };
  const sending = opt.send && !opt["dry-run"];
  const early = whyNot(flow, row, {}, { includeSpam: opt["include-spam"] }); // product conditions wait for the check
  if (early) return { ...report, skipped: early };
  const base = { "inquiry-id": inquiryId };
  let panel = [];
  let panelKnown = true;
  if (needsCheck(flow)) {
    // Dry runs still read facts; only the later write steps become plans.
    const res = (ctx.inspect || runApi)("inspect", { inquiryId, maxPages: Number(opt["max-pages"]) || 30 },
      account, ctx.configPath, spawn ? { spawn } : {});
    panel = res.found?.products;
    panelKnown = Array.isArray(panel);
    report.steps.push({ do: "check", status: res.status, panelKnown, products: panelKnown ? panel.map((p) => p.id) : null,
      reason: res.status === "ok" && panel === null ? PANEL_UNKNOWN : res.found?.productsReason ?? res.error ?? null,
      transport: res.transport });
    if (res.status !== "ok" || (!panelKnown && panel !== null)) return { ...report, stopped: "客户面板产品搜索失败" };
  }
  const products = productsOf(row, panel);
  const why = whyNot(flow, row, { products, panelKnown }, { includeSpam: opt["include-spam"] });
  if (why) return { ...report, skipped: why };
  const vars = { product_id: products[0]?.id, product_title: products[0]?.title, country: row.buyer_country };
  const runnable = [];
  for (const step of flow.steps || []) {
    const cmd = STEP_COMMAND[step.do];
    if (!cmd) continue; // check ran above; legacy open is a no-op
    const o = { ...base };
    if (step.do === "reply") { const f = fill(step.text || "", vars); if (f.missing) { report.steps.push({ do: step.do, skipped: `{${f.missing}没有值` }); continue; } o.text = f.value; }
    if (step.do === "product") { const f = fill(step.productId || "{product_id}", vars); if (f.missing) { report.steps.push({ do: step.do, skipped: `{${f.missing}没有值` }); continue; } o["product-id"] = f.value; }
    if (step.do === "file") {
      const f = fill(step.path || "", vars);
      const p = f.value && path.resolve(path.dirname(flow.file || "."), f.value);
      if (f.missing || !p || !existsSync(p)) { report.steps.push({ do: step.do, skipped: "没有文件" }); continue; }
      o.path = p;
    }
    runnable.push({ step, cmd, opt: o, reportIndex: report.steps.length });
    report.steps.push({ do: step.do, result: "pending" });
  }
  const previews = [];
  for (const item of runnable) {
    let preview;
    const code = onetalkMain(ONETALK[item.cmd], { ...item.opt, "dry-run": true }, { ...ctx, flow: flow.name,
      log: (line) => { try { const value = JSON.parse(line); if (value?.status) preview = value; } catch {}
        if (!ctx.quiet) log(line); } });
    if (code !== 0 || preview?.status !== "dry_run" || !preview.confirmToken || !preview.idempotencyKey) {
      report.steps[item.reportIndex] = { do: item.step.do, result: "fail", previewStatus: preview?.status || "preview_failed" };
      report.stopped = item.step.do + " 预览失败，未发送"; report.partialSent = false; return report;
    }
    previews.push(preview);
  }
  const journalRows = readSends(account).filter((e) => e.flow === flow.name && String(e.inquiryId) === inquiryId);
  const active = remainingFlowSteps(runnable, previews, journalRows);
  const activeIndexes = new Set(active.map(({ i }) => i));
  runnable.forEach((item, i) => {
    if (activeIndexes.has(i)) return;
    report.steps[item.reportIndex] = { do: item.step.do, result: "skipped_already_sent" };
  });
  const flowToken = createHash("sha256").update(active.map(({ preview }) => preview.confirmToken).join("\0")).digest("hex");
  report.flowToken = flowToken;
  report.stepTokens = active.map(({ item, preview }) => ({ do: item.step.do, confirmToken: preview.confirmToken, idempotencyKey: preview.idempotencyKey }));
  if (!sending) {
    for (const { item } of active) report.steps[item.reportIndex] = { do: item.step.do, result: "preview" };
    return report;
  }
  if (!opt["confirm-token"] || opt["confirm-token"] !== flowToken) {
    report.stopped = "流程确认令牌与当前步骤列表不同"; report.partialSent = false; return report;
  }
  let sent = 0;
  for (const { item, preview } of active) {
    const code = onetalkMain(ONETALK[item.cmd], { ...item.opt, send: true, "dry-run": false, "confirm-token": preview.confirmToken },
      { ...ctx, flow: flow.name, log: ctx.quiet ? () => {} : log });
    report.steps[item.reportIndex] = { do: item.step.do, result: code === 0 ? "success" : "fail" };
    if (code !== 0) { report.stopped = item.step.do + " 失败，中止剩余步骤"; report.partialSent = sent > 0; break; }
    sent++;
  }
  if (!report.stopped) report.partialSent = false;
  return report;
}

export function flowMain(args, opt, ctx) {
  const { log, err = console.error } = ctx;
  const flows = loadFlows(opt["flows-dir"] || ctx.flowsDir);
  if (args[0] === "list" || !args.length) {
    log(flows.length ? flows.map((f) => `${f.name.padEnd(28)} ${f.description || ""}`).join("\n") : "无流量 (flows/*.json)");
    return 0;
  }
  if (args[0] !== "run") { err("流量列表|流程运行 <名称> (--inquiry-id N | --unanswered)"); return 64; }
  const flow = flows.find((f) => f.name === args[1]);
  if (!flow) { err(`无流量： ${args[1]} (flow list)`); return 64; }
  if (!opt["inquiry-id"] && !opt.unanswered) { err("目标：--inquiry-id N 或 --unanswered"); return 64; }
  const rows = ctx.listInquiries(opt);
  const targets = opt["inquiry-id"] ? rows.filter((r) => String(r.inquiry_id) === String(opt["inquiry-id"]))
    : rows.filter((r) => String(r.reply_status) === "0");
  if (!targets.length) { err(opt["inquiry-id"] ? "该询价不在询价列表中（增加--days）" : "所有询问均得到答复"); return opt["inquiry-id"] ? 1 : 0; }
  let failed = 0;
  for (const row of targets) {
    const r = runFlowOn(flow, row, opt, ctx);
    if (r.stopped) failed++;
    log(JSON.stringify(r));
  }
  return failed ? 1 : 0;
}
