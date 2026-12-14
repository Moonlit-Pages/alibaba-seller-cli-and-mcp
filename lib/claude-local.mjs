import { spawnSync } from "node:child_process";
import { homedir, userInfo } from "node:os";
import { join, parse } from "node:path";
import { createInterface } from "node:readline";
import { stripVTControlCharacters } from "node:util";

const restricted = [
  "--safe-mode", "--restricted", "--strict-mcp-config",
  "--settings", JSON.stringify({ disableAllHooks: true, autoMemoryEnabled: false }),
];

function localOptions() {
  const home = homedir();
  const env = {
    HOME: home, CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1",
    DISABLE_TELEMETRY: "1", DISABLE_ERROR_REPORTING: "1",
  };
  if (process.platform === "win32") {
    env.USERPROFILE = home;
    env.SystemRoot = process.env.SystemRoot;
    env.PATH = join(env.SystemRoot, "System32");
  } else {
    env.PATH = "/usr/bin:/bin";
    // macOS Claude Code needs USER for local authentication; never inherit it from the shell.
    if (process.platform === "darwin") env.USER = userInfo().username;
  }
  return {
    env, cwd: parse(home).root, shell: false, windowsHide: true,
    stdio: ["pipe", "pipe", "ignore"], encoding: "utf8", killSignal: "SIGKILL",
  };
}

function externalAuth(env) {
  return Object.keys(env).some(key =>
    /^(ANTHROPIC_|CLAUDE_CODE_(USE_|OAUTH_|API_|AUTH_|SESSION_ACCESS_TOKEN)|CLAUDE_CONFIG_DIR|NODE_DEBUG)/i.test(key));
}

async function readLine() {
  const input = createInterface({ input: process.stdin, output: process.stdout, historySize: 0 });
  try {
    process.stdout.write("Claude Code · 一个悬而未决的问题： ");
    for await (const line of input) return line;
  } finally {
    input.close();
  }
}

// Only the official CLI owns authentication. The same binary and policy apply to both invocations.
export async function runLocalQuestion({ args, run, read, write, env }) {
  if (args.length !== 1 || args[0] !== "--confirmed-credits-off" || externalAuth(env)) return 77;
  const executable = join(homedir(), ".local", "bin", process.platform === "win32" ? "claude.exe" : "claude");
  const options = localOptions();
  const prompt = (await read())?.trim();
  if (!prompt || prompt.length > 2000 || /[\p{Cc}@]|^[!/]|(?:^|\s)(?:bearer\s|sk-|-----BEGIN )|(?:password|token|secret|api[_-]?key)\s*[:=]/iu.test(prompt)) {
    return 64;
  }
  const status = run(executable, [...restricted, "auth", "status", "--json"], {
    ...options, timeout: 15000, maxBuffer: 65536,
  });
  if (status.error || status.status !== 0) return 77;
  let account;
  try { account = JSON.parse(status.stdout); } catch { return 77; }
  if (account?.loggedIn !== true || account.authMethod !== "claude.ai" ||
      account.apiProvider !== "firstParty" || !["pro", "max", "ultra"].includes(account.subscriptionType) ||
      (account.apiKeySource != null && account.apiKeySource !== "none")) return 77;
  const response = run(executable, [
    "-p", ...restricted, "--tools", "", "--no-session-persistence", "--disable-slash-commands",
    "--no-chrome", "--permission-mode", "dontAsk", "--permission-prompts", "none",
    "--system-prompt-snapshot", "off",
    "--system-prompt", "Answer the user's single question in plain text. Do not use tools.",
    "--input-format", "text", "--output-format", "text",
  ], { ...options, input: prompt + "\n", timeout: 120000, maxBuffer: 1024 * 1024 });
  if (response.error || response.status !== 0 || !response.stdout?.trim()) return 1;
  const text = stripVTControlCharacters(response.stdout).replace(/(?![\n\t])\p{Cc}/gu, "");
  if (!text.trim()) return 1;
  write(text.trimEnd() + "\n");
  return 0;
}

export async function claudeLocal(args) {
  if (!process.stdin.isTTY || !process.stdout.isTTY || !process.stderr.isTTY ||
      process.env.CI || process.env.SSH_CONNECTION || process.env.SSH_TTY || process.env.SSH_CLIENT) return 77;
  try {
    const code = await runLocalQuestion({
      args, run: spawnSync, read: readLine, write: text => process.stdout.write(text), env: process.env,
    });
    if (code === 77) process.stderr.write("仅在确认您的个人 Claude Code 订阅并关闭额外使用积分后才可与 claude-local --confirmed-credits-off 一起运行。\n");
    if (code === 64) process.stderr.write("请仅输入一般性问题，不要输入敏感信息和文件参考。\n");
    if (code === 1) process.stderr.write("Claude Code 确认响应失败。\n");
    return code;
  } catch {
    process.stderr.write("执行Claude代码失败。\n");
    return 1;
  }
}
