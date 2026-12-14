import { fileURLToPath } from "node:url";
import { pythonCmd } from "./platform.mjs";
// OneTalk inbox commands.
// API commands (api/op): the CLI calls OneTalk's own HTTP endpoints with the account's saved login
// cookies (engine/onetalk_cli.mjs, no browser, no clicks): reply, send-card, send-file, send-product,
// template send/list, tags, conversations, messages, mark-read. A send goes out right away and the
// conversation is read back over the API to confirm the new message. --dry-run = plan only (nothing
// sent; template send still looks the template up, read-only, to show it exists and its length).
// inspect reads messages/customer-panel products; draft generates Copilot content over HTTP.
// Every send reserves a pending journal row before I/O and appends its outcome afterward (sendlog.mjs).
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { appendSend, reserveSend } from "./sendlog.mjs";

const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
export const SEND_ENV = "ALIBABA_SELLER_ALLOW_SEND";
export const SEND_ENV_VALUE = "owner-approved";
export class Refused extends Error {
  constructor(message) { super(message); this.code = 77; }
}
export class DuplicateSend extends Error { constructor(message) { super(message); this.code = 78; } }

export function sendGate(spec, opt, env = process.env) {
  const sending = opt.send && !opt["dry-run"];
  if (sending && !spec.write) throw new Refused("--send仅用于发送命令");
  if (sending && env[SEND_ENV] !== SEND_ENV_VALUE)
    throw new Refused(`拒绝实际交付：--send 和环境变量 ${SEND_ENV}=${SEND_ENV_VALUE} 两者必须都有`);
}

// command -> {action, write: sends or changes something for the buyer, conversation: needs a target,
//             item: log label of a send}
export const ONETALK = {
  reply: { action: "reply", api: "text", write: true, conversation: true, item: "reply", help: "回复 --text '…' | --text-file f.txt" },
  "send-card": { action: "send-card", api: "card", write: true, conversation: true, item: "card", help: "发送名片（Exchange名片）" },
  "send-file": { action: "send-file", api: "file", write: true, conversation: true, item: "file", help: "发送文件--path x.pdf（图像转换为照片）" },
  "send-product": { action: "send-product", api: "product", write: true, conversation: true, item: "product", help: "发送产品卡 --product-id N | --product ‘搜索词’" },
  buyer: { action: "buyer", op: "buyer", write: false, conversation: true, help: "买家评级查询。示例：买家--inquiry-id 123（查询ID；即使在对话中输入cid也会自动转换）或--buyer-ali-id 456" },
  conversations: { action: "conversations", op: "conversations", write: false, help: "对话列表（最新）[--count N] [--cursor T]：buyerAliId·级别（如果不存在则为空）·levelSource·未读计数·最后消息类型/时间" },
  messages: { action: "messages", op: "messages", write: false, conversation: true, help: "读取对话（不处理读取）[--count N] [--with-text：显示文本，隐藏电子邮件/电话]" },
  "mark-read": { action: "mark-read", op: "mark-read", write: true, conversation: true, item: "mark-read", help: "查询读取处理（--inquiry-id N | --trade-id N）" },
  "mark-unread": { action: "mark-unread", op: "mark-unread", write: true, conversation: true, item: "mark-unread", help: "查询未读（--inquiry-id N | --trade-id N）" },
  "template send": { action: "template-send", api: "template", dryOp: "template-find", write: true, conversation: true, item: "template", help: "发送快速回复模板 --template“名称”（准确地说，或 1 个以该单词开头/包含该单词的单词）" },
  "tag add": { action: "tag-add", op: "tag-add", write: true, conversation: true, item: "tag-add", help: "将标签添加到对话 --tag“名称”（我创建的标签/星星）" },
  "tag remove": { action: "tag-remove", op: "tag-remove", write: true, conversation: true, item: "tag-remove", help: "从对话 --tag“名称”中删除标签" },
  inspect: { action: "inspect", op: "inspect", write: false, conversation: true, help: "API 浏览次数：查看的产品（客户面板）、查看的消息数量、最近对话结束（电子邮件、电话被阻止）[--count N]" },
  draft: { action: "draft", op: "draft", write: false, conversation: true, help: "AI 草稿 API 仅创建（不发送）[--draft-kind 回复|摘要]" },
  inquiries: { action: "inquiries", op: "inquiries", write: false, help: "询价清单【--page N --size N --all --unanswered --unread】" },
  "template list": { action: "template-list", op: "templates", write: false, help: "快速回复模板列表（id·姓名）" },
  "tags list": { action: "tags-list", op: "tags", write: false, help: "帐户标签列表（名称、类型、颜色）" },
};

export function readText(opt) {
  if (opt["text-file"]) return readFileSync(opt["text-file"], "utf8");
  return opt.text ?? null;
}

export function validate(spec, opt) {
  if (spec.action === "draft" && opt["draft-kind"] && !["reply", "summary"].includes(opt["draft-kind"])) throw new Error("--draft-kind reply|summary");
  if (spec.action.startsWith("mark-") && !opt["inquiry-id"] && !opt["trade-id"]) throw new Error(`${spec.action}：需询价时注明 --inquiry-id N | --trade-id N`);
  if (spec.conversation && !opt["inquiry-id"] && !opt["trade-id"] && !opt["buyer-ali-id"]) throw new Error("会话名称：--inquiry-id N | --trade-id N | --buyer-ali-id N");
  const need = { reply: () => readText(opt), "send-file": () => opt.path, "send-product": () => opt["product-id"] || opt.product, "template-send": () => opt.template, "tag-add": () => opt.tag, "tag-remove": () => opt.tag }[spec.action];
  if (need && !need()) throw new Error(`${spec.action}：没有必需的值（${spec.help})`);
  if (spec.action === "send-file" && !existsSync(opt.path)) throw new Error(`没有文件： ${opt.path}`);
}

// Typed text and lookup keys never reach output, even inside an error tail.
export function redact(text, params) {
  const m = params.match || {};
  const secrets = [params.text, ...(m.aliIds || []), ...(m.cids || []), ...(m.names || []), ...(m.times || []).map(String)].filter((v) => v && String(v).length >= 2);
  return secrets.reduce((t, v) => t.replaceAll(String(v), "***"), text);
}

// Append the terminal send outcome. Its pending reservation was persisted before transport I/O.
export function logSend(spec, opt, account, res, { flow = null, now = new Date() } = {}) {
  const knownBeforeWrite = new Set(["conversation_not_found", "inquiry_not_found", "template_not_found", "template_empty", "tag_not_found", "product_not_found", "refused"]);
  const result = res.status === "ok" ? "success" :
    res.sentAttempted === false || knownBeforeWrite.has(res.status) ? "fail" : "ambiguous";
  return appendSend(account, {
    at: now.toISOString(), account: account.name, inquiryId: String(opt["inquiry-id"] ?? ""), tradeId: opt["trade-id"] ? String(opt["trade-id"]) : null,
    buyerAliId: res.buyerAliId ?? (opt["buyer-ali-id"] ? String(opt["buyer-ali-id"]) : null),
    flow, item: spec.item, text: spec.action === "reply" ? readText(opt) : spec.action === "template-send" ? opt.template : null,
    file: opt.path ? path.basename(opt.path) : null, productId: opt["product-id"] ? String(opt["product-id"]) : null, tag: opt.tag ?? null,
    result, status: res.status, readback: res.readback || null,
    cid: res.cid ?? null, idempotencyKey: res.idempotencyKey ?? null,
  });
}

function pendingEntry(spec, opt, account, preview, flow, now = new Date()) {
  return {
    at: now.toISOString(), account: account.name, inquiryId: String(opt["inquiry-id"] ?? ""), tradeId: opt["trade-id"] ? String(opt["trade-id"]) : null,
    buyerAliId: preview.buyerAliId ?? (opt["buyer-ali-id"] ? String(opt["buyer-ali-id"]) : null), flow, item: spec.item,
    text: spec.action === "reply" ? readText(opt) : spec.action === "template-send" ? opt.template : null,
    file: opt.path ? path.basename(opt.path) : null, productId: opt["product-id"] ? String(opt["product-id"]) : null, tag: opt.tag ?? null,
    cid: preview.cid ?? null, idempotencyKey: preview.idempotencyKey,
  };
}

// API request for engine/onetalk_cli.mjs. Reply text and file path travel on stdin only.
export function apiRequest(spec, opt) {
  const req = spec.write ? { operation: spec.item } : {};
  if (opt["buyer-ali-id"]) req.buyerAliId = String(opt["buyer-ali-id"]);
  if (opt["inquiry-id"]) req.inquiryId = String(opt["inquiry-id"]);
  if (opt["trade-id"]) req.tradeId = String(opt["trade-id"]);
  if (opt["max-pages"]) req.maxPages = Number(opt["max-pages"]);
  if (opt.count) req.count = Number(opt.count);
  if (opt.cursor) req.cursor = Number(opt.cursor);
  if (opt.page) req.page = Number(opt.page);
  if (opt.size) req.size = Number(opt.size);
  if (opt.all) req.all = true;
  if (opt.unanswered) req.unanswered = true;
  if (opt.unread) req.unread = true;
  if (opt["confirm-token"]) req.confirmToken = String(opt["confirm-token"]);
  if (opt["with-text"]) req.withText = true;
  if (spec.action === "draft" && opt["draft-kind"]) req.draftKind = opt["draft-kind"];
  if (opt.tag) req.tag = String(opt.tag);
  if (spec.api) {
    req.kind = spec.api;
    if (spec.api === "text") req.text = readText(opt);
    if (spec.api === "product") {
      if (opt["product-id"]) req.productId = String(opt["product-id"]);
      if (opt.product) req.product = String(opt.product);
    }
    if (spec.api === "file") req.path = path.resolve(opt.path);
    if (spec.api === "template") req.template = String(opt.template);
  }
  return req;
}

export function apiPlan(spec, req) {
  const { text, path: file, ...rest } = req;
  return { status: "dry_run", op: spec.op || "send", ...rest, ...(text != null ? { textLength: text.length } : {}), ...(file ? { file: path.basename(file) } : {}) };
}

// Saved login cookies (engine/cookie_store.py, written by `alibaba-data login`) go straight from
// that process's stdout pipe to the API engine's stdin: never printed, never on disk here.
export function loadCookies(account, configPath, { spawn = spawnSync } = {}) {
  const store = path.join(ROOT, "engine", "cookie_store.py");
  const missing = { status: "error", error: `未保存登录 cookie：alibaba-data login --account ${account.name}` };
  const [exe, ...pre] = pythonCmd();
  const r = spawn(exe, [...pre, store, "load", account.name, "--config", configPath], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"], timeout: 120000 });
  let cookies = null;
  try { cookies = JSON.parse(String(r.stdout || "").trim().split("\n").pop()); } catch (e) { cookies = null; }
  if (r.status === 0 && Array.isArray(cookies) && cookies.length) return { cookies };
  return { fail: Object.defineProperty(missing, "exitCode", { value: 2, enumerable: false }) };
}

export function runApi(op, req, account, configPath, { spawn = spawnSync } = {}) {
  const { cookies, fail } = loadCookies(account, configPath, { spawn });
  if (fail) return fail;
  let r;
  try {
    r = spawn(process.execPath, [path.join(ROOT, "engine", "onetalk_cli.mjs"), op],
      { input: JSON.stringify({ cookies, request: req }), encoding: "utf8", stdio: ["pipe", "pipe", "pipe"], timeout: 300000 });
  } catch (error) {
    return { status: "api_failed", sentAttempted: true, detail: redact(String(error?.message || error).slice(-300), { text: req.text, match: { aliIds: [req.buyerAliId] } }) };
  }
  const line = String(r.stdout || "").trim().split("\n").pop();
  try { return Object.defineProperty(JSON.parse(line), "exitCode", { value: r.status, enumerable: false }); } catch (e) {
    return { status: "api_failed", sentAttempted: true, detail: redact(String(r.stderr || r.error || "").slice(-300), { text: req.text, match: { aliIds: [req.buyerAliId] } }) };
  }
}

// --transport accio: conversations, messages, buyer from the Accio Work gateway's IM tools
// (engine/accio_gateway.py inquiry <op>, same JSON as onetalk_cli; what the tools lack stays null).
export const ACCIO_OPS = ["conversations", "messages", "buyer"];

export function accioRefusal(spec, opt) {
  if (!ACCIO_OPS.includes(spec.op)) return spec.write ? "发送和显示更改不是通过网关执行的（不调用写入工具）。" : "没有可用于网关的阅读工具";
  if (opt["inquiry-id"] || opt["trade-id"]) return "网关上没有查询列表工具，所以我只找到与--buyer-ali-id的对话";
  if (opt["with-text"]) return "网关消息中没有类型（messageType），因此无法仅选择文本消息。";
  return null;
}

export function runAccio(op, req, { spawn = spawnSync } = {}) {
  const [exe, ...pre] = pythonCmd();
  const r = spawn(exe, [...pre, path.join(ROOT, "engine", "accio_gateway.py"), "inquiry", op],
    { input: JSON.stringify({ request: req }), encoding: "utf8", stdio: ["pipe", "pipe", "pipe"], timeout: 300000 });
  const line = String(r.stdout || "").trim().split("\n").pop();
  try { return Object.defineProperty(JSON.parse(line), "exitCode", { value: r.status, enumerable: false }); } catch (e) {
    return { status: "accio_failed", detail: String(r.stderr || r.error || "").slice(-300) };
  }
}

function apiMain(spec, opt, { account, configPath, spawn, log, flow }) {
  const req = apiRequest(spec, opt);
  if (spec.write) req.account = account.name;
  if (spec.write) req.strictInquiry = true;
  const dry = spec.write && (!opt.send || opt["dry-run"]);
  if (dry) {
    // a dry run with a read-only lookup (template send: does the template exist, how long is it)
    const preview = runApi("preview", req, account, configPath, spawn ? { spawn } : {});
    log(JSON.stringify(preview, null, 1));
    log("dry-run：仅预览，发货需要 --send 并注明 --confirm-token");
    return preview.status === "dry_run" ? 0 : [2, 64].includes(preview.exitCode) ? preview.exitCode : 1;
  }
  if (spec.write) {
    const preview = runApi("preview", req, account, configPath, spawn ? { spawn } : {});
    if (!opt["confirm-token"] || opt["confirm-token"] !== preview.confirmToken) throw new Refused("确认令牌丢失或与当前目的地/正文不同");
    if (!preview.idempotencyKey) throw new Refused("实际交付被拒绝，因为预览中没有 idempotencyKey。");
    if (!reserveSend(account, pendingEntry(spec, opt, account, preview, flow))) throw new DuplicateSend("同一目标和内容有正在发送/成功/不清楚的发送记录。");
    Object.assign(req, { resolvedCid: preview.cid, maskedBuyerAliId: preview.buyerAliId, idempotencyKey: preview.idempotencyKey,
      confirmToken: preview.confirmToken, resolvedProductId: preview.productId, templateBodySha256: preview.templateBodySha256 });
  }
  const res = opt.transport === "accio" ? runAccio(spec.op, req, spawn ? { spawn } : {})
    : runApi(spec.op || "send", req, account, configPath, spawn ? { spawn } : {});
  log(JSON.stringify(res, null, 1));
  if (spec.action === "draft" && opt.out && typeof res.draft === "string") writeFileSync(opt.out, res.draft, "utf8");
  if (spec.write) logSend(spec, opt, account, { ...res, cid: req.resolvedCid, buyerAliId: req.maskedBuyerAliId, idempotencyKey: req.idempotencyKey }, { flow });
  if (spec.op === "buyer" && res.status === "no_buyer_info" && res.exitCode === 0) return 0;
  return res.status === "ok" ? 0 : [2, 64].includes(res.exitCode) ? res.exitCode : 1;  // login missing or expired, bad argument
}

export function onetalkMain(spec, opt, { account, configPath, enginePath, spawn, log = console.log, err = console.error, flow = null, conversation = null, env = process.env }) {
  // This gate intentionally precedes validation, cookie load and inquiry lookup.
  sendGate(spec, opt, env);
  if (opt.transport === "accio") {
    const why = accioRefusal(spec, opt);
    if (why) { err(`--transport accio 不工作（${spec.action}): ${why}`); return 64; }
  }
  validate(spec, opt);
  return apiMain(spec, opt, { account, configPath, spawn, log, flow });
}
