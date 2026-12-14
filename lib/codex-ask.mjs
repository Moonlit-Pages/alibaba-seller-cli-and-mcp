import { spawn } from "node:child_process";
import { mkdtemp, realpath, rm } from "node:fs/promises";
import { homedir, tmpdir } from "node:os";
import { delimiter, dirname, join } from "node:path";
import { createInterface } from "node:readline";
import { stripVTControlCharacters } from "node:util";

const instructions = "Answer only the user's single question in plain text. Never use tools, files, or external context.";
const disabled = [
  "apps", "plugins", "hooks", "memories", "shell_tool", "unified_exec", "shell_snapshot",
  "browser_use", "computer_use", "image_generation", "multi_agent", "multi_agent_v2", "js_repl",
];

export function askOptions(cwd) {
  const home = homedir();
  const env = {
    HOME: home,
    PATH: [dirname(process.execPath), join(home, ".local", "bin"), join(home, ".local", "npm-global", "bin"),
      "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"].join(delimiter),
  };
  if (process.platform === "win32") {
    env.USERPROFILE = home;
    env.SystemRoot = process.env.SystemRoot;
    env.PATH = dirname(process.execPath) + delimiter + join(env.SystemRoot, "System32");
  }
  const config = [
    'model_provider="openai"', 'chatgpt_base_url="https://chatgpt.com/backend-api"',
    'web_search="disabled"', "mcp_servers={}", "project_doc_max_bytes=0", "notify=[]",
    "features.skip_host_skill_discovery=true", "analytics.enabled=false", 'history.persistence="none"',
    ...disabled.map(key => "features." + key + "=false"),
  ];
  return {
    args: ["app-server", "--listen", "stdio://", ...config.flatMap(value => ["-c", value])],
    options: { cwd, env, shell: false, stdio: ["pipe", "pipe", "ignore"], windowsHide: true },
  };
}

export function allowedEnvironment(env) {
  return !Object.keys(env).some(key => /^(OPENAI_|CODEX_(API_|HOME$|BASE_URL|ENDPOINT|AUTH_|ACCESS_TOKEN)|NODE_DEBUG)/i.test(key));
}

export function allowedQuestion(text) {
  return typeof text === "string" && text.trim().length > 0 && text.length <= 2000 &&
    !/[\p{Cc}\p{Cf}@]|^\s*[!/]|(?:^|\s)(?:bearer\s|sk-|-----BEGIN )|(?:password|token|secret|api[_-]?key)\s*[:=]/iu.test(text);
}

// The workspace panel may send one synthetic trial question only. It is fixed here so the policy is
// decided by this module, not by the page or by an option a caller can widen.
export const FIXED_QUESTION = "Add 1729 and 3614. Reply only in the format SELLER_CODEX_<sum> using digits. Do not use tools.";

export function isFixedQuestion(text) {
  return text === FIXED_QUESTION;
}

export const failures = {
  transport: "Codex启动或通讯故障",
  account: "现有个人ChatGPT认购认证未确认",
  thread: "启动隔离对话或无法验证设置",
  turn: "问题处理失败",
  missing: "同一对话未经证实的最终回应",
  tool: "阻止工具或批准请求",
  timeout: "响应超时",
  cancelled: "取消提问",
};

// One request in flight. No account metadata, tool output or unconfirmed message reaches the terminal.
export async function askTurn(child, { cwd, prompt, signal, timeout = 120000 }) {
  const lines = createInterface({ input: child.stdout, crlfDelay: Infinity });
  let stopped;
  function stop() {
    stopped ??= signal.aborted ? "cancelled" : "transport";
    lines.close();
    child.kill();
  }
  const timer = setTimeout(() => { stopped = "timeout"; stop(); }, timeout);
  for (const source of [child, child.stdin, lines]) source.once("error", stop);
  signal.addEventListener("abort", stop, { once: true });
  const send = packet => child.stdin.write(JSON.stringify(packet) + "\n");
  let pending = 1;
  let threadId;
  let turnId;
  let answer;
  const failure = () => ({ failure: stopped ?? ["turn", "transport", "account", "thread", "turn"][pending] });
  try {
    if (signal.aborted) return { failure: "cancelled" };
    send({ id: 1, method: "initialize", params: {
      clientInfo: { name: "seller_local", title: "Seller Local", version: "0.1.0" },
    } });
    for await (const line of lines) {
      if (stopped || line.length > 1024 * 1024) return failure();
      const { id, method, params, result, error } = JSON.parse(line);
      if (error || method === "error") return failure();
      if (method && id != null) return { failure: "tool" };
      if (!method) {
        if (!pending || id !== pending || !result) return { failure: "transport" };
        if (pending === 1) {
          send({ method: "initialized" });
          send({ id: ++pending, method: "account/read", params: { refreshToken: false } });
        } else if (pending === 2) {
          if (result.account?.type !== "chatgpt" ||
              !["go", "plus", "pro", "prolite", "promax"].includes(result.account.planType)) return failure();
          send({ id: ++pending, method: "thread/start", params: {
            cwd, ephemeral: true, approvalPolicy: "never", sandbox: "read-only", modelProvider: "openai",
            baseInstructions: instructions, developerInstructions: instructions,
          } });
        } else if (pending === 3) {
          threadId = result.thread?.id;
          if (typeof threadId !== "string" || !threadId || result.thread.ephemeral !== true ||
              result.modelProvider !== "openai" || result.approvalPolicy !== "never" ||
              result.sandbox?.type !== "readOnly" || result.sandbox.networkAccess !== false ||
              result.cwd !== cwd || !Array.isArray(result.instructionSources) || result.instructionSources.length) return failure();
          send({ id: ++pending, method: "turn/start", params: {
            threadId, input: [{ type: "text", text: prompt, text_elements: [] }],
            approvalPolicy: "never", sandboxPolicy: { type: "readOnly", networkAccess: false },
            serviceTierForTurn: "default",
          } });
        } else {
          turnId = result.turn?.id;
          if (typeof turnId !== "string" || !turnId || result.turn.status !== "inProgress" || result.turn.error) return failure();
          pending = 0;
        }
        continue;
      }
      if (pending || params?.threadId !== threadId) continue;
      if (method === "turn/completed" && params.turn?.id === turnId) {
        if (params.turn.status !== "completed" || params.turn.error) return failure();
        return answer ? { answer } : { failure: "missing" };
      }
      if (params.turnId !== turnId || !["item/started", "item/completed"].includes(method)) continue;
      const { item } = params;
      if (!["userMessage", "agentMessage", "reasoning"].includes(item.type)) return { failure: "tool" };
      if (method !== "item/completed" || item.type !== "agentMessage" || item.phase !== "final_answer") continue;
      if (answer !== undefined || typeof item.text !== "string") return { failure: "missing" };
      answer = stripVTControlCharacters(item.text).replace(/(?![\n\t])[\p{Cc}\p{Cf}]/gu, "").trim();
    }
    return { failure: stopped ?? (pending ? "transport" : "missing") };
  } catch {
    return { failure: stopped ?? "transport" };
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", stop);
    lines.close();
    child.stdin.end();
    const force = setTimeout(() => child.kill("SIGKILL"), 1500);
    force.unref();
    child.once("close", () => clearTimeout(force));
  }
}

// One isolated question: environment check, throwaway cwd, one codex app-server, one turn.
export async function runIsolatedAsk(prompt, signal) {
  if (!allowedEnvironment(process.env)) return { failure: "environment" };
  const cwd = await mkdtemp(join(await realpath(tmpdir()), "seller-ask-"));
  try {
    const { args, options } = askOptions(cwd);
    return await askTurn(spawn("codex", args, options), { cwd, prompt, signal });
  } finally {
    await rm(cwd, { force: true, recursive: true });
  }
}

export async function askLocal(signal) {
  if (!allowedEnvironment(process.env)) {
    process.stderr.write("未运行，因为需要外部身份验证或连接设置。\n");
    return 77;
  }
  const input = createInterface({ input: process.stdin, output: process.stdout, historySize: 0, signal });
  let prompt;
  try {
    process.stderr.write("Codex · 一个悬而未决的问题： ");
    for await (const line of input) { prompt = line; break; }
  } finally {
    input.close();
  }
  if (signal.aborted || !allowedQuestion(prompt)) return 64;
  const result = await runIsolatedAsk(prompt, signal);
  if (result.failure === "environment") {
    process.stderr.write("未运行，因为需要外部身份验证或连接设置。\n");
    return 77;
  }
  if (result.failure) {
    process.stderr.write(failures[result.failure] + "\n");
    return 1;
  }
  process.stdout.write(result.answer + "\n");
  return 0;
}
