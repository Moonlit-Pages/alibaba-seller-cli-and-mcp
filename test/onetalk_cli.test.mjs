//文件仅供测试使用 — 不用于运行 CLI。其中的ID、姓名和联系信息是检查操作的示例值，不是实际的卖家/客户数据。
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { brief, convBrief, main, mask, reader, run as engineRun, templateText, TYPES } from "../engine/onetalk_cli.mjs";
import { ONETALK, MESSAGE, HttpError, MtopError } from "../engine/onetalk_api.mjs";
import { ONETALK as COMMANDS, ACCIO_OPS, apiRequest, onetalkMain } from "../lib/onetalk.mjs";

const SELF = "1000000000001";
const COOKIES = [{ name: "fixture_session", value: "fixture-cookie-value", domain: ".alibaba.com", path: "/" }];

// Public write tests exercise the same preview -> bound-token -> write round trip as the CLI.
async function run(op, req, r, deps) {
  const writes = new Set(["send", "mark-read", "mark-unread", "tag-add", "tag-remove"]);
  if (writes.has(op) && !req.confirmToken) {
    const preview = await engineRun("preview", { ...req, account: req.account || "fixture",
      operation: req.operation || (op === "send" ? req.kind : op) }, r, deps);
    if (preview.status !== "dry_run") return preview;
    req = { ...req, account: req.account || "fixture", operation: req.operation || (op === "send" ? req.kind : op),
      confirmToken: preview.confirmToken, idempotencyKey: preview.idempotencyKey, resolvedCid: preview.cid };
  }
  return engineRun(op, req, r, deps);
}

// In-memory OneTalk + message center behind the requester's form(); records every call.
function fakeWorld() {
  const w = {
    convs: [
      { cid: "c1", chatToken: "chat-token-a", selfAliId: SELF, contactAliId: "4000000000001", contactAccountId: "5000000000001", unreadCount: 0, modifyTime: 1, chatType: 1, latestMessage: { messageType: 1 } },
      { cid: "c2", chatToken: "chat-token-b", selfAliId: SELF, contactAliId: "4000000000002", contactAccountId: "5000000000002", unreadCount: 1, modifyTime: 2, chatType: 1, contactName: "Fixture Buyer" },
    ],
    msgs: { "4000000000001": [{ messageId: "m0", messageType: 1, messageSendType: "receive", sendTime: 1, content: "hi, mail me at fixture@example.com or +1 555 010 0000" }] },
    inquiries: [{ id: "900000001", tradeId: "800000001", secTradeId: "sec-1", hasUnread: true, sender: { accountId: "5000000000002", name: "Fixture Buyer" } }],
    calls: [],
  };
  w.tagDefs = [{ tagId: "T1", tagName: "VIP", tagType: 2, tagColor: "#f00", status: 1 }, { tagId: "T2", tagName: "Sample sent", tagType: 2, tagColor: "#0f0", status: 1 },
    { tagId: "T9", tagName: "Auto reception", tagType: 9, tagColor: "#00f", status: 1 }];
  w.contactTags = { "4000000000001": [{ tagId: "T2", tagType: 2 }] };
  w.templates = [{ id: 7001, templateName: "Fixture Brand is a sample line", content: "Hello,<br>Fixture Brand price list &amp; samples are ready." },
    { id: 7002, templateName: "Welcome note", content: "Thanks for your message." }, { id: 7003, templateName: "Welcome back", content: "Good to hear from you again." }];
  w.client = {
    async mtop(api, data, opts = {}) {
      w.calls.push([api, data, opts]);
      if (api === "mtop.alibaba.icbu.tag.feature.query") return { code: "0", data: { protocolList: w.tagDefs } };
      if (api === "mtop.alibaba.icbu.contact.tag.batch.query") {
        const id = JSON.parse(data.targetIds)[0];
        return { code: "0", data: (w.contactTags[id] || []).map((t) => ({ ...t, aliId: id, tagTargetId: id, status: 1 })) };
      }
      if (api === "mtop.alibaba.icbu.tag.relation.save") { w.contactTags[data.targetId] = JSON.parse(data.tagRelReqList); return { code: "0", data: true }; }
      assert.equal(api, "mtop.alibaba.icbu.im.getUserInfoByParams");
      assert.equal(opts.v, "1.1");
      assert.equal(data.queryType, "get_buyer_member_info");
      assert.ok(JSON.parse(data.contactAliIds).length <= 20);
      return { object: JSON.parse(data.contactAliIds).map((aliId) => ({
        aliId, ...(aliId % 2 ? { userNewLevel: "L2" } : {}), countryCode: "US", joiningYears: 3, potentialScore: 7,
        name: "Fixture Buyer", email: "fixture@example.com", phone: "+1 555 010 0000", loginId: "fixture-login", chatToken: "fixture-token",
      })).reverse() };
    },
    async form(url, params, opts = {}) {
      w.calls.push([url.replace(ONETALK, "OT").replace(MESSAGE, "MC"), params, opts]);
      if (url.endsWith("/pageListRecentConversation.htm")) return { code: 200, data: { dataList: w.convs, hasMore: false } };
      if (url.endsWith("/listRecentMessage.htm")) return { code: 200, data: { messageList: (w.msgs[params.contactAliId] || []).slice(0, params.count) } };
      if (url.endsWith("/subjectList.htm")) return { code: 200, data: { list: w.inquiries.map((x) => [x]), pagination: { totalCount: w.inquiries.length } } };
      if (url.endsWith("/markRead.htm")) {
        for (const x of w.inquiries) if (x.secTradeId === params.data[0].secTradeId) x.hasUnread = params.readStatus === "unread";
        return { code: 200, data: "ALL_SUCCESS" };
      }
      if (url.endsWith("/template/index.htm")) {
        const { cmd, params: p } = JSON.parse(opts.extra.json);
        if (cmd === "list") return { code: 200, data: { list: w.templates.map(({ content, ...t }) => ({ ...t, content: "" })) } };
        if (cmd === "find") return { code: 200, data: { list: w.templates.filter((t) => t.id === p.id) } };
      }
      throw new Error("unexpected " + url);
    },
  };
  // send module stand-in: the message shows up in the conversation like the real one
  let n = 0;
  const post = (type, extra = {}) => (cookies, { target }) => {
    assert.deepEqual(cookies, COOKIES);
    assert.equal(target.senderAliId, SELF);
    const m = { messageId: "s" + ++n, messageType: type, messageSendType: "send", sendTime: 10 + n, ...extra };
    if (w.dropSends) return { messageId: m.messageId };
    (w.msgs[target.recipientAliId] ||= []).unshift(m);
    w.sent.push([type, target]);
    return { messageId: m.messageId, messageType: type };
  };
  w.sent = [];
  w.send = {
    sendText: (c, a) => post(TYPES.text, { content: a.text })(c, a),
    sendNameCard: post(TYPES.card),
    sendProductCard: (c, a) => post(TYPES.product, { content: JSON.stringify({ cardType: 2000, ids: a.productId }) })(c, a),
    uploadFile: async (c, a) => { w.uploaded = { name: path.basename(a.path), contentType: a.contentType, size: a.bytes.byteLength }; return { fileCardUrl: "https://example.invalid/card", redirectFileUrl: "https://example.invalid/f" }; },
    sendImage: post(TYPES.image),
    sendFile: post(TYPES.file),
  };
  w.deps = { cookies: COOKIES, send: w.send, sleep: async () => {} };
  w.r = reader(w.client, { now: () => 1789000000000 });
  return w;
}

test("send-card by buyer ali id posts a type 57 card and confirms it in the read-back", async () => {
  const w = fakeWorld();
  const res = await run("send", { buyerAliId: "4000000000001", kind: "card" }, w.r, w.deps);
  assert.equal(res.status, "ok");
  assert.deepEqual(res.readback, { messageType: 57, seen: true });
  assert.deepEqual(w.sent.map(([t, tg]) => [t, tg.conversationId, tg.recipientAliId, tg.chatToken]), [[57, "c1", "4000000000001", "chat-token-a"]]);
});

test("every opposite write pair from the command registry rejects the other operation's token", async () => {
  const w = fakeWorld();
  const actions = new Set(Object.values(COMMANDS).filter((x) => x.write).map((x) => x.action));
  const pairs = [...actions].flatMap((action) => {
    const opposite = action.endsWith("-add") ? action.replace(/-add$/, "-remove") :
      action.endsWith("-read") ? action.replace(/-read$/, "-unread") : null;
    return opposite && actions.has(opposite) ? [[action, opposite]] : [];
  });
  assert.deepEqual(pairs, [["mark-read", "mark-unread"], ["tag-add", "tag-remove"]]);
  for (const [a, b] of pairs) {
    const req = a.startsWith("tag-") ? { buyerAliId: w.convs[0].contactAliId, tag: "VIP" } : { inquiryId: "900000001" };
    const pa = await run("preview", { ...req, account: "fixture", operation: a }, w.r, w.deps);
    const pb = await run("preview", { ...req, account: "fixture", operation: b }, w.r, w.deps);
    assert.equal(pa.kind, a); assert.equal(pb.kind, b);
    assert.notEqual(pa.confirmToken, pb.confirmToken);
    assert.notEqual(pa.idempotencyKey, pb.idempotencyKey);
    await assert.rejects(engineRun(b, { ...req, account: "fixture", operation: a, confirmToken: pa.confirmToken,
      idempotencyKey: pa.idempotencyKey, resolvedCid: pa.cid }, w.r, w.deps), /令牌/);
  }
});

test("engine rejects a changed resolved conversation before any send", async () => {
  const w = fakeWorld();
  const req = { buyerAliId: w.convs[0].contactAliId, account: "fixture", operation: "card", kind: "card", strictInquiry: true };
  const preview = await run("preview", req, w.r, w.deps);
  w.convs[0].cid = "changed-cid";
  await assert.rejects(run("send", { ...req, confirmToken: preview.confirmToken, idempotencyKey: preview.idempotencyKey,
    resolvedCid: preview.cid }, w.r, w.deps), /令牌|对象/);
  assert.equal(w.sent.length, 0);
});

test("product search result and template body are re-bound by engine token verification", async () => {
  const w = fakeWorld(); let product = "11000000000001";
  w.send.searchProducts = async () => ({ products: [{ id: product }], count: 1 });
  const productReq = { buyerAliId: w.convs[0].contactAliId, account: "fixture", operation: "product", kind: "product", product: "Tea", strictInquiry: true };
  const pp = await run("preview", productReq, w.r, w.deps);
  assert.equal(pp.productId, product);
  product = "11000000000002";
  await assert.rejects(run("send", { ...productReq, confirmToken: pp.confirmToken, idempotencyKey: pp.idempotencyKey, resolvedCid: pp.cid }, w.r, w.deps), /令牌/);
  assert.equal(w.sent.length, 0);

  const templateReq = { buyerAliId: w.convs[0].contactAliId, account: "fixture", operation: "template", kind: "template", template: "Fixture Brand", strictInquiry: true };
  const tp = await run("preview", templateReq, w.r, w.deps);
  assert.equal(tp.templateBodySha256.length, 64);
  w.templates[0].content = "Changed body";
  await assert.rejects(run("send", { ...templateReq, confirmToken: tp.confirmToken, idempotencyKey: tp.idempotencyKey, resolvedCid: tp.cid }, w.r, w.deps), /令牌/);
  assert.equal(w.sent.length, 0);
});

test("text and product are each confirmed by their own message in the read-back", async () => {
  const w = fakeWorld();
  const t = await run("send", { buyerAliId: "4000000000001", kind: "text", text: "Thanks for your message." }, w.r, w.deps);
  assert.equal(t.status, "ok");
  assert.equal(t.readback.textSeen, true);
  assert.ok(!JSON.stringify(t).includes("Thanks for your message"));
  const p = await run("send", { buyerAliId: "4000000000001", kind: "product", productId: "11000000000001" }, w.r, w.deps);
  assert.equal(p.status, "ok");
  assert.equal(p.readback.productSeen, true);
});

test("reply keeps its preview operation when the message kind is text", async () => {
  const w = fakeWorld();
  const req = { buyerAliId: "4000000000001", operation: "reply", kind: "text", text: "Thank you." };
  const preview = await engineRun("preview", { ...req, account: "fixture" }, w.r, w.deps);
  assert.equal(preview.kind, "reply");
  const res = await run("send", req, w.r, w.deps);
  assert.equal(res.status, "ok");
  assert.equal(res.readback.textSeen, true);
});

test("a send the conversation does not show is sent_not_confirmed", async () => {
  const w = fakeWorld();
  w.dropSends = true;
  const res = await run("send", { buyerAliId: "4000000000001", kind: "card" }, w.r, w.deps);
  assert.equal(res.status, "sent_not_confirmed");
  assert.equal(res.sentMessage, true);
  assert.equal(res.readback.seen, false);
});

test("read-back exceptions after transport return sent_not_confirmed with sentAttempted", async () => {
  const w = fakeWorld();
  const messages = w.r.messages.bind(w.r); let calls = 0;
  w.r.messages = async (...args) => { if (++calls > 1) throw new Error("fixture readback failure"); return messages(...args); };
  const res = await run("send", { buyerAliId: "4000000000001", kind: "card" }, w.r, w.deps);
  assert.equal(res.status, "sent_not_confirmed");
  assert.equal(res.sentAttempted, true);
  assert.equal(res.readback.error, "readback_failed");
});

test("file: a PDF goes out as a file card (53), an image as an image message (60)", async () => {
  const w = fakeWorld();
  const dir = mkdtempSync(path.join(tmpdir(), "asc-otc-"));
  for (const f of ["catalog.pdf", "photo.jpg"]) writeFileSync(path.join(dir, f), "fixture bytes");
  const pdf = await run("send", { buyerAliId: "4000000000001", kind: "file", path: path.join(dir, "catalog.pdf") }, w.r, w.deps);
  assert.equal(pdf.status, "ok");
  assert.equal(pdf.readback.messageType, 53);
  assert.deepEqual(w.uploaded, { name: "catalog.pdf", contentType: "application/pdf", size: 13 });
  const jpg = await run("send", { buyerAliId: "4000000000001", kind: "file", path: path.join(dir, "photo.jpg") }, w.r, w.deps);
  assert.equal(jpg.readback.messageType, 60);
  assert.equal(w.uploaded.contentType, "image/jpeg");
});

test("inquiry id resolves the conversation through the sender's account id (= contactAccountId)", async () => {
  const w = fakeWorld();
  const res = await run("messages", { inquiryId: "900000001" }, w.r, w.deps);
  assert.equal(res.status, "ok");
  assert.equal(res.conversation.buyerAliId, "4000000000002");
  const mc = w.calls.find(([u]) => u.endsWith("subjectList.htm"));
  assert.ok(mc[2].extra.postId, "message center posts carry a postId");
});

test("unknown inquiry and unknown buyer are reported, nothing is sent", async () => {
  const w = fakeWorld();
  assert.equal((await run("send", { inquiryId: "1", kind: "card" }, w.r, w.deps)).status, "inquiry_not_found");
  assert.equal((await run("send", { buyerAliId: "4999999999999", kind: "card" }, w.r, w.deps)).status, "conversation_not_found");
  assert.deepEqual(w.sent, []);
  await assert.rejects(run("send", { kind: "card" }, w.r, w.deps), (e) => e.code === 64);
  await assert.rejects(run("mark-read", { buyerAliId: "4000000000001" }, w.r, w.deps), (e) => e.code === 64);
});

test("mark-read / mark-unread flip the inquiry's unread flag and read its row back", async () => {
  const w = fakeWorld();
  const a = await run("mark-read", { inquiryId: "900000001" }, w.r, w.deps);
  assert.deepEqual(a, { status: "ok", sentAttempted: true, readback: { hasUnreadBefore: true, hasUnreadAfter: false } });
  const b = await run("mark-unread", { tradeId: "800000001" }, w.r, w.deps);
  assert.deepEqual(b, { status: "ok", sentAttempted: true, readback: { hasUnreadBefore: false, hasUnreadAfter: true } });
  // already unread: no call (the endpoint answers 400 to a no-op), same answer
  const n = w.calls.filter(([u]) => u.endsWith("markRead.htm")).length;
  const c = await run("mark-unread", { inquiryId: "900000001" }, w.r, w.deps);
  assert.deepEqual(c, { status: "ok", sentAttempted: false, unchanged: true, readback: { hasUnreadBefore: true, hasUnreadAfter: true } });
  assert.equal(w.calls.filter(([u]) => u.endsWith("markRead.htm")).length, n);
  const mark = w.calls.find(([u]) => u.endsWith("markRead.htm"));
  assert.deepEqual(mark[1], { readStatus: "read", data: [{ secTradeId: "sec-1" }], listMode: "REC_AGGREGATED" });
});

test("conversation list and messages carry no names, tokens or contact details", async () => {
  const w = fakeWorld();
  const list = await run("conversations", { count: 5 }, w.r, w.deps);
  assert.equal(list.count, 2);
  assert.deepEqual(Object.keys(list.conversations[0]).sort(), ["buyerAliId", "chatType", "lastSendType", "lastTime", "lastType", "level", "levelSource", "modifyTime", "unread"]);
  assert.equal(list.conversations[0].levelSource, "userNewLevel");
  assert.equal(list.conversations[1].levelSource, "no_level_field");
  for (const v of ["Fixture Buyer", "chat-token", "c1"]) assert.ok(!JSON.stringify(list).includes(v), v);
  const ms = await run("messages", { buyerAliId: "4000000000001", withText: true }, w.r, w.deps);
  assert.equal(ms.messages[0].text, "hi, mail me at [email] or [phone]");
  assert.equal(brief({ messageType: 1, content: "x" }).text, undefined);
  assert.equal(mask("a.b@c.io"), "[email]");
  assert.equal(convBrief({ contactAliId: 7 }).buyerAliId, "7");
});

test("main: one JSON line; a login redirect is exit 2; the cookie never reaches the output", async () => {
  const w = fakeWorld();
  let out = [];
  const code = await main(["conversations"], JSON.stringify({ cookies: COOKIES, request: { count: 2 } }), { output: (s) => out.push(s), client: () => w.client });
  assert.equal(code, 0);
  assert.equal(out.length, 1);
  assert.equal(JSON.parse(out[0]).status, "ok");
  out = [];
  const redirect = { form: async () => { const e = new Error("https://onetalk.alibaba.com/x?token=fixture-cookie-value: HTTP 302"); e.status = 302; throw e; } };
  assert.equal(await main(["conversations"], JSON.stringify({ cookies: COOKIES }), { output: (s) => out.push(s), client: () => redirect }), 2);
  assert.match(JSON.parse(out[0]).error, /alibaba-data login/);
  assert.ok(!out.join("").includes("fixture-cookie-value"));
  out = [];
  assert.equal(await main(["conversations"], "{}", { output: (s) => out.push(s), client: () => w.client }), 2);
  assert.equal(await main(["bogus"], JSON.stringify({ cookies: COOKIES }), { output: (s) => out.push(s), client: () => w.client }), 64);
});

test("buyer uses all existing target forms and returns only non-identifying fields", async () => {
  const w = fakeWorld();
  const first = await run("buyer", { buyerAliId: w.convs[0].contactAliId }, w.r);
  assert.deepEqual(first, { status: "ok", buyer: { buyerAliId: w.convs[0].contactAliId, level: "L2", levelSource: "userNewLevel", countryCode: "US", joiningYears: 3, potentialScore: 7 } });
  for (const req of [{ inquiryId: "900000001" }, { tradeId: "800000001" }]) {
    const result = await run("buyer", req, w.r);
    assert.deepEqual(result.buyer, { ...first.buyer, buyerAliId: w.convs[1].contactAliId, level: null, levelSource: "no_level_field" });
  }
  const conversationId = await run("buyer", { inquiryId: "c2" }, w.r);
  assert.deepEqual(conversationId.buyer, { ...first.buyer, buyerAliId: w.convs[1].contactAliId, level: null, levelSource: "no_level_field" });
  assert.equal((await run("buyer", { inquiryId: "missing" }, w.r)).status, "inquiry_not_found");
  assert.equal((await run("buyer", { buyerAliId: "missing" }, w.r)).status, "conversation_not_found");
  await assert.rejects(run("buyer", {}, w.r), (e) => e.code === 64);
  assert.ok(!w.calls.some(([url]) => /markRead|listRecentMessage|sendMessage/.test(url)));
  assert.deepEqual(w.sent, []);
});

test("conversations batches buyer lookup in twenties and maps unordered responses by id", async () => {
  const w = fakeWorld();
  w.convs = Array.from({ length: 41 }, (_, i) => ({ ...w.convs[0], contactAliId: String(4000000000001 + i), chatToken: `fixture-token-${i}` }));
  const result = await run("conversations", { count: 41, cursor: 123 }, w.r);
  assert.equal(result.count, 41);
  assert.deepEqual(result.conversations.map((c) => c.level), w.convs.map((_, i) => i % 2 ? null : "L2"));
  const calls = w.calls.filter(([api]) => api.startsWith("mtop."));
  assert.deepEqual(calls.map(([, params]) => JSON.parse(params.contactAliIds).length), [20, 20, 1]);
  assert.deepEqual(calls.map(([, params]) => params.chatTokens.split(",")), [w.convs.slice(0, 20), w.convs.slice(20, 40), w.convs.slice(40)].map((part) => part.map((c) => c.chatToken)));
  assert.equal(w.calls[0][1].limitTimeStamp, 123);
  w.convs = [];
  w.calls = [];
  assert.deepEqual(await run("conversations", {}, w.r), { status: "ok", count: 0, hasMore: false, nextCursor: null, conversations: [] });
  assert.equal(w.calls.length, 1);
});

test("buyer lookup failures stay errors, while missing records are reported", async () => {
  for (const op of ["conversations", "buyer"]) {
    const w = fakeWorld();
    const req = { buyerAliId: w.convs[0].contactAliId };
    for (const error of [new HttpError("https://fixture.invalid/buyer", 503), new MtopError("fixture.buyer", ["FAIL_FIXTURE"])]) {
      w.client.mtop = async () => { throw error; };
      await assert.rejects(run(op, req, w.r), (e) => e === error);
      const output = [];
      assert.equal(await main([op], JSON.stringify({ cookies: COOKIES, request: req }), { client: () => w.client, output: (line) => output.push(JSON.parse(line)) }), 1);
      assert.equal(output[0].status, "error");
    }
    w.client.mtop = async () => ({ object: [] });
    const output = [];
    assert.equal(await main([op], JSON.stringify({ cookies: COOKIES, request: req }), { client: () => w.client, output: (line) => output.push(JSON.parse(line)) }), 0);
    const result = output[0];
    assert.equal(result.status, op === "conversations" ? "ok" : "no_buyer_info");
    const buyers = op === "conversations" ? result.conversations : [result.buyer];
    assert.ok(buyers.length > 0);
    for (const buyer of buyers) {
      assert.equal(buyer.level, null);
      assert.equal(buyer.levelSource, "no_buyer_info");
    }
    w.client.mtop = async () => ({});
    await assert.rejects(run(op, req, w.r), /NO_OBJECT_ARRAY/);
  }
});

test("missing one buyer row preserves the other rows and group chats skip lookup", async () => {
  const w = fakeWorld();
  w.client.mtop = async (...args) => {
    const ids = JSON.parse(args[1].contactAliIds);
    return { object: ids.filter((id) => String(id) !== w.convs[0].contactAliId).map((aliId) => ({ aliId, userNewLevel: "L3" })) };
  };
  const result = await run("conversations", {}, w.r);
  assert.equal(result.conversations[0].level, null);
  assert.equal(result.conversations[0].levelSource, "no_buyer_info");
  assert.equal(result.conversations[1].level, "L3");
  assert.equal(result.conversations[1].levelSource, "userNewLevel");
  w.convs[0].chatType = 2;
  w.client.mtop = async (...args) => {
    w.calls.push(args);
    return { object: JSON.parse(args[1].contactAliIds).map((aliId) => ({ aliId, userNewLevel: "L4" })) };
  };
  w.calls = [];
  const group = await run("buyer", { buyerAliId: w.convs[0].contactAliId }, w.r);
  assert.deepEqual(group, { status: "ok", buyer: { buyerAliId: w.convs[0].contactAliId, level: null, levelSource: "not_one_to_one" } });
  assert.equal(w.calls.filter(([api]) => api.startsWith("mtop.")).length, 0);
  w.calls = [];
  const mixed = await run("conversations", {}, w.r);
  assert.deepEqual(mixed.conversations.map((c) => [c.level, c.levelSource]), [[null, "not_one_to_one"], ["L4", "userNewLevel"]]);
  const mixedLookup = w.calls.find(([api]) => api.startsWith("mtop."));
  assert.deepEqual(JSON.parse(mixedLookup[1].contactAliIds), [Number(w.convs[1].contactAliId)]);
  w.convs[1].chatType = 2;
  w.calls = [];
  const allGroups = await run("conversations", {}, w.r);
  assert.deepEqual(allGroups.conversations.map((c) => [c.level, c.levelSource]), [[null, "not_one_to_one"], [null, "not_one_to_one"]]);
  assert.equal(w.calls.filter(([api]) => api.startsWith("mtop.")).length, 0);
});

test("send-product revalidates the sole search result and confirms its resolved id", async () => {
  const w = fakeWorld();
  const queries = [];
  w.send.searchProducts = async (cookies, args) => {
    assert.deepEqual(cookies, COOKIES);
    queries.push(args);
    return { products: [{ id: "11000000000001" }], count: "1" };
  };
  const req = { buyerAliId: w.convs[0].contactAliId, kind: "product", product: " Fixture Tea " };
  const result = await run("send", req, w.r, w.deps);
  assert.equal(result.status, "ok");
  assert.equal(result.readback.productSeen, true);
  assert.deepEqual(queries, [{ query: "Fixture Tea" }, { query: "Fixture Tea" }]);
  assert.equal(w.sent.length, 1);
  assert.equal(req.productId, undefined);
  assert.equal(req.productIdResolved, undefined);
  const explicit = await run("send", { ...req, productId: "11000000000002" }, w.r, w.deps);
  assert.equal(explicit.readback.productSeen, true);
  assert.equal(queries.length, 2, "explicit product id does not search");
});

test("send-product refuses zero, multiple, paginated and invalid results without sending", async () => {
  for (const [products, count] of [[[], 0], [[{ id: "11000000000001" }, { id: "11000000000002" }], 2], [[{ id: "11000000000001" }], 20]]) {
    const w = fakeWorld();
    w.send.searchProducts = async () => ({ products, count });
    await assert.rejects(run("send", { buyerAliId: w.convs[0].contactAliId, kind: "product", product: "Fixture" }, w.r, w.deps), (e) => e.code === 64 && e.message.includes("产品搜索结果") && e.message.includes(String(count)));
    assert.deepEqual(w.sent, []);
  }
  {
    const w = fakeWorld();
    const queries = [];
    w.send.searchProducts = async (cookies, args) => {
      queries.push(args);
      return args.query ? { products: [], count: 0 } : { products: [{ id: "11000000000001", subject: "Fixture Mug" }], count: 1 };
    };
    await assert.rejects(run("send", { buyerAliId: w.convs[0].contactAliId, kind: "product", product: "Other Brand" }, w.r, w.deps),
      (e) => e.code === 64 && e.status === "product_not_found" && e.message.includes('"Other Brand"'));
    assert.deepEqual(queries, [{ query: "Other Brand" }], "empty results stop without a second product lookup");
    w.send.searchProducts = async () => ({ products: [{ id: "11000000000001", subject: "Fixture Mug" }, { id: "11000000000002", subject: "Fixture Cup" }], count: 2 });
    await assert.rejects(run("send", { buyerAliId: w.convs[0].contactAliId, kind: "product", product: "Fixture" }, w.r, w.deps),
      (e) => e.code === 64 && e.message.includes("11000000000001 Fixture Mug | 11000000000002 Fixture Cup"));
    assert.deepEqual(w.sent, []);
  }
  const w = fakeWorld();
  const req = { buyerAliId: w.convs[0].contactAliId, kind: "product", product: "Fixture" };
  w.send.searchProducts = async () => ({ products: [{}], count: 1 });
  await assert.rejects(run("send", req, w.r, w.deps), (e) => e.code === 64);
  w.send.searchProducts = async () => { throw new Error("fixture search failure"); };
  await assert.rejects(run("send", req, w.r, w.deps), /fixture search failure/);
  await assert.rejects(run("send", { ...req, product: "   " }, w.r, w.deps), (e) => e.code === 64);
  assert.deepEqual(w.sent, []);
});

test("public buyer CLI treats missing info as success without hiding engine errors", () => {
  for (const [status, engineExit, expected] of [["no_buyer_info", 0, 0], ["no_buyer_info", 1, 1], ["error", 1, 1], ["error", 2, 2]]) {
    const output = [];
    const code = onetalkMain(COMMANDS.buyer, { "buyer-ali-id": "4000000000001" }, {
      account: { name: "fixture" }, configPath: "/fixture/accounts.json", log: (line) => output.push(JSON.parse(line)),
      spawn: (cmd, args, opts) => {
        if (args.some((arg) => String(arg).endsWith("cookie_store.py"))) return { status: 0, stdout: JSON.stringify(COOKIES) };
        assert.equal(args.at(-1), "buyer");
        assert.deepEqual(JSON.parse(opts.input).request, { buyerAliId: "4000000000001" });
        return { status: engineExit, stdout: JSON.stringify({ status }) };
      },
    });
    assert.equal(code, expected);
    assert.deepEqual(output, [{ status }]);
  }
});

test("buyer and product search use the existing public API command wiring", () => {
  assert.equal(COMMANDS.buyer.write, false);
  assert.equal(COMMANDS.buyer.conversation, true);
  assert.deepEqual(apiRequest(COMMANDS.buyer, { "trade-id": "800000001" }), { tradeId: "800000001" });
  const opt = { "buyer-ali-id": "4000000000001", product: "Fixture Tea", "dry-run": true };
  assert.deepEqual(apiRequest(COMMANDS["send-product"], opt), { operation: "product", buyerAliId: "4000000000001", kind: "product", product: "Fixture Tea" });
  const log = [];
  const code = onetalkMain(COMMANDS["send-product"], opt, { account: { name: "fixture" }, log: (line) => log.push(line), spawn: (cmd, args) =>
    args.some((a) => String(a).endsWith("cookie_store.py")) ? { status: 0, stdout: JSON.stringify(COOKIES) } :
      { status: 0, stdout: JSON.stringify({ status: "dry_run", product: "Fixture Tea", confirmToken: "fixture-token" }) } });
  assert.equal(code, 0);
  assert.equal(JSON.parse(log[0]).product, "Fixture Tea");
});

test("tags: the account's tags; tag add/remove save the contact's whole manual set and keep the other tags", async () => {
  const w = fakeWorld();
  const list = await run("tags", {}, w.r, w.deps);
  assert.deepEqual(list.tags.map((t) => [t.name, t.manual]), [["VIP", true], ["Sample sent", true], ["Auto reception", false]]);
  const add = await run("tag-add", { buyerAliId: "4000000000001", tag: "VIP" }, w.r, w.deps);
  assert.equal(add.status, "ok");
  assert.deepEqual(add.readback, { tagged: true, otherTagsKept: true, countBefore: 1, countAfter: 2 });
  const save = w.calls.find(([api]) => api === "mtop.alibaba.icbu.tag.relation.save");
  assert.deepEqual(save[1], { tagObjType: 1, targetId: "4000000000001", tagTypeList: "[1,2]", tagRelReqList: JSON.stringify([{ tagId: "T2", tagType: 2 }, { tagId: "T1", tagType: 2 }]), userRole: "seller" });
  assert.equal(save[2].v, "1.1");
  const again = await run("tag-add", { buyerAliId: "4000000000001", tag: "VIP" }, w.r, w.deps);
  assert.equal(again.unchanged, true);
  const rm = await run("tag-remove", { buyerAliId: "4000000000001", tag: "VIP" }, w.r, w.deps);
  assert.deepEqual([rm.status, rm.readback.tagged, rm.readback.otherTagsKept], ["ok", false, true]);
  assert.deepEqual(w.contactTags["4000000000001"], [{ tagId: "T2", tagType: 2 }]);
  // system tags are not set by hand; unknown names are reported
  assert.equal((await run("tag-add", { buyerAliId: "4000000000001", tag: "Auto reception" }, w.r, w.deps)).status, "tag_not_found");
  assert.equal((await run("tag-add", { buyerAliId: "4000000000001", tag: "Nope" }, w.r, w.deps)).status, "tag_not_found");
  await assert.rejects(run("tag-add", { buyerAliId: "4000000000001" }, w.r, w.deps), (e) => e.code === 64);
});

test("templates: list over the template API; send finds the one matching body and sends it as text with read-back", async () => {
  const w = fakeWorld();
  const list = await run("templates", {}, w.r, w.deps);
  assert.deepEqual(list, { status: "ok", count: 3, templates: [{ id: "7001", name: "Fixture Brand is a sample line" }, { id: "7002", name: "Welcome note" }, { id: "7003", name: "Welcome back" }] });
  const tplCall = w.calls.find(([u]) => u === "MC/template/index.htm");
  assert.deepEqual(JSON.parse(tplCall[2].extra.json), { params: {}, cmd: "list" });
  // dry-run lookup: read-only, the body length but not the body
  const find = await run("template-find", { template: "fixture brand" }, w.r, w.deps);
  assert.deepEqual(find, { status: "ok", template: "Fixture Brand is a sample line", id: "7001", textLength: "Hello,\nFixture Brand price list & samples are ready.".length });
  assert.equal(w.sent.length, 0);
  const sent = await run("send", { buyerAliId: "4000000000001", kind: "template", template: "Fixture Brand" }, w.r, w.deps);
  assert.equal(sent.status, "ok");
  assert.equal(sent.template, "Fixture Brand is a sample line");
  assert.equal(sent.readback.textSeen, true);
  assert.equal(w.sent.length, 1);
  assert.equal(w.msgs["4000000000001"][0].content, "Hello,\nFixture Brand price list & samples are ready.");
  // no match -> template_not_found; two matches -> refused; nothing sent either way
  assert.equal((await run("send", { buyerAliId: "4000000000001", kind: "template", template: "Nope" }, w.r, w.deps)).status, "template_not_found");
  await assert.rejects(run("send", { buyerAliId: "4000000000001", kind: "template", template: "Welcome" }, w.r, w.deps), (e) => e.code === 64 && e.message.includes("Welcome note | Welcome back"));
  await assert.rejects(run("template-find", { template: " " }, w.r, w.deps), (e) => e.code === 64);
  assert.equal(w.sent.length, 1);
});

test("templateText turns the stored HTML into the send box text", () => {
  assert.equal(templateText("Hi&nbsp;there<br/>Line two↵<b>bold</b> &#39;q&#39; &lt;3"), "Hi there\nLine two\nbold 'q' <3");
});

test("tag save that the read-back does not show is sent_not_confirmed", async () => {
  const w = fakeWorld();
  const real = w.client.mtop;
  w.client.mtop = async (api, data, opts) => (api === "mtop.alibaba.icbu.tag.relation.save" ? { code: "0", data: true } : real(api, data, opts));
  const res = await run("tag-add", { buyerAliId: "4000000000001", tag: "VIP" }, w.r, w.deps);
  assert.equal(res.status, "sent_not_confirmed");
  assert.equal(res.readback.tagged, false);
});

test("--transport accio: conversations|messages|buyer go to the Accio gateway engine; sends and inquiry ids refused with 64", () => {
  const base = { account: { name: "fixture" }, configPath: "/fixture/accounts.json" };
  for (const op of ACCIO_OPS) {
    const output = [];
    const opt = { transport: "accio", ...(op === "conversations" ? { count: "20" } : { "buyer-ali-id": "4000000000001" }) };
    const code = onetalkMain(COMMANDS[op], opt, { ...base, log: (line) => output.push(JSON.parse(line)),
      spawn: (cmd, args, opts) => {
        assert(!args.some((a) => String(a).endsWith("cookie_store.py")), "accio never loads cookies");
        assert.deepEqual(args.slice(-3).map((a) => path.basename(String(a))), ["accio_gateway.py", "inquiry", op]);
        assert.deepEqual(JSON.parse(opts.input).request, apiRequest(COMMANDS[op], opt));
        return { status: 0, stdout: JSON.stringify({ status: "ok" }) };
      } });
    assert.equal(code, 0, op);
    assert.deepEqual(output, [{ status: "ok" }]);
  }
  const refused = [["reply", { text: "fixture", "buyer-ali-id": "4000000000001" }], ["mark-read", { "inquiry-id": "900000001" }],
    ["messages", { "inquiry-id": "900000001" }], ["messages", { "buyer-ali-id": "4000000000001", "with-text": true }], ["tags list", {}]];
  for (const [cmd, opt] of refused) {
    const errs = [];
    const code = onetalkMain(COMMANDS[cmd], { ...opt, transport: "accio" }, { ...base, log: () => assert.fail("no output"),
      err: (m) => errs.push(m), spawn: () => assert.fail("nothing spawned") });
    assert.equal(code, 64, cmd);
    assert.match(errs[0], /^--transport accio 不工作/);
  }
});

test("inspect uses API history and customer panel, masks contacts, and never sends or marks read", async () => {
  const conv = { contactAliId: '4000000000001' };
  const calls = [];
  const r = {
    find: async () => conv,
    inquiryFor: async () => { calls.push('inquiry'); return { tradeId: '800000001' }; },
    products: async () => { calls.push('products'); return { products: [{ id: '900000001', title: 'Fixture Tea' }], reason: null }; },
    messages: async () => { calls.push('messages'); return [
      { messageType: 1, sendTime: 20, content: 'email fixture@example.test +1 555 010 0000' },
      { messageType: 1, sendTime: 10, content: 'older' }]; },
  };
  const result = await run('inspect', { buyerAliId: conv.contactAliId }, r);
  assert.deepEqual(calls, ['inquiry', 'products', 'messages']);
  assert.equal(result.found.products.length, 1);
  assert.equal(result.found.chat.messageCount, 2);
  assert.equal(result.found.chat.latestMessageTime, 20);
  assert.equal(result.found.chat.elements, null);
  assert.equal(result.tail, 'older\nemail [email] [phone]');
  assert.equal(result.asideCalls, 0);
  r.products = async () => ({ products: null, reason: 'missing history' });
  assert.equal((await run('inspect', { buyerAliId: conv.contactAliId }, r)).found.products, null);
});

test('inspect inquiry matching is exact, bounded and preserves not-found results', async () => {
  const w = fakeWorld(), r = reader(w.client);
  const inquiry = await r.inquiryFor(w.convs[1]);
  assert.equal(inquiry.id, '900000001');
  assert.equal(await r.inquiryFor({ contactAccountId: 'missing' }, 1), null);
  assert.deepEqual(await run('inspect', { inquiryId: 'not-present' }, r), { status: 'inquiry_not_found' });
  assert.deepEqual(await run('inspect', { buyerAliId: 'not-present' }, r), { status: 'conversation_not_found' });
});

test('draft dispatch masks generated contacts and never enters send', async () => {
  const calls = [];
  const r = {
    find: async () => ({ contactAliId: '4000000000001' }),
    inquiryFor: async () => ({ tradeId: '800000001' }),
    messages: async () => [],
    draft: async (...args) => { calls.push(args[3]); return { status: 'ok', sent: false, draft: 'fixture@example.test +1 555 010 0000' }; },
  };
  const out = await run('draft', { buyerAliId: '4000000000001', draftKind: 'summary' }, r);
  assert.equal(out.draft, '[email] [phone]');
  assert.deepEqual(calls, ['summary']);
  assert.equal(out.sent, false);
  await assert.rejects(run('draft', { buyerAliId: '4000000000001', draftKind: 'enhance' }, r), /draft-kind/);
});

test("inquiries all fails closed when pagination cannot reach totalCount", async () => {
  const r = { inquiries: async () => ({ items: [{ id: "fixture-inquiry", replyStatus: 0 }], total: 3 }) };
  await assert.rejects(run("inquiries", { all: true, maxPages: 2 }, r), /完整性失败/);
});

test("messages cursor stops when the server repeats the cursor", async () => {
  let calls = 0;
  const conv = { cid: "fixture-cid", contactAliId: "4000000000001", contactAccountId: "5000000000001" };
  const r = { find: async () => conv, inquiryFor: async () => null,
    messages: async () => { calls++; return { rows: [], cursor: 123, more: true }; } };
  const out = await run("messages", { buyerAliId: "4000000000001", maxPages: 20 }, r);
  assert.equal(out.status, "ok");
  assert.equal(calls, 2);
});
