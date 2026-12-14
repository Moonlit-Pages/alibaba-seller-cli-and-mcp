//文件仅供测试使用 — 不用于运行 CLI。 ID、金额和点击次数是检查操作的示例值，不是实际的卖家或客户数据。
process.env.ALIBABA_SELLER_PYTHON = "python3"; // same launcher name on every OS in these offline tests
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, mkdirSync, readFileSync, rmSync, utimesSync, writeFileSync } from "node:fs";
import { spawn as spawnChild } from "node:child_process";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { ONETALK, apiRequest, apiPlan, runApi, Refused, logSend } from "../lib/onetalk.mjs";
import { alreadySent, appendSend, readSends, reserveSend, sendLogPath, flowAlreadySent, unblockSend } from "../lib/sendlog.mjs";
import { whyNot, fill, runFlowOn, loadFlows } from "../lib/flow.mjs";
import { main } from "../lib/cli.mjs";

const PRIVATE = "private-fixture-reply-text";

// --- API commands (engine/onetalk_cli.mjs): saved cookies + request on stdin, one JSON line back ---
const API = "onetalk_cli.mjs";
const STORE = "cookie_store.py";
const FAKE_COOKIES = [{ name: "fixture_session", value: "fixture-cookie-value", domain: ".alibaba.com", path: "/" }];
const isApi = (args) => (args || []).some((a) => String(a).endsWith(API));
const apiOp = (args) => args[args.findIndex((a) => String(a).endsWith(API)) + 1];
const reqOf = (o) => JSON.parse(o.input).request;
// The cookie store answers a fake cookie list; every other spawn goes to `spawn`.
const withStore = (spawn) => (c, a, o) => (a || []).some((x) => String(x).endsWith(STORE))
  ? { status: 0, stdout: JSON.stringify(FAKE_COOKIES) + "\n" } : spawn(c, a, o);

test("API: each send command maps to one request kind; reply text and file path ride on stdin, never in args", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "asc-ot-"));
  const f = path.join(dir, "t.txt");
  writeFileSync(f, PRIVATE);
  assert.deepEqual(apiRequest(ONETALK.reply, { "text-file": f, "inquiry-id": "5" }), { operation: "reply", inquiryId: "5", kind: "text", text: PRIVATE });
  assert.deepEqual(apiRequest(ONETALK["send-card"], { "buyer-ali-id": "4000000000001" }), { operation: "card", buyerAliId: "4000000000001", kind: "card" });
  assert.deepEqual(apiRequest(ONETALK["send-product"], { "trade-id": "77", "product-id": "900000001" }), { operation: "product", tradeId: "77", kind: "product", productId: "900000001" });
  assert.equal(apiRequest(ONETALK["send-file"], { "inquiry-id": "5", path: f }).path, path.resolve(f));
  assert.deepEqual(apiRequest(ONETALK.messages, { "inquiry-id": "5", count: "3", "with-text": true }), { inquiryId: "5", count: 3, withText: true });
  let seen;
  const res = runApi("send", apiRequest(ONETALK.reply, { "text-file": f, "inquiry-id": "5" }), { name: "fixture" }, "/x/accounts.json",
    { spawn: withStore((cmd, args, opts) => { seen = { cmd, args, opts }; return { stdout: 'noise\n{"status":"ok"}\n', stderr: "" }; }) });
  assert.equal(res.status, "ok");
  assert.equal(seen.cmd, process.execPath);
  assert.equal(apiOp(seen.args), "send");
  assert.ok(!seen.args.join(" ").includes(PRIVATE) && !seen.args.join(" ").includes("fixture-cookie-value"));
  assert.equal(reqOf(seen.opts).text, PRIVATE);
  assert.deepEqual(JSON.parse(seen.opts.input).cookies, FAKE_COOKIES);
});

test("API: no saved login -> exit 2 with the login hint, and the engine is never started", () => {
  let engine = 0;
  const spawn = (c, a) => { if (isApi(a)) engine++; return a.some((x) => String(x).endsWith(STORE)) ? { status: 2, stdout: "" } : { stdout: '{"status":"ok"}' }; };
  const res = runApi("conversations", {}, { name: "fixture" }, "/x/a.json", { spawn });
  assert.equal(res.status, "error");
  assert.equal(res.exitCode, 2);
  assert.match(res.error, /alibaba-data login --account fixture/);
  assert.equal(engine, 0);
});

test("API: dry-run plan shows the text length and file name, not the text; an unreadable engine answer becomes api_failed without the text", () => {
  const plan = apiPlan(ONETALK.reply, { inquiryId: "5", kind: "text", text: PRIVATE });
  assert.deepEqual(plan, { status: "dry_run", op: "send", inquiryId: "5", kind: "text", textLength: PRIVATE.length });
  assert.deepEqual(apiPlan(ONETALK["send-file"], { kind: "file", path: "/a/b/catalog.pdf" }), { status: "dry_run", op: "send", kind: "file", file: "catalog.pdf" });
  const bad = runApi("send", { text: PRIVATE, buyerAliId: "4000000000001" }, { name: "fixture" }, "/x/a.json", { spawn: withStore(() => ({ stdout: "", stderr: "Error " + PRIVATE + " 4000000000001" })) });
  assert.equal(bad.status, "api_failed");
  assert.ok(!bad.detail.includes(PRIVATE) && !bad.detail.includes("4000000000001"));
});

test("mark-read needs an inquiry (--inquiry-id | --trade-id); conversations needs no target", () => {
  const { cfg } = cliFixture([]);
  assert.throws(() => main(["mark-read", "--account", "fixture", "--config", cfg, "--buyer-ali-id", "4000000000001"], { spawn: () => ({}), log() {}, err() {}, gatewayRead() { throw new Error("off"); } }), /需询价时注明/);
  const ops = [];
  const spawn = withStore((c, a, o) => { ops.push([apiOp(a), reqOf(o)]); return { stdout: apiOp(a) === "preview"
    ? JSON.stringify({ status: "dry_run", confirmToken: "mark-token", idempotencyKey: "mark-key" })
    : '{"status":"ok","count":0,"conversations":[]}' }; });
  assert.equal(main(["conversations", "--account", "fixture", "--config", cfg, "--count", "5"], { spawn, log() {}, err() {} }), 0);
  assert.equal(main(["mark-read", "--account", "fixture", "--config", cfg, "--inquiry-id", "5", "--send", "--confirm-token", "mark-token"],
    { spawn, env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" }, log() {}, err() {} }), 0);
  assert.deepEqual(ops.map(([op]) => op), ["conversations", "preview", "mark-read"]);
  // the engine's own exit code for an expired login (2) or a bad argument (64) comes through; other failures are 1
  const fail = (status) => ({ spawn: withStore(() => ({ status, stdout: '{"status":"error","error":"x"}' })), log() {}, err() {} });
  assert.equal(main(["conversations", "--account", "fixture", "--config", cfg], fail(2)), 2);
  assert.equal(main(["conversations", "--account", "fixture", "--config", cfg], fail(64)), 64);
  assert.equal(main(["conversations", "--account", "fixture", "--config", cfg], fail(3)), 1);
});

test("template send --dry-run only looks the template up (read-only op); template list and failed tag changes exit by status", () => {
  const { cfg } = cliFixture([]);
  const ops = [];
  const answer = (out, status = 0) => withStore((c, a, o) => { ops.push([apiOp(a), reqOf(o)]); return { status, stdout: JSON.stringify(out) }; });
  const logs = [];
  const io = (spawn) => ({ spawn, log: (s) => logs.push(s), err() {} });
  const send = ["template", "send", "--account", "fixture", "--config", cfg, "--buyer-ali-id", "4000000000001", "--template", "Fixture Brand", "--dry-run"];
  assert.equal(main(send, io(answer({ status: "dry_run", lookup: { template: "Fixture Brand line", id: "7001", textLength: 42 }, confirmToken: "template-token" }))), 0);
  assert.deepEqual(ops, [["preview", { operation: "template", buyerAliId: "4000000000001", kind: "template", template: "Fixture Brand", account: "fixture", strictInquiry: true }]]);
  assert.equal(JSON.parse(logs[0]).lookup.textLength, 42);
  assert.equal(main(send, io(answer({ status: "template_not_found", template: "Fixture Brand" }))), 1);
  ops.length = 0;
  assert.equal(main(["template", "list", "--account", "fixture", "--config", cfg], io(answer({ status: "ok", count: 0, templates: [] }))), 0);
  assert.equal(ops[0][0], "templates");
  // a tag the account does not have is a failure, not a quiet ok
  assert.equal(main(["tag", "add", "--account", "fixture", "--config", cfg, "--buyer-ali-id", "4000000000001", "--tag", "Nope"], io(answer({ status: "tag_not_found", tag: "Nope" }))), 1);
});

function dumpWith(items) {
  const d = mkdtempSync(path.join(tmpdir(), "asc-inq-"));
  mkdirSync(path.join(d, "raw"));
  writeFileSync(path.join(d, "raw", "inquiries.jsonl"), JSON.stringify({ replay: { kind: "inquiry" }, json: { list: items } }) + "\n");
  return d;
}

function cliFixture(items) {
  const dir = mkdtempSync(path.join(tmpdir(), "asc-cfg-"));
  const cfg = path.join(dir, "accounts.json");
  writeFileSync(cfg, JSON.stringify({ fixture: { loginId: "fixture-login", outDir: path.join(dir, "out") } }));
  return { cfg, d: dumpWith(items), account: { name: "fixture", outDir: path.join(dir, "out") } };
}


test("CLI: send-card previews by default and sends only after preview-token confirmation", () => {
  const { cfg } = cliFixture([]);
  const calls = [];
  const spawn = withStore((c, a, o) => { calls.push([isApi(a), apiOp(a), reqOf(o)]); return { stdout: apiOp(a) === "preview"
    ? '{"status":"dry_run","confirmToken":"card-token","idempotencyKey":"card-key"}' : '{"status":"ok"}' }; });
  assert.equal(main(["send-card", "--account", "fixture", "--config", cfg, "--inquiry-id", "5", "--send", "--confirm-token", "card-token"],
    { spawn, env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" }, log() {}, err() {} }), 0);
  assert.equal(main(["send-card", "--account", "fixture", "--config", cfg, "--inquiry-id", "5", "--dry-run"], { spawn, log() {}, err() {} }), 0);
  assert.equal(main(["send-card", "--account", "fixture", "--config", cfg, "--inquiry-id", "5", "--send", "--dry-run"],
    { spawn, env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" }, log() {}, err() {} }), 0);
  assert.deepEqual(calls.map((c) => c[1]), ["preview", "send", "preview", "preview"]);
});

test("manual unblock records its reason and permits the exact key again", () => {
  const { account, cfg } = cliFixture([]);
  const entry = { at: new Date().toISOString(), idempotencyKey: "blocked-key", item: "reply" };
  assert.equal(reserveSend(account, entry), true);
  assert.equal(unblockSend(account, "blocked-key", "fixture correction", { actor: "fixture",
    env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" }, now: new Date(Date.now() + 16 * 60 * 1000) }), true);
  assert.equal(reserveSend(account, entry), true);
  const audit = readSends(account).find((x) => x.status === "manual_unblock");
  assert.deepEqual([audit.reason, audit.actor, audit.result], ["fixture correction", "fixture", "unblocked"]);
  assert.equal(main(["unblock", "--account", "fixture", "--config", cfg, "--key", "blocked-key", "--reason", "operator review"],
    { env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" }, log() {}, err() {} }), 77);
});

test("CLI: every send is logged (reply body, no buyer contact); dry-run is not; `log --days` reads it back", () => {
  const { cfg, account } = cliFixture([]);
  const deps = (status, token, key) => ({ spawn: withStore((c, a) => ({ stdout: JSON.stringify(apiOp(a) === "preview"
    ? { status: "dry_run", confirmToken: token, idempotencyKey: key }
    : { status, sentAttempted: true, readback: { messageType: 1, seen: status === "ok", textSeen: status === "ok" } }) })),
    env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" }, log() {}, err() {} });
  main(["reply", "--account", "fixture", "--config", cfg, "--inquiry-id", "6", "--text", "Hello there", "--send", "--confirm-token", "reply-token"], deps("ok", "reply-token", "reply-key"));
  main(["send-card", "--account", "fixture", "--config", cfg, "--inquiry-id", "6", "--send", "--confirm-token", "card-token"], deps("sent_not_confirmed", "card-token", "card-key"));
  main(["reply", "--account", "fixture", "--config", cfg, "--inquiry-id", "6", "--text", "preview", "--dry-run"], deps("ok"));
  const rows = readSends(account);
  assert.deepEqual(rows.map((r) => r.result), ["pending", "success", "pending", "ambiguous"]);
  const terminal = rows.filter((r) => r.result !== "pending");
  assert.deepEqual(terminal.map((r) => [r.inquiryId, r.item, r.result, r.text]), [["6", "reply", "success", "Hello there"], ["6", "card", "ambiguous", null]]);
  assert.equal(terminal[0].account, "fixture");
  assert.equal(terminal[0].readback.textSeen, true);
  assert.ok(existsSync(sendLogPath(account)));
  let out = "";
  assert.equal(main(["log", "--account", "fixture", "--config", cfg, "--days", "1"], { log: (x) => { out += x; }, err() {} }), 0);
  assert.match(out, /reply\tsuccess/);
});

test("post-transport runApi failures are ambiguous while known pre-transport refusals remain retryable", () => {
  const { account } = cliFixture([]);
  for (const [status, result] of [["conversation_not_found", "fail"], ["template_not_found", "fail"],
    ["sent_not_confirmed", "ambiguous"], ["api_failed", "ambiguous"], ["error", "ambiguous"]]) {
    logSend(ONETALK.reply, { "inquiry-id": "7", text: "fixture" }, account,
      { status, sentAttempted: result === "ambiguous", idempotencyKey: `status-${status}` });
    assert.equal(readSends(account).at(-1).result, result, status);
  }
});

test("lost, malformed, and timed-out engine answers are ambiguous and block a second send", () => {
  for (const [name, failed] of [["empty", { status: null, stdout: "" }], ["broken", { status: 1, stdout: "{bad" }],
    ["timeout", { status: null, stdout: "", error: new Error("fixture timeout") }]]) {
    const { cfg, account } = cliFixture([]);
    const spawn = withStore((c, a) => ({ status: 0, stdout: apiOp(a) === "preview"
      ? JSON.stringify({ status: "dry_run", confirmToken: `${name}-token`, idempotencyKey: `${name}-key` }) : failed.stdout,
      ...(apiOp(a) === "preview" ? {} : failed) }));
    const argv = ["reply", "--account", "fixture", "--config", cfg, "--inquiry-id", "7", "--text", "fixture",
      "--send", "--confirm-token", `${name}-token`];
    assert.equal(main(argv, { spawn, env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" }, log() {}, err() {} }), 1);
    assert.equal(readSends(account).at(-1).result, "ambiguous");
    assert.throws(() => main(argv, { spawn, env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" }, log() {}, err() {} }), /进行中|不清楚|发货记录/);
  }
});

test("flow: conditions (spam skipped by default, country, level, first inquiry, viewed product) and placeholders", () => {
  const flow = { name: "f", when: { country: ["US"], buyerLevel: ["L2"], firstInquiry: true, viewedProduct: "any" } };
  const row = { buyer_country: "us", buyer_level: "L2", spam: false, history_inquiry: false, inquiry_count: "1" };
  assert.equal(whyNot(flow, row, { products: [{ id: "1" }] }), null);
  assert.match(whyNot(flow, { ...row, spam: true }, {}), /垃圾邮件/);
  assert.equal(whyNot(flow, { ...row, spam: true }, { products: [{ id: "1" }] }, { includeSpam: true }), null);
  assert.match(whyNot(flow, { ...row, buyer_country: "DE" }, {}), /国家/);
  assert.match(whyNot(flow, { ...row, buyer_level: "L0" }, {}), /评级/);
  assert.match(whyNot(flow, { ...row, history_inquiry: true }, {}), /第一次询问/);
  assert.match(whyNot(flow, row, { products: [] }), /没有看到任何产品/);
  assert.deepEqual(fill("Hi {product_title}", { product_title: "Tea" }), { value: "Hi Tea", missing: null });
  assert.equal(fill("Hi {product_title}", {}).missing, "product_title");
  assert.ok(loadFlows().some((f) => f.name === "first-reply-product"));
});

test("flow run: API check, then reply / card / product in order, PDF skipped when missing; the same flow never twice", () => {
  const { account, cfg } = cliFixture([]);
  const flow = { ...loadFlows().find((f) => f.name === "first-reply-product") };
  const actions = [];
  const spawn = withStore((c, a, o) => {
    assert.ok(isApi(a));
    if (apiOp(a) === "inspect") {
      actions.push(["api", "inspect"]);
      return { stdout: JSON.stringify({ status: "ok", transport: "api", found: { products: [{ id: "900000001", title: "Fixture Tea" }] } }) };
    }
    actions.push(["api", reqOf(o).kind]); return { stdout: JSON.stringify(apiOp(a) === "preview"
      ? { status: "dry_run", confirmToken: `${reqOf(o).kind}-token`, idempotencyKey: `flow-${reqOf(o).kind}` }
      : { status: "ok" }) };
  });
  const ctx = { account, configPath: cfg, log() {}, spawn, quiet: true, env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" } };
  const row = { inquiry_id: "11", buyer_country: "US", spam: false, reply_status: "0" };
  const flowToken = createHash("sha256").update(["text-token", "card-token", "product-token"].join("\0")).digest("hex");
  const r = runFlowOn(flow, row, { send: true, "confirm-token": flowToken }, ctx);
  assert.deepEqual(actions, [["api", "inspect"], ["api", "text"], ["api", "card"], ["api", "product"],
    ["api", "text"], ["api", "text"], ["api", "card"], ["api", "card"], ["api", "product"], ["api", "product"]]);
  assert.deepEqual(r.steps.map((s) => s.do), ["check", "reply", "card", "product", "file"]);
  assert.equal(r.steps.at(-1).skipped, "没有文件");
  assert.equal(readSends(account).find((e) => e.item === "reply").text.includes("Fixture Tea"), true);
  assert.equal(readSends(account).find((e) => e.item === "product").productId, "900000001");
  assert.ok(flowAlreadySent(account, flow.name, "11"));
  actions.length = 0;
  const rerunToken = createHash("sha256").update("").digest("hex");
  const resumedPreview = runFlowOn(flow, row, { "dry-run": true }, ctx);
  assert.equal(resumedPreview.flowToken, rerunToken, "resume preview token is derived from the same remaining-step set");
  assert.deepEqual(resumedPreview.stepTokens, []);
  actions.length = 0;
  const rerun = runFlowOn(flow, row, { send: true, "confirm-token": rerunToken }, ctx);
  assert.deepEqual(rerun.steps.filter((s) => s.result === "skipped_already_sent").map((s) => s.do), ["reply", "card", "product"]);
  assert.deepEqual(actions, [["api", "inspect"], ["api", "text"], ["api", "card"], ["api", "product"]]);
  assert.match(runFlowOn(flow, { ...row, inquiry_id: "12", spam: true }, {}, ctx).skipped, /垃圾邮件/);
});

test('flow dry-run checks live API facts but never sends; missing panel cannot satisfy viewedProduct none', () => {
  const { account, cfg } = cliFixture([]);
  const flow = { name: 'fixture-check', when: { viewedProduct: 'any' }, steps: [{ do: 'check' }, { do: 'reply', text: '{product_title}' }] };
  const row = { inquiry_id: '11' }, ops = [];
  const ctx = { account, configPath: cfg, log() {}, quiet: true,
    spawn: withStore((c, a) => { ops.push(apiOp(a)); return { stdout: JSON.stringify({ status: 'ok', transport: 'api', found: { products: [{ id: '900000001', title: 'Fixture Tea' }] } }) }; }) };
  const result = runFlowOn(flow, row, { 'dry-run': true }, ctx);
  assert.deepEqual(ops, ['inspect', 'preview']);
  assert.equal(result.steps[0].products.length, 1);
  assert.equal(readSends(account).length, 0);
  ctx.inspect = () => ({ status: 'ok', found: { products: null, productsReason: 'missing' } });
  const unknown = runFlowOn({ ...flow, when: { viewedProduct: 'none' } }, row, { 'dry-run': true }, ctx);
  assert.equal(unknown.stopped, undefined);
  assert.equal(unknown.skipped, '客户小组访问产品字段缺失（API 响应中缺失 productVisitHistory）');
});

// test-only: fabricated rows and API responses; no live account or network access.
for (const scenario of [
  { name: 'unknown panel + row product satisfies any', panel: null, rowProduct: true, viewed: 'any', plans: true },
  { name: 'unknown panel + no row product cannot satisfy any', panel: null, viewed: 'any', unknown: true },
  { name: 'unknown panel + no row product cannot satisfy none', panel: null, viewed: 'none', unknown: true },
  { name: 'unknown panel + row product disproves none', panel: null, rowProduct: true, viewed: 'none', skipped: '该产品有货' },
  { name: 'unknown panel + matching row product satisfies list', panel: null, rowProduct: true, viewed: ['900000001'], plans: true },
  { name: 'unknown panel + nonmatching row product leaves list unknown', panel: null, rowProduct: true, viewed: ['900000002'], unknown: true },
  { name: 'unknown panel + no row product leaves list unknown', panel: null, viewed: ['900000001'], unknown: true },
  { name: 'unknown panel without a product condition proceeds', panel: null, rowProduct: true, plans: true },
  { name: 'inspect failure stops even with a row product', panel: null, rowProduct: true, viewed: 'any', status: 'error', stopped: true },
  { name: 'inspect failure stops even with known panel products', panel: [], rowProduct: true, viewed: 'any', status: 'error', stopped: true },
  { name: 'malformed panel stops', panel: {}, rowProduct: true, viewed: 'any', stopped: true },
  { name: 'known empty panel + no row product disproves any', panel: [], viewed: 'any', skipped: '没有看到任何产品' },
  { name: 'known empty panel + no row product satisfies none', panel: [], viewed: 'none', plans: true },
  { name: 'known empty panel + row product satisfies any', panel: [], rowProduct: true, viewed: 'any', plans: true },
]) {
  test(`flow dry-run (test-only): ${scenario.name}`, () => {
    const { account, cfg } = cliFixture([]);
    const reason = '客户小组访问产品字段缺失（API 响应中缺失 productVisitHistory）';
    const row = { inquiry_id: '11', ...(scenario.rowProduct ? { product_id: '900000001', viewed_products: '900000001 Fixture Tea' } : {}) };
    const flow = { name: 'fixture-check', when: { viewedProduct: scenario.viewed },
      steps: [{ do: 'check' }, { do: 'reply', text: scenario.rowProduct ? 'Hi {product_title} {product_id}' : 'Fixture reply' },
        { do: 'product', productId: '{product_id}' }] };
    const logs = [];
    let inspections = 0;
    const result = runFlowOn(flow, row, { 'dry-run': true }, {
      account, configPath: cfg, log: (line) => logs.push(line),
      spawn: withStore((c, a, o) => {
        assert.equal(apiOp(a), 'preview');
        const req = reqOf(o);
        return { status: 0, stdout: JSON.stringify({ ...apiPlan({ op: 'send' }, req), confirmToken: 'fixture-token', idempotencyKey: 'fixture-key' }) };
      }),
      inspect: (op, req) => {
        inspections++;
        assert.equal(op, 'inspect');
        assert.equal(req.inquiryId, row.inquiry_id);
        return { status: scenario.status || 'ok', transport: 'api',
          found: { products: scenario.panel, productsReason: 'fixture panel reason' } };
      },
    });
    assert.equal(inspections, 1);
    assert.equal(result.steps[0].panelKnown, Array.isArray(scenario.panel));
    assert.deepEqual(result.steps[0].products, Array.isArray(scenario.panel) ? [] : null);
    assert.equal(result.steps[0].reason, scenario.panel === null && !scenario.status ? reason : 'fixture panel reason');
    assert.equal(result.stopped, scenario.stopped ? '客户面板产品搜索失败' : undefined);
    assert.equal(result.skipped, scenario.unknown ? reason : scenario.skipped);
    const plans = logs.filter((line) => line.startsWith('{')).map((line) => JSON.parse(line));
    assert.equal(plans.length, scenario.plans ? (scenario.rowProduct ? 2 : 1) : 0);
    assert.ok(plans.every((plan) => plan.status === 'dry_run'));
    if (scenario.plans && scenario.rowProduct) {
      assert.equal(plans.find((plan) => plan.kind === 'product').productId, row.product_id);
      assert.equal(plans.find((plan) => plan.kind === 'text').textLength, 'Hi Fixture Tea 900000001'.length);
    }
    if (!scenario.plans) assert.equal(result.steps.length, 1);
    assert.equal(readSends(account).length, 0);
  });
}

test('inspect and draft route to read-only HTTP even with --dry-run; UI command and options are rejected', () => {
  const { cfg } = cliFixture([]), ops = [];
  const spawn = withStore((c, a, o) => { assert.ok(isApi(a)); ops.push([apiOp(a), reqOf(o)]); return { stdout: '{"status":"ok"}' }; });
  const context = { spawn, log() {}, err() {} };
  const args = ['--account', 'fixture', '--config', cfg, '--buyer-ali-id', '4000000000001'];
  assert.equal(main(['inspect', ...args], context), 0);
  assert.equal(main(['draft', ...args, '--draft-kind', 'summary'], context), 0);
  assert.equal(main(['draft', ...args, '--dry-run'], context), 0);
  assert.deepEqual(ops, [['inspect', { buyerAliId: '4000000000001' }], ['draft', { buyerAliId: '4000000000001', draftKind: 'summary' }], ['draft', { buyerAliId: '4000000000001' }]]);
  for (const option of ['runner', 'shot', 'button']) assert.throws(() => main(['inspect', ...args, '--'+option, 'x'], context), /删除了 UI 选项/);
  assert.equal(main(['ui', 'probe', ...args], context), 64);
});

test("CLI: --send without the env is refused before the inquiry lookup (no engine, no Aside) with code 77", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "asc-cfg-"));
  const cfg = path.join(dir, "accounts.json");
  writeFileSync(cfg, JSON.stringify({ fixture: { loginId: "fixture-login" } }));
  let runs = 0, spawns = 0;
  const deps = { run: () => { runs++; return 0; }, spawn: () => { spawns++; return { stdout: "" }; }, env: {}, log() {}, err() {} };
  for (const argv of [["reply", "--text", "x"], ["send-card"], ["tag", "add", "--tag", "VIP"]]) {
    assert.throws(() => main([...argv, "--account", "fixture", "--config", cfg, "--inquiry-id", "123", "--send"], deps), (e) => e instanceof Refused && e.code === 77);
  }
  assert.equal(runs, 0);
  assert.equal(spawns, 0);
});

test("write commands default to a live preview operation", () => {
  const { cfg } = cliFixture([]), ops = [];
  const spawn = withStore((c, a, o) => { ops.push(apiOp(a)); return { status: 0, stdout: JSON.stringify({ status: "dry_run", cid: "fixture-cid", buyerAliId: "40***01", confirmToken: "fixture-token" }) }; });
  assert.equal(main(["send-card", "--account", "fixture", "--config", cfg, "--inquiry-id", "5"], { spawn, log() {}, err() {} }), 0);
  assert.deepEqual(ops, ["preview"]);
});

test("send refuses a mismatched confirmation token before the send operation", () => {
  const { cfg } = cliFixture([]), ops = [];
  const spawn = withStore((c, a) => { ops.push(apiOp(a)); return { status: 0, stdout: JSON.stringify({ status: "dry_run", confirmToken: "expected", idempotencyKey: "fixture-key" }) }; });
  assert.throws(() => main(["reply", "--account", "fixture", "--config", cfg, "--inquiry-id", "5", "--text", "synthetic body", "--send", "--confirm-token", "wrong"],
    { spawn, env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" }, log() {}, err() {} }), /确认令牌/);
  assert.deepEqual(ops, ["preview"]);
});

test("successful and ambiguous idempotency keys both block a second send", async () => {
  const { account } = cliFixture([]);
  const { appendSend } = await import("../lib/sendlog.mjs");
  appendSend(account, { at: new Date().toISOString(), idempotencyKey: "success-key", result: "success" });
  appendSend(account, { at: new Date().toISOString(), idempotencyKey: "ambiguous-key", result: "ambiguous" });
  const { alreadySent } = await import("../lib/sendlog.mjs");
  assert.equal(alreadySent(account, "success-key"), true);
  assert.equal(alreadySent(account, "ambiguous-key"), true);
});

test("reply, file, card, product, template, tag add/remove all preview then use that token to send", () => {
  const cases = [
    ["reply", ["reply", "--text", "fixture reply"]],
    ["send-file", ["send-file", "--path", null]],
    ["send-card", ["send-card"]],
    ["send-product", ["send-product", "--product-id", "900000001"]],
    ["template", ["template", "send", "--template", "Fixture Template"]],
    ["tag-add", ["tag", "add", "--tag", "Fixture Tag"]],
    ["tag-remove", ["tag", "remove", "--tag", "Fixture Tag"]],
  ];
  for (const [name, original] of cases) {
    const { cfg } = cliFixture([]), logs = [], ops = [];
    const args = [...original];
    if (name === "send-file") {
      const file = path.join(path.dirname(cfg), "fixture.pdf"); writeFileSync(file, "fixture"); args[2] = file;
    }
    const token = `${name}-token`, key = `${name}-key`;
    const spawn = withStore((c, a) => {
      ops.push(apiOp(a));
      return { status: 0, stdout: JSON.stringify(apiOp(a) === "preview"
        ? { status: "dry_run", confirmToken: token, idempotencyKey: key }
        : { status: "ok" }) };
    });
    const base = [...args, "--account", "fixture", "--config", cfg, "--inquiry-id", "55"];
    assert.equal(main(base, { spawn, log: (line) => logs.push(line), err() {} }), 0, name);
    const preview = JSON.parse(logs[0]);
    assert.equal(main([...base, "--send", "--confirm-token", preview.confirmToken],
      { spawn, env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" }, log() {}, err() {} }), 0, name);
    assert.deepEqual(ops, ["preview", "preview", name.startsWith("tag-") ? name : "send"], name);
  }
});

test("send-log lock waits for a contender and then appends", async () => {
  const { account } = cliFixture([]), lock = sendLogPath(account) + ".lock";
  mkdirSync(lock, { recursive: true });
  writeFileSync(path.join(lock, "owner.json"), JSON.stringify({ pid: 999999, createdAt: Date.now() }));
  const child = spawnChild(process.execPath, ["-e", `setTimeout(() => require('fs').rmSync(${JSON.stringify(lock)}, {recursive:true,force:true}), 80)`]);
  appendSend(account, { at: new Date().toISOString(), idempotencyKey: "contended", result: "success" }, { timeoutMs: 1000, retryMs: 10 });
  await new Promise((resolve) => child.once("exit", resolve));
  assert.equal(alreadySent(account, "contended"), true);
});

test("send-log reclaims a stale lock containing pid and creation time", () => {
  const { account } = cliFixture([]), lock = sendLogPath(account) + ".lock";
  let clock = Date.now();
  mkdirSync(lock, { recursive: true });
  writeFileSync(path.join(lock, "owner.json"), JSON.stringify({ pid: 999999, createdAt: clock - 1000 }));
  appendSend(account, { at: new Date().toISOString(), idempotencyKey: "stale", result: "success" }, { timeoutMs: 50, now: () => clock++ });
  assert.equal(existsSync(lock), false);
  assert.equal(alreadySent(account, "stale"), true);
});

test("send-log reclaims stale empty and corrupt locks left before owner creation", () => {
  for (const corrupt of [false, true]) {
    const { account } = cliFixture([]), lock = sendLogPath(account) + ".lock";
    mkdirSync(lock, { recursive: true });
    if (corrupt) writeFileSync(path.join(lock, "owner.json"), "not-json");
    let clock = Date.now();
    const old = new Date(clock - 1000); utimesSync(lock, old, old);
    appendSend(account, { at: new Date().toISOString(), idempotencyKey: `incomplete-${corrupt}`, result: "success" }, { timeoutMs: 50, now: () => clock++ });
    assert.equal(existsSync(lock), false);
  }
});

test("CLI unblock audit records actor, reason, timestamp, key, and previous result", () => {
  const { account, cfg } = cliFixture([]), at = new Date("2026-01-01T00:00:00.000Z"), now = new Date("2026-01-01T00:20:00.000Z");
  appendSend(account, { at: at.toISOString(), idempotencyKey: "audit-key", result: "pending" });
  assert.equal(main(["unblock", "--account", "fixture", "--config", cfg, "--key", "audit-key", "--reason", "fixture review"],
    { env: { ALIBABA_SELLER_ALLOW_SEND: "owner-approved" }, actor: "fixture-operator", now, log() {}, err() {} }), 0);
  const audit = readSends(account).at(-1);
  assert.deepEqual([audit.actor, audit.reason, audit.at, audit.idempotencyKey, audit.previousResult],
    ["fixture-operator", "fixture review", now.toISOString(), "audit-key", "pending"]);
});

test("pending reservation blocks a second reservation and survives terminal-log failure", () => {
  const { account } = cliFixture([]), entry = { at: new Date().toISOString(), idempotencyKey: "pending-key", item: "reply" };
  assert.equal(reserveSend(account, entry), true);
  assert.equal(reserveSend(account, entry), false);
  const lock = sendLogPath(account) + ".lock";
  mkdirSync(lock, { recursive: true });
  const createdAt = Date.parse(entry.at), owner = JSON.stringify({ pid: process.pid, createdAt });
  writeFileSync(path.join(lock, "owner.json"), owner);
  // A delayed EEXIST can arrive after both the deadline and the stale threshold.
  for (const delay of [20, 41]) {
    let reads = 0;
    const now = () => reads++ === 0 ? createdAt : createdAt + delay;
    assert.throws(() => appendSend(account, { ...entry, result: "success" }, { timeoutMs: 20, now }), /时限内/);
    assert.equal(readFileSync(path.join(lock, "owner.json"), "utf8"), owner);
    assert.deepEqual(readSends(account).map(row => row.result), ["pending"]);
  }
  rmSync(lock, { recursive: true, force: true });
  assert.equal(alreadySent(account, "pending-key"), true);
  assert.equal(reserveSend(account, entry), false);
});

test("send-log cannot acquire a lock released while a retry oversleeps", (t) => {
  const { account } = cliFixture([]), lock = sendLogPath(account) + ".lock";
  let clock = Date.now();
  mkdirSync(lock, { recursive: true });
  writeFileSync(path.join(lock, "owner.json"), JSON.stringify({ pid: process.pid, createdAt: clock }));
  t.mock.method(Atomics, "wait", () => {
    rmSync(lock, { recursive: true });
    clock += 41;
  });
  assert.throws(() => appendSend(account, { result: "success" },
    { timeoutMs: 20, retryMs: 5, now: () => clock }), /时限内/);
  assert.equal(existsSync(lock), false);
  assert.equal(existsSync(sendLogPath(account)), false);
});
