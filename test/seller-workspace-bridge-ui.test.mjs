import test from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createServer, request } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { Cdp } from "../engine/cdp_runner.mjs";
import { FIXED_QUESTION } from "../lib/codex-ask.mjs";
import { createBridge } from "../lib/codex-bridge.mjs";

const chromium = process.env.CHROMIUM_PATH;
const skip = chromium ? false : "CHROMIUM_PATH is not set";
const root = fileURLToPath(new URL("../workspace", import.meta.url));
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const unavailable = "我无法使用它，因为我没有在本地网桥上打开它 · alibaba-seller codex-local 在终端中服务";
const fixed = FIXED_QUESTION;
// The page only explains how to approve; the four-character code itself exists only in the terminal.
const awaitingApproval = "等待终端审核 · 输入本设备终端显示的4位验证码，按回车键发送。其他输入：Ctrl-C、Ctrl-D 被拒绝。";

// Records every fetch the page makes, so the test can see the exact bridge calls and prove that an
// inactive page makes none.
const spy = `(() => {
  const original = window.fetch;
  window.__sellerFetch = [];
  window.fetch = function (input, init) {
    window.__sellerFetch.push(String(input));
    return original.apply(this, arguments);
  };
})();`;

async function launch(exe) {
  const dir = mkdtempSync(join(tmpdir(), "seller-bridge-ui-"));
  const proc = spawn(exe, [
    "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${dir}`,
    "--no-first-run", "--no-default-browser-check", "--disable-sync", "--mute-audio",
    "--disable-features=Translate,MediaRouter", "--password-store=basic",
    // Containers without unprivileged user namespaces and with a small /dev/shm.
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
  await send("Log.enable");
  // Input dispatch in a headless window can be dropped when Chrome does not consider the page focused.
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

function httpGet(origin, path, token) {
  const { hostname, port } = new URL(origin);
  return new Promise((resolve, reject) => {
    const req = request({ host: hostname, port, path, method: "GET",
      headers: { "x-seller-bridge": token } }, res => {
      let text = "";
      res.setEncoding("utf8");
      res.on("data", chunk => { text += chunk; });
      res.on("end", () => resolve({ status: res.statusCode, text }));
    });
    req.on("error", reject);
    req.end();
  });
}

async function waitFor(check, label, ms = 15000) {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    if (await check()) return;
    await sleep(50);
  }
  throw new Error("timed out: " + label);
}

// The textarea is read-only and already holds the fixed question; a script can still try to change it,
// and the page must neither keep nor send that value.
async function replaceQuestion(page, text) {
  await page.evaluate(`(() => {
    const el = document.getElementById('codexQuestion');
    el.value = ${JSON.stringify(text)};
    el.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
}

test("the local bridge drives one approved Codex question from the real seller screen", { skip, timeout: 180000 }, async t => {
  const events = [];
  const seen = { approvePreview: null, approveAborts: 0, askCalls: 0, askAborts: 0, askQuestion: null };
  const answerText = "模拟答案：4。";
  let approveResolve = null;
  let askMode = "answer";

  const approve = (question, signal) => {
    seen.approvePreview = question;
    return new Promise(resolve => {
      let settled = false;
      const done = value => {
        if (settled) return;
        settled = true;
        resolve(value);
      };
      if (signal.aborted) {
        seen.approveAborts++;
        return done(false);
      }
      signal.addEventListener("abort", () => {
        seen.approveAborts++;
        done(false);
      }, { once: true });
      approveResolve = done;
    });
  };
  const ask = async (question, signal) => {
    seen.askCalls++;
    seen.askQuestion = question;
    if (askMode === "pending") {
      await new Promise(resolve => {
        if (signal.aborted) return resolve();
        signal.addEventListener("abort", resolve, { once: true });
      });
      if (signal.aborted) seen.askAborts++;
      return { failure: "cancelled" };
    }
    assert.equal(signal.aborted, false);
    return { answer: answerText };
  };

  const bridge = await createBridge({ root, approve, ask, notify: event => events.push(event), heartbeatMs: 10000 });
  t.after(() => bridge.close());
  const browser = await launch(chromium);
  t.after(() => browser.close());
  const errors = [];
  let checkpoint = 0;
  browser.ws.addEventListener("message", event => {
    const message = JSON.parse(String(event.data));
    if (message.method === "Runtime.exceptionThrown") {
      errors.push(String(message.params.exceptionDetails?.exception?.description || message.params.exceptionDetails?.text));
    }
    if (message.method === "Log.entryAdded" && message.params.entry.level === "error") {
      errors.push(String(message.params.entry.text));
    }
  });
  const page = await openPage(browser.cdp);

  await t.test("the one-time link is consumed and the block only exists on the local origin", async () => {
    await page.navigate(bridge.url);
    await waitFor(async () => (await page.evaluate("location.href")) === bridge.origin + "/", "hash removed");
    assert.equal(await page.evaluate("location.hash"), "");
    assert.equal(await page.evaluate("location.href.includes('bridge=')"), false);
    assert.equal(await page.evaluate("document.querySelector('#codexRow dd').textContent"), "需要当地桥梁/码头批准");
    assert.equal(await page.evaluate("document.getElementById('codexQuestion').disabled"), false);
    // The only question this screen can send is shown, read-only, exactly as the bridge will receive it.
    assert.equal(await page.evaluate("document.getElementById('codexQuestion').readOnly"), true);
    assert.equal(await page.evaluate("document.getElementById('codexQuestion').value"), fixed);
    assert.equal(await page.evaluate("document.querySelector('label[for=\\\"codexQuestion\\\"]').textContent"),
      "固定考试题（您只能发送这些）");
    assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), true);
    // Loading the page starts nothing.
    assert.equal(await page.evaluate("window.__sellerFetch.length"), 0);
  });

  await t.test("preview, request, terminal approval and one delivered answer", async () => {
    await page.evaluate("document.querySelector('a[href=\\\"#settings\\\"]').click()");
    await waitFor(async () => await page.evaluate("!document.getElementById('settings').hidden"), "settings visible");
    assert.equal(await page.evaluate("document.getElementById('codexQuestion').value"), fixed);
    assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), true);

    await page.click("#codexPreview");
    assert.equal(await page.evaluate("document.getElementById('codexPreviewText').textContent"), fixed);
    assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), false);

    // A scripted change to the read-only textarea throws the preview away and cannot become the question.
    await replaceQuestion(page, "2加2？告诉我更多");
    assert.equal(await page.evaluate("document.getElementById('codexQuestion').value"), fixed);
    assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), true);
    assert.equal(await page.evaluate("document.getElementById('codexPreviewText').textContent"), "");
    await page.click("#codexPreview");
    assert.equal(await page.evaluate("document.getElementById('codexPreviewText').textContent"), fixed);
    assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), false);

    await page.click("#codexSend");
    await waitFor(async () => (await page.evaluate("document.getElementById('codexStatus').textContent")) === awaitingApproval,
      "waiting status");
    // The guidance is the whole story on screen: the page never shows or asks for the code itself.
    assert.equal(await page.evaluate("document.getElementById('codexStatus').textContent"), awaitingApproval);
    assert.ok(await page.evaluate("document.body.innerText.includes('4位验证码')"));
    assert.equal(await page.evaluate("/确认码\\s*[A-Z0-9]{4}/.test(document.body.innerText)"), false);
    assert.equal(seen.approvePreview, fixed);
    assert.equal(seen.askCalls, 0);
    // the poll keeps the request alive
    await waitFor(async () => (await page.evaluate("window.__sellerFetch.length")) >= 2, "poll after create");
    const calls = await page.evaluate("window.__sellerFetch.slice()");
    assert.match(calls[0], /^\/codex\/requests$/);
    const posted = calls.filter(url => /^\/codex\/requests\/[^/]+$/.test(url));
    assert.ok(posted.length >= 1, "the page polls the id it was given");

    approveResolve(true);
    await waitFor(async () => (await page.evaluate("document.getElementById('codexAnswer').textContent")) === answerText, "answer shown");
    assert.equal(seen.askCalls, 1);
    assert.equal(seen.askQuestion, fixed);
    // Success names the same request: the first 8 characters of the id this page is polling.
    const requestId = posted.at(-1).split("/").pop();
    assert.equal(await page.evaluate("document.getElementById('codexStatus').textContent"),
      "成功 · 响应到达（请求 " + requestId.slice(0, 8) + ")");
    assert.equal(requestId.slice(0, 8).length, 8);
    assert.equal(await page.evaluate("document.getElementById('codexCancel').disabled"), true);
    assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), false);
    assert.deepEqual(events.filter(event => event.type === "answered"), [{ type: "answered" }]);
  });

  await t.test("a replay of the delivered request is refused and never reaches the page twice", async () => {
    const calls = await page.evaluate("window.__sellerFetch.slice()");
    const polled = calls.filter(url => /^\/codex\/requests\/[^/]+$/.test(url));
    assert.ok(polled.length >= 1);
    const replay = await httpGet(bridge.origin, polled.at(-1), bridge.token);
    assert.equal(replay.status, 410);
    assert.equal(replay.text, "");
    const before = await page.evaluate("window.__sellerFetch.length");
    await sleep(1400);
    assert.equal(await page.evaluate("window.__sellerFetch.length"), before);
    assert.equal(await page.evaluate("document.getElementById('codexAnswer').textContent"), answerText);
  });

  await t.test("终端决定时取消显示失败并中止批准", async () => {
    const aborts = seen.approveAborts;
    const asks = seen.askCalls;
    approveResolve = null;
    await page.click("#codexPreview");
    await page.click("#codexSend");
    await waitFor(async () => (await page.evaluate("document.getElementById('codexStatus').textContent")) === awaitingApproval,
      "second request waiting");
    await page.click("#codexCancel");
    await waitFor(async () => (await page.evaluate("document.getElementById('codexStatus').textContent")) === "失败·取消", "cancelled status");
    assert.equal(seen.approveAborts, aborts + 1);
    assert.equal(seen.askCalls, asks);
    assert.equal(await page.evaluate("document.getElementById('codexAnswer').textContent"), "", "a failure shows no answer");
    assert.equal(await page.evaluate("document.getElementById('codexCancel').disabled"), true);
  });

  await t.test("取消正在运行的问题会中止 Codex 并显示失败", async () => {
    const aborts = seen.askAborts;
    askMode = "pending";
    await page.click("#codexPreview");
    await page.click("#codexSend");
    await waitFor(async () => (await page.evaluate("document.getElementById('codexStatus').textContent")) === awaitingApproval,
      "third request waiting");
    approveResolve(true);
    await waitFor(async () => (await page.evaluate("document.getElementById('codexStatus').textContent")) === "Codex 正在撰写答案",
      "running status");
    await page.click("#codexCancel");
    await waitFor(async () => (await page.evaluate("document.getElementById('codexStatus').textContent")) === "失败·取消", "running cancel");
    assert.equal(seen.askAborts, aborts + 1);
    assert.equal(await page.evaluate("document.getElementById('codexAnswer').textContent"), "");
    askMode = "answer";
  });

  await t.test("the same page opened from file:// is inert and makes no request", async fileTest => {
    const calls = seen.askCalls;
    try {
      await page.navigate(pathToFileURL(join(root, "index.html")).href);
    } catch (error) {
      if (error.message !== "navigate: net::ERR_BLOCKED_BY_ADMINISTRATOR") throw error;
      return fileTest.skip("Chromium policy blocks file:// navigation");
    }
    await waitFor(async () => (await page.evaluate("document.getElementById('codexStatus').textContent")) === unavailable, "file:// notice");
    assert.equal(await page.evaluate("document.getElementById('codexQuestion').disabled"), true);
    assert.equal(await page.evaluate("document.getElementById('codexQuestion').value"), fixed, "the fixed text is still shown");
    assert.equal(await page.evaluate("document.getElementById('codexPreview').disabled"), true);
    assert.equal(await page.evaluate("document.getElementById('codexSend').disabled"), true);
    assert.equal(await page.evaluate("document.getElementById('codexCancel').disabled"), true);
    assert.equal(await page.evaluate("document.querySelector('#codexRow dd').textContent"), "未连接/不可用");
    assert.deepEqual(await page.evaluate("window.__sellerFetch || []"), []);
    await page.evaluate("document.querySelector('a[href=\"#settings\"]').click()");
    await sleep(300);
    assert.equal(await page.evaluate("document.getElementById('codexStatus').textContent"), unavailable);
    assert.equal(seen.askCalls, calls);
    checkpoint = errors.length; // everything logged so far belongs to the bridge page and its CSP
  });

  await t.test("another local origin cannot drive the bridge even with the token", async () => {
    const asks = seen.askCalls;
    const approves = seen.approvePreview;
    const foreign = createServer((req, res) => {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      res.end(`<!doctype html><meta charset="utf-8"><title>other</title><script>
        window.__foreign = 'pending';
        fetch(${JSON.stringify(bridge.origin + "/codex/requests")}, {
          method: 'POST', credentials: 'omit',
          headers: { 'content-type': 'application/json', 'x-seller-bridge': ${JSON.stringify(bridge.token)} },
          body: JSON.stringify({ question: 'foreign question' }),
        }).then(() => { window.__foreign = 'ok'; }, error => { window.__foreign = 'error:' + error.name; });
      </script>`);
    });
    await new Promise(resolve => foreign.listen(0, "127.0.0.1", resolve));
    t.after(() => new Promise(resolve => { foreign.closeAllConnections?.(); foreign.close(resolve); }));
    await page.navigate(`http://127.0.0.1:${foreign.address().port}/`);
    await waitFor(async () => (await page.evaluate("window.__foreign")) !== "pending", "foreign fetch settled");
    assert.match(await page.evaluate("window.__foreign"), /^error:/);
    assert.equal(seen.askCalls, asks);
    assert.equal(seen.approvePreview, approves);
  });

  await t.test("the page stayed inside its own CSP and scripts", async () => {
    const relevant = errors.slice(0, checkpoint).filter(text => !/favicon/i.test(text));
    assert.deepEqual(relevant, []);
  });
});
