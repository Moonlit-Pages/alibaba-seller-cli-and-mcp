#!/usr/bin/env node
import { main } from "../lib/cli.mjs";

try {
  //异步命令（捆绑等）返回一个承诺 - 该承诺被解包并用作退出代码。
  const r = main(process.argv.slice(2), { scope: "data" });
  const code = typeof r?.then === "function" ? (await r) : r;
  // main() 已经返回一个数字退出代码。不正确的值被视为使用错误。
  process.exitCode = Number.isInteger(code) ? code : 0;
} catch (e) {
  console.error((e.code === 77 ? "拒绝： " : "错误：") + e.message);
  process.exitCode = e.code === 77 ? 77 : 64;
}
