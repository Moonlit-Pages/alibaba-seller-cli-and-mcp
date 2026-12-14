import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { join } from "node:path";
import { allowedQuestion, failures, isFixedQuestion } from "./codex-ask.mjs";

// The page is fully static; it may only talk back to this same origin.
const CSP = "default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self'; " +
  "script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'";
const FILES = new Map([
  ["/", ["index.html", "text/html; charset=utf-8", true]],
  ["/index.html", ["index.html", "text/html; charset=utf-8", true]],
  ["/app.js", ["app.js", "text/javascript; charset=utf-8", true]],
  ["/model.js", ["model.js", "text/javascript; charset=utf-8", true]],
  ["/bridge.js", ["bridge.js", "text/javascript; charset=utf-8", true]],
  ["/style.css", ["style.css", "text/css; charset=utf-8", false]],
]);
const LIMIT = 4096;
const SWEEP_MS = 250;
const LIVE = new Set(["awaiting-approval", "running"]);

// One local page, one in-flight question, one terminal approval. The token never leaves this process
// except in the printed URL fragment, and no answer, question or token is written to disk or logs.
// `allowQuestion` narrows what may be asked further than `allowedQuestion` does; by default only the
// fixed synthetic trial question is accepted, and both checks must pass.
export async function createBridge({ root, ask, approve, notify = () => {}, allowQuestion = isFixedQuestion, ttlMs = 120000, heartbeatMs = 30000, now = Date.now }) {
  if (typeof root !== "string" || !root || typeof ask !== "function" || typeof approve !== "function") {
    throw new TypeError("createBridge: root, ask and approve are required");
  }
  const token = randomBytes(32).toString("base64url");
  const requests = new Map();
  const keys = new Map(); // clientKey -> request id, so a lost create reply can be resolved to its record
  // Keys are minted by this bridge, not by the page: base64url(epoch | 16 random bytes | 16-byte MAC).
  // The MAC proves the bridge issued the key, and the epoch makes "a key whose lookup missed" a
  // property of the key itself instead of an entry in a list that could be evicted.
  //
  // A key whose lookup missed is retired: the create POST it belonged to may still be on its way and
  // arrive later. Refusing it keeps the page's 404 a real promise that nothing was recorded, so a late
  // POST can never become a record the page does not track. The retired set is bounded: when it would
  // overflow, the epoch advances and the set is cleared — every key minted before it is refused for
  // creation from then on, with no state at all and no reliance on a clock.
  const sessionSecret = randomBytes(32);
  const retired = new Set();
  const RETIRED_LIMIT = 64;
  let epoch = 0;
  let current = null; // id holding the single-request slot
  let closed = false;
  let port = 0;
  let origin = "";
  const server = createServer((req, res) => {
    handle(req, res).catch(() => {
      if (!res.headersSent) send(res, 400, { error: "request" });
      else res.end();
    });
  });

  function headers(extra = {}) {
    return {
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
      "X-Frame-Options": "DENY",
      ...extra,
    };
  }

  function send(res, status, payload, extra = {}) {
    const body = payload === undefined ? "" : JSON.stringify(payload);
    res.writeHead(status, headers({
      "Content-Type": "application/json; charset=utf-8",
      "Content-Length": Buffer.byteLength(body),
      ...extra,
    }));
    res.end(body);
  }

  function sameToken(value) {
    if (typeof value !== "string") return false;
    const given = Buffer.from(value);
    const expected = Buffer.from(token);
    return given.length === expected.length && timingSafeEqual(given, expected);
  }

  async function handle(req, res) {
    req.on("error", () => {});
    if (req.headers.host !== `127.0.0.1:${port}`) return send(res, 421, { error: "host" });
    if (req.method === "OPTIONS") return send(res, 403, { error: "method" });
    // The request target is matched literally: no URL normalisation, so encoded or dotted traversal
    // stays a plain miss instead of resolving to an allowed name.
    const target = typeof req.url === "string" ? req.url : "";
    if (!target.startsWith("/")) return send(res, 400, { error: "path" });
    const end = target.indexOf("?");
    const pathname = end === -1 ? target : target.slice(0, end);
    const search = end === -1 ? "" : target.slice(end);
    if (/[\x00-\x20\\]/.test(pathname)) return send(res, 404);
    if (pathname.startsWith("/codex/")) return api(req, res, pathname, search);
    if (req.method !== "GET") return send(res, 404);
    const entry = FILES.get(pathname);
    if (!entry) return send(res, 404);
    let data;
    try {
      data = await readFile(join(root, entry[0]));
    } catch {
      return send(res, 404);
    }
    res.writeHead(200, headers({
      "Content-Type": entry[1],
      "Content-Length": data.length,
      ...(entry[2] ? { "Content-Security-Policy": CSP } : {}),
    }));
    res.end(data);
  }

  async function api(req, res, pathname, search) {
    if (!sameToken(req.headers["x-seller-bridge"])) return send(res, 403, { error: "token" });
    if (req.headers.origin !== undefined && req.headers.origin !== origin) return send(res, 403, { error: "origin" });
    // The page asks the server for the key of each attempt; it never invents one, so a key can always
    // be traced back to the epoch and no key exists that this bridge did not issue.
    if (pathname === "/codex/keys") {
      if (req.method !== "GET") return send(res, 404);
      return send(res, 200, { key: mintKey() });
    }
    if (pathname === "/codex/requests") {
      if (req.method === "POST") return createRequest(req, res);
      // A key lookup never creates, never runs and never returns an answer: it only names the record the
      // key already belongs to, so a page whose create reply was lost can re-attach to it.
      if (req.method === "GET") return lookupRequest(res, search);
      return send(res, 404);
    }
    const cancel = /^\/codex\/requests\/([^/]+)\/cancel$/.exec(pathname);
    if (cancel) return req.method === "POST" ? cancelRequest(req, res, cancel[1]) : send(res, 404);
    const single = /^\/codex\/requests\/([^/]+)$/.exec(pathname);
    if (single) return req.method === "GET" ? readRequest(res, single[1]) : send(res, 404);
    return send(res, 404);
  }

  // Body: exact JSON media type, at most 4096 bytes, parseable. An empty body means "{}".
  function readBody(req) {
    return new Promise(resolve => {
      const chunks = [];
      let size = 0;
      let settled = false;
      const done = value => {
        if (settled) return;
        settled = true;
        resolve(value);
      };
      const declared = Number(req.headers["content-length"]);
      if (Number.isFinite(declared) && declared > LIMIT) return done({ status: 413 });
      req.on("data", chunk => {
        if (settled) return;
        size += chunk.length;
        if (size > LIMIT) return done({ status: 413 });
        chunks.push(chunk);
      });
      req.on("end", () => done({ text: Buffer.concat(chunks).toString("utf8") }));
      req.on("error", () => done({ status: 413 }));
      req.on("aborted", () => done({ status: 413 }));
    });
  }

  async function json(req, res) {
    if ((req.headers["content-type"] || "").trim().toLowerCase() !== "application/json") {
      send(res, 415, { error: "content-type" });
      return null;
    }
    const body = await readBody(req);
    if (body.status) {
      send(res, body.status, { error: "body" }, body.status === 413 ? { Connection: "close" } : {});
      return null;
    }
    try {
      return body.text.trim() ? JSON.parse(body.text) : {};
    } catch {
      send(res, 400, { error: "json" });
      return null;
    }
  }

  const KEY_SHAPE = /^[A-Za-z0-9_-]{48}$/;
  const KEY_BYTES = 36; // 4 epoch + 16 random + 16 MAC

  function keyMac(body) {
    return createHmac("sha256", sessionSecret).update(body).digest().subarray(0, 16);
  }

  // A key is only valid if this bridge minted it: canonical base64url, 36 bytes, MAC over epoch|random.
  function parseKey(value) {
    if (typeof value !== "string" || !KEY_SHAPE.test(value)) return null;
    const raw = Buffer.from(value, "base64url");
    if (raw.length !== KEY_BYTES || raw.toString("base64url") !== value) return null;
    const body = raw.subarray(0, 20);
    if (!timingSafeEqual(keyMac(body), raw.subarray(20))) return null;
    return { value, epoch: body.readUInt32BE(0) };
  }

  function mintKey() {
    const body = Buffer.alloc(20);
    body.writeUInt32BE(epoch >>> 0, 0);
    randomBytes(16).copy(body, 4);
    return Buffer.concat([body, keyMac(body)]).toString("base64url");
  }

  async function createRequest(req, res) {
    const body = await json(req, res);
    if (body === null) return;
    const question = body && typeof body === "object" ? body.question : undefined;
    if (!allowedQuestion(question) || !allowQuestion(question)) return send(res, 400, { error: "question" });
    const clientKey = body && typeof body === "object" ? body.clientKey : undefined;
    let key = null;
    if (clientKey !== undefined) {
      key = parseKey(clientKey);
      // Only a key this bridge minted may name a request; anything else could never be verified later.
      if (!key) return send(res, 400, { error: "clientKey" });
    }
    // Idempotent before the busy check: the same key while its own request holds the slot returns that
    // record (200) rather than 409, and nothing is created or run again. This holds for keys of an old
    // epoch too — re-attaching to a record is not creating one.
    if (key) {
      const existing = requests.get(keys.get(key.value));
      if (existing) {
        return send(res, 200, { id: existing.id, state: existing.state, expiresAt: existing.expiresAt });
      }
      // A key whose lookup already missed may still be on its way from the page as a create POST:
      // refuse it, so the page's 404 stays true and no untracked record is ever created or run. A key
      // from a past epoch is refused the same way with no state at all.
      if (key.epoch < epoch || retired.has(key.value)) return send(res, 409, { error: "key-retired" });
    }
    if (current) return send(res, 409, { error: "busy" });
    const record = {
      id: randomBytes(16).toString("base64url"),
      question,
      clientKey: key === null ? null : key.value,
      state: "awaiting-approval",
      expiresAt: now() + ttlMs,
      lastSeen: now(),
      answeredAt: null,
      answer: null,
      message: null,
      finished: false,
      delivered: false,
      controller: new AbortController(),
    };
    requests.set(record.id, record);
    if (record.clientKey !== null) keys.set(record.clientKey, record.id);
    current = record.id;
    send(res, 201, { id: record.id, preview: question, state: record.state, expiresAt: record.expiresAt });
    notify({ type: "request", preview: question });
    void runApproval(record);
  }

  function lookupRequest(res, search) {
    const match = /^\?key=([A-Za-z0-9_-]{16,64})$/.exec(search);
    if (!match) return send(res, 404);
    // A key this bridge did not mint is a plain miss: it is never retired, so garbage cannot consume
    // the bounded set or move the epoch.
    const key = parseKey(match[1]);
    if (!key) return send(res, 404);
    const record = requests.get(keys.get(key.value));
    if (!record) {
      // Nothing owns this key: retire it so a create POST carrying it can no longer be recorded later.
      // A key from a past epoch is already refused for creation and needs no state. When the set is
      // full the epoch advances instead of evicting an entry, so no retired key is ever forgotten.
      if (key.epoch >= epoch) {
        retired.add(key.value);
        if (retired.size > RETIRED_LIMIT) {
          epoch += 1;
          retired.clear();
        }
      }
      return send(res, 404);
    }
    // State only: the answer is never re-exposed here, and this read never counts as its delivery.
    return send(res, 200, { id: record.id, state: record.state, expiresAt: record.expiresAt });
  }

  async function runApproval(record) {
    let approved = false;
    try {
      approved = await approve(record.question, record.controller.signal);
    } catch {
      approved = false;
    }
    if (record.state !== "awaiting-approval") return; // cancelled, expired or disconnected while waiting
    if (approved !== true) return finish(record, "rejected");
    record.state = "running";
    let result = null;
    try {
      result = await ask(record.question, record.controller.signal);
    } catch {
      result = { failure: "transport" };
    }
    if (record.state !== "running") return; // cancelled or disconnected while running
    const answer = result && typeof result.answer === "string" ? result.answer : "";
    if (answer) {
      record.state = "answered";
      record.answer = answer;
      record.answeredAt = now();
      notify({ type: "answered" });
      return;
    }
    record.message = failures[result?.failure] || failures.transport;
    finish(record, "failed");
    notify({ type: "failed" });
  }

  function finish(record, state) {
    if (record.finished) return false;
    record.finished = true;
    record.state = state;
    if (current === record.id) current = null;
    return true;
  }

  function readRequest(res, id) {
    const record = requests.get(id);
    if (!record) return send(res, 404);
    if (record.delivered) return send(res, 410);
    if (record.state === "answered") {
      // The answer is readable exactly once; that delivery also frees the slot.
      record.delivered = true;
      if (current === record.id) current = null;
      return send(res, 200, { id, state: "answered", expiresAt: record.expiresAt, answer: record.answer });
    }
    if (LIVE.has(record.state)) record.lastSeen = now();
    const payload = { id, state: record.state, expiresAt: record.expiresAt };
    if (record.message) payload.message = record.message;
    return send(res, 200, payload);
  }

  async function cancelRequest(req, res, id) {
    const body = await json(req, res);
    if (body === null) return;
    const record = requests.get(id);
    if (!record) return send(res, 404);
    if (!LIVE.has(record.state)) return send(res, 409, { error: "finished", state: record.state });
    finish(record, "cancelled");
    record.controller.abort();
    notify({ type: "cancelled" });
    return send(res, 200, { id, state: "cancelled" });
  }

  function sweep() {
    const at = now();
    for (const record of requests.values()) {
      if (record.finished) continue;
      if (record.state === "awaiting-approval" && at >= record.expiresAt) {
        finish(record, "expired");
        record.controller.abort();
        notify({ type: "expired" });
        continue;
      }
      if (record.state === "answered" && at - record.answeredAt >= ttlMs) {
        record.answer = null; // never delivered in time: drop it
        finish(record, "expired");
        notify({ type: "expired" });
        continue;
      }
      if (LIVE.has(record.state) && at - record.lastSeen >= heartbeatMs) {
        finish(record, "cancelled");
        record.controller.abort();
        notify({ type: "disconnected" });
      }
    }
  }

  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      server.off("error", reject);
      resolve();
    });
  });
  port = server.address().port;
  origin = `http://127.0.0.1:${port}`;
  const timer = setInterval(sweep, SWEEP_MS);
  timer.unref();

  return {
    url: `${origin}/#bridge=${token}`,
    token,
    origin,
    // Diagnostics for tests: the key state is finite by construction — one counter plus at most
    // RETIRED_LIMIT keys.
    keyState: () => ({ epoch, retired: retired.size }),
    async close() {
      if (closed) return;
      closed = true;
      clearInterval(timer);
      for (const record of requests.values()) record.controller.abort();
      await new Promise(resolve => {
        const done = setTimeout(resolve, 1000);
        done.unref();
        server.close(() => {
          clearTimeout(done);
          resolve();
        });
        server.closeAllConnections?.();
      });
    },
  };
}
