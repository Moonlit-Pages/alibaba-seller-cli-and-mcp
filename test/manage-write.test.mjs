// alibaba-manage entrypoint: no network, no account, no token — --help and usage only.
import assert from "node:assert/strict";
import { statSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { manageCommand, runManage, ENGINE } from "../lib/manage_write.mjs";

const entry = fileURLToPath(new URL("../bin/alibaba-manage.mjs", import.meta.url));

test("alibaba-manage stays executable (POSIX)", { skip: process.platform === "win32" }, () => {
  assert.ok(statSync(entry).mode & 0o111, "bin/alibaba-manage.mjs must stay executable");
});

test("alibaba-manage help says when to use it", () => {
  const result = spawnSync(process.execPath, [entry, "--help"], { encoding: "utf8" });  // node: Windows cannot run a .mjs directly
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /alibaba-manage/);
  //第一行 = 何时写入
 assert.match(result.stdout, /在广告之外操纵卖家中心/);
  for (const group of ["products", "showcase", "rfq", "promo", "shipping", "store", "settings", "reviews"]) {
    assert.match(result.stdout, new RegExp(group));
  }
});

test("every subcommand --help parses (a stray % in help text must not break the CLI)", () => {
  for (const argv of [["rfq", "search-delete"], ["rfq", "search-notify"], ["store", "version", "delete"],
    ["store", "version", "publish"], ["shipping", "price-ratio"], ["settings", "privacy"]]) {
    const result = spawnSync(process.execPath, [entry, ...argv, "--help"], { encoding: "utf8" });
    assert.equal(result.status, 0, argv.join(" ") + "\n" + result.stderr);
    assert.match(result.stdout, /usage:/);
  }
});

test("no command exits 64 with usage on stderr and sends nothing", () => {
  const result = spawnSync(process.execPath, [entry], { encoding: "utf8" });  // node: Windows cannot run a .mjs directly
  assert.equal(result.status, 64, result.stdout);
 assert.match(result.stderr, /用途：所需命令/);
  assert.doesNotMatch(result.stdout + result.stderr, /_csrf|cookie|token/i);
});

test("manageCommand runs the engine with the arguments untouched", () => {
  const { exe, args } = manageCommand(["products", "offline", "--ids", "1", "--yes"], {});
  assert.ok(exe.length > 0);
  assert.equal(args[args.length - 6], ENGINE);
  assert.deepEqual(args.slice(-5), ["products", "offline", "--ids", "1", "--yes"]);
});

test("runManage passes the child exit code through and reports a missing interpreter", () => {
  const ok = runManage(["backups"], { spawn: () => ({ status: 77 }) });
  assert.equal(ok, 77);
  const broken = runManage(["backups"], { spawn: () => ({ error: new Error("nope") }) });
  assert.equal(broken, 1);
});

test("blocked accounts are refused by the engine before any request (exit 77)", () => {
  // 即使没有帐户文件，也会首先检查被阻止的帐户，因此 77 无法访问网络或文件。
  const result = spawnSync(process.execPath, [entry, "products", "offline", "--ids", "1", "--account", "linea",
    "--config", "/nonexistent/config.json"], { encoding: "utf8" });
  assert.equal(result.status, 77, result.stdout + result.stderr);
  assert.match(result.stderr, /拒绝/);
});

test("a dry-run needs an account before it reads anything (exit 64, no request)", () => {
  const result = spawnSync(process.execPath, [entry, "products", "offline", "--ids", "1"], { encoding: "utf8" });
  assert.equal(result.status, 64, result.stdout);
  assert.match(result.stderr, /--account/);
});
