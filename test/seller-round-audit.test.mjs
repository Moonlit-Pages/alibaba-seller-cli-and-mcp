import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";

function run(input, ...args) {
  return spawnSync(process.execPath, ["scripts/seller-round-audit.mjs", ...args],
    { input, encoding: "utf8" });
}

function audit(expectedSlots, results) {
  const { status, stdout, stderr } = run(JSON.stringify({ expectedSlots, results }));
  assert.equal(status, 0);
  assert.equal(stderr, "");
  assert.doesNotMatch(stdout, /s12345|SYNTHETIC|\/tmp|accountId|error/);
  return JSON.parse(stdout);
}

test("partial round merges duplicate slots and emits only aggregate fields", () => {
  const row = { slot: "s12345", session: "valid", periodUniqueVisitors: 0,
    dailyVisitorSum: 8, durationMs: 0, accountId: "SYNTHETIC", error: "/tmp/SYNTHETIC" };
  assert.deepEqual(audit(["s12345", "s12345", "s2", "s3"], [
    row, row, { slot: "s12345", auth_reason: null },
    { slot: "s2", auth_reason: null, saved_item: true },
  ]), {
    coverage: { expected: 3, reported: 2, unreported: 1, sessionReported: 1 },
    authCheck: { reported: 2, ready: 2 },
    outcomes: { valid: 1, expiredOrChallenge: 0, securityStop: 0, priorRejectionSkipped: 0,
      wrongAccount: 0, unknown: 1, missing: 1 },
    periodUniqueVisitors: { measuredSlots: 1, sum: 0 },
    dailyVisitorSumUpperBound: { measuredSlots: 1, sum: 8 },
    durationMs: { samples: 1, p50: 0, p95: 0 },
  });
});

test("only explicit challenge stops, and failure rows never supply visitors", () => {
  const results = [
    { session: "expired" }, { auth_reason: "session_expired" },
    { session: "expired", auth_reason: "challenge_required" },
    { priorRejectionSkipped: true }, { session: "wrong_account", periodUniqueVisitors: 9 },
    { session: "unknown" }, { session: "none" }, { auth_reason: "no_browser_session" },
    { auth_reason: "SYNTHETIC", error: "challenge_required" },
    { session: "valid", weeklySum: 99, dailyVisitorSum: 0 },
  ].map((row, i) => ({ slot: "s" + (i + 1), ...row }));
  const out = audit(results.map(row => row.slot), results);
  assert.deepEqual(out.outcomes, { valid: 1, expiredOrChallenge: 2, securityStop: 1,
    priorRejectionSkipped: 1, wrongAccount: 1, unknown: 2, missing: 2 });
  assert.deepEqual(out.periodUniqueVisitors, { measuredSlots: 0, sum: null });
  assert.deepEqual(out.dailyVisitorSumUpperBound, { measuredSlots: 1, sum: 0 });
  assert.deepEqual(out.durationMs, { samples: 0, p50: null, p95: null });
});

test("nearest ranks use measured slots only", () => {
  const results = Array.from({ length: 20 }, (_, i) => ({ slot: "s" + (i + 1), durationMs: 20 - i }));
  const out = audit(results.map(row => row.slot), [...results, results[0]]);
  assert.deepEqual(out.durationMs, { samples: 20, p50: 10, p95: 19 });
});

function assertInvalid(input) {
  const { status, stdout, stderr } = run(input);
  assert.equal(status, 1);
  assert.equal(stdout, "");
  assert.equal(stderr, "Invalid round input\n");
}

for (const [name, rows] of [
  ["one row", [{ periodUniqueVisitors: 17, dailyVisitorSum: 12 }]],
  ["period first", [{ periodUniqueVisitors: 17 }, { dailyVisitorSum: 0 }]],
  ["daily first", [{ dailyVisitorSum: 0 }, { periodUniqueVisitors: 17 }]],
]) {
  test(`rejects a daily sum below period uniques without leaking values (${name})`, () => {
    assertInvalid(JSON.stringify({ expectedSlots: ["s12345"],
      results: rows.map(row => ({ slot: "s12345", session: "valid", ...row })) }));
  });
}

test("equal visitor counts include measured zero and merged rows", () => {
  const out = audit(["s1", "s2"], [
    { slot: "s1", session: "valid", periodUniqueVisitors: 0, dailyVisitorSum: 0 },
    { slot: "s2", session: "valid", dailyVisitorSum: 5 },
    { slot: "s2", periodUniqueVisitors: 5 },
  ]);
  assert.deepEqual(out.periodUniqueVisitors, { measuredSlots: 2, sum: 5 });
  assert.deepEqual(out.dailyVisitorSumUpperBound, { measuredSlots: 2, sum: 5 });
});

test("null and missing measurements never trigger comparisons across slots", () => {
  const out = audit(["s1", "s2", "s3", "s4"], [
    { slot: "s1", session: "valid", periodUniqueVisitors: 9, dailyVisitorSum: null },
    { slot: "s2", session: "valid", periodUniqueVisitors: null, dailyVisitorSum: 1 },
    { slot: "s3", session: "valid", periodUniqueVisitors: 3 },
    { slot: "s4", session: "valid", dailyVisitorSum: 0 },
  ]);
  assert.deepEqual(out.periodUniqueVisitors, { measuredSlots: 2, sum: 12 });
  assert.deepEqual(out.dailyVisitorSumUpperBound, { measuredSlots: 2, sum: 1 });
});

test("invalid input and conflicting duplicates produce one fixed diagnostic", () => {
  const round = (...rows) => JSON.stringify({ expectedSlots: ["s1"],
    results: rows.map(row => ({ slot: "s1", ...row })) });
  for (const input of ["", "null", "{}", '{"SYNTHETIC":"/tmp/bad"', Buffer.from([255]),
    round({ slot: "/tmp/SYNTHETIC" }), round({ slot: "s2" }), round({ session: {} }),
    round({ durationMs: -1 }), round({ periodUniqueVisitors: "0" }), round({ dailyVisitorSum: 1.5 }),
    round({ durationMs: 1e20 }), round({ priorRejectionSkipped: "false" }),
    round({ dailyVisitorSum: 0 }, { dailyVisitorSum: 1 }),
    round({ periodUniqueVisitors: 1 }, { periodUniqueVisitors: 2 }),
    round({ session: "valid" }, { session: "expired" })]) {
    assertInvalid(input);
  }
});
