#!/usr/bin/env python3
"""seller-central screen-api: Accio gateway custom MCP server (read only).

Gateway /mcp/custom/servers -> this server -> the alibaba-data CLI -> seller-center screen APIs
(the same requests the seller-center pages send, engine/pages.json). Auth = the CLI's saved seller
session. Which commands it may run comes from commands.json (made from lib/cli.mjs READ_COMMANDS,
no write command in it); accounts in BLOCKED_ACCOUNTS are refused here as well.

Layout next to this file (alibaba-accio attach writes it under ~/.aliops-ops/seller-gw):
  config.json     {"SELLER_CLI": "<alibaba-data.mjs of a copy outside ~/Documents>", "NODE": "<node>"}
                  the file beats env: Accio keeps the env it registered, and a CLI under ~/Documents
                  hangs on TCC (SELLER_GW_CONFIG points elsewhere, for tests)
  commands.json   ["ads quality", ...] read commands only
  runs/<job>.json finished job results (the gateway gives one tools/call 30 s)

Tools: seller_central_read{command,account,start,end} -> result, or {state:"running",job_id} when it
does not finish within WAIT seconds; seller_central_result{job_id} -> result (still running: wait again).
Read-only task tools and their bundled skills cover onboarding, weekly ads and weekly reporting.
The CLI runs with --transport api, so a gateway call never loops back into the gateway.
"""
from datetime import date
import ast
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid

# seller_ops is repository-native and dependency-free.  Keep this adapter thin:
# its registry and execution live beside the shared service used by the CLI.
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
try:
    from seller_ops.mcp_tools import definitions as seller_ops_definitions, execute as seller_ops_execute
except ImportError:  # attached standalone gateway copies predate the optional repository package
    seller_ops_definitions = lambda: []
    seller_ops_execute = None

HERE = os.path.dirname(os.path.abspath(__file__))
WAIT = 25  # the gateway gives one tools/call 30 s
INLINE_LIMIT = 200000  # the gateway cuts a tool result near 400k chars: bigger answers go to runs/<job>.json
DEFAULT_ACCOUNT = "thedozers"
BLOCKED_ACCOUNTS = ("wonnischoice", "linea")
ACCOUNT = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
def _auth_reason_next():
    """Read the Python-owned registry without maintaining an MCP-side copy."""
    roots = [Path(HERE)]
    config_path = Path(os.environ.get("SELLER_GW_CONFIG") or Path(HERE) / "config.json")
    try:
        roots.append(Path(json.loads(config_path.read_text(encoding="utf-8"))["SELLER_CLI"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        candidates = (ancestor / "engine" / "auth_reasons.py"
                      for root in roots for ancestor in (root, *root.parents))
        registry = next(path for path in candidates if path.is_file())
        tree = ast.parse(registry.read_text(encoding="utf-8"), filename=str(registry))
        assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == "AUTH_REASONS"
                                  for target in node.targets))
        value = ast.literal_eval(assignment.value)
        return {reason: fields["next"] for reason, fields in value.items()}
    except (OSError, SyntaxError, ValueError, TypeError, KeyError, AttributeError, StopIteration) as exc:
        print("warning: auth reason registry unavailable; forwarding reason codes without next (%s)" %
              type(exc).__name__, file=sys.stderr)
        return {}


AUTH_REASON_NEXT = _auth_reason_next()
JOB_ID = re.compile(r"^[0-9a-f]{12}$")
AUTH_REASON = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
RUNS = os.environ.get("SELLER_GW_RUNS", os.path.join(HERE, "runs"))
SKILLS_EXTENSION = "io.modelcontextprotocol/skills"
SKILL_URIS = {
    f"skill://{name}/SKILL.md": name
    for name in ("seller-onboarding", "seller-weekly-ads", "seller-weekly-report", "seller-weekly-brief", "seller-inquiry")
}
ONBOARDING_URI = "skill://seller-onboarding/SKILL.md"
WEEKLY_REPORT_SOURCES = (
    ("ads report", "account_day"),
    ("store summary", "store_summary"),
    ("inquiries stats", "inquiry_stats"),
)

TOOLS = [{
  "name": "seller_central_read",
  "description": "读取卖家中心屏幕数据（广告、产品分析、询盘统计等）。 command = alibaba-data 读取命令（例如“广告报告”、“分析产品”、“查询统计信息”）— commands.json 用于列表。只读。如果无法在25秒内完成，则返回state=running和job_id，并继续seller_central_result。",
  "inputSchema": {"type": "object", "properties": {
    "command": {"type": "string"}, "account": {"type": "string"},
    "start": {"type": "string"}, "end": {"type": "string"},
    "format": {"type": "string", "enum": ["json", "csv", "table"]},
    "out": {"type": "string"}},
    "required": ["command"], "additionalProperties": False}},
 {"name": "seller_central_result",
  "description": "当 seller_central_read 在 30 秒内未能完成并返回 job_id 时，将收到结果（最多等待 25 秒，如果还没有，则 state=running）。",
  "inputSchema": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"], "additionalProperties": False}}]

# One group tool covers each CLI executable.  Keeping the CLI command as data
# (rather than creating a second registry with a tool per subcommand) makes the
# MCP surface follow the CLI exactly; docs/COVERAGE.md records this 1:N mapping.
TOOLS.insert(1, {"name": "seller_cli", "description": "MCP 所有 Seller CLI 命令的组工具。该程序是data/inquiry/manage/accio/ads。客户公司按帐户选择每个请求。写命令需要 confirm:true。",
 "inputSchema": {"type": "object", "properties": {
   "program": {"type": "string", "enum": ["data", "inquiry", "manage", "accio", "ads"]},
   "command": {"type": "string"}, "args": {"type": "array", "items": {"type": "string"}},
   "account": {"type": "string"}, "confirm": {"type": "boolean"}},
   "required": ["program", "command", "account"], "additionalProperties": False}})
TASK_TOOLS = {
    "seller_onboarding_status": (
        "检查认证/许可文件的注册清单和审核状态。", ("account",)),
    "seller_onboarding_guidance": (
        "返回认证/许可文件注册和审查确认程序以指导运营商。", ()),
    "seller_weekly_ads": (
        "查看指定连续7天的广告效果表。 report_timezone 是 America/Los_Angeles。", ("account", "start", "end")),
    "seller_weekly_report": (
        "返回指定连续7天的广告/店铺/查询报表的来源表和查询状态。广告 report_timezone 是 America/Los_Angeles。", ("account", "start", "end")),
    "seller_campaigns": (
        "返回指定时间段内的只读广告系列设置和每日效果。", ("account", "start", "end")),
    "seller_inquiry_list": ("阅读查询清单。", ("account",)),
    "seller_inquiry_messages": ("阅读查询对话历史记录。", ("account", "inquiry_id")),
    "seller_inquiry_draft": ("起草对您的询问的答复，但不要发送。", ("account", "inquiry_id")),
}
TOOLS.extend({
    "name": name,
    "description": description + ("如果 state=running，则继续 seller_central_result。" if fields else ""),
    "inputSchema": {"type": "object", "properties": {field: {"type": "string"} for field in fields},
                    "required": list(fields), "additionalProperties": False},
    "annotations": {"readOnlyHint": True},
} for name, (description, fields) in TASK_TOOLS.items())
TOOLS.extend(seller_ops_definitions())

INQUIRY_WRITES = frozenset(("reply", "send-card", "send-file", "send-product", "mark-read", "mark-unread", "template send", "tag add", "tag remove"))
REFUSED_OPTIONS = frozenset(("send", "confirm-token", "flow-token", "key", "yes", "ye", "no-dry-run", "allow-resend"))


def _load_value_flags():
    """Use the CLI parser's checked-in data file; failure makes inquiry parsing fail closed."""
    try:
        path = Path(HERE).parents[1] / "lib" / "flags-with-value.json"
        values = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise ValueError("invalid flags-with-value.json")
        return frozenset(values)
    except (OSError, ValueError):
        return None


VALUE_FLAGS = _load_value_flags()


def parse_cli_args(tokens):
    """Mirror lib/cli.mjs parseArgs, including its intentionally non-special `--` handling."""
    if VALUE_FLAGS is None:
        raise ValueError("CLI value option registry unavailable")
    pos, opt = [], {"from": [], "seed": [], "transport": "accio"}
    i = 0
    while i < len(tokens):
        value = tokens[i]
        if not value.startswith("--"):
            pos.append(value)
            i += 1
            continue
        option, separator, inline = value[2:].partition("=")
        if option in VALUE_FLAGS:
            if separator:
                parsed = inline
            else:
                i += 1
                if i >= len(tokens):
                    raise ValueError("missing option value")
                parsed = tokens[i]
            if option in ("from", "seed"):
                opt[option].append(parsed)
            else:
                opt[option] = parsed
        else:
            opt[option] = True
        i += 1
    return pos, opt


def has_send_flag(tokens):
    """Compatibility helper: report whether parsed arguments violate the MCP safety boundary."""
    try:
        _, opt = parse_cli_args(tokens)
    except ValueError:
        return True
    return unsafe_cli_args(tokens, opt)


def unsafe_cli_args(tokens, opt):
    if REFUSED_OPTIONS.intersection(opt) or "" in opt:
        return True
    # Check inline dry-run values only in option positions; a value option may legitimately contain
    # text such as "--dry-run=false".
    skip_value = False
    for value in tokens:
        if skip_value:
            skip_value = False
            continue
        option, separator, inline = value[2:].partition("=") if value.startswith("--") else ("", "", "")
        if option == "dry-run" and separator and inline.lower() in ("false", "0", "no"):
            return True
        if option in VALUE_FLAGS and not separator:
            skip_value = True
    return any(value.startswith("-") and not value.startswith("--") for value in tokens)

JOBS = {}
JOBS_LOCK = threading.Lock()
_READ = None


def _config():
    path = os.environ.get("SELLER_GW_CONFIG") or os.path.join(HERE, "config.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def read_commands():
    """The read allowlist (commands.json next to this file). Missing list = every command refused."""
    global _READ
    if _READ is None:
        try:
            with open(os.path.join(HERE, "commands.json"), encoding="utf-8") as fh:
                _READ = frozenset(x.strip() for x in json.load(fh) if isinstance(x, str) and x.strip())
        except (OSError, ValueError):
            _READ = frozenset()
    return _READ


def cli_argv():
    conf = _config()
    cli = conf.get("SELLER_CLI") or os.environ.get("SELLER_CLI", "")
    node = conf.get("NODE") or os.environ.get("SELLER_NODE") or "/opt/homebrew/bin/node"
    return node, cli


def grouped_cli(args):
    program = str(args.get("program") or "")
    if program not in ("data", "inquiry", "manage", "accio", "ads"):
        return result({"success": False, "reason": "bad_program"}, True)
    command = " ".join(str(args.get("command") or "").split())
    account = str(args.get("account") or "").strip()
    extra = args.get("args") or []
    if any(b in account for b in BLOCKED_ACCOUNTS) or not ACCOUNT.match(account):
        return result({"success": False, "reason": "account_refused"}, True)
    if not command or not isinstance(extra, list) or not all(isinstance(x, str) for x in extra):
        return result({"success": False, "reason": "bad_command_or_args"}, True)
    tokens = [*command.split(), *extra]
    try:
        pos, opt = parse_cli_args(tokens)
    except ValueError:
        return result({"success": False, "rc": 64, "reason": "cli_args_unparseable_via_mcp"}, True)
    if pos and (pos[0] == "unblock" or pos[:2] == ["inquiry", "unblock"]):
        return result({"success": False, "rc": 64, "reason": "inquiry_unblock_refused_via_mcp"}, True)
    if unsafe_cli_args(tokens, opt):
        return result({"success": False, "rc": 64, "reason": "send_flag_refused_via_mcp"}, True)
    inquiry_write = any(pos[:len(prefix)] == prefix for prefix in
                        (value.split() for value in (*INQUIRY_WRITES, "flow", "flow run")))
    is_write = (program == "manage" or program == "inquiry" and inquiry_write
                or program == "data" and pos[:2] == ["auth", "refresh"]
                or program == "ads" and pos[:1] != ["backups"])
    if is_write and args.get("confirm") is not True:
        return result({"success": False, "rc": 64, "reason": "confirm_true_required"}, True)
    node, data_cli = cli_argv()
    if not data_cli:
        return result({"success": False, "reason": "cli_missing"}, True)
    names = {"data": "alibaba-data.mjs", "inquiry": "alibaba-inquiry.mjs", "manage": "alibaba-manage.mjs", "accio": "alibaba-accio.mjs", "ads": "alibaba-ads.mjs"}
    executable = os.path.join(os.path.dirname(data_cli), names[program])
    if not os.path.isfile(executable):
        return result({"success": False, "reason": "cli_missing", "program": program}, True)
    argv = [node, executable, *command.split(), *extra, "--account", account]
    if program == "inquiry" and is_write:
        # MCP inquiry writes are preview-only even if a caller supplies token/send fields.
        # A human must copy the preview token into the local CLI.
        argv.append("--dry-run")
    elif is_write:
        argv.append("--yes")
    answer = started(uuid.uuid4().hex[:12], argv, program + " " + command)[1]
    if program == "inquiry" and is_write:
        answer["content"].append({"type": "text", "text": "仅预览：在 CLI 中进行人工验证后，发送至 --send --confirm-token。"})
    return answer


def result(value, error=False, structured=False):
    answer = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "isError": error}
    if structured and isinstance(value, dict):
        answer["structuredContent"] = value
    return answer


def start_job(job, command, operation, *args):
    with JOBS_LOCK:
        JOBS[job] = {"state": "running", "started": time.time(), "command": command}
    threading.Thread(target=_run, args=(job, operation, args), daemon=True).start()
    return job, wait(job)


def started(job, argv, command):
    """-> (job, answer). Runs one CLI command; wait() gives the answer or running."""
    return start_job(job, command, execute_cli, argv)


def read_argv(node, cli, command, account):
    return [node, cli, *command.split(), "--account", account, "--transport", "api"]


def read(args, *, require_full_week=False):
    command = " ".join(str(args.get("command") or "").split())
    account = str(args.get("account") or DEFAULT_ACCOUNT).strip()
    if command not in read_commands():
        return result({"success": False, "reason": "not_a_read_command", "command": command}, True)
    if any(b in account for b in BLOCKED_ACCOUNTS) or not ACCOUNT.match(account):
        return result({"success": False, "reason": "account_refused"}, True)
    node, cli = cli_argv()
    if not cli or not os.path.isfile(cli):
        return result({"success": False, "reason": "cli_missing", "detail": "alibaba-accio attach"}, True)
    argv = read_argv(node, cli, command, account)
    fmt = str(args.get("format") or "json")  # the CLI's own output contract: json / csv / table
    if fmt not in ("json", "csv", "table"):
        return result({"success": False, "reason": "bad_format", "field": "format"}, True)
    if fmt != "table":
        argv.append("--" + fmt)
    if args.get("out"):
        argv += ["--out", str(args["out"])]
    for key in ("start", "end"):
        if args.get(key):
            if not DATE.match(str(args[key])):
                return result({"success": False, "reason": "bad_date", "field": key}, True)
            argv += ["--" + key, str(args[key])]
    job = uuid.uuid4().hex[:12]
    if require_full_week:
        return start_job(job, command, execute_cli, argv, require_full_week)[1]
    return started(job, argv, command)[1]


def _pattern(text):
    """stderr joined with \\n so the caller can find these lines again in its own run."""
    return "\\n".join(x.strip() for x in text.splitlines() if x.strip())[-1500:]


def auth_failure(stderr, rc=None):
    """Last valid auth contract line wins; unrelated JSON diagnostics are ignored."""
    if not rc:
        return {}
    for line in reversed((stderr or "").splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        reason = value.get("auth_reason") if isinstance(value, dict) else None
        if not isinstance(reason, str):
            continue
        if not AUTH_REASON_NEXT:
            return {"auth_reason": reason}
        if reason in AUTH_REASON_NEXT:
            return {"auth_reason": reason, "next": AUTH_REASON_NEXT[reason]}
    return {}


def _count(data):
    """(mode, n) of the rows in one CLI JSON answer, so the caller can compare two runs.
    'list' = len of the first row list found, 'flat' = items of a flat row object."""
    if isinstance(data, list):
        return "list", len(data)
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                return "list", len(v)
            if isinstance(v, dict):
                mode, n = _count(v)
                if mode == "list":
                    return mode, n
        if data and all(not isinstance(v, (list, dict)) for v in data.values()):
            return "flat", len(data)
    return "none", 0


def execute_cli(argv, require_full_week=False):
    try:
        proc = subprocess.run(argv, capture_output=True, encoding="utf-8", timeout=1800,
                              cwd=os.path.dirname(os.path.dirname(argv[1])))
        try:
            data = json.loads(proc.stdout) if proc.stdout.strip() else None
        except ValueError:
            data = None
        # what this run answered (row mode + count, stderr lines): the caller compares it with its own
        # run and drops the lines the CLI printed the same way, so nothing shows twice
        passed = {"mode": _count(data)[0], "rows": _count(data)[1], "stderr": _pattern(proc.stderr)}
        out = {"success": proc.returncode == 0, "rc": proc.returncode, "data": data,
               "stdout": proc.stdout, "stderr": proc.stderr[-20000:], "passed": passed}
        out.update(auth_failure(proc.stderr, proc.returncode))
        if require_full_week and out["success"]:
            missing = data.get("missing_dates") if isinstance(data, dict) else None
            if missing:
                out.update(success=False, reason="partial_period", incomplete=True)
            elif any(word in proc.stderr for word in ("尚未统计", "尚未计算")):  # compatibility fallback for older CLI output
                out.update(success=False, reason="period_clipped", incomplete=True)
    except subprocess.TimeoutExpired:
        # A timeout has no child return code and may leave a partial stderr line; do not
        # promote an unconfirmed auth reason from a process that did not finish.
        out = {"success": False, "rc": None, "reason": "timeout_1800s", "data": None}
    except OSError as e:
        out = {"success": False, "rc": None, "reason": type(e).__name__, "data": None}
    return out


def job_failure(exc):
    return {"success": False, "rc": None, "reason": type(exc).__name__, "data": None}


def _run(job, operation, args):
    try:
        out = operation(*args)
    except Exception as exc:
        out = job_failure(exc)
    with JOBS_LOCK:
        info = dict(JOBS.get(job) or {})
    finished = {"state": "done", "job_id": job, "command": info.get("command"),
                "seconds": round(time.time() - (info.get("started") or time.time()), 1)}
    runs_file = os.path.join(RUNS, job + ".json")
    tmp = runs_file + ".tmp"
    answer = None
    try:
        full = dict(out, **finished)
        if len(out.get("stdout") or "") > INLINE_LIMIT or len(json.dumps(out.get("data"))) > INLINE_LIMIT:
            # The gateway cuts a tool result when it is large (a truncated string is invalid JSON).
            # Keep the whole answer in runs/<job>.json and answer with where it is.
            fields = ("state", "success", "rc", "reason", "stderr", "passed", "command", "seconds", "job_id")
            answer = {key: full[key] for key in fields if key in full}
            answer["result_file"] = runs_file
        else:
            answer = full
        # write the file before state=done: a poller that sees done reads a complete file (atomic replace)
        os.makedirs(RUNS, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(full, fh, ensure_ascii=False)
        os.replace(tmp, runs_file)
    except Exception as exc:
        if isinstance(exc, OSError) and answer is not None:
            if "result_file" in answer:
                del answer["result_file"]
                answer.update(success=False, rc=None, reason="runs_file_failed")
                full = answer
        else:
            full = answer = dict(job_failure(exc), **finished)
        try:
            os.unlink(tmp)
        except OSError:
            pass
    with JOBS_LOCK:
        info.update(full)
        info["_answer"] = answer
        JOBS[job] = info
    return answer


def wait(job):
    end = time.time() + WAIT
    while time.time() < end:
        with JOBS_LOCK:
            info = JOBS.get(job)
        if info and info.get("state") == "done":
            return result(info.get("_answer") or info, not info.get("success"))
        time.sleep(0.5)
    with JOBS_LOCK:
        info = JOBS.get(job)
    if not info:
        return result({"success": False, "reason": "unknown_job", "job_id": job}, True)
    return result({"success": True, "state": "running", "job_id": job, "command": info.get("command"),
                   "seconds": round(time.time() - (info.get("started") or time.time()), 1),
                   "next": "seller_central_result 中的相同 job_id"})


def weekly_report(node, cli, account, start, end):
    sections = {}
    for command, table in WEEKLY_REPORT_SOURCES:
        argv = read_argv(node, cli, command, account) + ["--json", "--start", start, "--end", end]
        output = execute_cli(argv)
        data = output["data"]
        rows = data.get(table) if isinstance(data, dict) else None
        reason = None
        auth_reason = output.get("auth_reason")
        trusted_auth = isinstance(auth_reason, str) and auth_reason in AUTH_REASON_NEXT
        if output["rc"] == 3:
            stderr = output.get("stderr", "")
            range_incomplete = ("range tables short of totalRows" in stderr or
                                bool(re.search(r'"rangeIncomplete"\s*:\s*true|rangeIncomplete\s*=\s*true',
                                               stderr)))
            reason = ("auth_failed" if trusted_auth else
                      "incomplete" if range_incomplete else "incomplete_or_auth")
        elif not output["success"]:
            reason = output.get("reason", "read_failed")
        elif not isinstance(rows, list):
            reason = "missing_table"
        elif any(word in output["stderr"] for word in ("尚未统计", "尚未计算")):
            reason = "period_clipped"
        notices = [line.strip() for line in output.get("stderr", "").splitlines()
                   if line.strip().startswith(("说明：", "信息："))]
        sections[table] = {"source": command, "success": reason is None, "rc": output["rc"],
                           "rows": rows if reason is None else None}
        if notices:
            sections[table]["notices"] = notices
        if command == "ads report" and isinstance(data, dict):
            campaign_rows = data.get("campaign_day")
            sections[table]["account_spend_basis"] = "campaign_day sum (account tables overlap by source_table)"
            sections[table]["campaign_day"] = campaign_rows if isinstance(campaign_rows, list) else None
            for key in ("report_timezone", "server_timezone_note", "server_available_until",
                        "covered_dates", "missing_dates", "missing_date_reasons", "table_coverage",
                        "incomplete", "period_total_basis", "period_totals", "seven_day_totals"):
                if key in data:
                    sections[table][key] = data[key]
            if data.get("missing_dates"):
                sections[table].update(success=False, reason="partial_period", incomplete=True)
        if reason:
            sections[table]["reason"] = reason
            if trusted_auth:
                sections[table].update(auth_reason=auth_reason, next=AUTH_REASON_NEXT[auth_reason])
    success = all(section["success"] for section in sections.values())
    answer = {"success": success, "rc": 0 if success else 1,
              "data": {"requested_period": {"start": start, "end": end}, "sections": sections}}
    auth = next((section for section in sections.values() if section.get("auth_reason")), {})
    answer.update({key: auth[key] for key in ("auth_reason", "next") if key in auth})
    return answer


def task_tool(name, args):
    _, fields = TASK_TOOLS[name]
    if not isinstance(args, dict) or set(args) != set(fields) or any(not isinstance(args[f], str) for f in fields):
        return result({"success": False, "reason": "bad_arguments"}, True)
    if name == "seller_onboarding_guidance":
        _, _, guidance = skill_document(ONBOARDING_URI)
        return result({"success": True, "skill_uri": ONBOARDING_URI, "guidance": guidance.strip()})
    account = args["account"]
    if not ACCOUNT.fullmatch(account) or any(blocked in account for blocked in BLOCKED_ACCOUNTS):
        return result({"success": False, "reason": "account_refused"}, True)
    if name == "seller_onboarding_status":
        return read({"command": "certifications list", "account": account})
    if name.startswith("seller_inquiry_"):
        command = {"seller_inquiry_list": "inquiries", "seller_inquiry_messages": "messages",
                   "seller_inquiry_draft": "draft"}[name]
        extra = [] if name == "seller_inquiry_list" else ["--inquiry-id", args["inquiry_id"]]
        return grouped_cli({"program": "inquiry", "command": command, "args": extra, "account": account})
    start, end = args["start"], args["end"]
    if name == "seller_campaigns":
        try:
            valid_range = bool(DATE.fullmatch(start) and DATE.fullmatch(end) and
                               date.fromisoformat(start) <= date.fromisoformat(end))
        except ValueError:
            valid_range = False
        if not valid_range:
            return result({"success": False, "reason": "valid_date_range_required"}, True)
        if any(command not in read_commands() for command in ("ads campaigns", "ads report")):
            return result({"success": False, "reason": "not_a_read_command"}, True)
        node, cli = cli_argv()
        if not cli or not os.path.isfile(cli):
            return result({"success": False, "reason": "cli_missing", "detail": "alibaba-accio attach"}, True)
        return start_job(uuid.uuid4().hex[:12], name, campaign_report, node, cli, account, start, end)[1]
    try:
        start_date = date.fromisoformat(start)
        is_week = (DATE.fullmatch(start) and DATE.fullmatch(end) and
                   (date.fromisoformat(end) - start_date).days == 6)
    except ValueError:
        is_week = False
    if not is_week:
        return result({"success": False, "reason": "seven_day_range_required"}, True)
    if name == "seller_weekly_ads":
        return read({"command": "ads report", **args}, require_full_week=True)
    if any(command not in read_commands() for command, _ in WEEKLY_REPORT_SOURCES):
        return result({"success": False, "reason": "not_a_read_command"}, True)
    node, cli = cli_argv()
    if not cli or not os.path.isfile(cli):
        return result({"success": False, "reason": "cli_missing", "detail": "alibaba-accio attach"}, True)
    return start_job(uuid.uuid4().hex[:12], name, weekly_report, node, cli, account, start, end)[1]


def campaign_report(node, cli, account, start, end):
    """Combine only allowlisted read commands; never invoke an ads writer."""
    outputs = {}
    for command in ("ads campaigns", "ads report"):
        argv = read_argv(node, cli, command, account) + ["--json", "--start", start, "--end", end]
        outputs[command] = execute_cli(argv)
    campaigns = (outputs["ads campaigns"].get("data") or {}).get("campaigns")
    days = (outputs["ads report"].get("data") or {}).get("campaign_day")
    success = all(out.get("success") for out in outputs.values()) and isinstance(campaigns, list) and isinstance(days, list)
    performance = {}
    for row in days or []:
        performance.setdefault(str(row.get("campaign_id") or ""), []).append(row)
    def attach(campaign, rows):
        currency_rows = {}
        unknown = missing_cost = 0
        for row in rows:
            if row.get("spend") is None:
                cost_reason = str(row.get("cost_reason") or "")
                if cost_reason in ("missing_cost", "no_cost_field"):
                    missing_cost += 1
                else:
                    # A present currency does not make an unparseable amount usable.
                    unknown += 1
                continue
            code = row.get("spend_currency") or ""
            unknown += not bool(code)
            currency_rows.setdefault(code, []).append(row["spend"])
        by_currency = {code: sum(values) for code, values in sorted(currency_rows.items())}
        known = [code for code in by_currency if code]
        currency = known[0] if len(known) == 1 and not unknown else ""
        spend = by_currency.get(currency) if currency and not missing_cost else None
        return {**campaign, "campaign_day": rows,
                "period_spend": spend, "period_spend_currency": currency,
                "period_spend_by_currency": by_currency,
                "period_spend_unknown_currency_rows": unknown,
                "period_spend_missing_cost_rows": missing_cost,
                "period_spend_partial": bool(unknown or missing_cost),
                **({"period_spend_reason": "no_raw_rows"} if not rows else {})}

    joined = [attach(campaign, performance.get(str(campaign.get("campaign_id") or ""), []))
              for campaign in campaigns or []]
    known = {str(c.get("campaign_id") or "") for c in campaigns or []}
    joined.extend(attach({"campaign_id": cid, "campaign_title": "", "campaign_title_reason": "campaign_not_found"}, rows)
                  for cid, rows in performance.items() if cid not in known)
    ads = outputs["ads report"].get("data") or {}
    partial = bool(ads.get("missing_dates"))
    def safe_stderr(value):
        value = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[email]", str(value or ""))
        value = re.sub(r"(?:/Users/|/home/|/root/|[A-Za-z]:\\Users\\)[^\s:'\"]+", "[home]", value)
        value = re.sub(r"(?i)\b(token|cookie|secret)\s*=\s*[^\s,;]+", r"\1=[redacted]", value)
        return value[-500:]
    failures = {command: {**{key: out.get(key) for key in ("success", "rc", "reason") if key in out},
                          **({"stderr": safe_stderr(out.get("stderr"))} if "stderr" in out else {})}
                for command, out in outputs.items() if not out.get("success")}
    return {"success": success and not partial, "rc": 0 if success and not partial else 1,
            **({"reason": "source_failed"} if failures else
               {"reason": "partial_period", "incomplete": True} if partial else {}),
            **({"incomplete": True} if partial else {}), "data": {
        "requested_period": {"start": start, "end": end}, "campaigns": joined,
        "join_key": "campaign_id", "sources": ["ads campaigns", "ads report"],
        **({"source_failures": failures} if failures else {}),
        **{key: ads[key] for key in ("report_timezone", "server_timezone_note", "server_available_until",
                                     "covered_dates", "missing_dates", "missing_date_reasons", "table_coverage",
                                     "period_total_basis") if key in ads}}}


class InvalidParams(ValueError):
    pass


def skill_document(uri):
    if not isinstance(uri, str) or uri not in SKILL_URIS:
        raise InvalidParams("Unknown skill resource URI")
    name = SKILL_URIS[uri]
    attached = Path(HERE) / "skills"
    root = attached if attached.is_dir() else Path(HERE).parent.parent / "skills"
    raw = (root / name / "SKILL.md").read_bytes()
    text = raw.decode("utf-8")
    opening, frontmatter, body = text.replace("\r\n", "\n").split("---\n", 2)
    # These bundled documents use one JSON-quoted YAML string per field.
    metadata = {key: json.loads(value) for key, value in
                (line.split(": ", 1) for line in frontmatter.splitlines())}
    if opening or set(metadata) != {"name", "description"} or metadata["name"] != name:
        raise ValueError("Invalid packaged skill frontmatter")
    entry = {"uri": uri, "frontmatter": metadata,
             "resources": [{"uri": uri, "digest": "sha256:" + sha256(raw).hexdigest(), "size": len(raw)}]}
    return entry, text, body


def skill_dispatch(method, params):
    if not isinstance(params, dict):
        raise InvalidParams("Expected an object")
    if method in ("skills/list", "resources/list"):
        if "cursor" in params:
            raise InvalidParams("Unknown cursor")
        if method == "skills/list":
            return {"skills": [skill_document(uri)[0] for uri in SKILL_URIS]}
        return {"resources": [{"uri": uri, "name": name, "mimeType": "text/markdown"}
                              for uri, name in SKILL_URIS.items()]}
    uri = params.get("uri")
    entry, text, _ = skill_document(uri)
    if method == "skills/get":
        return {"skill": entry}
    return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": text}]}


def dispatch(req):
    method = req.get("method")
    if method == "initialize":
        version = (req.get("params") or {}).get("protocolVersion")
        return {"protocolVersion": version if version in ("2024-11-05", "2025-03-26", "2025-06-18") else "2024-11-05",
                "capabilities": {"tools": {}, "resources": {}, "extensions": {SKILLS_EXTENSION: {}}},
                "serverInfo": {"name": "seller-central-screen-api", "version": "0.2.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method in ("skills/list", "skills/get", "resources/list", "resources/read"):
        return skill_dispatch(method, req.get("params", {}))
    if method == "tools/call":
        params = req.get("params") or {}
        args = params.get("arguments", {})
        name = params.get("name")
        seller_domains = ("setup_", "flow_", "sales_", "deal_", "notify_", "ads_", "cert_", "report_", "listing_")
        if seller_ops_execute and isinstance(name, str) and name.startswith(seller_domains):
            args = args or {}
            company = str(args.get("company_id") or "").strip()
            # Seller-ops tools share the gateway's account gate.  Do this
            # before confirmation so malformed/blocked tenants never reach the
            # repository service or create storage.
            if any(blocked in company for blocked in BLOCKED_ACCOUNTS) or not ACCOUNT.match(company):
                return result({"ok": False, "error": {"code": "account_refused", "message": "account refused", "retryable": False}}, True)
            definition = next((item for item in seller_ops_definitions() if item["name"] == name), None)
            if not definition:
                return result({"ok": False, "error": {"code": "unknown_operation", "message": name, "retryable": False}}, True)
            preview_tools = {"listing_upload", "listing_import", "listing_run", "listing_reconcile", "listing_brief_draft",
                             "listing_detail_render", "listing_main_images", "listing_copy_generate"}
            if name in preview_tools:
                confirm = args.get("confirm", False)
                if not isinstance(confirm, bool):
                    return result({"ok": False, "error": {"code": "confirm_boolean_required", "message": "confirm must be a boolean", "retryable": False}}, True)
            elif not definition.get("annotations", {}).get("readOnlyHint"):
                if args.get("confirm") is not True:
                    return result({"ok": False, "error": {"code": "confirm_true_required", "message": "write tools require confirm:true", "retryable": False}}, True)
                confirm = True
            args = dict(args)
            # Listing operations have a second gate in the service. Preserve
            # the boolean that was validated here instead of turning previews
            # into writes.
            args.pop("confirm", None)
            if name in preview_tools or name == "listing_approve":
                args["confirm"] = confirm
            answer = seller_ops_execute(name, args, mcp=True)
            return result(answer, not answer.get("ok", False), structured=True)
        if isinstance(name, str) and name in TASK_TOOLS:
            return task_tool(name, args)
        args = args or {}
        if name == "seller_cli":
            return grouped_cli(args)
        if name == "seller_central_result":
            job = str(args.get("job_id") or "")
            if not JOB_ID.match(job):
                return result({"success": False, "reason": "bad_job_id"}, True)
            return wait(job)
        if name != "seller_central_read":
            return result({"success": False, "reason": "unknown_tool", "tool": name}, True)
        return read(args)
    raise KeyError("method_not_found")


def main():
    os.umask(0o077)
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        if not isinstance(req, dict) or "id" not in req:
            continue  # notifications (notifications/initialized) have no answer
        try:
            out = {"jsonrpc": "2.0", "id": req["id"], "result": dispatch(req)}
        except InvalidParams as e:
            out = {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32602, "message": str(e)}}
        except KeyError:
            out = {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32601, "message": "Method not found"}}
        except Exception as e:  # noqa: BLE001 — one bad call must not end the server
            out = {"jsonrpc": "2.0", "id": req["id"], "result": result({"success": False, "reason": type(e).__name__}, True)}
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
