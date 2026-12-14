// The real seller screen in a real Chromium: the Codex panel shows one fixed synthetic question
// read-only, sends only that text, and shows the same request's outcome. Only ask/approve are fakes;
// no Codex process and no model call exists in this test.
import test from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { Cdp } from "../engine/cdp_runner.mjs";
import { FIXED_QUESTION } from "../lib/codex-ask.mjs";
import { createBridge } from "../lib/codex-bridge.mjs";

const chromium = process.env.CHROMIUM_PATH;
const skip = chromium ? false : "CHROMIUM_PATH is not set";
const root = fileURLToPath(new URL("../workspace", import.meta.url));
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const label = "固定考试题（您只能发送这些）";

// Records every bridge call the page makes — fetch bodies and the key XHR — so the test can prove
// both what was sent and that an idle page sends nothing.
const spy = `(() => {
  const original = window.fetch;
  window.__sellerCalls = [];
  window.fetch = function (input, init) {
    window.__sellerCalls.push({
      url: String(input),
      method: init && init.method ? String(init.method) : 'GET',
      body: init && typeof init.body === 'string' ? init.body : null,
    });
    return original.apply(this, arguments);
  };
  window.__sellerXhr = [];
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url) {
    window.__sellerXhr.push(String(url));
    return open.apply(this, arguments);
  };
})();`;

async function launch(exe) {
  const dir = mkdtempSync(join(tmpdir(), "seller-fixed-ui-"));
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
  await send("Page.addScriptToEvaluateOnNewDocument", { source: spy });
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

async function waitFor(check, name, ms = 15000) {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    if (await check()) return;
    await sleep(50);
  }
  throw new Error("timed out: " + name);
}

const text = (page, id) => page.evaluate(`document.getElementById(${JSON.stringify(id)}).textContent`);

test("the seller screen sends only the fixed question and shows the same request's outcome", { skip, timeout: 180000 }, async t => {
  const events = [];
  const asked = [];
  const answers = ["SELLER_CODEX_5343", "OTHER"];
  let approve = true;
  const bridge = await createBridge({
    root,
    approve: async () => approve,
    ask: async question => {
      asked.push(question);
      return { answer: answers.shift() };
    },
    notify: event => events.push(event),
  });
  t.after(() => bridge.close());
  const browser = await launch(chromium);
  t.after(() => browser.close());
  const page = await openPage(browser.cdp);

  await t.test("the panel shows the fixed question read-only and starts nothing", async () => {
    await page.navigate(bridge.url);
    await waitFor(async () => (await page.evaluate("document.getElementById('codexQuestion').disabled")) === false,
      "bridge ready");
    assert.equal(await page.evaluate("document.getElementById('codexQuestion').readOnly"), true);
    assert.equal(await page.evaluate("document.getElementById('codexQuestion').value"), FIXED_QUESTION);
    assert.equal(await page.evaluate("document.querySelector('label[for=\\\"codexQuestion\\\"]').textContent"), label);
    assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), true, "Send needs a preview");
    // Nothing runs on load: no session mint, no create, no poll.
    await sleep(700);
    assert.deepEqual(await page.evaluate("window.__sellerCalls.slice()"), []);
    assert.deepEqual(await page.evaluate("window.__sellerXhr.slice()"), []);
    assert.deepEqual(events, []);
    assert.deepEqual(asked, []);
  });

  await t.test("a changed textarea cannot change the question, and success names the same request", async () => {
    await page.evaluate("document.querySelector('a[href=\\\"#settings\\\"]').click()");
    await waitFor(async () => await page.evaluate("!document.getElementById('settings').hidden"), "settings visible");
    // The textarea is read-only; even a script that changes it cannot change what is sent.
    await page.evaluate(`(() => {
      const el = document.getElementById('codexQuestion');
      el.value = 'What is 2 + 2?';
      el.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
    assert.equal(await page.evaluate("document.getElementById('codexQuestion').value"), FIXED_QUESTION);
    await page.click("#codexPreview");
    assert.equal(await text(page, "codexPreviewText"), FIXED_QUESTION);

    await page.click("#codexSend");
    await waitFor(async () => (await text(page, "codexStatus")).startsWith("成功 ·"), "success status");
    const status = await text(page, "codexStatus");
    assert.match(status, /^成功·答复到达\(请求[A-Za-z0-9_-]{8}\)$/);

    // The success text names the request whose answer is on screen, not another one.
    const calls = await page.evaluate("window.__sellerCalls.slice()");
    const posted = calls.filter(call => call.method === "POST" && call.url === "/codex/requests");
    assert.equal(posted.length, 1, "exactly one create POST");
    const body = JSON.parse(posted[0].body);
    assert.equal(body.question, FIXED_QUESTION, "the body is the fixed question, not the textarea value");
    assert.equal(typeof body.clientKey, "string");
    const polled = calls.filter(call => /^\/codex\/requests\/[^/]+$/.test(call.url));
    const id = polled[0].url.split("/").pop();
    assert.equal(status, "成功 · 响应到达（请求 " + id.slice(0, 8) + ")");
    // The answer is the runner's value, exactly as returned (nothing is computed or hardcoded).
    assert.equal(await text(page, "codexAnswer"), "SELLER_CODEX_5343");
    assert.deepEqual(asked, [FIXED_QUESTION]);
    assert.deepEqual(events.filter(event => event.type === "answered"), [{ type: "answered" }]);
  });

  await t.test("a refused request is shown as a failure with no answer", async () => {
    approve = false;
    await page.evaluate("document.getElementById('codexAnswer').textContent = 'stale answer'");
    await page.click("#codexPreview");
    await page.click("#codexSend");
    await waitFor(async () => (await text(page, "codexStatus")) === "失败/拒绝", "failure status");
    assert.equal(await text(page, "codexAnswer"), "", "a failure shows no answer");
    assert.equal((await text(page, "codexStatus")).includes("成功"), false);
    assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), false, "the next Send is allowed");
    assert.deepEqual(asked, [FIXED_QUESTION], "a rejected request never reached the runner");
    assert.equal(events.filter(event => event.type === "answered").length, 1);
  });
});
