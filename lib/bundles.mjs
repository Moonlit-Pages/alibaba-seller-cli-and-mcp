//捆绑包定义 (lib/bundles.json) 是 CLI 和 MCP 使用的单个源代码。无需重写代码中的命令列表
// 从此文件中读取。捆绑= {名称，ko，何时，命令[]}，排除= {命令，原因}。
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const BUNDLES_FILE = path.join(path.dirname(fileURLToPath(import.meta.url)), "bundles.json");
export const BUNDLES_SCHEMA = "alibaba-seller-bundles/1";

// "ads report" -> "ads_report", "ads industry-compare" -> "ads_industry-compare", "keywords" -> "keywords"
export const slugOf = (command) => String(command).trim().split(/\s+/).join("_");

export function loadBundles(file = BUNDLES_FILE) {
  if (!existsSync(file)) throw new Error(`无捆绑定义： ${file}`);
  const def = JSON.parse(readFileSync(file, "utf8"));
  const fail = (msg) => { throw new Error(`捆绑包定义错误（${file}): ${msg}`); };
  if (def.schema !== BUNDLES_SCHEMA) fail(`架构是 ${BUNDLES_SCHEMA}`);
  if (!Array.isArray(def.bundles) || !def.bundles.length) fail("捆绑包为空");
  if (!Array.isArray(def.excluded)) fail("排除的是一个数组");
  const names = new Set();
  const excluded = new Set();
  for (const e of def.excluded) {
    if (!e || typeof e.command !== "string" || !e.command.trim()) fail("排除项中没有命令");
    if (typeof e.reason !== "string" || !e.reason.trim()) fail(`excluded ${e.command} 没有理由`);
    if (excluded.has(e.command)) fail(`排除重复项： ${e.command}`);
    excluded.add(e.command);
  }
  const bundles = def.bundles.map((b) => {
    if (typeof b.name !== "string" || !/^[a-z][a-z0-9-]*$/.test(b.name)) fail(`捆绑包名称采用小写字母： ${b.name}`);
    if (names.has(b.name)) fail(`重复的捆绑包名称： ${b.name}`);
    names.add(b.name);
    if (!Array.isArray(b.commands) || !b.commands.length) fail(`束 ${b.name} 中没有命令`);
    for (const c of b.commands) {
      if (typeof c !== "string" || !c.trim()) fail(`束 ${b.name} 命令为空`);
      if (excluded.has(c)) fail(`束 ${b.name} 包含排除的命令： ${c}`);
    }
    if (new Set(b.commands).size !== b.commands.length) fail(`束 ${b.name} 命令重复`);
    return { name: b.name, ko: b.ko || "", when: b.when || "", commands: [...b.commands] };
  });
  return { schema: def.schema, bundles, excluded: def.excluded.map((e) => ({ command: e.command, reason: e.reason })) };
}

// 选择：[“广告”、“商店”] | [“全部”] | []（=全部）。 -> {已选择：[姓名...]，未知：[姓名...]}
export function pickBundles(def, chosen = []) {
  const want = chosen.length ? chosen : ["all"];
  if (want.includes("all") && want.length > 1) return { selected: [], unknown: want.filter((n) => n !== "all") };
  if (want.length === 1 && want[0] === "all") return { selected: def.bundles.map((b) => b.name), unknown: [] };
  const unknown = want.filter((n) => !def.bundles.some((b) => b.name === n));
  return { selected: want.filter((n) => !unknown.includes(n)), unknown };
}

// 按捆绑顺序（定义文件顺序）的命令列表。如果输入相同的命令两次，则使用前一个包。
// 如果选择为空或包含“全部”，则全部。
export function commandsOf(def, selected = []) {
  const every = !selected.length || selected.includes("all");
  const out = [], seen = new Set();
  for (const b of def.bundles) {
    if (!every && !selected.includes(b.name)) continue;
    for (const command of b.commands) {
      if (seen.has(command)) continue;
      seen.add(command);
      out.push({ bundle: b.name, command, slug: slugOf(command) });
    }
  }
  return out;
}
