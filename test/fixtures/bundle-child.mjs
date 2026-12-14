//子命令带：`node bundle-child.mjs <命令…> --account A --json --out DIR`
// 如果是 --json，则将 stdout 写入 result.json，并在 --out 文件夹中保留一个 CSV。没有网络。
import { mkdirSync, writeFileSync } from "node:fs";
import path from "node:path";

const argv = process.argv.slice(2);
const dir = argv.includes("--out") ? argv[argv.indexOf("--out") + 1] : null;
const slug = dir ? path.basename(dir) : "child";
if (dir) {
  mkdirSync(dir, { recursive: true });
  writeFileSync(path.join(dir, `${slug}.csv`), "a,b\n1,2\n");
}
if (process.env.BUNDLE_CHILD_FAIL && argv.join(" ").startsWith(process.env.BUNDLE_CHILD_FAIL)) {
  process.stderr.write("fixture child: server error\n");
  process.exit(5);
}
const rows = [{ period: "2026-11-09~2026-11-15", note: slug }];
process.stdout.write(`${JSON.stringify({ [`${slug}_rows`]: rows })}\n`);
process.stderr.write(`fixture child: ${slug}\n`);
