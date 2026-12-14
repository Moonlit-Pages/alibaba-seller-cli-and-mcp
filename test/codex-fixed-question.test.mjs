// The seller workspace panel may send one fixed synthetic question only. These tests pin that policy
// on the real bridge over a real socket: only ask/approve are fakes, and no Codex process is started.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { request } from "node:http";
import { fileURLToPath } from "node:url";
import { FIXED_QUESTION, allowedQuestion, isFixedQuestion } from "../lib/codex-ask.mjs";
import { createBridge } from "../lib/codex-bridge.mjs";

const root = fileURLToPath(new URL("../workspace", import.meta.url));
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function call(origin, path, { method = "GET", token, headers = {}, body } = {}) {
  const { hostname, port } = new URL(origin);
  return new Promise((resolve, reject) => {
    const req = request({ host: hostname, port, path, method,
      headers: { ...(token ? { "x-seller-bridge": token } : {}), ...headers } }, res => {
      let text = "";
      res.setEncoding("utf8");
      res.on("data", chunk => { text += chunk; });
      res.on("end", () => {
        let json = null;
        try { json = JSON.parse(text); } catch { /* not JSON */ }
        resolve({ status: res.statusCode, headers: res.headers, text, json });
      });
    });
    req.on("error", reject);
    if (body !== undefined) req.write(body);
    req.end();
  });
}

function post(origin, path, token, value, headers = {}) {
  return call(origin, path, {
    method: "POST", token,
    headers: { "content-type": "application/json", ...headers },
    body: typeof value === "string" ? value : JSON.stringify(value),
  });
}

async function mint(bridge) {
  const res = await call(bridge.origin, "/codex/keys", { token: bridge.token });
  assert.equal(res.status, 200);
  assert.equal(typeof res.json.key, "string");
  return res.json.key;
}

// A bridge with the production default policy and fakes that record exactly what they were asked.
async function setup(t, { answer = "SELLER_CODEX_5343", approve = true } = {}) {
  const seen = { approve: 0, previews: [], asks: 0, prompts: [], aborts: 0 };
  const events = [];
  const bridge = await createBridge({
    root,
    approve: async (question, signal) => {
      seen.approve++;
      seen.previews.push(question);
      if (signal.aborted) { seen.aborts++; return false; }
      return approve;
    },
    ask: async (question, signal) => {
      seen.asks++;
      seen.prompts.push(question);
      assert.equal(signal.aborted, false);
      return { answer };
    },
    notify: event => events.push(event),
  });
  t.after(() => bridge.close());
  return { bridge, seen, events };
}

async function waitFor(fetchBody, predicate, ms = 5000) {
  const end = Date.now() + ms;
  let last = null;
  while (Date.now() < end) {
    const body = await fetchBody();
    last = body;
    if (predicate(body)) return body;
    await sleep(20);
  }
  throw new Error("timed out; last body " + JSON.stringify(last));
}

test("the fixed question is one exact line that passes the ordinary question policy", () => {
  assert.equal(FIXED_QUESTION,
    "Add 1729 and 3614. Reply only in the format SELLER_CODEX_<sum> using digits. Do not use tools.");
  assert.equal(FIXED_QUESTION.trim(), FIXED_QUESTION, "no leading or trailing whitespace");
  assert.equal(FIXED_QUESTION.includes("\n"), false, "one line");
  assert.equal(isFixedQuestion(FIXED_QUESTION), true);
  assert.equal(isFixedQuestion(FIXED_QUESTION + " "), false, "a trailing space is not the fixed question");
  assert.equal(isFixedQuestion(" " + FIXED_QUESTION), false);
  assert.equal(isFixedQuestion(FIXED_QUESTION.slice(0, -1)), false);
  assert.equal(isFixedQuestion(FIXED_QUESTION.toLowerCase()), false, "case variants are not the fixed question");
  assert.equal(isFixedQuestion(""), false);
  assert.equal(isFixedQuestion(undefined), false);
  assert.equal(isFixedQuestion(null), false);
  assert.equal(allowedQuestion(FIXED_QUESTION), true, "the fixed question is otherwise safe to send");
});

test("the default bridge refuses every other question and never approves or asks", async t => {
  const { bridge, seen, events } = await setup(t);
  const refused = [
    "What is 2 + 2?", // a different question
    FIXED_QUESTION + " ", // trailing whitespace
    " " + FIXED_QUESTION, // leading whitespace
    FIXED_QUESTION.replace("1729", "1730"), // one digit changed
    FIXED_QUESTION.toLowerCase(), // case variant
    FIXED_QUESTION.slice(0, -1), // truncated
    FIXED_QUESTION + FIXED_QUESTION, // doubled
    "\n" + FIXED_QUESTION + "\n", // padded with newlines
    "",
    " ",
    42,
    null,
    [FIXED_QUESTION],
    { text: FIXED_QUESTION },
  ];
  for (const question of refused) {
    const res = await post(bridge.origin, "/codex/requests", bridge.token, { question });
    assert.equal(res.status, 400, JSON.stringify(question));
    assert.deepEqual(res.json, { error: "question" }, JSON.stringify(question));
  }
  // An empty body is no question at all: the bridge refuses it the same way.
  const empty = await post(bridge.origin, "/codex/requests", bridge.token, "");
  assert.equal(empty.status, 400);
  assert.deepEqual(empty.json, { error: "question" });
  const noQuestionField = await post(bridge.origin, "/codex/requests", bridge.token, { clientKey: "x" });
  assert.equal(noQuestionField.status, 400);
  assert.deepEqual(noQuestionField.json, { error: "question" });

  await sleep(50);
  assert.equal(seen.approve, 0, "no terminal approval was ever requested");
  assert.equal(seen.asks, 0, "nothing ran");
  assert.deepEqual(events, [], "no request event was emitted");
  // The single-request slot was never taken: the fixed question is still accepted afterwards.
  const accepted = await post(bridge.origin, "/codex/requests", bridge.token, { question: FIXED_QUESTION });
  assert.equal(accepted.status, 201);
});

test("the exact fixed question is approved once and asked once with that text", async t => {
  const { bridge, seen, events } = await setup(t, { answer: "SELLER_CODEX_5343" });
  const created = await post(bridge.origin, "/codex/requests", bridge.token, { question: FIXED_QUESTION });
  assert.equal(created.status, 201);
  assert.equal(created.json.preview, FIXED_QUESTION);
  assert.equal(created.json.state, "awaiting-approval");

  const answered = await waitFor(async () =>
    (await call(bridge.origin, `/codex/requests/${created.json.id}`, { token: bridge.token })).json,
  body => body.state === "answered");
  assert.equal(answered.answer, "SELLER_CODEX_5343", "the runner's answer is returned unchanged");
  assert.deepEqual(seen.previews, [FIXED_QUESTION], "approve saw exactly the fixed question");
  assert.deepEqual(seen.prompts, [FIXED_QUESTION], "ask saw exactly the fixed question");
  assert.equal(seen.approve, 1);
  assert.equal(seen.asks, 1);
  assert.deepEqual(events.map(event => event.type), ["request", "answered"]);
});

// The answer shown is whatever the runner returned: nothing in the bridge or the page computes a sum.
test("a different fake runner answer is returned unchanged, so nothing is computed or hardcoded", async t => {
  for (const answer of ["SELLER_CODEX_5343", "OTHER"]) {
    const { bridge, seen } = await setup(t, { answer });
    const created = await post(bridge.origin, "/codex/requests", bridge.token, { question: FIXED_QUESTION });
    assert.equal(created.status, 201);
    const answered = await waitFor(async () =>
      (await call(bridge.origin, `/codex/requests/${created.json.id}`, { token: bridge.token })).json,
    body => body.state === "answered");
    assert.equal(answered.answer, answer);
    assert.equal(seen.asks, 1);
  }
});

test("a second POST cannot run the same consumed request again", async t => {
  const { bridge, seen } = await setup(t, { answer: "SELLER_CODEX_5343" });
  const key = await mint(bridge);
  const created = await post(bridge.origin, "/codex/requests", bridge.token, { question: FIXED_QUESTION, clientKey: key });
  assert.equal(created.status, 201);

  const answered = await waitFor(async () =>
    (await call(bridge.origin, `/codex/requests/${created.json.id}`, { token: bridge.token })).json,
  body => body.state === "answered");
  assert.equal(answered.answer, "SELLER_CODEX_5343");
  assert.equal(seen.asks, 1);
  assert.equal(seen.approve, 1);

  // The same key names the same finished record: 200 with the same id, and nothing is re-run.
  const replay = await post(bridge.origin, "/codex/requests", bridge.token, { question: FIXED_QUESTION, clientKey: key });
  assert.equal(replay.status, 200);
  assert.deepEqual(replay.json, { id: created.json.id, state: "answered", expiresAt: created.json.expiresAt });
  assert.equal("answer" in replay.json, false, "a replay never re-exposes the answer");
  // The delivered record is gone: a further POST of it is refused rather than re-run.
  assert.equal((await post(bridge.origin, "/codex/requests", bridge.token, { question: FIXED_QUESTION, clientKey: key })).status, 200);
  assert.equal(seen.approve, 1, "the terminal approval was not requested twice");
  assert.equal(seen.asks, 1, "the runner ran exactly once");
  assert.equal(seen.prompts.length, 1);
});

test("a wrong Host or Origin is refused before the fixed question is accepted", async t => {
  const { bridge, seen, events } = await setup(t);
  const wrongHost = await call(bridge.origin, "/codex/requests", {
    method: "POST", token: bridge.token,
    headers: { host: "localhost:" + new URL(bridge.origin).port, "content-type": "application/json" },
    body: JSON.stringify({ question: FIXED_QUESTION }),
  });
  assert.equal(wrongHost.status, 421);
  assert.deepEqual(wrongHost.json, { error: "host" });

  const wrongOrigin = await post(bridge.origin, "/codex/requests", bridge.token,
    { question: FIXED_QUESTION }, { origin: "http://127.0.0.1:1" });
  assert.equal(wrongOrigin.status, 403);
  assert.deepEqual(wrongOrigin.json, { error: "origin" });

  const foreignToken = await post(bridge.origin, "/codex/requests", "x".repeat(43), { question: FIXED_QUESTION });
  assert.equal(foreignToken.status, 403);
  assert.deepEqual(foreignToken.json, { error: "token" });

  assert.equal(seen.approve, 0);
  assert.equal(seen.asks, 0);
  assert.deepEqual(events, []);
});

// Production must keep the default policy: a permissive allowQuestion here would reopen free questions.
test("the production createBridge call in codex-local.mjs keeps the fixed-question default", () => {
  const file = fileURLToPath(new URL("../lib/codex-local.mjs", import.meta.url));
  const source = readFileSync(file, "utf8");
  const start = source.indexOf("createBridge({");
  assert.ok(start !== -1, "codex-local.mjs calls createBridge");
  const call_ = source.slice(start, source.indexOf("})", start));
  assert.equal(call_.includes("allowQuestion"), false, "no permissive question policy is passed");
  // The wired pieces are exactly the existing ones: the isolated runner and the terminal approval.
  assert.match(call_, /ask: runIsolatedAsk/);
  assert.match(call_, /approve: terminalApprove/);
});
