// Offline only. Never serialize input objects or exception details.
import { stdin } from "node:process";

function check(condition) {
  if (!condition) throw new Error();
}

function outcome(row) {
  const { session, auth_reason, priorRejectionSkipped } = row;
  if (auth_reason === "challenge_required") return "securityStop";
  if (session === "wrong_account" || auth_reason === "wrong_account") return "wrongAccount";
  if (priorRejectionSkipped) return "priorRejectionSkipped";
  if (session === "expired" || auth_reason === "session_expired") return "expiredOrChallenge";
  if (session === "none" || auth_reason === "no_browser_session") return "missing";
  if (session === "valid") return "valid";
  return "unknown";
}

function merge(target, row) {
  if (Object.hasOwn(row, "auth_reason")) target.authChecked = true;
  for (const key of ["auth_reason", "session", "priorRejectionSkipped",
    "durationMs", "periodUniqueVisitors", "dailyVisitorSum"]) {
    const value = row[key];
    if (value == null) continue;
    if (key === "auth_reason" || key === "session") check(typeof value === "string");
    else if (key === "priorRejectionSkipped") check(typeof value === "boolean");
    else check(Number.isSafeInteger(value) && value >= 0);
    // Multiple exports can complement each other, but must agree on measurements.
    check(target[key] === undefined || target[key] === value);
    target[key] = value;
  }
}

function measure(rows, key) {
  const values = rows.map(row => row[key]).filter(value => value !== undefined);
  const sum = values.reduce((total, value) => total + value, 0);
  check(Number.isSafeInteger(sum));
  return { measuredSlots: values.length, sum: values.length ? sum : null };
}

function summarize({ expectedSlots, results }) {
  check(Array.isArray(expectedSlots) && Array.isArray(results));
  const expected = new Set(expectedSlots);
  for (const slot of expected) check(typeof slot === "string" && /^s[1-9][0-9]{0,8}$/.test(slot));
  const reported = new Map();
  for (const row of results) {
    check(expected.has(row.slot));
    if (!reported.has(row.slot)) reported.set(row.slot, {});
    merge(reported.get(row.slot), row);
  }

  const unreported = expected.size - reported.size;
  const outcomes = {
    valid: 0, expiredOrChallenge: 0, securityStop: 0, priorRejectionSkipped: 0,
    wrongAccount: 0, unknown: 0, missing: unreported,
  };
  const authCheck = { reported: 0, ready: 0 };
  let sessionReported = 0;
  const valid = [];
  const durations = [];
  for (const row of reported.values()) {
    const { dailyVisitorSum, periodUniqueVisitors } = row;
    if (dailyVisitorSum !== undefined && periodUniqueVisitors !== undefined) {
      check(dailyVisitorSum >= periodUniqueVisitors);
    }
    if (row.authChecked) {
      authCheck.reported++;
      if (row.auth_reason === undefined) authCheck.ready++;
    }
    if (row.session !== undefined) sessionReported++;
    const status = outcome(row);
    outcomes[status]++;
    if (status === "valid") valid.push(row);
    if (row.durationMs !== undefined) durations.push(row.durationMs);
  }
  durations.sort((a, b) => a - b);
  const percentile = p => durations[Math.ceil(durations.length * p / 100) - 1] ?? null;
  return {
    coverage: { expected: expected.size, reported: reported.size, unreported, sessionReported },
    authCheck,
    outcomes,
    periodUniqueVisitors: measure(valid, "periodUniqueVisitors"),
    dailyVisitorSumUpperBound: measure(valid, "dailyVisitorSum"),
    durationMs: { samples: durations.length, p50: percentile(50), p95: percentile(95) },
  };
}

try {
  check(process.argv.length === 2);
  const chunks = [];
  let bytes = 0;
  for await (const chunk of stdin) {
    bytes += chunk.length;
    check(bytes <= 4 * 1024 * 1024);
    chunks.push(chunk);
  }
  const input = new TextDecoder("utf-8", { fatal: true }).decode(Buffer.concat(chunks));
  console.log(JSON.stringify(summarize(JSON.parse(input))));
} catch {
  console.error("Invalid round input");
  process.exitCode = 1;
}
