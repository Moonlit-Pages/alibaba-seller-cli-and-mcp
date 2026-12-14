#!/usr/bin/env node
// alibaba-inquiry's API commands on top of the shared OneTalk requester (onetalk_api.mjs) and the
// send module (onetalk_send.mjs). No browser, no clicks.
//   node engine/onetalk_cli.mjs <op>   stdin {"cookies":[...], "request":{...}}   stdout one JSON line
//   ops: inspect | draft | conversations | buyer | messages | send | mark-read | mark-unread | tags | tag-add | tag-remove |
//        templates | template-find (send with request.kind "template" sends a template's body as text)
//   target: request.buyerAliId (OneTalk contact id) or request.inquiryId / request.tradeId (inquiry
//   list row; its sender's account id is the conversation's contactAccountId)
// Endpoints: onetalk.alibaba.com/message/pageListRecentConversation.htm (list),
//   /message/listRecentMessage.htm (history, does not mark read), /message/sendMessage.htm (via
//   onetalk_send.mjs), message.alibaba.com/message/ajax/feedback/subjectList.htm (inquiry list),
//   /message/ajax/feedback/markRead.htm (read | unread). Tags (mtop, appKey 24889839): tag.feature.query 1.1
//   (the account's tags), contact.tag.batch.query 1.0 (one contact's tags), tag.relation.save 1.1 (the contact's
//   whole manual tag set: star 1 + manual 2, as the web client saves it). Templates: message.alibaba.com
//   /template/index.htm, form field json = {cmd: list | find, params} (list = names, find = one body).
// Cookies, csrf and chat tokens stay in this process: the result carries types, times, ids of the
// conversation only, never names, contact details, tokens or the sent text.
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { basename, extname, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { createClient, ONETALK, MESSAGE, getBuyerInfo } from "./onetalk_api.mjs";
import * as sender from "./onetalk_send.mjs";
import { customerProducts } from "./onetalk_inspect.mjs";
import { generateDraft } from "./onetalk_draft.mjs";

export const TYPES = { text: 1, card: 57, product: 2000, file: 53, image: 60 };
const MIME = { pdf: "application/pdf", jpg: "image/jpeg", jpeg: "image/jpeg", png: "image/png", gif: "image/gif", webp: "image/webp",
  xls: "application/vnd.ms-excel", xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", doc: "application/msword",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ppt: "application/vnd.ms-powerpoint",
  pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation", txt: "text/plain", csv: "text/csv", zip: "application/zip", mp4: "video/mp4" };
const SENDER_IDS = ["accountId", "alitalkId", "vaccountId"];
const MANUAL_TAG_TYPES = [1, 2];  // seller star + seller manual: the only tags a seller sets by hand

export class CliError extends Error {
  constructor(message, code = 1) { super(message); this.code = code; }
}

const attempted = (result, sentAttempted) => ({ ...result, sentAttempted });
async function transportAttempt(fn) {
  try { return await fn(); }
  catch (error) { error.sentAttempted = true; throw error; }
}

const EMAIL = /[\w.+-]+@[\w-]+(\.[\w-]+)+/g;
const PHONE = /\+?\d[\d\s().-]{6,}\d/g;
export const mask = (t) => String(t || "").replace(EMAIL, "[email]").replace(PHONE, "[phone]");
export const maskId = (id) => { const s = String(id || ""); return s.length < 5 ? "***" : `${s.slice(0, 2)}***${s.slice(-2)}`; };
const hash = (value) => createHash("sha256").update(String(value)).digest("hex");
const messageRows = (page) => Array.isArray(page) ? page : page?.rows || [];

export function replyStatus(value) {
  const meanings = { "0": "unanswered", "1": "answered" };
  return { code: value, meaning: meanings[String(value)] || "unknown" };
}

// A message: type, direction, time, id; the text only on request, masked and cut to 300 characters.
export function brief(m, withText = false) {
  const out = { messageId: m.messageId, messageType: m.messageType, sendType: m.messageSendType, sendTime: m.sendTime, read: m.contactRead };
  if (withText && m.messageType === TYPES.text && typeof m.content === "string") out.text = mask(m.content).slice(0, 300);
  return out;
}

// A conversation row without names or tokens. buyerAliId is what --buyer-ali-id takes.
export function convBrief(c) {
  const lm = c.latestMessage || {};
  return { buyerAliId: String(c.contactAliId ?? ""), unread: c.unreadCount, modifyTime: c.modifyTime, chatType: c.chatType,
    lastType: lm.messageType, lastSendType: lm.messageSendType, lastTime: lm.sendTime };
}

export function targetOf(conv) {
  return { conversationId: conv.cid, senderAliId: String(conv.selfAliId), recipientAliId: String(conv.contactAliId), chatToken: conv.chatToken };
}

// Reads over the shared requester. form() answers the full JSON; message.alibaba.com strings come decoded.
export function reader(client, { now = Date.now } = {}) {
  const ok = (path, j) => {
    if (String(j?.code) !== "200") throw new CliError(`${path}: ${j?.code} ${j?.message || ""}`.trim());
    return j.data;
  };
  const ot = async (path, params) => ok(path, await client.form(ONETALK + path, params)) || {};
  const mc = async (path, params) => ok(path, await client.form(MESSAGE + path, params, { extra: { postId: String(now()) } }));
  const r = {
    products: (inquiry) => customerProducts(client, inquiry),
    draft: (conv, inquiry, messages, kind) => generateDraft(client, conv, inquiry, messages, kind),
    async inquiryFor(conv, maxPages = 30) {
      for (let page = 1; page <= maxPages; page++) {
        const { items, total } = await r.inquiries(page);
        const hit = items.find((it) => SENDER_IDS.some((key) => it.sender?.[key] != null &&
          String(it.sender[key]) === String(conv.contactAccountId)));
        if (hit) return hit;
        if (!items.length || (total != null && page * 20 >= Number(total))) break;
      }
      return null;
    },
    async buyerInfo(convs) {
      if (!convs.length) return [];
      const contacts = convs.filter((c) => Number(c.chatType) === 1)
        .map((c) => ({ aliId: c.contactAliId, chatToken: c.chatToken }));
      if (!contacts.length) return convs.map((c) => ({ buyerAliId: String(c.contactAliId), level: null, levelSource: "not_one_to_one" }));
      const { rows } = await getBuyerInfo(client, { contacts });
      const byId = new Map(rows.map((row) => [String(row.aliId), row]));
      return convs.map((conv) => {
        if (Number(conv.chatType) !== 1) return { buyerAliId: String(conv.contactAliId), level: null, levelSource: "not_one_to_one" };
        const aliId = conv.contactAliId;
        const row = byId.get(String(aliId));
        if (!row) return { buyerAliId: String(aliId), level: null, levelSource: "no_buyer_info" };
        const buyer = { buyerAliId: String(aliId), level: row.level, levelSource: row.level == null ? "no_level_field" : "userNewLevel" };
        for (const key of ["countryCode", "joiningYears", "potentialScore"]) {
          if (row[key] != null && ["string", "number", "boolean"].includes(typeof row[key])) buyer[key] = row[key];
        }
        return buyer;
      });
    },
    async conversations(count = 50, cursor = null) {
      const d = await ot("/message/pageListRecentConversation.htm", { count, limitTimeStamp: cursor || now() });
      return { rows: d.dataList || [], cursor: d.nextTimeStamp ?? null, more: !!d.hasMore };
    },
    async find(ids, key = "contactAliId", maxPages = 40) {
      const want = new Set([].concat(ids).filter((v) => v != null && v !== "").map(String));
      let cursor = null;
      for (let i = 0; i < maxPages; i++) {
        const page = await r.conversations(50, cursor);
        const hit = page.rows.find((c) => want.has(String(c[key])));
        if (hit) return hit;
        if (!page.more || !page.cursor) return null;
        cursor = page.cursor;
      }
      return null;
    },
    async messages(conv, count = 20, cursor = null) {
      const d = await ot("/message/listRecentMessage.htm", { contactAliId: conv.contactAliId, pointTimeStamp: cursor || now(), forward: false, count });
      return { rows: d.messageList || [], cursor: d.pointTimeStamp ?? d.nextTimeStamp ?? null, more: !!(d.hasMore ?? d.more) };
    },
    async inquiries(page = 1, size = 20) {
      const d = (await mc("/message/ajax/feedback/subjectList.htm", { listType: "all", pagination: { nextPage: page, pageSize: size },
        filter: { isShowAtm: false }, order: { order: "desc", orderBy: "latest_contact_time" }, search: {} })) || {};
      const items = (d.list || []).flatMap((g) => (Array.isArray(g) ? g : [g])).filter((x) => x && typeof x === "object");
      return { items, total: d.pagination?.totalCount ?? d.totalCount ?? null };
    },
    async findInquiry(inquiryId, tradeId, maxPages = 30) {
      for (let page = 1; page <= maxPages; page++) {
        const { items, total } = await r.inquiries(page);
        const hit = items.find((it) => {
          const ids = ["id", "tradeId", "secTradeId", "feedbackId"].map((k) => it[k]).filter((v) => v != null && v !== "").map(String);
          return (inquiryId && ids.includes(String(inquiryId))) || (tradeId && [String(it.tradeId), String(it.secTradeId)].includes(String(tradeId)));
        });
        if (hit) return hit;
        if (!items.length || (total && page * 20 >= Number(total))) return null;
      }
      return null;
    },
    markInquiry: (secTradeId, status) => mc("/message/ajax/feedback/markRead.htm", { readStatus: status, data: [{ secTradeId }], listMode: "REC_AGGREGATED" }),
    // tag definitions of the account: [{tagId, tagName, tagType, tagColor, status}]
    async tagDefs() {
      const d = await client.mtop("mtop.alibaba.icbu.tag.feature.query", { language: "en", userRole: "seller" }, { v: "1.1" });
      if (!["0", "200"].includes(String(d?.code))) throw new CliError("tag.feature.query: " + d?.code);
      return d.data?.protocolList || [];
    },
    // live manual tags on one contact: [{tagId, tagType}]
    async contactTags(aliId) {
      const d = await client.mtop("mtop.alibaba.icbu.contact.tag.batch.query", { targetIds: JSON.stringify([String(aliId)]), tagObjType: 1, tagTypeList: JSON.stringify(MANUAL_TAG_TYPES) }, { v: "1.0" });
      if (String(d?.code) !== "0") throw new CliError("contact.tag.batch.query: " + d?.code);
      return (d.data || []).filter((t) => t.status !== -1 && String(t.tagTargetId ?? t.aliId) === String(aliId)).map((t) => ({ tagId: t.tagId, tagType: t.tagType }));
    },
    // quick-reply templates (the send box's template panel): list has names, find has the body
    async templates() {
      const d = await client.form(MESSAGE + "/template/index.htm", {}, { extra: { json: JSON.stringify({ params: {}, cmd: "list" }) } });
      if (String(d?.code) !== "200") throw new CliError("template list: " + d?.code);
      return d.data?.list || [];
    },
    async templateBody(id) {
      const d = await client.form(MESSAGE + "/template/index.htm", {}, { extra: { json: JSON.stringify({ params: { id }, cmd: "find" }) } });
      if (String(d?.code) !== "200") throw new CliError("template find: " + d?.code);
      return d.data?.list?.[0]?.content ?? null;
    },
    async saveContactTags(aliId, tags) {
      const d = await client.mtop("mtop.alibaba.icbu.tag.relation.save", { tagObjType: 1, targetId: String(aliId), tagTypeList: JSON.stringify(MANUAL_TAG_TYPES),
        tagRelReqList: JSON.stringify(tags.map(({ tagId, tagType }) => ({ tagId, tagType }))), userRole: "seller" }, { v: "1.1" });
      if (String(d?.code) !== "0" || !d.data) throw new CliError("tag.relation.save: " + (d?.code ?? "no code"));
    },
  };
  return r;
}

export async function resolveTarget(r, req) {
  let inq = null;
  if (req.inquiryId || req.tradeId) {
    inq = await r.findInquiry(req.inquiryId, req.tradeId, Number(req.maxPages) || 30);
    if (!inq) {
      if (req.strictInquiry) return { conv: null, inq: null };
      const conversation = await r.find(req.inquiryId, "cid");
      if (!conversation) return { conv: null, inq: null };
      return { conv: conversation, inq: await r.inquiryFor(conversation, Number(req.maxPages) || 30), idKind: "conversation_id" };
    }
  }
  if (req.buyerAliId) {
    const conv = await r.find(req.buyerAliId);
    if (inq && conv && !SENDER_IDS.some((k) => String(inq.sender?.[k] ?? "") === String(conv.contactAccountId)))
      throw new CliError("--buyer-ali-id和--inquiry-id指的是不同的买家", 64);
    return { conv, inq };
  }
  if (inq) return { conv: await r.find(SENDER_IDS.map((k) => inq.sender?.[k]), "contactAccountId"), inq, idKind: "inquiry_id" };
  throw new CliError("会话名称：--inquiry-id N | --trade-id N | --buyer-ali-id N", 64);
}

// One upload, then the image bubble (images) or the file card (other files).
async function sendUpload(send, cookies, target, path) {
  const bytes = await readFile(path);
  const name = basename(path), ext = extname(name).slice(1).toLowerCase();
  const contentType = MIME[ext] || "application/octet-stream";
  const up = await transportAttempt(() => send.uploadFile(cookies, { target, path, bytes, contentType }));
  const upload = { nodeName: name, nodeSize: bytes.byteLength, materialType: ext, md5: createHash("md5").update(bytes).digest("hex"), ...up };
  const image = contentType.startsWith("image/");
  return { mtype: image ? TYPES.image : TYPES.file,
    res: await transportAttempt(() => (image ? send.sendImage : send.sendFile)(cookies, { target, upload })) };
}

// Send one message, then read the conversation back: the new message of that type above the old top.
export async function sendAndConfirm(r, conv, req, { cookies, send = sender, sleep = (ms) => new Promise((ok) => setTimeout(ok, ms)), tries = 4 } = {}) {
  const before = (await r.messages(conv, 5)).rows ?? await r.messages(conv, 5);
  const top0 = before[0]?.messageId;
  const target = targetOf(conv);
  let mtype, res, productId = req.productId;
  if (req.kind === "text") {
    if (!String(req.text || "").trim()) throw new CliError("要发送的消息为空", 64);
    [mtype, res] = [TYPES.text, await transportAttempt(() => send.sendText(cookies, { target, text: req.text }))];
  } else if (req.kind === "card") [mtype, res] = [TYPES.card, await transportAttempt(() => send.sendNameCard(cookies, { target }))];
  else if (req.kind === "product") {
    if (!productId && String(req.product || "").trim()) {
      const query = String(req.product).trim();
      const found = await send.searchProducts(cookies, { query });
      const total = found.count == null ? found.products.length : Number(found.count);
      if (total === 0) {
        throw Object.assign(new CliError(`无法发送，因为有 0 个产品搜索结果：标题中的“${query}"No products included. Designated as --product-id`, 64), { status: "product_not_found" });
      }
      if (total !== 1 || found.products.length !== 1) {
        const picks = found.products.slice(0, 10).map((p) => `${p.id} ${String(p.subject || "").slice(0, 60)}`).join(" | ");
        throw new CliError(`Product search results ${total}我无法发送它，因为它是一只狗。 Specify one as --product-id: ${picks}`, 64);
      }
      productId = found.products[0].id;
      if (!/^\d+$/.test(String(productId))) throw new CliError("产品搜索结果中没有有效产品ID", 64);
    }
    if (!productId) throw new CliError("需要 --product-id 或 --product", 64);
    [mtype, res] = [TYPES.product, await transportAttempt(() => send.sendProductCard(cookies, { target, productId: String(productId) }))];
  } else if (req.kind === "file") ({ mtype, res } = await sendUpload(send, cookies, target, req.path));
  else throw new CliError("Types you don't know: " + req.kind, 64);
  let found = null;
  try {
    for (let i = 0; i < tries && !found; i++) {
      await sleep(1500);
      const after0 = await r.messages(conv, 5); const after = after0.rows ?? after0;
      const ids = after.map((m) => m.messageId);
      const fresh = top0 != null && ids.includes(top0) ? after.slice(0, ids.indexOf(top0)) : after;
      found = fresh.find((m) => m.messageType === mtype && m.messageSendType === "send") || null;
    }
  } catch {
    return { status: "sent_not_confirmed", sentAttempted: true, sentMessage: !!res?.messageId,
      readback: { messageType: mtype, seen: false, error: "readback_failed" }, message: null };
  }
  const rb = { messageType: mtype, seen: !!found };
  if (found && req.kind === "text") rb.textSeen = String(found.content || "").includes(String(req.text).trim().slice(0, 60));
  if (found && req.kind === "product") rb.productSeen = JSON.stringify(found).includes(String(productId));
  const ok = found && rb.textSeen !== false && rb.productSeen !== false;
  return { status: ok ? "ok" : "sent_not_confirmed", sentAttempted: true, sentMessage: !!res?.messageId, readback: rb, message: found ? brief(found) : null };
}

// Mark the inquiry read or unread (the message center button), then read its list row back.
export async function markRead(r, inq, status) {
  if (!inq?.secTradeId) throw new CliError("读取处理需要查询规范：--inquiry-id N | --trade-id N", 64);
  const before = !!inq.hasUnread;
  // already in that state: the endpoint refuses a no-op (400 "can't edit other's inquiries status"), so skip it
  if (before === (status === "unread")) return { status: "ok", sentAttempted: false, unchanged: true, readback: { hasUnreadBefore: before, hasUnreadAfter: before } };
  await transportAttempt(() => r.markInquiry(inq.secTradeId, status));
  const after = await r.findInquiry(inq.id);
  const unreadAfter = !!after?.hasUnread;
  return { status: after && unreadAfter === (status === "unread") ? "ok" : "sent_not_confirmed", sentAttempted: true, readback: { hasUnreadBefore: before, hasUnreadAfter: unreadAfter } };
}

// Add or remove one manual tag: read the contact's manual set, save the set with/without it, read it back.
export async function changeTag(r, conv, name, add) {
  if (!String(name || "").trim()) throw new CliError("--tag 'name' required", 64);
  const def = (await r.tagDefs()).find((t) => t.tagName === name && MANUAL_TAG_TYPES.includes(t.tagType));
  if (!def) return { status: "tag_not_found", sentAttempted: false, tag: name };
  const aliId = conv.contactAliId;
  const before = await r.contactTags(aliId);
  const has = before.some((t) => t.tagId === def.tagId);
  if (has === add) return { status: "ok", sentAttempted: false, unchanged: true, tag: name, readback: { tagged: has } };
  await transportAttempt(() => r.saveContactTags(aliId, add ? [...before, { tagId: def.tagId, tagType: def.tagType }] : before.filter((t) => t.tagId !== def.tagId)));
  const after = await r.contactTags(aliId);
  const tagged = after.some((t) => t.tagId === def.tagId);
  // the other manual tags must still be there
  const kept = before.filter((t) => t.tagId !== def.tagId).every((t) => after.some((x) => x.tagId === t.tagId));
  return { status: tagged === add && kept ? "ok" : "sent_not_confirmed", sentAttempted: true, tag: name, readback: { tagged, otherTagsKept: kept, countBefore: before.length, countAfter: after.length } };
}

// Template body as the web client puts it in the send box: <br> -> new line, tags dropped, entities decoded.
export function templateText(html) {
  return String(html || "").replace(/↵/g, "\n").replace(/<br *\/?>/gi, "\n").replace(/<[^>]*>/g, "")
    .replace(/&nbsp;/g, " ").replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n)))
    .replace(/&(quot|amp|lt|gt|#39);/g, (m, k) => ({ quot: '"', amp: "&", lt: "<", gt: ">", "#39": "'" })[k]).trim();
}

// --template = the exact name, else the one name that starts with or contains it (case ignored).
export async function resolveTemplate(r, name) {
  const q = String(name || "").trim();
  if (!q) throw new CliError("--template 'name' required", 64);
  const list = await r.templates();
  const low = q.toLowerCase(), nameOf = (t) => String(t.templateName || "");
  const [exact, starts, contains] = [(t) => nameOf(t) === q, (t) => nameOf(t).toLowerCase().startsWith(low), (t) => nameOf(t).toLowerCase().includes(low)].map((f) => list.filter(f));
  const hits = exact.length ? exact : starts.length ? starts : contains;
  if (!hits.length) return { status: "template_not_found", template: q, count: list.length };
  if (hits.length > 1) throw new CliError(`模板 ${hits.length} 个匹配多项，请指定更长的名字：${hits.map((t) => t.templateName).join(" | ")}`, 64);
  const text = templateText(await r.templateBody(hits[0].id));
  if (!text) return { status: "template_empty", template: hits[0].templateName };
  return { status: "ok", template: hits[0].templateName, id: String(hits[0].id), text };
}

async function resolveProduct(req, deps) {
  if (req.kind !== "product" || req.productId) return req.productId == null ? null : String(req.productId);
  const query = String(req.product || "").trim();
  if (!query) return null;
  const found = await (deps.send || sender).searchProducts(deps.cookies, { query });
  const total = found.count == null ? found.products.length : Number(found.count);
  if (total === 0) {
    throw Object.assign(new CliError(`无法发送：产品搜索结果为 0 个——标题中包含 "${query}" 的产品不存在。请用 --product-id 指定。`, 64), { status: "product_not_found" });
  }
  if (total !== 1 || found.products.length !== 1) {
    const picks = found.products.slice(0, 10).map((p) => `${p.id} ${String(p.subject || "").slice(0, 60)}`).join(" | ");
    throw new CliError(`产品搜索结果为 ${total} 个，无法发送。请用 --product-id 指定一个：${picks}`, 64);
  }
  if (!/^\d+$/.test(String(found.products[0]?.id || ""))) throw new CliError("产品搜索结果中没有有效的产品 ID", 64);
  return String(found.products[0].id);
}

async function previewIdentity(req, r, conv, inquiry, deps) {
  const operation = req.operation || req.kind;
  let body = req.text ?? req.tag ?? "", productId = null, templateBodySha256 = null, templateTextResolved = null, templateName = null;
  if (req.kind === "product") { productId = await resolveProduct(req, deps); body = productId || ""; }
  if (req.kind === "template") {
    const found = await resolveTemplate(r, req.template);
    if (found.text == null) return found;
    templateTextResolved = found.text; templateName = found.template;
    templateBodySha256 = hash(found.text); body = templateBodySha256;
  }
  if (req.kind === "file") body = createHash("md5").update(await readFile(req.path)).digest("hex");
  const buyer = conv ? (await r.buyerInfo([conv]))[0] || {} : {};
  const cid = conv ? String(conv.cid) : `inquiry:${String(inquiry?.id ?? inquiry?.feedbackId ?? "")}`;
  const identity = { cid, buyerAliId: conv ? maskId(conv.contactAliId) : null,
    inquiryId: String(inquiry?.id ?? inquiry?.feedbackId ?? ""), country: buyer.countryCode ?? inquiry?.sender?.countryCode ?? null,
    level: buyer.level ?? null, kind: String(operation || ""), body: String(body) };
  const bodySha256 = hash(body);
  const out = { status: "dry_run", ...identity, bodySha256, ...(productId ? { productId } : {}),
    ...(templateName ? { template: templateName } : {}),
    ...(templateBodySha256 ? { templateBodySha256 } : {}), confirmToken: hash(JSON.stringify(identity)),
    idempotencyKey: hash([req.account || "", cid, identity.kind, bodySha256].join("\0")) };
  if (templateTextResolved != null) Object.defineProperty(out, "templateText", { value: templateTextResolved });
  return out;
}

async function verifyWrite(req, r, conv, inquiry, deps) {
  const current = await previewIdentity(req, r, conv, inquiry, deps);
  if (current.status !== "dry_run" || !req.confirmToken || req.confirmToken !== current.confirmToken ||
      !req.idempotencyKey || req.idempotencyKey !== current.idempotencyKey)
    throw new CliError("确认令牌与当前对象/操作/内容不同", 64);
  if (!req.resolvedCid || String(req.resolvedCid) !== current.cid)
    throw new CliError("预览后目标对话发生了变化。", 64);
  return current;
}

export async function run(op, req, r, deps = {}) {
  if (op === "inquiries") {
    const size = Number(req.size) || 20, first = Number(req.page) || 1, all = !!req.all;
    const rows = []; let totalCount = null, page = first;
    do {
      const got = await r.inquiries(page, size); totalCount = got.total;
      rows.push(...got.items); page++;
      if (!all || !got.items.length || (totalCount != null && rows.length >= Number(totalCount))) break;
    } while (page <= (Number(req.maxPages) || 1000));
    if (all && totalCount != null && rows.length < Number(totalCount)) throw new CliError(`联系页面完整性失败： ${rows.length}/${totalCount}`);
    const filtered = rows.filter((x) => (!req.unanswered || String(x.replyStatus) === "0") && (!req.unread || !!x.hasUnread));
    return { status: "ok", page: first, size, totalCount, nextPage: first + Math.ceil(rows.length / size), inquiries: filtered.map((x) => ({
      inquiryId: String(x.id ?? x.feedbackId ?? ""), buyerAliId: maskId(SENDER_IDS.map((k) => x.sender?.[k]).find(Boolean)), country: x.sender?.countryCode ?? x.countryCode ?? null,
      replyStatus: replyStatus(x.replyStatus), unread: !!x.hasUnread, targetIds: x.targetIds ?? (x.productId != null ? [x.productId] : []) })) };
  }
  if (op === "templates") {
    const list = await r.templates();
    return { status: "ok", count: list.length, templates: list.map((t) => ({ id: String(t.id), name: t.templateName })) };
  }
  if (op === "template-find") {
    const { text, ...found } = await resolveTemplate(r, req.template);
    return text == null ? found : { ...found, textLength: text.length };
  }
  if (op === "tags") {
    const defs = await r.tagDefs();
    return { status: "ok", count: defs.length, tags: defs.map((t) => ({ name: t.tagName, type: t.tagType, manual: MANUAL_TAG_TYPES.includes(t.tagType), color: t.tagColor })) };
  }
  if (op === "conversations") {
    const page = await r.conversations(Number(req.count) || 50, req.cursor || null);
    const buyers = await r.buyerInfo(page.rows);
    return { status: "ok", count: page.rows.length, hasMore: page.more, nextCursor: page.cursor,
      conversations: page.rows.map((c, i) => ({ ...convBrief(c), level: buyers[i].level, levelSource: buyers[i].levelSource })) };
  }
  if (!["draft", "inspect", "buyer", "messages", "preview", "send", "mark-read", "mark-unread", "tag-add", "tag-remove"].includes(op)) throw new CliError("Commands you don't know: " + op, 64);
  if (op === "draft" && req.draftKind && !["reply", "summary"].includes(req.draftKind)) throw new CliError("--draft-kind reply|summary", 64);
  if (op.startsWith("mark-") && !req.inquiryId && !req.tradeId) throw new CliError("读取处理需要查询规范：--inquiry-id N | --trade-id N", 64);
  const writeOp = ["send", "mark-read", "mark-unread", "tag-add", "tag-remove"].includes(op);
  // Approval binds to the operation selected by this engine invocation, never a caller-supplied label.
  if (writeOp) req = { ...req, operation: op === "send" ? (req.operation || req.kind) : op };
  const { conv, inq } = await resolveTarget(r, req);
  if ((req.inquiryId || req.tradeId) && !inq) return writeOp ? attempted({ status: "inquiry_not_found" }, false) : { status: "inquiry_not_found" };
  const inquiry = inq || (conv && (["preview", "draft", "inspect"].includes(op) || writeOp)
    ? await r.inquiryFor(conv, Number(req.maxPages) || 30) : null);
  if (op === "preview") {
    if (!conv && !op.startsWith("mark-") && !String(req.operation || "").startsWith("mark-"))
      return req.operation ? attempted({ status: "conversation_not_found" }, false) : { status: "conversation_not_found" };
    return previewIdentity(req, r, conv, inquiry, deps);
  }
  if (op.startsWith("mark-")) { await verifyWrite(req, r, conv, inquiry, deps); return markRead(r, inq, op === "mark-read" ? "read" : "unread"); }
  if (!conv) return writeOp ? attempted({ status: "conversation_not_found" }, false) : { status: "conversation_not_found" };
  if (op === "draft") {
    const result = await r.draft(conv, inquiry, messageRows(await r.messages(conv, 20)), req.draftKind || "reply");
    return result.draft == null ? result : { ...result, draft: mask(result.draft) };
  }
  if (op === "inspect") {
    const panel = await r.products(inquiry);
    const messages = messageRows(await r.messages(conv, Number(req.count) || 20))
      .slice().sort((a, b) => Number(a.sendTime) - Number(b.sendTime));
    const text = messages.filter((m) => m.messageType === TYPES.text && typeof m.content === "string")
      .map((m) => mask(m.content)).join("\n");
    return { status: "ok", transport: "api", asideCalls: 0, collectionTabOpens: 0,
      found: { conversation: true, inquiryProducts: inquiry?.targetIds ?? (inquiry?.productId != null ? [inquiry.productId] : []), products: panel.products, productsReason: panel.reason,
        chat: { messageCount: messages.length, countScope: "returned_messages", elements: null,
          elementsReason: "DOM 元素计数不在 HTTP API 中", latestMessageTime: messages.at(-1)?.sendTime ?? null } },
      tail: text ? text.slice(-700) : null, tailReason: text ? null : "命中范围内没有短信" };
  }
  if (op === "buyer") {
    const buyer = (await r.buyerInfo([conv]))[0];
    return { status: buyer.levelSource === "no_buyer_info" ? "no_buyer_info" : "ok", buyer };
  }
  if (op === "tag-add" || op === "tag-remove") { await verifyWrite(req, r, conv, inquiry, deps); return changeTag(r, conv, req.tag, op === "tag-add"); }
  if (op === "messages") {
    const count = Number(req.count) || 20, all = []; let cursor = req.cursor || null, previous = null, nextCursor = null;
    for (let i = 0; i < (Number(req.maxPages) || 1); i++) {
      const pg = await r.messages(conv, count, cursor); all.push(...messageRows(pg)); nextCursor = Array.isArray(pg) ? null : pg.cursor ?? null;
      if (Array.isArray(pg) || !pg.more || !pg.cursor || String(pg.cursor) === String(previous ?? cursor)) break;
      previous = cursor; cursor = pg.cursor;
    }
    return { status: "ok", count: all.length, nextCursor, conversation: convBrief(conv), messages: all.map((m) => brief(m, !!req.withText)) };
  }
  if (req.kind === "template") {
    // a template goes out as the text message the web client sends after filling the box with it
    const verified = await verifyWrite(req, r, conv, inquiry, deps);
    if (!verified) {
      const { text, ...found } = await resolveTemplate(r, req.template);
      if (text == null) return found;
      return { ...(await sendAndConfirm(r, conv, { ...req, kind: "text", text }, deps)), template: found.template };
    }
    return { ...(await sendAndConfirm(r, conv, { ...req, kind: "text", text: verified.templateText }, deps)), template: verified.template };
  }
  const verified = await verifyWrite(req, r, conv, inquiry, deps);
  return sendAndConfirm(r, conv, verified?.productId ? { ...req, productId: verified.productId, product: undefined } : req, deps);
}

// -> exit code. 2 = login missing or expired (a redirect), 64 = bad argument, 1 = anything else.
export async function main(argv, stdin, { output = (s) => process.stdout.write(s + "\n"), client: makeClient = createClient, ...deps } = {}) {
  let client = null;
  try {
    const [op] = argv;
    const { cookies, request = {} } = JSON.parse(stdin || "{}");
    if (!Array.isArray(cookies) || !cookies.length) throw new CliError("未保存登录 cookie：alibaba-data login", 2);
    client = makeClient(cookies);
    output(JSON.stringify(await run(op, request, reader(client), { cookies, ...deps })));
    return 0;
  } catch (e) {
    const login = e.status >= 300 && e.status < 400 || e.httpStatus >= 300 && e.httpStatus < 400;
    const code = login ? 2 : e.code === 64 || e.code === 2 ? e.code : 1;
    // one line, no request data; transport errors name the endpoint and status only
    output(JSON.stringify({ status: typeof e.status === "string" ? e.status : "error", sentAttempted: e.sentAttempted === true,
      error: login ? "需要登录（cookie 已过期）：alibaba-data login" : String(e.message || e).replace(/\?.*$/s, "").slice(0, 200) }));
    return code;
  } finally {
    client?.close?.();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const chunks = [];
  for await (const chunk of process.stdin) chunks.push(chunk);
  process.exitCode = await main(process.argv.slice(2), Buffer.concat(chunks).toString("utf8"));
}
