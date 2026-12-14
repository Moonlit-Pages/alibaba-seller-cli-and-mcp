#!/usr/bin/env node
// Dedicated stdio MCP surface. It intentionally exposes only three fixed read commands.
import { spawnSync } from "node:child_process";
import { createInterface } from "node:readline";
import path from "node:path";
import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const DEFAULT_CLI = path.join(ROOT, "bin", "alibaba-data.mjs");
/** SELLER_CLI swaps in a fake CLI for offline tests only; elsewhere the fixed read CLI always runs. */
export function sellerCli(env = process.env) {
  return env.NODE_ENV === "test" && env.SELLER_CLI ? env.SELLER_CLI : DEFAULT_CLI;
}
const CLI = sellerCli();
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const ACCOUNT = /^[a-z0-9][a-z0-9_-]*$/;

const tools = [
  ["weekly", "连续7天新增询价，TM，订单数，每日总访客数（上限），广告费1行", ["weekly"]],
  ["ads_report", "阅读广告持续时间报告", ["ads", "report"]],
  ["inquiry_list", "阅读询价清单", ["inquiries", "list"]],
].map(([name, description, command]) => ({
  name,
  description,
  command,
  inputSchema: {
    type: "object",
    properties: {
      account: { type: "string" },
      start: { type: "string", pattern: "^\\d{4}-\\d{2}-\\d{2}$" },
      end: { type: "string", pattern: "^\\d{4}-\\d{2}-\\d{2}$" },
    },
    required: ["account", "start", "end"],
    additionalProperties: false,
  },
  annotations: { readOnlyHint: true },
}));

function result(value, isError = false) {
  return { content: [{ type: "text", text: JSON.stringify(value) }], isError };
}

function validDate(value) {
  if (!DATE.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

function sanitizeInquiry(value) {
  if (Array.isArray(value)) return value.map(sanitizeInquiry);
  if (!value || typeof value !== "object") return value;
  return Object.fromEntries(Object.entries(value)
    .filter(([key]) => !/(password|token|cookie|authorization|message|subject|email|phone)/i.test(key))
    .map(([key, item]) => [key, sanitizeInquiry(item)]));
}

function callTool(name, args) {
  const tool = tools.find((item) => item.name === name);
  if (!tool) return result({ success: false, reason: "unknown_tool" }, true);
  if (!args || Object.keys(args).some((key) => !["account", "start", "end"].includes(key))) {
    return result({ success: false, reason: "bad_arguments" }, true);
  }
  if (!ACCOUNT.test(args.account || "")) return result({ success: false, reason: "account_refused" }, true);
  if (!validDate(args.start) || !validDate(args.end)) return result({ success: false, reason: "bad_date" }, true);
  if (name === "weekly") {
    const days = (Date.parse(args.end + "T00:00:00Z") - Date.parse(args.start + "T00:00:00Z")) / 864e5;
    if (days !== 6) return result({ success: false, reason: "weekly_requires_seven_days" }, true);
  }
  const argv = [CLI, ...tool.command, "--account", args.account, "--start", args.start, "--end", args.end,
    "--transport", "api", "--json"];
  const proc = spawnSync(process.execPath, argv, { encoding: "utf8", timeout: 1_800_000,
    cwd: ROOT, env: process.env, maxBuffer: 16 * 1024 * 1024 });
  if (proc.error || proc.status !== 0) {
    return result({ success: false, rc: proc.status ?? null,
      reason: proc.error?.code === "ETIMEDOUT" ? "timeout" : "cli_failed" }, true);
  }
  try {
    const data = JSON.parse(proc.stdout);
    return result({ success: true, data: name === "inquiry_list" ? sanitizeInquiry(data) : data });
  } catch {
    return result({ success: false, rc: proc.status, reason: "invalid_cli_json" }, true);
  }
}

function dispatch(request) {
  if (request.method === "initialize") {
    return { protocolVersion: request.params?.protocolVersion || "2025-06-18",
      capabilities: { tools: {} }, serverInfo: { name: "alibaba-seller-readonly", version: "1.0.0" } };
  }
  if (request.method === "notifications/initialized") return undefined;
  if (request.method === "tools/list") {
    return { tools: tools.map(({ command, ...tool }) => tool) };
  }
  if (request.method === "tools/call") return callTool(request.params?.name, request.params?.arguments);
  throw Object.assign(new Error("method_not_found"), { code: -32601 });
}

const isMain = (() => {
  // Resolve both sides the same way (symlinked npm bins, Windows drive-letter case and short names).
  const same = (a, b) => process.platform === "win32" ? a.toLowerCase() === b.toLowerCase() : a === b;
  try { return Boolean(process.argv[1]) && same(realpathSync(process.argv[1]), realpathSync(fileURLToPath(import.meta.url))); }
  catch { return false; }
})();
const lines = isMain ? createInterface({ input: process.stdin, crlfDelay: Infinity }) : [];
for await (const line of lines) {
  let request;
  try {
    request = JSON.parse(line);
    const value = dispatch(request);
    if (request.id == null || value === undefined) continue;
    process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: request.id, result: value }) + "\n");
  } catch (error) {
    if (request?.id == null) continue;
    process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: request.id,
      error: { code: error.code || -32603, message: error.message || "internal_error" } }) + "\n");
  }
}
