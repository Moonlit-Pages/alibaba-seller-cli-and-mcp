// Offline stdio contract tests. The fake CLI contains synthetic output only.
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { pathToFileURL } from "node:url";
import test from "node:test";

const server = path.resolve("bin/alibaba-readonly-mcp.mjs");

function request(lines, env = {}) {
  return spawnSync(process.execPath, [server], {
    input: lines.map((line) => JSON.stringify(line)).join("\n") + "\n",
    encoding: "utf8",
    env: { ...process.env, NODE_ENV: "test", ...env },
  });
}

test("read-only stdio MCP exposes exactly weekly, ads report and inquiry list", () => {
  const proc = request([{ jsonrpc: "2.0", id: 1, method: "tools/list" }]);
  assert.equal(proc.status, 0, proc.stderr);
  const answer = JSON.parse(proc.stdout);
  assert.deepEqual(answer.result.tools.map((tool) => tool.name), ["weekly", "ads_report", "inquiry_list"]);
  assert.ok(answer.result.tools.every((tool) => tool.annotations.readOnlyHint));
  assert.ok(answer.result.tools.every((tool) => tool.inputSchema.additionalProperties === false));
});

test("weekly tool invokes one fixed read command and does not accept extra CLI arguments", () => {
  const directory = mkdtempSync(path.join(tmpdir(), "readonly-mcp-"));
  const fakeCli = path.join(directory, "fake-cli.mjs");
  writeFileSync(fakeCli, `process.stdout.write(JSON.stringify({argv:process.argv.slice(2),weekly:[{ad_spend:0}]}));`);
  const good = request([{ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "weekly", arguments: {
    account: "fixture", start: "2026-11-30", end: "2026-12-06" } } }], { SELLER_CLI: fakeCli });
  const payload = JSON.parse(JSON.parse(good.stdout).result.content[0].text);
  assert.equal(payload.success, true);
  assert.deepEqual(payload.data.argv, ["weekly", "--account", "fixture", "--start", "2026-11-30",
    "--end", "2026-12-06", "--transport", "api", "--json"]);

  const bad = request([{ jsonrpc: "2.0", id: 2, method: "tools/call", params: { name: "weekly", arguments: {
    account: "fixture", start: "2026-11-30", end: "2026-12-06", out: "/tmp/no" } } }], { SELLER_CLI: fakeCli });
  const rejected = JSON.parse(JSON.parse(bad.stdout).result.content[0].text);
  assert.equal(rejected.reason, "bad_arguments");
});

test("inquiry list strips credential and message fields from CLI JSON", () => {
  const directory = mkdtempSync(path.join(tmpdir(), "readonly-mcp-"));
  const fakeCli = path.join(directory, "fake-cli.mjs");
  writeFileSync(fakeCli, `process.stdout.write(JSON.stringify({inquiries:[{inquiry_id:"1",email:"x",message:"raw",cookie:"secret"}]}));`);
  const proc = request([{ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "inquiry_list", arguments: {
    account: "fixture", start: "2026-11-30", end: "2026-12-06" } } }], { SELLER_CLI: fakeCli });
  const payload = JSON.parse(JSON.parse(proc.stdout).result.content[0].text);
  assert.deepEqual(payload.data, { inquiries: [{ inquiry_id: "1" }] });
});

test("SELLER_CLI is ignored outside NODE_ENV=test, so an env var cannot swap the executed script", async () => {
  // Windows: dynamic import needs a file:// URL, not a "D:\\..." path.
  const { sellerCli } = await import(pathToFileURL(server).href);
  const fixed = path.resolve("bin/alibaba-data.mjs");
  assert.equal(sellerCli({ SELLER_CLI: "/tmp/other.mjs" }), fixed);
  assert.equal(sellerCli({ SELLER_CLI: "/tmp/other.mjs", NODE_ENV: "production" }), fixed);
  assert.equal(sellerCli({ SELLER_CLI: "/tmp/other.mjs", NODE_ENV: "test" }), "/tmp/other.mjs");
  assert.equal(sellerCli({ NODE_ENV: "test" }), fixed);
});
