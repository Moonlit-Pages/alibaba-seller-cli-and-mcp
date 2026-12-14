import test from "node:test";
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { once, EventEmitter, getEventListeners } from "node:events";
import { PassThrough } from "node:stream";
import { fileURLToPath } from "node:url";
import { managedLogin, terminalApprove } from "../lib/codex-local.mjs";
import { allowedEnvironment, allowedQuestion, askOptions, askTurn } from "../lib/codex-ask.mjs";

const fixtureEnv = { PATH: "", SystemRoot: process.env.SystemRoot };

// Runs in a separate Node process. Assert the actual line protocol, not a transcript of the client.
function fakeServer(scenario, mode) {
  const assert = require("node:assert/strict");
  const lines = require("node:readline").createInterface({ input: process.stdin });
  function reply(packet) { process.stdout.write(JSON.stringify(packet) + "\n"); }
  let stage = "initialize";
  lines.on("line", line => {
    const { id, method, params } = JSON.parse(line);
    assert.equal(method, stage);
    if (method === "initialize") {
      assert.ok(params.clientInfo.name);
      stage = "initialized";
      reply({ id, result: { userAgent: "synthetic" } });
    } else if (method === "initialized") {
      assert.equal(id, undefined);
      stage = "account/read";
    } else if (method === "account/read") {
      assert.deepEqual(params, { refreshToken: false });
      const first = id === 2;
      assert.ok(first || id === 4);
      const account = scenario === "other" ? { type: "apiKey" }
        : scenario === "existing" || (!first && scenario !== "missing") ? { type: "chatgpt" } : null;
      stage = first && !account ? "account/login/start" : "done";
      reply({ id, result: { account } });
    } else if (method === "account/login/start") {
      assert.deepEqual(params, { type: mode });
      stage = "account/login/cancel";
      if (scenario === "error") {
        stage = "done";
        return reply({ id, error: { message: "synthetic private detail" } });
      }
      const result = { type: mode, loginId: "local-fixture",
        authUrl: "https://auth.openai.com/oauth/authorize?example=true",
        verificationUrl: "https://auth.openai.com/codex/device", userCode: "DEMO-ONLY" };
      if (scenario === "untrusted") result.authUrl = "https://chatgpt.com.invalid/";
      if (scenario === "credentials") result.authUrl = "https://example.invalid@chatgpt.com/";
      if (scenario === "http") result.authUrl = "http://chatgpt.com/example";
      if (scenario === "port") result.authUrl = "https://auth.openai.com:8443/example";
      if (scenario === "mismatch") result.type = "chatgptDeviceCode";
      if (scenario === "badCode") result.userCode += "\n";
      if (scenario === "wrongSite") result.verificationUrl += "/other";
      if (scenario === "chatgpt") result.authUrl = "https://chatgpt.com/example";
      reply({ id, result });
      if (!["ok", "chatgpt", "missing", "rejected"].includes(scenario)) return;
      reply({ id, result }); // repeated response must not open a second window or show a second code
      reply({ method: "account/login/completed", params: { loginId: "unrelated", success: false } });
      stage = scenario === "rejected" ? "done" : "account/read";
      reply({ method: "account/login/completed", params: {
        loginId: result.loginId, success: scenario !== "rejected",
      } });
    } else if (method === "account/login/cancel") {
      assert.deepEqual(params, { loginId: "local-fixture" });
      stage = "done";
    } else assert.fail("unexpected request");
  });
  lines.on("close", () => assert.equal(stage, "done"));
}

async function run(scenario, mode = "chatgpt") {
  const child = spawn(process.execPath, ["--input-type=commonjs", "-e",
    "(" + fakeServer.toString() + ")(...process.argv.slice(1))", scenario, mode],
  { stdio: ["pipe", "pipe", "ignore"], shell: false, env: fixtureEnv });
  const exit = once(child, "close");
  const controller = new AbortController();
  let opened = 0;
  let shown = 0;
  const outcome = await managedLogin(child, mode, {
    signal: controller.signal, timeout: scenario === "timeout" ? 1000 : 5000,
    open(url, fail) {
      opened++;
      if (scenario === "cancel") controller.abort();
      if (scenario === "openFailed") fail();
    },
    display(url, code) {
      assert.equal(url, "https://auth.openai.com/codex/device");
      assert.equal(code, "DEMO-ONLY");
      shown++;
    },
  });
  assert.equal((await exit)[0], 0, scenario);
  return [outcome, opened, shown];
}

test("browser and device managed logins require matching completion and re-read", async () => {
  assert.deepEqual(await run("ok"), ["connected", 1, 0]);
  assert.deepEqual(await run("chatgpt"), ["connected", 1, 0]);
  assert.deepEqual(await run("ok", "chatgptDeviceCode"), ["connected", 0, 1]);
  assert.deepEqual(await run("missing"), ["failed", 1, 0]);
  assert.deepEqual(await run("rejected"), ["failed", 1, 0]);
  assert.deepEqual(await run("error"), ["failed", 0, 0]);
});

test("neither existing ChatGPT nor a different account starts another login", async () => {
  assert.deepEqual(await run("existing"), ["connected", 0, 0]);
  assert.deepEqual(await run("other"), ["existing", 0, 0]);
});

test("disallowed destinations and malformed codes fail before display", async () => {
  for (const scenario of ["untrusted", "credentials", "http", "port", "mismatch"]) {
    assert.deepEqual(await run(scenario), ["failed", 0, 0]);
  }
  for (const scenario of ["badCode", "wrongSite"]) {
    assert.deepEqual(await run(scenario, "chatgptDeviceCode"), ["failed", 0, 0]);
  }
});

test("cancellation, timeout and browser failure explicitly cancel the same request", async () => {
  assert.deepEqual(await run("cancel"), ["cancelled", 1, 0]);
  assert.deepEqual(await run("openFailed"), ["failed", 1, 0]);
  assert.deepEqual(await run("timeout"), ["timeout", 1, 0]);
});

test("an unavailable executable fails without exposing the system error", async () => {
  const child = spawn(process.execPath + ".unavailable-fixture", [], {
    stdio: ["pipe", "pipe", "ignore"], shell: false, env: fixtureEnv,
  });
  assert.equal(await managedLogin(child, "chatgpt", {
    signal: new AbortController().signal, timeout: 2000,
  }), "failed");
});

test("redirected seller CLI rejects login silently without a Codex executable", () => {
  const entry = fileURLToPath(new URL("../bin/alibaba-seller.mjs", import.meta.url));
  const result = spawnSync(process.execPath, [entry, "codex-local", "device"], {
    env: fixtureEnv, encoding: "utf8",
  });
  assert.equal(result.status, 77);
  assert.equal(result.stdout + result.stderr, "");
});

test("the local seller bridge refuses to start without a TTY", () => {
  const entry = fileURLToPath(new URL("../bin/alibaba-seller.mjs", import.meta.url));
  const result = spawnSync(process.execPath, [entry, "codex-local", "serve"], {
    env: fixtureEnv, encoding: "utf8", timeout: 20000,
  });
  assert.equal(result.status, 77);
  assert.equal(result.stdout + result.stderr, "");
});

// Terminal approval, driven through fake streams: no pty is needed because the prompt is parsed
// here, not by readline. Bytes that arrive inside a request's 150 ms arming window count as
// residual input, so wait for the code to appear before typing.
const approvalQuestion = "What is 2 + 2?";
const approvalEvents = ["data", "end", "close", "error"];
const approvalBaseline = { data: 0, end: 0, close: 0, error: 0, abort: 0 };
const KEY_DELAY_MS = 5;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const promptCode = /验证码 ([A-Z0-9]{4})/;
const approvalAlphabet = "ACDEFHJKMNPRTUVWXY3479";

function approvalStreams({ tty = false } = {}) {
  const input = new PassThrough();
  input.isTTY = tty;
  const raw = [];
  if (tty) {
    input.isRaw = false;
    input.setRawMode = mode => {
      raw.push(mode);
      input.isRaw = mode;
    };
  }
  const output = new PassThrough();
  let text = "";
  output.on("data", chunk => { text += chunk; });
  return { input, output, raw, text: () => text };
}

function listenerCounts(input, signal) {
  return {
    ...Object.fromEntries(approvalEvents.map(event => [event, input.listenerCount(event)])),
    abort: signal ? getEventListeners(signal, "abort").length : 0,
  };
}

function occurrences(text, value) {
  return text.split(value).length - 1;
}

function matchCode(text) {
  return promptCode.exec(text)?.[1] || "";
}

// A different code of the same shape, so a wrong line cannot accidentally be the printed one.
function otherCode(code) {
  const next = (approvalAlphabet.indexOf(code[0]) + 1) % approvalAlphabet.length;
  return approvalAlphabet[next] + code.slice(1);
}

// Starts a request, waits for its prompt and reports the code the terminal shows for it.
async function askApproval(streams, { signal = new AbortController().signal, question = approvalQuestion, code } = {}) {
  const from = streams.text().length;
  const promise = terminalApprove(question, signal, { input: streams.input, output: streams.output, code });
  for (let attempt = 0; attempt < 100 && !matchCode(streams.text().slice(from)); attempt += 1) await sleep(5);
  return { promise, code: matchCode(streams.text().slice(from)), signal };
}

async function answer(streams, bytes) {
  await sleep(KEY_DELAY_MS);
  streams.input.write(bytes);
}

// Resolves with the settled value, or null when the promise is still waiting after `ms`.
async function within(promise, ms) {
  const pending = Symbol("pending");
  let timer;
  try {
    const raced = await Promise.race([promise, new Promise(resolve => {
      timer = setTimeout(() => resolve(pending), ms);
      // A pending approval has no other live handle on Node 22. Keep this
      // deadline referenced until it wins or the finally block clears it.
    })]);
    return raced === pending ? null : raced;
  } finally {
    clearTimeout(timer);
  }
}

test("a code queued before the prompt or typed inside the arming window is residual input", { timeout: 5000 }, async () => {
  for (const tty of [false, true]) {
    // 1. the code is already buffered on the stream before the request exists
    const queued = approvalStreams({ tty });
    const queuedSignal = new AbortController().signal;
    const queuedCode = tty ? "K7MY" : "K7MX";
    queued.input.write(queuedCode + "\n");
    assert.equal(await within(terminalApprove(approvalQuestion, queuedSignal, {
      input: queued.input, output: queued.output, code: queuedCode,
    }), 1000), false, "queued (tty=" + tty + ")");
    assert.equal(occurrences(queued.text(), "取消"), 1, "queued (tty=" + tty + ")");
    assert.ok(queued.text().includes("显示前收到的输入"), "queued (tty=" + tty + ")");
    assert.deepEqual(listenerCounts(queued.input, queuedSignal), approvalBaseline, "queued (tty=" + tty + ")");

    // 2. bytes that arrive before the 150 ms window closes (here in the same tick as the prompt)
    //    are residual too.
    const fast = approvalStreams({ tty });
    const fastSignal = new AbortController().signal;
    const pending = terminalApprove(approvalQuestion, fastSignal, { input: fast.input, output: fast.output });
    assert.equal(matchCode(fast.text()), "");
    fast.input.write("yes\n");
    assert.equal(await within(pending, 1000), false, "early (tty=" + tty + ")");
    assert.equal(occurrences(fast.text(), "取消"), 1, "early (tty=" + tty + ")");
    assert.ok(fast.text().includes("显示前收到的输入"), "early (tty=" + tty + ")");
    assert.deepEqual(listenerCounts(fast.input, fastSignal), approvalBaseline, "early (tty=" + tty + ")");
  }
});

test("a code typed without Enter never approves when the stream ends", { timeout: 5000 }, async () => {
  for (const tty of [false, true]) {
    const streams = approvalStreams({ tty });
    const started = await askApproval(streams);
    await sleep(KEY_DELAY_MS);
    streams.input.write(started.code); // the code is on the stream, but Enter never comes
    await sleep(20);
    streams.input.end();
    assert.equal(await within(started.promise, 500), false, "no Enter (tty=" + tty + ")");
    assert.equal(occurrences(streams.text(), "取消"), 1, "no Enter (tty=" + tty + ")");
    assert.deepEqual(listenerCounts(streams.input, started.signal), approvalBaseline, "no Enter (tty=" + tty + ")");
  }
});

test("only the exact fresh code submitted with Enter approves a request", { timeout: 10000 }, async () => {
  for (const tty of [false, true]) {
    const streams = approvalStreams({ tty });
    const controller = new AbortController();

    const first = await askApproval(streams, { signal: controller.signal });
    await answer(streams, first.code + "\r");
    assert.equal(await first.promise, true, "\\r (tty=" + tty + ")");
    assert.equal(occurrences(streams.text(), "取消"), 0, "\\r (tty=" + tty + ")");
    assert.equal(occurrences(streams.text(), approvalQuestion), 1);

    // a second request on the same stream gets its own code and accepts "\n"
    const second = await askApproval(streams, { signal: controller.signal, question: "Second question" });
    assert.notEqual(second.code, first.code, "codes must differ (tty=" + tty + ")");
    await answer(streams, " " + second.code.toLowerCase() + " \n"); // trimmed, case-insensitive
    assert.equal(await second.promise, true, "\\n (tty=" + tty + ")");

    // the code that approved the first request is dead, even when it is forced back in
    const before = occurrences(streams.text(), "取消");
    assert.equal(await terminalApprove("Third question", controller.signal, {
      input: streams.input, output: streams.output, code: first.code,
    }), false, "reused code (tty=" + tty + ")");
    assert.equal(occurrences(streams.text(), "取消") - before, 1, "reused code (tty=" + tty + ")");
    assert.equal(occurrences(streams.text(), "验证码 " + first.code), 1, "a refused code is not printed again");
    assert.deepEqual(listenerCounts(streams.input, controller.signal), approvalBaseline);

    // y, yes and a wrong code are rejections, never approvals
    for (const reply of ["y", "yes", "YES", otherCode(second.code)]) {
      const wrong = approvalStreams({ tty });
      const wrongController = new AbortController();
      const started = await askApproval(wrong, { signal: wrongController.signal });
      await answer(wrong, reply + "\n");
      assert.equal(await within(started.promise, 500), false, JSON.stringify(reply) + " (tty=" + tty + ")");
      assert.equal(occurrences(wrong.text(), "取消"), 1, JSON.stringify(reply) + " (tty=" + tty + ")");
      assert.ok(wrong.text().includes("验证码 " + started.code), JSON.stringify(reply));
      assert.deepEqual(listenerCounts(wrong.input, wrongController.signal), approvalBaseline);
    }
  }
});

test("a forced code must be four characters of the alphabet and unused", { timeout: 5000 }, async () => {
  for (const code of ["ACD1", "acde", "ACD", "ACDEF", "ACD ", "", 1234]) {
    const streams = approvalStreams();
    const signal = new AbortController().signal;
    assert.equal(await terminalApprove(approvalQuestion, signal, {
      input: streams.input, output: streams.output, code,
    }), false, JSON.stringify(code));
    assert.equal(occurrences(streams.text(), "取消"), 1, JSON.stringify(code));
    assert.ok(streams.text().includes("Codex 问题预览： " + approvalQuestion), JSON.stringify(code));
    assert.equal(occurrences(streams.text(), "验证码 "), 0, "a refused code is never printed");
    assert.deepEqual(listenerCounts(streams.input, signal), approvalBaseline, JSON.stringify(code));
  }
});

test("control characters never reach the terminal through the preview", { timeout: 5000 }, async () => {
  const streams = approvalStreams();
  const { promise: pending, code } = await askApproval(streams, { question: "\u001b[31mSend\u0007 this\u0000?" });
  await answer(streams, code.toLowerCase() + "\n");
  assert.equal(await pending, true);
  assert.ok(!/[\u0000-\u001f\u007f]/.test(streams.text().split("\n")[0]));
  assert.ok(streams.text().includes("Codex 问题预览： [31mSend this?"));
});

test("Ctrl-C, Ctrl-D, EOF, a stream error, a close and an abort reject within 100 ms", { timeout: 10000 }, async () => {
  const triggers = [
    ["ctrl-c", ({ input }) => input.write("\u0003")],
    ["ctrl-d", ({ input }) => input.write("\u0004")],
    ["eof", ({ input }) => input.end()],
    ["stream error", ({ input }) => input.destroy(new Error("fixture"))],
    ["close", ({ input }) => input.destroy()],
    ["abort", ({ controller }) => controller.abort()],
  ];
  for (const tty of [false, true]) {
    for (const [name, trigger] of triggers) {
      const label = name + " (tty=" + tty + ")";
      const streams = approvalStreams({ tty });
      const controller = new AbortController();
      const started = await askApproval(streams, { signal: controller.signal });
      await sleep(KEY_DELAY_MS);
      const rawBefore = streams.raw.length;
      const before = occurrences(streams.text(), "取消");
      const startedAt = Date.now();
      trigger({ ...streams, controller });
      assert.equal(await within(started.promise, 100), false, label);
      assert.ok(Date.now() - startedAt < 100, label + " did not settle within 100 ms");
      assert.equal(occurrences(streams.text(), "取消") - before, 1, label);
      assert.deepEqual(listenerCounts(streams.input, controller.signal), approvalBaseline, label);
      if (tty) assert.deepEqual(streams.raw.slice(rawBefore), [false], label + " raw mode restored");
    }
  }

  // An already-aborted signal rejects without waiting for a prompt at all.
  const streams = approvalStreams();
  const controller = new AbortController();
  controller.abort();
  assert.equal(await terminalApprove(approvalQuestion, controller.signal, {
    input: streams.input, output: streams.output,
  }), false);
  assert.equal(occurrences(streams.text(), "取消"), 1);
  assert.equal(occurrences(streams.text(), "Codex 问题预览"), 1);
  assert.deepEqual(listenerCounts(streams.input, controller.signal), approvalBaseline);
});

test("a line typed after Ctrl-C can never approve the next request", { timeout: 5000 }, async () => {
  const streams = approvalStreams();
  const controller = new AbortController();
  const first = await askApproval(streams, { signal: controller.signal });
  await answer(streams, "\u0003");
  assert.equal(await first.promise, false);
  assert.equal(occurrences(streams.text(), "取消"), 1); // exactly one rejection for one Ctrl-C

  // Late keystrokes stay in the stream: a "yes" and the old code, typed after the prompt closed.
  streams.input.write("yes\n" + first.code + "\n");
  const second = await askApproval(streams, { signal: controller.signal, question: "Second question" });
  const outcome = await within(second.promise, 150);
  assert.notEqual(outcome, true, "buffered input approved a new request");
  if (outcome === null) {
    await sleep(KEY_DELAY_MS);
    streams.input.write(second.code + "\n"); // it still answers to its own code only
    assert.equal(await second.promise, true);
    assert.equal(occurrences(streams.text(), "取消"), 1);
  } else {
    assert.equal(outcome, false);
    assert.equal(occurrences(streams.text(), "取消"), 2);
  }
  assert.equal(occurrences(streams.text(), approvalQuestion), 1);
});

test("a duplicate Enter or a pasted second line is judged once and never leaks forward", { timeout: 5000 }, async () => {
  const streams = approvalStreams();
  const controller = new AbortController();
  const first = await askApproval(streams, { signal: controller.signal });
  await answer(streams, first.code + "\n\n"); // Enter twice in one chunk
  assert.equal(await first.promise, true);
  assert.equal(occurrences(streams.text(), "取消"), 0);
  assert.equal(occurrences(streams.text(), "验证码 " + first.code), 1);

  // The extra newline neither answers the next request nor rejects it.
  const second = await askApproval(streams, { signal: controller.signal, question: "Second question" });
  assert.equal(await within(second.promise, 120), null, "the extra newline reached the next request");
  await sleep(KEY_DELAY_MS);
  streams.input.write(second.code + "\r");
  assert.equal(await second.promise, true);

  // "yes\nCODE\n" pasted at once is rejected on its first line.
  const pasted = approvalStreams();
  const third = await askApproval(pasted);
  await answer(pasted, "yes\n" + third.code + "\n");
  assert.equal(await third.promise, false);
  assert.equal(occurrences(pasted.text(), "取消"), 1);
});

test("backspace corrects a typo while escapes, long lines and non-ASCII reject", { timeout: 5000 }, async () => {
  for (const tty of [false, true]) {
    const streams = approvalStreams({ tty });
    const started = await askApproval(streams);
    await sleep(KEY_DELAY_MS);
    streams.input.write(started.code.slice(0, 3) + "X\u007f" + started.code.slice(3) + "\r");
    assert.equal(await started.promise, true, "backspace (tty=" + tty + ")");
    if (tty) assert.ok(streams.text().includes("\b \b"), "the erased character is rubbed out");
  }

  for (const [name, bytes] of [
    ["escape", "\u001b[D\n"],
    ["non-ascii", "加拿大\n"],
    ["overlong", "X".repeat(17)],
  ]) {
    const streams = approvalStreams();
    const started = await askApproval(streams);
    await sleep(KEY_DELAY_MS);
    streams.input.write(bytes);
    assert.equal(await within(started.promise, 500), false, name);
    assert.equal(occurrences(streams.text(), "取消"), 1, name);
  }
});

test("every prompt leaves the input stream, raw mode and the signal exactly as it found them", { timeout: 10000 }, async () => {
  for (const tty of [false, true]) {
    const streams = approvalStreams({ tty });
    const controller = new AbortController();
    assert.deepEqual(listenerCounts(streams.input, controller.signal), approvalBaseline, "tty=" + tty);

    let issued = "";
    const steps = [
      ["approve", started => started.code + "\n", true],
      ["reject", () => "no\n", false],
      ["ctrl-c", () => "\u0003", false],
      ["abort", null, false],
      ["end", null, false],
    ];
    for (const [name, typed, approved] of steps) {
      const label = name + " (tty=" + tty + ")";
      const rawBefore = streams.raw.length;
      const before = occurrences(streams.text(), "取消");
      const step = new AbortController(); // an abort is permanent, so each call gets its own signal
      const started = await askApproval(streams, { signal: step.signal, question: name + " question" });
      await sleep(KEY_DELAY_MS);
      if (name === "abort") step.abort();
      else if (name === "end") streams.input.end();
      else streams.input.write(typed(started));
      assert.equal(await within(started.promise, 500), approved, label);
      // 每个被拒绝的呼叫恰好有一个“取消”，没有一个需要批准
      assert.equal(occurrences(streams.text(), "取消") - before, approved ? 0 : 1, label);
      assert.deepEqual(listenerCounts(streams.input, step.signal), approvalBaseline, label);
      if (tty) assert.deepEqual(streams.raw.slice(rawBefore), [true, false], label + " raw mode round trip");
      if (name === "approve") issued = started.code;
    }

    // A refused forced code rejects before the terminal is touched at all.
    const rawBefore = streams.raw.length;
    assert.equal(await terminalApprove(approvalQuestion, controller.signal, {
      input: streams.input, output: streams.output, code: issued,
    }), false);
    assert.equal(streams.raw.length, rawBefore, "no raw mode for a refused code");
    assert.deepEqual(listenerCounts(streams.input, controller.signal), approvalBaseline);
  }
});


const cwd = "/synthetic/empty";
const prompt = "What is 2 + 2?";
const account = { type: "chatgpt", planType: "pro", email: "private@example.invalid" };
const thread = {
  thread: { id: "T", ephemeral: true }, cwd, modelProvider: "openai", approvalPolicy: "never",
  sandbox: { type: "readOnly", networkAccess: false }, instructionSources: [],
};
const finalItem = { type: "agentMessage", phase: "final_answer", text: "\u001b[33m4\u001b[0m\u0007" };
const item = (value = finalItem, threadId = "T", turnId = "U") => ({
  method: "item/completed", params: { threadId, turnId, item: value },
});
const done = (status = "completed", threadId = "T", id = "U") => ({
  method: "turn/completed", params: { threadId, turn: { id, status } },
});

async function simulate(events, overrides = {}) {
  const child = new EventEmitter();
  child.stdin = new PassThrough();
  child.stdout = new PassThrough();
  child.kill = () => child.stdout.end();
  const sent = [];
  child.stdin.on("data", data => sent.push(JSON.parse(data)));
  const controller = new AbortController();
  const result = askTurn(child, { cwd, prompt, signal: controller.signal, timeout: events ? 1000 : 10 });
  if (events) {
    const packets = [
      { id: 1, result: {} }, { id: 2, result: { account } },
      { id: 3, result: thread }, { id: 4, result: { turn: { id: "U", status: "inProgress" } } },
      ...events,
    ];
    for (const packet of packets) child.stdout.write(JSON.stringify(overrides[packet.id] ?? packet) + "\n");
    child.stdout.end();
  } else if (overrides.abort) controller.abort();
  const outcome = await result;
  child.emit("close");
  return { outcome, sent };
}

test("ask sends only one isolated question and displays only the confirmed final response", async () => {
  const { outcome, sent } = await simulate([
    item({ ...finalItem, phase: "commentary" }), item(finalItem, "other"), item(finalItem, "T", "other"),
    done("failed", "other"), done("failed", "T", "other"), item(), done(),
  ]);
  assert.deepEqual(outcome, { answer: "4" });
  assert.deepEqual(sent.map(x => x.method), ["initialize", "initialized", "account/read", "thread/start", "turn/start"]);
  assert.deepEqual(sent[2].params, { refreshToken: false });
  assert.equal(sent[3].params.cwd, cwd);
  assert.equal(sent[3].params.ephemeral, true);
  assert.equal(sent[3].params.sandbox, "read-only");
  assert.equal(sent[3].params.approvalPolicy, "never");
  assert.equal(sent[4].params.threadId, "T");
  assert.deepEqual(sent[4].params.input, [{ type: "text", text: prompt, text_elements: [] }]);
  assert.deepEqual(sent[4].params.sandboxPolicy, thread.sandbox);
});

test("ask refuses absent, key, free and unknown accounts without attempting login", async () => {
  for (const value of [null, { type: "apiKey" }, { ...account, planType: "free" }, { type: "chatgpt" }]) {
    const { sent, outcome } = await simulate([], { 2: { id: 2, result: { account: value } } });
    assert.deepEqual(outcome, { failure: "account" });
    assert.equal(sent.at(-1).method, "account/read");
  }
});

test("ask fails closed when thread policy, working directory or provider differs", async () => {
  for (const change of [{ cwd: "/other" }, { thread: { id: "T", ephemeral: false } }, { modelProvider: "other" },
    { approvalPolicy: "on-request" }, { sandbox: { type: "readOnly", networkAccess: true } },
    { instructionSources: ["private"] }]) {
    const { sent, outcome } = await simulate([], { 3: { id: 3, result: { ...thread, ...change } } });
    assert.deepEqual(outcome, { failure: "thread" });
    assert.equal(sent.at(-1).method, "thread/start");
  }
});

test("ask rejects tools, RPC errors and interrupted turns without leaking raw detail", async () => {
  for (const event of [item({ type: "commandExecution" }), { method: "item/tool/requestApproval", id: 10 }]) {
    assert.deepEqual((await simulate([event, item(), done()])).outcome, { failure: "tool" });
  }
  for (const event of [done("failed"), done("interrupted"), { method: "error", params: { message: "private" } }]) {
    assert.deepEqual((await simulate([item(), event])).outcome, { failure: "turn" });
  }
  const limited = { id: 4, error: { message: "private quota detail" } };
  assert.deepEqual((await simulate([], { 4: limited })).outcome, { failure: "turn" });
  assert.deepEqual((await simulate([], { 1: { id: 9, result: {} } })).outcome, { failure: "transport" });
});

test("ask never returns a partial, duplicate, empty or unmatched answer", async () => {
  for (const events of [[item()], [done()], [item(), item(), done()], [item(), done("completed", "T", "other")],
    [item(finalItem, "other"), done()], [item({ ...finalItem, text: " " }), done()],
    [item({ ...finalItem, phase: "commentary" }), done()]]) {
    assert.deepEqual((await simulate(events)).outcome, { failure: "missing" });
  }
});

test("ask cancellation and timeout release a silent client", async () => {
  assert.deepEqual((await simulate(null, { abort: true })).outcome, { failure: "cancelled" });
  assert.deepEqual((await simulate(null)).outcome, { failure: "timeout" });
});

test("ask rejects redirected input, unsafe questions and inherited authentication overrides", () => {
  const entry = fileURLToPath(new URL("../bin/alibaba-seller.mjs", import.meta.url));
  const result = spawnSync(process.execPath, [entry, "codex-local", "ask"], { env: fixtureEnv, input: prompt, encoding: "utf8" });
  assert.equal(result.status, 77);
  assert.equal(result.stdout + result.stderr, "");
  for (const value of ["", " \n", "a\nb", "x".repeat(2001), "@file", "/run", "token=example", "sk-example"]) {
    assert.equal(allowedQuestion(value), false);
  }
  assert.ok(allowedQuestion(prompt));
  for (const key of ["OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "CODEX_HOME", "NODE_DEBUG"]) {
    assert.equal(allowedEnvironment({ [key]: "fixture" }), false);
  }
  const { options, args } = askOptions(cwd);
  assert.ok(allowedEnvironment(options.env));
  assert.equal(options.shell, false);
  assert.equal(options.cwd, cwd);
  assert.ok(args.includes("mcp_servers={}"));
  assert.ok(args.includes('web_search="disabled"'));
  assert.ok(!args.includes(prompt));
});
