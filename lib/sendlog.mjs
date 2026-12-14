// Durable OneTalk send journal. A pending row is reserved before transport I/O; a terminal row follows it.
import { appendFileSync, existsSync, mkdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";

export const SEND_LOG = "inquiry-replies.jsonl";
export const LOCK_TIMEOUT_MS = 3000;
export const PENDING_STALE_MS = 15 * 60 * 1000;
const LOCK_RETRY_MS = 25;

export function sendLogPath(account) {
  const base = account.outDir || path.join(homedir(), "30_Assets", account.name, "seller-report");
  return path.join(base, SEND_LOG);
}

const sleep = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);

function lockAge(lock, now) {
  try {
    const owner = JSON.parse(readFileSync(path.join(lock, "owner.json"), "utf8"));
    if (Number.isFinite(Number(owner.createdAt))) return now - Number(owner.createdAt);
  } catch { /* a creator may not have written owner.json yet */ }
  try { return now - statSync(lock).mtimeMs; } catch { return 0; }
}

function lockSnapshot(lock) {
  try {
    const owner = JSON.parse(readFileSync(path.join(lock, "owner.json"), "utf8"));
    return { nonce: owner.nonce, createdAt: Number(owner.createdAt), mtimeMs: statSync(lock).mtimeMs };
  } catch { return null; }
}

function incompleteLockIsStale(lock, now, timeoutMs) {
  try { return !lockSnapshot(lock) && now - statSync(lock).mtimeMs > timeoutMs * 2; }
  catch { return false; }
}

export function withSendLock(account, fn, { timeoutMs = LOCK_TIMEOUT_MS, retryMs = LOCK_RETRY_MS, now = Date.now } = {}) {
  const file = sendLogPath(account);
  mkdirSync(path.dirname(file), { recursive: true });
  const lock = file + ".lock";
  const nonce = `${process.pid}-${Math.random().toString(16).slice(2)}`;
  const started = now();
  const checkDeadline = () => {
    const current = now();
    if (current - started >= timeoutMs) throw new Error("未能在时限内获取调度日志锁");
    return current;
  };
  for (let attempt = 0; ; attempt++) {
    // A delayed waiter must neither acquire a newly free lock nor reclaim an aged one.
    if (attempt > 0) checkDeadline();
    try {
      mkdirSync(lock);
      try { writeFileSync(path.join(lock, "owner.json"), JSON.stringify({ pid: process.pid, nonce, createdAt: now() }) + "\n", "utf8"); }
      catch (error) { rmSync(lock, { recursive: true, force: true }); throw error; }
      break;
    } catch (error) {
      if (error.code !== "EEXIST") throw error;
      const current = checkDeadline();
      // Give a live contender a full acquisition timeout before declaring its lock abandoned.
      if (lockAge(lock, current) > timeoutMs * 2 || incompleteLockIsStale(lock, current, timeoutMs)) {
        const before = lockSnapshot(lock);
        const stale = `${lock}.stale-${process.pid}-${Math.random().toString(16).slice(2)}`;
        checkDeadline();
        try { renameSync(lock, stale); } catch (e) { if (e.code === "ENOENT") continue; throw e; }
        const after = lockSnapshot(stale);
        // The owner refreshed/replaced its lease while it was being inspected: restore it.
        const incomplete = !before && !after && incompleteLockIsStale(stale, now(), timeoutMs);
        if (!incomplete && (!before || !after || before.nonce !== after.nonce || before.mtimeMs !== after.mtimeMs || lockAge(stale, now()) <= timeoutMs * 2)) {
          try { renameSync(stale, lock); } catch (e) { if (e.code !== "EEXIST") throw e; }
          continue;
        }
        rmSync(stale, { recursive: true, force: true });
        continue;
      }
      sleep(Math.min(retryMs, Math.max(1, timeoutMs - (current - started))));
    }
  }
  try { return fn(file); } finally {
    if (lockSnapshot(lock)?.nonce === nonce) rmSync(lock, { recursive: true, force: true });
  }
}

function appendLine(file, entry) { appendFileSync(file, JSON.stringify(entry) + "\n", "utf8"); }

export function appendSend(account, entry, lockOptions) {
  return withSendLock(account, (file) => { appendLine(file, entry); return file; }, lockOptions);
}

function keyBlocks(rows, key) {
  if (!key) return false;
  const latest = rows.findLast((e) => e.idempotencyKey === key);
  return Boolean(latest && ["pending", "success", "ambiguous"].includes(latest.result));
}

// Duplicate check and reservation share the lock. If this append fails, transport is never called.
export function reserveSend(account, entry, lockOptions) {
  return withSendLock(account, (file) => {
    if (keyBlocks(readSends(account), entry.idempotencyKey)) return false;
    appendLine(file, { ...entry, result: "pending", status: "pending" });
    return true;
  }, lockOptions);
}

export function alreadySent(account, idempotencyKey) {
  return keyBlocks(readSends(account), idempotencyKey);
}

export function unblockSend(account, key, reason, { now = new Date(), actor = process.env.USER || "cli-user",
  env = process.env, allowResend = false, pendingStaleMs = PENDING_STALE_MS } = {}) {
  if (!String(key || "").trim()) throw new Error("需要 --key idempotencyKey");
  if (!String(reason || "").trim()) throw new Error("--reason 必填原因");
  if (env.ALIBABA_SELLER_ALLOW_SEND !== "owner-approved") throw new Error("解锁需要ALIBABA_SELLER_ALLOW_SEND=owner-approved批准");
  return withSendLock(account, (file) => {
    const rows = readSends(account);
    const latest = rows.findLast((e) => e.idempotencyKey === key);
    if (!latest) return false;
    const age = now.getTime() - Date.parse(latest.at);
    const allowed = latest.result === "ambiguous" || latest.result === "pending" && age >= pendingStaleMs ||
      latest.result === "success" && allowResend;
    if (!allowed) throw new Error(latest.result === "pending" ? "待处理过程中无法取消。" :
      latest.result === "success" ? "成功重发需要--allow-resend" : "不是最新的，无法关闭");
    appendLine(file, { at: now.toISOString(), account: account.name, idempotencyKey: key,
      result: "unblocked", status: "manual_unblock", reason: String(reason), actor,
      previousResult: latest.result, allowResend: Boolean(allowResend) });
    return true;
  });
}

export function readSends(account, { days = null, now = new Date() } = {}) {
  const file = sendLogPath(account);
  if (!existsSync(file)) return [];
  const since = days ? now.getTime() - Number(days) * 86400000 : -Infinity;
  return readFileSync(file, "utf8").split("\n").filter((l) => l.trim()).map((l) => { try { return JSON.parse(l); } catch (e) { return null; } })
    .filter((e) => e && Date.parse(e.at) >= since);
}

// A flow is blocked by any latest per-step state that is pending, successful, or ambiguous.
export function flowAlreadySent(account, flow, inquiryId) {
  const matching = readSends(account).filter((e) => e.flow === flow && String(e.inquiryId) === String(inquiryId));
  const latest = new Map();
  for (const entry of matching) latest.set(entry.idempotencyKey || `${entry.item}:${entry.at}`, entry);
  return [...latest.values()].some((e) => ["pending", "success", "ambiguous"].includes(e.result));
}

export function formatSends(rows) {
  if (!rows.length) return "无发送记录";
  return rows.map((e) => [e.at, e.inquiryId, e.flow || "-", e.item, e.result, e.file || e.productId || e.tag || "",
    e.text ? JSON.stringify(e.text.length > 80 ? e.text.slice(0, 80) + "…" : e.text) : ""].join("\t")).join("\n");
}
