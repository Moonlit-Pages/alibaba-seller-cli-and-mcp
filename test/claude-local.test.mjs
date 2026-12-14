import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { userInfo } from "node:os";
import { isAbsolute } from "node:path";
import { fileURLToPath } from "node:url";
import { runLocalQuestion } from "../lib/claude-local.mjs";

const personal = {
  loggedIn: true, authMethod: "claude.ai", apiProvider: "firstParty",
  subscriptionType: "max", ignored: "synthetic metadata",
};
const confirmed = ["--confirmed-credits-off"];
const question = "请为我们的夏季广告提出一个标题。";

async function simulate({
  args = confirmed, prompt = question, env = {}, account = personal,
  status = { status: 0, stdout: JSON.stringify(account) },
  answer = { status: 0, stdout: "\x1b[31m夏季特价\x1b[0m\x07\n" },
} = {}) {
  const calls = [], output = [];
  let reads = 0;
  const code = await runLocalQuestion({
    args, env, read: () => { reads++; return prompt; }, write: text => output.push(text),
    run(exe, argv, options) {
      calls.push({ exe, argv, options });
      return calls.length === 1 ? status : answer;
    },
  });
  return { code, calls, output, reads };
}

test("only a confirmed personal subscription reaches a single stdin-only question", async () => {
  const { code, calls, output, reads } = await simulate({ env: { UNRELATED: "synthetic" } });
  assert.equal(code, 0);
  assert.equal(reads, 1);
  assert.deepEqual(output, ["夏季特价\n"]);
  assert.equal(calls.length, 2);
  const [status, response] = calls;
  assert.deepEqual(status.argv.slice(-3), ["auth", "status", "--json"]);
  assert.equal(status.options.input, undefined);
  assert.equal(status.exe, response.exe);
  assert.ok(isAbsolute(status.exe));
  for (const { argv, options } of calls) {
    for (const name of ["--safe-mode", "--restricted", "--strict-mcp-config"]) assert.ok(argv.includes(name));
    assert.equal(options.shell, false);
    assert.equal(options.stdio[2], "ignore");
    assert.equal(options.env.UNRELATED, undefined);
    assert.ok(options.timeout > 0);
    assert.ok(!argv.join(" ").includes(question));
    assert.ok(!argv.some(arg => /fallback|bypass|dangerously|resume|synthetic/i.test(arg)));
  }
  assert.equal(response.argv[0], "-p");
  assert.equal(response.options.input, question + "\n");
  for (const flag of ["--no-session-persistence", "--no-chrome", "--disable-slash-commands"]) {
    assert.ok(response.argv.includes(flag));
  }
  for (const [flag, value] of [["--tools", ""], ["--permission-mode", "dontAsk"], ["--permission-prompts", "none"]]) {
    assert.equal(response.argv[response.argv.indexOf(flag) + 1], value);
  }
});

test("only macOS receives the OS username, never an inherited USER, for both CLI calls", async (t) => {
  const previous = process.env.USER;
  t.after(() => {
    if (previous === undefined) delete process.env.USER;
    else process.env.USER = previous;
  });
  process.env.USER = "synthetic-injected-user";
  const { code, calls } = await simulate({ env: { USER: process.env.USER } });
  assert.equal(code, 0);
  assert.equal(calls.length, 2);
  for (const { options } of calls) {
    if (process.platform === "darwin") {
      assert.ok(options.env.USER === userInfo().username);
      assert.ok(options.env.USER !== process.env.USER);
    } else {
      assert.ok(!Object.hasOwn(options.env, "USER"));
    }
  }
});

test("absent confirmation, extra options and conflicting auth stop before input or subprocesses", async () => {
  const cases = [[], ["--help"], [...confirmed, "extra"]].map(args => ({ args }));
  for (const key of ["ANTHROPIC_API_KEY", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CONFIG_DIR", "NODE_DEBUG"]) {
    cases.push({ env: { get [key]() { assert.fail("do not read credential values"); } } });
  }
  for (const fixture of cases) {
    assert.deepEqual(await simulate(fixture), { code: 77, calls: [], output: [], reads: 0 });
  }
});

test("commands, file references, credential-shaped and multiline input never reach the CLI", async () => {
  for (const prompt of ["", "/login", "!pwd", "@file", "token: demo", "a\nb", "x".repeat(2001)]) {
    assert.deepEqual(await simulate({ prompt }), { code: 64, calls: [], output: [], reads: 1 });
  }
});

test("invalid account, other billing, malformed and failed status never start a question", async () => {
  const fixtures = [
    { loggedIn: false }, { authMethod: "apiKey" }, { apiProvider: "other" }, { apiKeySource: "env" },
    { subscriptionType: "team" }, { subscriptionType: null },
  ].map(change => ({ account: { ...personal, ...change } }));
  fixtures.push({ status: { status: 0, stdout: "invalid" } }, { status: { status: 1, stdout: "private" } });
  for (const fixture of fixtures) {
    const { code, calls, output } = await simulate(fixture);
    assert.equal(code, 77);
    assert.equal(calls.length, 1);
    assert.deepEqual(output, []);
  }
});

test("empty, failed and timed out answers are not printed or retried", async () => {
  for (const answer of [{ status: 0, stdout: "\x07" }, { status: 1, stdout: "private" },
    { error: new Error("synthetic timeout"), stdout: "partial" }]) {
    const { code, calls, output } = await simulate({ answer });
    assert.equal(code, 1);
    assert.equal(calls.length, 2);
    assert.deepEqual(output, []);
  }
});

test("Seller CLI refuses piped execution without displaying any diagnostics", () => {
  const entry = fileURLToPath(new URL("../bin/alibaba-seller.mjs", import.meta.url));
  const result = spawnSync(process.execPath, [entry, "claude-local", ...confirmed], {
    env: { PATH: "", SystemRoot: process.env.SystemRoot }, encoding: "utf8", timeout: 10000,
  });
  assert.equal(result.status, 77);
  assert.equal(result.stdout + result.stderr, "");
});
