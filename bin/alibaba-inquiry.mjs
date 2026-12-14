#!/usr/bin/env node
import { main } from "../lib/cli.mjs";

try {
  process.exitCode = main(process.argv.slice(2), { scope: "inquiry" });
} catch (e) {
  console.error((e.code === 77 ? "拒绝： " : "错误：") + e.message);
  process.exitCode = e.code === 77 ? 77 : 64;
}
