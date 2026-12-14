#!/usr/bin/env node
import { main } from "../lib/cli.mjs";

try {
  let result;
  if (process.argv[2] === "codex-local") {
    result = (await import("../lib/codex-local.mjs")).codexLocal(process.argv.slice(3));
  } else if (process.argv[2] === "claude-local") {
    result = (await import("../lib/claude-local.mjs")).claudeLocal(process.argv.slice(3));
  } else {
    result = main(process.argv.slice(2));
  }
  if (result && typeof result.then === "function") {
    result.then((code) => { process.exitCode = code; },
      (e) => { console.error((e.code === 77 ? "拒绝： " : "错误：") + e.message); process.exitCode = e.code === 77 ? 77 : 64; });
  } else {
    process.exitCode = result;
  }
} catch (e) {
  console.error((e.code === 77 ? "拒绝： " : "错误：") + e.message);
  process.exitCode = e.code === 77 ? 77 : 64;
}
