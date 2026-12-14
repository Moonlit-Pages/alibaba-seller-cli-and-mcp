// alibaba-ads entrypoint: no network, no account, no token — --help and usage only.
import assert from "node:assert/strict";
import { statSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { adsCommand, runAds, ENGINE } from "../lib/ads_write.mjs";

const entry = fileURLToPath(new URL("../bin/alibaba-ads.mjs", import.meta.url));

test("alibaba-ads is executable and its help says when to use it", { skip: process.platform === "win32" }, () => {
  assert.ok(statSync(entry).mode & 0o111, "bin/alibaba-ads.mjs must stay executable");
  const result = spawnSync(process.execPath, [entry, "--help"], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /alibaba-ads/);
  assert.match(result.stdout, /手动创建营销活动/);
  assert.match(result.stdout, /dry-run/);
  assert.doesNotMatch(result.stdout, /锁定|硬阻止|不可用/);
  // 命令不是隐藏的，而是在列表中可见。
  for (const group of ["campaign", "products", "keywords", "restore"]) {
    assert.match(result.stdout, new RegExp(group), `help must still list ${group}`);
  }
});

test("no command exits 64 with usage on stderr and sends nothing", () => {
  const result = spawnSync(process.execPath, [entry], { encoding: "utf8" });  // node: Windows cannot run a .mjs directly
  assert.equal(result.status, 64, result.stdout);
  assert.match(result.stderr, /用途：所需命令/);
  assert.doesNotMatch(result.stdout + result.stderr, /_csrf|cookie|token/i);
});

test("adsCommand runs the engine with the arguments untouched", () => {
  const { exe, args } = adsCommand(["campaign", "set", "1", "--name", "x", "--yes"], {});
  assert.ok(exe.length > 0);
  assert.equal(args[args.length - 7], ENGINE);
  assert.deepEqual(args.slice(-6), ["campaign", "set", "1", "--name", "x", "--yes"]);
});

test("runAds passes the child exit code through and reports a missing interpreter", () => {
  const ok = runAds(["backups"], { spawn: () => ({ status: 77 }) });
  assert.equal(ok, 77);
  const broken = runAds(["backups"], { spawn: () => ({ error: new Error("nope") }) });
  assert.equal(broken, 1);
});

// The former owner lock must be gone: every write leaf should now reach normal
// argument/account handling, never the old exit-69 lock gate.
const WRITE_COMMANDS = [
  ["campaign", "set", "1", "--name", "x"],
  ["campaign", "create", "--name", "x", "--budget", "30", "--bid", "0.5", "--products", "1", "--start-billing"],
  ["products", "add", "1", "2"],
  ["products", "remove", "1", "2"],
  ["products", "pause", "1", "2"],
  ["products", "resume", "1", "2"],
  ["keywords", "add", "1", "word"],
  ["keywords", "remove", "1", "word"],
  ["keywords", "pause", "1", "word"],
  ["keywords", "resume", "1", "word"],
  ["keywords", "bid", "1", "word", "--price", "1.5"],
  ["restore", "/nonexistent/b.json"],
];

test("ads write commands are no longer blocked by the owner lock", () => {
  for (const argv of WRITE_COMMANDS) {
    const result = spawnSync(process.execPath,
      [entry, ...argv, "--account", "thedozers", "--config", "/nonexistent/config.json", "--yes"],
      { encoding: "utf8" });
    assert.notEqual(result.status, 69, `${argv.slice(0, 2).join(" ")}: ${result.stderr}`);
    assert.doesNotMatch(result.stderr, /锁定广告操作|活动创建被硬阻止|ads_write_locked/);
  }
});
