// Race tests for workspace/bridge.js against a stub bridge server whose POST/GET/cancel timing the
// test releases by hand. One test per defect: cancel before the create POST answers, a second Send
// while the create POST is pending, and a delayed poll racing a 409 cancel.
import test from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createServer, request } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { Cdp } from "../engine/cdp_runner.mjs";
import { createBridge } from "../lib/codex-bridge.mjs";

const chromium = process.env.CHROMIUM_PATH;
const skip = chromium ? false : "CHROMIUM_PATH is not set";
const root = fileURLToPath(new URL("../workspace", import.meta.url));
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

// Same shape as lib/codex-bridge.mjs: the page is static and only talks to this origin with the token.
const CSP = "default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self'; " +
  "script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'";
const FILES = new Map([
  ["/", ["index.html", "text/html; charset=utf-8"]],
  ["/index.html", ["index.html", "text/html; charset=utf-8"]],
  ["/app.js", ["app.js", "text/javascript; charset=utf-8"]],
  ["/model.js", ["model.js", "text/javascript; charset=utf-8"]],
  ["/bridge.js", ["bridge.js", "text/javascript; charset=utf-8"]],
  ["/style.css", ["style.css", "text/css; charset=utf-8"]],
]);

function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return { promise, resolve };
}

function headers(extra = {}) {
  return {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    ...extra,
  };
}

function send(res, status, payload) {
  const body = payload === undefined ? "" : JSON.stringify(payload);
  res.writeHead(status, headers({
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body),
  }));
  res.end(body);
}

function readBody(req) {
  return new Promise(resolve => {
    const chunks = [];
    req.on("data", chunk => chunks.push(chunk));
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", () => resolve(""));
  });
}

// The stub records the exact bridge traffic and exposes gates the tests release on demand. `scenario`
// is swapped before each test so the counts always belong to that test alone.
async function startStub() {
  const token = randomBytes(32).toString("base64url");
  let scenario = null;
  let port = 0;
  const server = createServer(async (req, res) => {
    try {
      if (req.headers.host !== `127.0.0.1:${port}`) return send(res, 421, { error: "host" });
      const target = req.url || "";
      const split = target.indexOf("?");
      const pathname = split === -1 ? target : target.slice(0, split);
      const search = split === -1 ? "" : target.slice(split);
      if (pathname.startsWith("/codex/")) return await api(req, res, pathname, search);
      if (req.method !== "GET") return send(res, 404);
      const entry = FILES.get(pathname);
      if (!entry) return send(res, 404);
      const data = readFileSync(join(root, entry[0]));
      res.writeHead(200, headers({
        "Content-Type": entry[1],
        "Content-Length": data.length,
        ...(entry[0].endsWith(".html") ? { "Content-Security-Policy": CSP } : {}),
      }));
      res.end(data);
    } catch {
      if (!res.headersSent) send(res, 400, { error: "request" });
      else res.end();
    }
  });

  async function api(req, res, pathname, search) {
    if (req.headers["x-seller-bridge"] !== token) return send(res, 403, { error: "token" });
    const state = scenario;
    if (pathname === "/codex/keys") {
      if (req.method !== "GET") return send(res, 404);
      state.counters.mint++;
      // A scenario may hold the mint open, the way a bridge that never answers looks to the page.
      if (state.mint) return state.mint(res, req);
      return send(res, 200, { key: randomBytes(36).toString("base64url") });
    }
    if (pathname === "/codex/requests") {
      if (req.method === "GET") {
        // Mirrors GET /codex/requests?key=: state only, and 404 when no record owns the key.
        state.counters.lookup++;
        const match = /^\?key=([A-Za-z0-9_-]{16,64})$/.exec(search);
        const id = match ? state.keys.get(match[1]) : undefined;
        if (!id) return send(res, 404);
        return state.lookup(res, id, match[1]);
      }
      if (req.method !== "POST") return send(res, 404);
      state.counters.create++;
      const raw = await readBody(req);
      let body = {};
      try { body = JSON.parse(raw || "{}"); } catch { body = {}; }
      return state.create(res, body);
    }
    const cancel = /^\/codex\/requests\/([^/]+)\/cancel$/.exec(pathname);
    if (cancel) {
      if (req.method !== "POST") return send(res, 404);
      state.counters.cancel++;
      await readBody(req);
      return state.cancel(res, cancel[1]);
    }
    const single = /^\/codex\/requests\/([^/]+)$/.exec(pathname);
    if (single) {
      if (req.method !== "GET") return send(res, 404);
      state.counters.read++;
      state.readIds.push(single[1]);
      state.inflightReads++;
      state.maxInflightReads = Math.max(state.maxInflightReads, state.inflightReads);
      res.on("finish", () => { state.inflightReads--; });
      return state.read(res, single[1]);
    }
    return send(res, 404);
  }

  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      server.off("error", reject);
      resolve();
    });
  });
  port = server.address().port;
  return {
    token,
    origin: `http://127.0.0.1:${port}`,
    url: `http://127.0.0.1:${port}/#bridge=${token}`,
    use(next) { scenario = next; },
    state: () => scenario,
    close: () => new Promise(resolve => {
      server.closeAllConnections?.();
      server.close(resolve);
    }),
  };
}

// A 201 whose body is not a usable create reply, the way a torn or id-less success looks to the page.
function badCreate(res, kind) {
  const body = kind === "truncated" ? '{"id":"req-torn","state":"awaiting-appr"'
    : kind === "invalid" ? "not json at all"
    : '{"state":"awaiting-approval"}'; // valid JSON, but no string id
  res.writeHead(201, headers({
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body),
  }));
  res.end(body);
}

// A scenario defaults to an immediately created, still-awaiting request; each test overrides the
// handlers it needs to delay.
function scenario(overrides = {}) {
  return {
    counters: { create: 0, read: 0, cancel: 0, lookup: 0, mint: 0 },
    readIds: [],
    inflightReads: 0,
    maxInflightReads: 0,
    keys: new Map(),
    create(res) { send(res, 201, { id: "req-1", state: "awaiting-approval" }); },
    read(res, id) { send(res, 200, { id, state: "awaiting-approval", expiresAt: Date.now() + 60000 }); },
    cancel(res, id) { send(res, 200, { id, state: "cancelled" }); },
    lookup(res, id) { send(res, 200, { id, state: "awaiting-approval" }); },
    ...overrides,
  };
}

async function launch(exe) {
  const dir = mkdtempSync(join(tmpdir(), "seller-bridge-races-"));
  const proc = spawn(exe, [
    "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${dir}`,
    "--no-first-run", "--no-default-browser-check", "--disable-sync", "--mute-audio",
    "--disable-features=Translate,MediaRouter", "--password-store=basic",
    "--no-sandbox", "--disable-dev-shm-usage",
    "--window-size=1200,900", "about:blank",
  ], { stdio: "ignore" });
  const exited = new Promise(resolve => proc.once("exit", resolve));
  let ws = null;
  try {
    const file = join(dir, "DevToolsActivePort");
    let text = "";
    const deadline = Date.now() + 30000;
    while (Date.now() < deadline) {
      if (proc.exitCode !== null) throw new Error("browser exited before opening a DevTools port");
      try {
        text = readFileSync(file, "utf8");
        if (text.includes("\n")) break;
      } catch { /* port file not written yet */ }
      await sleep(100);
    }
    const [port, path] = text.trim().split("\n");
    if (!port) throw new Error("browser did not open a DevTools port");
    ws = new WebSocket(`ws://127.0.0.1:${port}${path}`);
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve, { once: true });
      ws.addEventListener("error", () => reject(new Error("CDP websocket failed")), { once: true });
    });
  } catch (error) {
    proc.kill("SIGKILL");
    await exited;
    rmSync(dir, { recursive: true, force: true });
    throw error;
  }
  const cdp = new Cdp(ws);
  return {
    cdp,
    ws,
    async close() {
      await Promise.race([cdp.send("Browser.close").catch(() => {}), sleep(3000)]);
      try { ws.close(); } catch { /* already closed */ }
      await Promise.race([exited, sleep(5000)]);
      if (proc.exitCode === null) proc.kill("SIGKILL");
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

async function openPage(cdp) {
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Emulation.setFocusEmulationEnabled", { enabled: true }).catch(() => {});
  await send("Page.bringToFront").catch(() => {});
  const evaluate = async expression => {
    const result = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true });
    if (result.exceptionDetails) {
      throw new Error("evaluate: " + String(result.exceptionDetails.exception?.description || result.exceptionDetails.text).slice(0, 300));
    }
    return result.result?.value;
  };
  const navigate = async url => {
    const loaded = cdp.waitEvent("Page.loadEventFired", sessionId, 30000);
    const nav = await send("Page.navigate", { url });
    if (nav.errorText) {
      loaded.catch(() => {});
      throw new Error("navigate: " + nav.errorText);
    }
    await loaded;
  };
  const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
  return { send, evaluate, navigate, click };
}

async function waitFor(check, label, ms = 15000) {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    if (await check()) return;
    await sleep(25);
  }
  throw new Error("timed out: " + label);
}

async function openBridge(page, stub) {
  await page.navigate(stub.url);
  await waitFor(async () => (await page.evaluate("document.getElementById('codexQuestion').disabled")) === false,
    "bridge ready");
  await page.evaluate("document.querySelector('a[href=\"#settings\"]').click()");
  await waitFor(async () => await page.evaluate("!document.getElementById('settings').hidden"), "settings visible");
}

// The page holds the fixed question read-only; Send is still the user's click, so only the two
// buttons are driven here. Nothing is typed and nothing else can be sent.
async function previewAndSend(page) {
  await page.click("#codexPreview");
  await page.click("#codexSend");
}

const status = page => page.evaluate("document.getElementById('codexStatus').textContent");
const answer = page => page.evaluate("document.getElementById('codexAnswer').textContent");
// The success text names the same request by the first 8 characters of its id.
const succeeded = id => "成功 · 响应到达（请求 " + id.slice(0, 8) + ")";
const failed = reason => "失败· " + reason;

test("bridge: cancel clicked before the create POST answers is honoured once and hides the answer", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const created = deferred();
  const lateAnswer = "迟回复";
  const state = scenario({
    create(res) { created.promise.then(() => send(res, 201, { id: "req-late", state: "awaiting-approval" })); },
    read(res, id) { send(res, 200, { id, state: "answered", answer: lateAnswer }); },
    cancel(res, id) { send(res, 200, { id, state: "cancelled" }); },
  });
  stub.use(state);
  await openBridge(page, stub);
  await previewAndSend(page);

  // The POST has reached the server but its 201 is still held.
  await waitFor(() => state.counters.create === 1, "create POST in flight");
  await page.click("#codexCancel");
  created.resolve();

  await waitFor(async () => (await status(page)) === failed("取消"), "cancelled status");
  await sleep(700);
  assert.equal(state.counters.cancel, 1, "exactly one cancel POST after the id arrived");
  assert.equal(state.counters.read, 0, "a cancelled-before-id request is never polled");
  assert.equal(await answer(page), "", "no answer is ever shown");
  assert.equal(await status(page), failed("取消"));
});

test("bridge: a second Send while the create POST is pending does not create another request", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const created = deferred();
  const state = scenario({
    create(res) { created.promise.then(() => send(res, 201, { id: "req-one", state: "awaiting-approval" })); },
  });
  stub.use(state);
  await openBridge(page, stub);
  await previewAndSend(page);
  await waitFor(() => state.counters.create === 1, "first create POST");

  // Re-preview and press Send again before the first 201 lands; the slot must stay locked.
  await page.click("#codexPreview");
  assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), true, "Send locked while creating");
  await page.click("#codexSend");
  await sleep(400);
  assert.equal(state.counters.create, 1, "only one POST /codex/requests");

  created.resolve();
  await waitFor(async () => (await status(page)).includes("等待批准"), "poll after create");
  assert.equal(state.counters.create, 1);
});

test("bridge: a delayed poll racing a 409 cancel keeps one GET and shows the answer once", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const held = deferred();
  const answerText = "模拟答案：4。";
  const state = scenario({
    create(res) { send(res, 201, { id: "req-slow", state: "running" }); },
    read(res, id) {
      if (state.counters.read > 1) return send(res, 410); // a second, redundant GET
      held.promise.then(() => send(res, 200, { id, state: "answered", answer: answerText }));
    },
    cancel(res, id) { send(res, 409, { error: "finished", state: "answered" }); },
  });
  stub.use(state);
  await openBridge(page, stub);
  await page.evaluate(`(() => {
    window.__answers = [];
    const el = document.getElementById('codexAnswer');
    new MutationObserver(() => { if (el.textContent) window.__answers.push(el.textContent); })
      .observe(el, { childList: true, characterData: true, subtree: true });
  })()`);
  await previewAndSend(page);

  await waitFor(() => state.counters.read === 1, "first GET held");
  await page.click("#codexCancel"); // server answers 409: the request already finished
  await sleep(300);
  assert.equal(state.counters.read, 1, "the 409 cancel reuses the GET already in flight");

  held.resolve();
  await waitFor(async () => (await status(page)) === succeeded("req-slow"), "answer delivered");
  assert.equal(await answer(page), answerText);
  assert.deepEqual(await page.evaluate("window.__answers.slice()"), [answerText], "answer displayed exactly once");
  assert.equal(state.counters.read, 1);
  assert.equal(state.maxInflightReads, 1, "never two GETs at the same time");

  await sleep(1500);
  assert.equal(await answer(page), answerText, "the late 410 cannot hide the answer");
  assert.equal(await status(page), succeeded("req-slow"));
});

// Watch the status and answer nodes before a Send so a test can prove what was shown, and in which
// order, rather than only the final text.
async function observe(page) {
  await page.evaluate(`(() => {
    window.__statuses = [];
    window.__answers = [];
    const s = document.getElementById('codexStatus');
    new MutationObserver(() => { window.__statuses.push(s.textContent); })
      .observe(s, { childList: true, characterData: true, subtree: true });
    const a = document.getElementById('codexAnswer');
    new MutationObserver(() => { if (a.textContent) window.__answers.push(a.textContent); })
      .observe(a, { childList: true, characterData: true, subtree: true });
  })()`);
}

test("bridge: a cancel before the 201 on an already answered request collects the answer once", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const created = deferred();
  const answerText = "服务器已经创建的答案：4。";
  const state = scenario({
    create(res) {
      // The first 201 is held so Cancel lands while the id is still unknown; the server has already
      // finished that request by the time the id arrives.
      if (state.counters.create === 1) {
        return created.promise.then(() => send(res, 201, { id: "req-answered", state: "answered" }));
      }
      send(res, 201, { id: "req-next", state: "awaiting-approval" });
    },
    read(res, id) {
      if (state.counters.read > 1) return send(res, 200, { id, state: "running" });
      send(res, 200, { id, state: "answered", answer: answerText });
    },
    cancel(res, id) { send(res, 409, { error: "finished", state: "answered" }); },
  });
  stub.use(state);
  await openBridge(page, stub);
  await observe(page);
  await previewAndSend(page);

  await waitFor(() => state.counters.create === 1, "create POST in flight");
  await page.click("#codexCancel");
  await waitFor(async () => (await status(page)) === "请求取消", "neutral cancel text");
  created.resolve();

  await waitFor(async () => (await status(page)) === succeeded("req-answered"), "answer delivered");
  await sleep(600);
  assert.equal(state.counters.cancel, 1, "exactly one cancel POST for the attempt");
  assert.equal(state.counters.read, 1, "exactly one GET reads the finished outcome");
  assert.equal(await answer(page), answerText);
  assert.deepEqual(await page.evaluate("window.__answers.slice()"), [answerText], "answer displayed exactly once");
  const statuses = await page.evaluate("window.__statuses.slice()");
  assert.equal(statuses.includes(failed("取消")), false, "cancelled is never claimed before a server 200");
  assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), false, "the slot was freed");

  // The delivery freed the server slot, so the next Send must be accepted rather than answered 409.
  await page.click("#codexSend");
  await waitFor(() => state.counters.create === 2, "second create POST");
  await waitFor(() => state.readIds.includes("req-next"), "second attempt polls its own id");
  assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), true, "second attempt locked");
  await waitFor(async () => (await status(page)) === "Codex 正在撰写答案", "second attempt running");
  assert.deepEqual(await page.evaluate("window.__answers.slice()"), [answerText], "answer still shown once");
});

test("bridge: a cancel POST that fails at the network level keeps the slot locked until a re-check settles", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const state = scenario({
    create(res) { send(res, 201, { id: "req-" + state.counters.create, state: "running" }); },
    read(res, id) {
      // The request stays live through the first re-check; only the next poll reports it finished.
      if (state.counters.read <= 2) return send(res, 200, { id, state: "running" });
      send(res, 200, { id, state: "cancelled" });
    },
    // If the cancel ever reached the server it would succeed, so the counter proves it did not.
    cancel(res, id) { send(res, 200, { id, state: "cancelled" }); },
  });
  stub.use(state);
  await openBridge(page, stub);
  await observe(page);
  // The cancel POST dies in the browser's network stack: fetch rejects before any byte of a response,
  // the server never sees the call, and the page cannot learn the outcome from it.
  await page.send("Network.enable");
  await page.send("Network.setBlockedURLs", { urls: ["*codex/requests/*/cancel*"] });
  await previewAndSend(page);

  await waitFor(() => state.counters.read === 1, "first GET");
  await page.click("#codexCancel");
  await waitFor(() => state.counters.read >= 2, "re-check GET for the same id");
  assert.equal(state.counters.cancel, 0, "the failed cancel POST never reached the server");
  assert.equal(state.counters.create, 1, "no second create POST while the outcome is unknown");
  assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), true, "Send stays locked");
  assert.equal(await status(page), "请求取消", "没有提前取消");
  assert.deepEqual([...new Set(state.readIds)], ["req-1"], "the re-check reuses the same id");

  await waitFor(async () => (await status(page)) === failed("取消"), "terminal state unlocks");
  assert.equal(state.counters.create, 1, "still no second create before the terminal state");
  assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), false, "Send unlocked by the truth");
  assert.equal(state.maxInflightReads, 1, "never two GETs at the same time");

  await page.click("#codexSend");
  await waitFor(() => state.counters.create === 2, "next Send accepted");
  await waitFor(() => state.readIds.includes("req-2"), "second attempt polls the new id");
  assert.notEqual(await status(page), failed("已有一个请求正在进行中"));
  await waitFor(async () => (await status(page)) === failed("取消"), "second attempt settled");
});

test("bridge: a create whose reply is lost re-attaches to the same request and never posts again", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const answerText = "重新连接后收到的答复：4。";
  const state = scenario({
    // The POST is recorded, then the socket dies before the 201 can reach the page.
    create(res, body) {
      if (state.counters.create === 1) {
        state.keys.set(body.clientKey, "req-lost");
        return res.destroy();
      }
      send(res, 201, { id: "req-second", state: "awaiting-approval" });
    },
    read(res, id) { send(res, 200, { id, state: "answered", answer: answerText }); },
  });
  stub.use(state);
  await openBridge(page, stub);
  await observe(page);
  await previewAndSend(page);

  await waitFor(() => state.counters.create === 1, "create POST reached the server");
  assert.equal(typeof (await page.evaluate("document.getElementById('codexSend').disabled")), "boolean");
  // The key lookup resolves the recorded request; that same attempt then polls its id.
  await waitFor(() => state.counters.lookup >= 1, "key re-check");
  await waitFor(() => state.readIds.includes("req-lost"), "re-attached to the existing id");
  await waitFor(async () => (await status(page)) === succeeded("req-lost"), "answer delivered after re-attach");
  assert.equal(await answer(page), answerText);
  assert.deepEqual(await page.evaluate("window.__answers.slice()"), [answerText], "answer displayed exactly once");
  assert.equal(state.counters.create, 1, "no second create POST while the outcome was unknown");
  assert.equal(state.counters.cancel, 0);

  await waitFor(async () => (await page.evaluate("document.getElementById('codexSend').disabled")) === false, "slot freed");
  await page.click("#codexSend");
  await waitFor(() => state.counters.create === 2, "next Send accepted");
  await waitFor(() => state.readIds.includes("req-second"), "next attempt polls its own id");
  assert.notEqual(await status(page), failed("已有一个请求正在进行中"));
});

test("bridge: a create that never reached the server unlocks only after the key says no record", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const state = scenario({
    create(res) { send(res, 201, { id: "req-" + state.counters.create, state: "awaiting-approval" }); },
  });
  stub.use(state);
  // The create POST is refused inside the page's network layer: no byte reaches the server, so the
  // server holds no record for this attempt's key. The key lookup still goes out.
  await page.send("Page.addScriptToEvaluateOnNewDocument", { source: `(() => {
    const real = window.fetch;
    let dropped = false;
    window.fetch = (input, init) => {
      if (!dropped && init && init.method === 'POST' && /\\/codex\\/requests$/.test(String(input))) {
        dropped = true;
        return Promise.reject(new TypeError('Failed to fetch'));
      }
      return real(input, init);
    };
  })();` });
  await openBridge(page, stub);
  await observe(page);
  await previewAndSend(page);

  await waitFor(() => state.counters.lookup >= 1, "key re-check");
  await waitFor(async () => (await page.evaluate("document.getElementById('codexSend').disabled")) === false, "unlocked");
  assert.equal(state.counters.create, 0, "the dropped POST never reached the server");
  assert.equal(state.counters.lookup, 1, "one re-check answered the question");
  assert.equal(await status(page), failed("连接丢失·稍后重试"));
  await page.click("#codexSend");
  await waitFor(() => state.counters.create === 1, "next Send accepted");
  await sleep(500);
  assert.equal(state.counters.create, 1, "exactly one create reached the server");
  assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), true, "second attempt locked");
});

test("bridge: an answered GET lost in transit is reported as unread, never as already delivered", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const state = scenario({
    create(res) { send(res, 201, { id: "req-torn", state: "running" }); },
    read(res, id) {
      if (state.counters.read === 1) {
        // The server hands the answer to this response and frees its slot, but the body arrives
        // truncated, so the page cannot read what it was given.
        const partial = '{"id":"' + id + '","state":"answered","answer":"4';
        res.writeHead(200, headers({
          "Content-Type": "application/json; charset=utf-8",
          "Content-Length": Buffer.byteLength(partial),
        }));
        return res.end(partial);
      }
      send(res, 410);
    },
  });
  stub.use(state);
  await openBridge(page, stub);
  await observe(page);
  await previewAndSend(page);

  await waitFor(() => state.counters.read >= 2, "re-read after the lost answer");
  await waitFor(async () => (await status(page)).includes(failed("未确认收到答复")), "unread text");
  const statuses = await page.evaluate("window.__statuses.slice()");
  assert.equal(statuses.includes(failed("该请求已发送")), false, "never claims the request was received");
  assert.equal(await status(page),
    failed("未确认收到答复 · 您的答复可能已送达，但您可能尚未在此屏幕上收到"));
  assert.equal(await answer(page), "");
  assert.deepEqual(await page.evaluate("window.__answers.slice()"), []);
  assert.equal(state.counters.create, 1, "no new POST after the lost answer");
  assert.equal(state.counters.read, 2, "one lost read and one truth-telling re-read");
});

test("bridge: the normal path answers once and the next request works", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const state = scenario({
    create(res) { send(res, 201, { id: "req-" + state.counters.create, state: "running" }); },
    read(res, id) { send(res, 200, { id, state: "answered", answer: "回答 " + id }); },
  });
  stub.use(state);
  await openBridge(page, stub);
  await observe(page);
  await previewAndSend(page);

  await waitFor(async () => (await status(page)) === succeeded("req-1"), "first answer");
  assert.equal(await answer(page), "答案 req-1");
  await waitFor(async () => (await page.evaluate("document.getElementById('codexSend').disabled")) === false, "slot freed");
  await page.click("#codexSend");
  await waitFor(() => state.counters.create === 2, "second create POST");
  await waitFor(async () => (await answer(page)) === "答案 req-2", "second answer");
  assert.deepEqual(await page.evaluate("window.__answers.slice()"), ["答案 req-1", "答案 req-2"], "one display per answer");
  assert.equal(state.maxInflightReads, 1, "never two GETs at the same time");
  assert.equal(state.counters.cancel, 0);
});

// Defect 1: a 2xx create reply without a usable id (torn body, invalid JSON, no id) says nothing about
// whether the POST was recorded, so it must be verified by key exactly like a 5xx — never unlock.
const unusable201 = [
  ["truncated body", "truncated"],
  ["invalid JSON", "invalid"],
  ["no id", "missing"],
];

for (const [label, kind] of unusable201) {
  test(`bridge: a 201 with a ${label} is verified by key and never unlocks the slot`, { skip, timeout: 120000 }, async t => {
    const stub = await startStub();
    const browser = await launch(chromium);
    t.after(() => browser.close());
    t.after(() => stub.close());
    const page = await openPage(browser.cdp);
    const id = "req-" + kind;
    const answerText = "确认后得到的答复：4。";
    const lookupHeld = deferred();
    const state = scenario({
      create(res, body) {
        state.keys.set(body.clientKey, id); // recorded server-side; only the reply was unusable
        badCreate(res, kind);
      },
      lookup(res, lookedUp) {
        lookupHeld.promise.then(() => send(res, 200, { id: lookedUp, state: "awaiting-approval" }));
      },
      read(res, readId) { send(res, 200, { id: readId, state: "answered", answer: answerText }); },
    });
    stub.use(state);
    await openBridge(page, stub);
    await observe(page);
    await previewAndSend(page);

    // The create answered without an id: the page must ask for the key instead of unlocking.
    await waitFor(() => state.counters.lookup >= 1, "key verification");
    assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), true, "Send stays locked");
    assert.equal(await status(page), "确认收货");
    assert.equal(state.counters.read, 0, "no poll before the id is known");
    assert.equal(await answer(page), "", "no answer is shown before the request is resolved");

    lookupHeld.resolve();
    await waitFor(() => state.readIds.includes(id), "re-attached to the recorded id");
    await waitFor(async () => (await status(page)) === succeeded(id), "answer delivered");
    assert.equal(await answer(page), answerText);
    assert.deepEqual(await page.evaluate("window.__answers.slice()"), [answerText], "answer displayed exactly once");
    assert.equal(state.counters.create, 1, "no extra create POST");
    assert.equal(state.counters.cancel, 0);
  });
}

test("bridge: an early cancel of a 201 without a usable id sends one cancel and reports the truth", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const answerText = "已经给出答案：4。";
  const lookupHeld = deferred();
  const state = scenario({
    create(res, body) {
      state.keys.set(body.clientKey, "req-torn");
      badCreate(res, "truncated");
    },
    lookup(res, lookedUp) {
      lookupHeld.promise.then(() => send(res, 200, { id: lookedUp, state: "answered" }));
    },
    read(res, readId) { send(res, 200, { id: readId, state: "answered", answer: answerText }); },
    cancel(res) { send(res, 409, { error: "finished", state: "answered" }); },
  });
  stub.use(state);
  await openBridge(page, stub);
  await observe(page);
  await previewAndSend(page);

  // Cancel lands while the id is still unknown: the intent is kept and no cancel is sent yet.
  await waitFor(() => state.counters.lookup >= 1, "key verification");
  await page.click("#codexCancel");
  await waitFor(async () => (await status(page)) === "请求取消", "neutral cancel text");
  assert.equal(state.counters.cancel, 0, "no cancel POST before the id is known");

  lookupHeld.resolve();
  await waitFor(async () => (await status(page)) === succeeded("req-torn"), "truthful outcome");
  await sleep(400);
  assert.equal(state.counters.cancel, 1, "exactly one cancel POST once the key resolved the id");
  assert.equal(state.counters.read, 1, "the 409 is resolved by the single poll");
  assert.equal(state.counters.create, 1, "no extra create POST");
  assert.equal(await answer(page), answerText);
  assert.deepEqual(await page.evaluate("window.__answers.slice()"), [answerText], "answer displayed exactly once");
  const statuses = await page.evaluate("window.__statuses.slice()");
  assert.equal(statuses.includes(failed("取消")), false, "cancelled is never claimed without a server 200");
});

// Defect 2: the key lookup can be answered 404 before the original POST reaches the server. The page
// may unlock on that 404 only because the server retired the key, so the late POST is refused. This
// runs against the real bridge so the refusal (not a stub) is what the page is relying on.
test("bridge: a lookup miss that beats the late create POST creates nothing and unlocks once", { skip, timeout: 120000 }, async t => {
  const events = [];
  let asked = 0;
  const answerText = "下一个请求的答案：4。";
  const bridge = await createBridge({
    root,
    approve: async () => true,
    ask: async () => { asked++; return { answer: answerText }; },
    notify: event => events.push(event),
  });
  t.after(() => bridge.close());
  const browser = await launch(chromium);
  t.after(() => browser.close());
  const page = await openPage(browser.cdp);
  // The first create POST is held in the page for 600ms and only then sent for real, so the key
  // lookup is answered before the server has seen it. Its late reply is never read by the page.
  await page.send("Page.addScriptToEvaluateOnNewDocument", { source: `(() => {
    const real = window.fetch;
    let held = false;
    window.fetch = (input, init) => {
      if (!held && init && init.method === 'POST' && /\\/codex\\/requests$/.test(String(input))) {
        held = true;
        setTimeout(() => { real(input, init).catch(() => {}); }, 600);
        return Promise.reject(new TypeError('Failed to fetch'));
      }
      return real(input, init);
    };
  })();` });
  await openBridge(page, bridge);
  await observe(page);
  await previewAndSend(page);

  // The key lookup is answered 404 while the POST is still on its way: the page unlocks, truthfully.
  await waitFor(async () => (await page.evaluate("document.getElementById('codexSend').disabled")) === false,
    "unlocked on the key's 404");
  assert.equal(await status(page), failed("连接丢失·稍后重试"));
  assert.equal(events.length, 0, "the lookup created nothing");

  // The delayed POST now arrives carrying the retired key: it is refused, so nothing exists or runs.
  await sleep(1500);
  assert.equal(events.length, 0, "the late POST created no record");
  assert.equal(asked, 0, "and nothing ran");
  assert.equal(await status(page), failed("连接丢失·稍后重试"));
  assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), false, "still unlocked");
  const unlockedOnce = (await page.evaluate("window.__statuses.slice()"))
    .filter(text => text === failed("连接丢失·稍后重试"));
  assert.equal(unlockedOnce.length, 1, "unlocked exactly once");

  // The next Send is the only record created, and it is accepted rather than answered 409.
  await page.click("#codexSend");
  await waitFor(() => events.some(event => event.type === "request"), "next create recorded");
  await waitFor(async () => (await status(page)).startsWith("成功 · 响应到达（请求 "), "second answer");
  assert.match(await status(page), /^成功·答复到达\(请求[A-Za-z0-9_-]{8}\)$/);
  assert.equal(await answer(page), answerText);
  assert.equal(events.filter(event => event.type === "request").length, 1, "total created = 1");
  assert.equal(asked, 1);
});

// Direct HTTP at the real bridge, so a test can push the key state far past its bound while a create
// POST is still on its way.
function httpCall(origin, path, token) {
  const { hostname, port } = new URL(origin);
  return new Promise((resolve, reject) => {
    const req = request({ host: hostname, port, path, method: "GET", headers: { "x-seller-bridge": token } }, res => {
      let text = "";
      res.setEncoding("utf8");
      res.on("data", chunk => { text += chunk; });
      res.on("end", () => {
        let json = null;
        try { json = JSON.parse(text); } catch { /* not JSON */ }
        resolve({ status: res.statusCode, text, json });
      });
    });
    req.on("error", reject);
    req.end();
  });
}

// The retired set is bounded at 64 entries, so the guarantee cannot rest on the set: after hundreds of
// later misses the evicted key must still be refused, and the page's next Send must be the only record.
test("bridge: a late create is refused after 300 later misses and the next Send is the only record", { skip, timeout: 180000 }, async t => {
  const events = [];
  let asked = 0;
  const answerText = "下一个请求的答案：4。";
  const bridge = await createBridge({
    root,
    approve: async () => true,
    ask: async () => { asked++; return { answer: answerText }; },
    notify: event => events.push(event),
  });
  t.after(() => bridge.close());
  const browser = await launch(chromium);
  t.after(() => browser.close());
  const page = await openPage(browser.cdp);
  // The create POST is kept in the page and released on demand, so the key lookup is answered 404
  // first and the POST only arrives long after the key state has moved on.
  await page.send("Page.addScriptToEvaluateOnNewDocument", { source: `(() => {
    const real = window.fetch;
    let held = false;
    window.__late = null;
    window.fetch = (input, init) => {
      if (!held && init && init.method === 'POST' && /\\/codex\\/requests$/.test(String(input))) {
        held = true;
        window.__late = { input, init };
        return Promise.reject(new TypeError('Failed to fetch'));
      }
      return real(input, init);
    };
    window.__release = () => {
      const late = window.__late;
      window.__late = null;
      if (late) real(late.input, late.init).catch(() => {});
    };
  })();` });
  await openBridge(page, bridge);
  await observe(page);
  await previewAndSend(page);

  // The key's 404 unlocks the page; at that moment the server holds no record at all.
  await waitFor(async () => (await page.evaluate("document.getElementById('codexSend').disabled")) === false,
    "unlocked on the key's 404");
  assert.equal(await status(page), failed("连接丢失·稍后重试"));
  assert.equal(events.length, 0);
  assert.equal(await page.evaluate("window.__late !== null"), true, "the create POST is still held");

  // 300 other keys miss: far past the 64-entry bound, so the epoch has moved on and the set was cleared.
  for (let i = 0; i < 300; i++) {
    const minted = await httpCall(bridge.origin, "/codex/keys", bridge.token);
    assert.equal(minted.status, 200);
    assert.equal(typeof minted.json.key, "string");
    const miss = await httpCall(bridge.origin, "/codex/requests?key=" + encodeURIComponent(minted.json.key), bridge.token);
    assert.equal(miss.status, 404);
  }
  assert.equal(bridge.keyState().retired <= 64, true, "the key state stayed bounded");
  assert.equal(bridge.keyState().epoch > 0, true, "the epoch advanced");

  // The late POST now arrives carrying the key the page was told 404 about: refused, nothing created.
  await page.evaluate("window.__release()");
  await sleep(1200);
  assert.equal(events.length, 0, "the late POST created no record");
  assert.equal(asked, 0, "and nothing ran");
  assert.equal(await status(page), failed("连接丢失·稍后重试"));
  assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), false, "still unlocked");

  // The next Send mints a fresh key and is the only record created.
  await page.click("#codexSend");
  await waitFor(() => events.some(event => event.type === "request"), "next create recorded");
  await waitFor(async () => (await status(page)).startsWith("成功 · 响应到达（请求 "), "next answer");
  assert.match(await status(page), /^成功·答复到达\(请求[A-Za-z0-9_-]{8}\)$/);
  assert.equal(await answer(page), answerText);
  assert.equal(events.filter(event => event.type === "request").length, 1, "total created = 1");
  assert.equal(asked, 1);
});

test("bridge: a failed key mint sends nothing and unlocks with the offline text", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const state = scenario({
    read(res, id) { send(res, 200, { id, state: "answered", answer: "回答 " + id }); },
  });
  stub.use(state);
  await openBridge(page, stub);
  await observe(page);
  await page.send("Network.enable");
  await page.send("Network.setBlockedURLs", { urls: ["*codex/keys*"] });
  await previewAndSend(page);

  await waitFor(async () => (await status(page)) === failed("连接丢失·稍后重试"), "offline text");
  assert.equal(state.counters.create, 0, "no create without a key");
  assert.equal(state.counters.mint, 0);
  assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), false, "unlocked");

  // With the mint reachable again the same Send works, and it creates exactly one request.
  await page.send("Network.setBlockedURLs", { urls: [] });
  await page.click("#codexSend");
  await waitFor(() => state.counters.create === 1, "next Send creates");
  await waitFor(async () => (await status(page)) === succeeded("req-1"), "answer after retry");
  assert.equal(state.counters.mint, 1);
});

test("bridge: a mint held without an answer can be cancelled and its late key never creates", { skip, timeout: 120000 }, async t => {
  const stub = await startStub();
  const browser = await launch(chromium);
  t.after(() => browser.close());
  t.after(() => stub.close());
  const page = await openPage(browser.cdp);
  const mintReply = deferred();
  const state = scenario({
    // The key is minted on the server but its reply is only released when the test says so.
    mint(res) { mintReply.promise.then(() => send(res, 200, { key: randomBytes(36).toString("base64url") })); },
    read(res, id) { send(res, 200, { id, state: "answered", answer: "回答 " + id }); },
  });
  stub.use(state);
  await openBridge(page, stub);
  await previewAndSend(page);

  await waitFor(() => state.counters.mint === 1, "mint in flight");
  await page.click("#codexCancel");
  await waitFor(async () => (await status(page)) === failed("取消"), "cancelled text during the mint");
  assert.equal(state.counters.create, 0, "cancel during the mint sends nothing");
  assert.equal(state.counters.cancel, 0, "and no cancel of a request that never existed");
  assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), false, "unlocked");

  // The minted key arrives after the cancel: it must not create anything or change the status.
  mintReply.resolve();
  await sleep(1200);
  assert.equal(state.counters.create, 0, "the late key creates nothing");
  assert.equal(await status(page), failed("取消"));
  assert.equal(state.counters.mint, 1);

  // The next Send mints a fresh key and is the only create.
  await page.click("#codexSend");
  await waitFor(() => state.counters.create === 1, "next Send creates");
  await waitFor(async () => (await status(page)) === succeeded("req-1"), "answer after retry");
  assert.equal(state.counters.create, 1, "total created = 1");
  assert.equal(state.counters.mint, 2);
});