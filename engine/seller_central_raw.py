#!/usr/bin/env python3
"""Dump seller-center (Alibaba.com Seller Central) data as raw JSON through direct authenticated HTTP.

Executes fixed read contracts in pages.json, including list pagination and date windows.
Saved cookies arrive over a RAM pipe; auto falls back to Aside REPL. Only login and OneTalk lookup may open tabs.

Output (<out>/):
  raw/<page>.jsonl        one line per request: method, url, body, status, json|text, replay
  tables/<page>/*.csv     every array of objects found in the responses, flattened
  manifest.json           per page: status, record count, endpoints, notes

Accounts come from a JSON file outside any repo (default ~/.aliops-ops/seller-report/accounts.json):
  {"<name>": {"loginId": "<seller login id in the cookie>", "outDir": "...",
              "keychainService": "...", "keychainAccount": "<login email>"}}
"""
import argparse
import csv
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs
from http_session import aside_command

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cookie_store  # noqa: E402
import secret_store  # noqa: E402
import auth_reasons  # noqa: E402
from ad_capture_status import response_error  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.expanduser("~/.aliops-ops/seller-report/accounts.json")
# Any query/form key with csrf/xsrf/token in its name (ctoken, _tb_token_, _csrf_token_, p_csrf, access_token, ...).
SECRET_RES = [re.compile(p, re.I) for p in (r"[\w-]*(?:csrf|xsrf|token)[\w-]*=[A-Za-z0-9]", r"_m_h5_tk(?:_enc)?=[A-Za-z0-9]",
                                               r"\"[\w-]*(?:csrf|xsrf)[\w-]*\\?\"\s*:\s*\\?\"[A-Za-z0-9]")]
REDACT = re.compile(r"((?:[\w-]*(?:csrf|xsrf|token)[\w-]*|_m_h5_tk(?:_enc)?)=)[^&\"'\s;\\]+", re.I)
REDACT_JSON = re.compile(r"(\\?\"[\w-]*(?:csrf|xsrf)[\w-]*\\?\"\s*:\s*\\?\")[^\"\\]+", re.I)
EXIT_SESSION, EXIT_ACCOUNT, EXIT_SECRET, EXIT_BLOCKED = 2, 3, 4, 5
EXIT_LOGIN = 3  # login needed: no saved cookies, or still expired after one re-read from the browser
AUTH_INTERRUPTION_EXITS = {
    "session_expired": EXIT_SESSION,
    "session_expired_or_captcha": EXIT_SESSION,
    "wrong_account": EXIT_ACCOUNT,
    "login_expired": EXIT_LOGIN,
    "saved_cookie_unavailable": EXIT_LOGIN,
    "bot_blocked": EXIT_BLOCKED,
}
LOGIN_URL = re.compile(r"^https?://(?:login|passport)\.(?:[\w-]+\.)*alibaba\.com", re.I)


def parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--account", help="account name in the config file")
    p.add_argument("--start", help="YYYY-MM-DD for the ads report range replay (default: end - 29 days)")
    p.add_argument("--end", help="YYYY-MM-DD (default: today)")
    p.add_argument("--pages", default="all", help="comma-separated page keys from pages.json, or 'all'")
    p.add_argument("--list-pages", action="store_true", help="print the page keys and exit")
    p.add_argument("--skip-tables", action="store_true", help="fetch only fixed requests (e.g. server date bounds)")
    p.add_argument("--max-pages", type=int, default=30, help="max list pages replayed per endpoint")
    p.add_argument("--resume", action="store_true", help="retain existing records and continue unfinished ad range tables")
    p.add_argument("--max-passes", type=int, default=20,
                   help="ads report: rerun the capture (keeping what it got) until every range table reaches totalRows, at most this many runs")
    p.add_argument("--config", default=DEFAULT_CONFIG)
    p.add_argument("--out", help="output directory (default: <outDir>/sellercentral-raw-<end>)")
    p.add_argument("--login", action="store_true", help="sign Aside in with the keychain password, then exit")
    p.add_argument("--browser-login", choices=("chrome", "edge", "aside"),
                   help="store the seller-center cookies of this browser (cookie_store.py), then exit")
    p.add_argument("--profile", help="--browser-login: browser profile folder (Default, Profile 1 ...); default = the one signed in as loginId")
    p.add_argument("--via-cdp", action="store_true", help="--browser-login: read through the browser itself (CDP) instead of its cookie file")
    p.add_argument("--user-data-dir", help="--browser-login: read the profiles of this browser user data folder instead of the default one")
    p.add_argument("--sign-in", action="store_true", help="--browser-login chrome|edge: sign a dedicated profile in with the keychain password first")
    p.add_argument("--session-status", action="store_true", help="check the stored cookies with one read request, then exit")
    p.add_argument("--transport", choices=("auto", "api", "repl"), default="api")
    p.add_argument("--granularity", choices=("week", "month", "both"), default="month",
                   help="data advisor product stats periods replayed over --start..--end (analytics-product page)")
    p.add_argument("--seeds", default="", help="keyword-index page: seed head terms separated by '|' (1-2 words each)")
    p.add_argument("--kw-nd", default="30d", help="keyword-index window: 7d, 30d, 90d ... (Alibaba nd form)")
    p.add_argument("--kw-pages", type=int, default=None, help="optional keyword-index page limit; default: collect every page")
    p.add_argument("--discovery-options", default="{}", help="validated Keyword/Visitor/Market query options JSON")
    p.add_argument("--skip-extras", action="store_true", help="only selected fixed contracts")
    p.add_argument("--requests", default="", help="fixed request tags (comma-separated)")
    p.add_argument("--skip-requests", action="store_true", help="only selected range/extra contracts")
    p.add_argument("--extras", default="", help="extra request tags to capture (default: all)")
    p.add_argument("--tables", default="", help="ads range tables to replay, comma-separated rangeTables keys (default: all)")
    p.add_argument("--generated", choices=("segments", "industry"),
                   help="replay a generated ads contract (ads segments / ads industry) instead of a pages.json page")
    p.add_argument("--category-id", type=int, default=0,
                   help="--generated industry: category whose peer products/production compare (0 = account's own)")
    a = p.parse_args(argv)
    if min(a.max_pages, a.max_passes) < 1 or (a.kw_pages is not None and a.kw_pages < 1):
        p.error("page/pass limits must be positive")
    a.seeds = [x.strip() for x in a.seeds.split("|") if x.strip()]
    if not __import__("re").fullmatch(r"\d+d", a.kw_nd):
        p.error("--kw-nd must look like 30d")
    end = dt.date.fromisoformat(a.end) if a.end else dt.date.today()
    start = dt.date.fromisoformat(a.start) if a.start else end - dt.timedelta(days=29)
    if start > end:
        p.error("--start is after --end")
    a.start_d, a.end_d = start, end
    return a


def load_pages():
    with open(os.path.join(HERE, "pages.json"), encoding="utf-8") as fh:
        return json.load(fh)["pages"]


def load_account(path, name):
    with open(path, encoding="utf-8") as fh:
        accounts = json.load(fh)
    if name not in accounts:
        raise SystemExit("account %r not in %s (have: %s)" % (name, path, ", ".join(sorted(accounts))))
    acc = dict(accounts[name])
    if not isinstance(acc.get("loginId"), str) or not acc["loginId"].strip():
        raise SystemExit("nonempty loginId is required")
    acc.setdefault("asideAccount", "u0")
    acc["name"] = name
    if not re.fullmatch(r"u\d+", acc["asideAccount"]):
        raise SystemExit("invalid asideAccount")
    return acc


def range_resume(records):
    # Count distinct pages, never infer that earlier pages exist from the last offset.
    state, pages = {}, {}
    for record in records:
        replay = record.get("replay") or {}
        if replay.get("kind") != "range":
            continue
        if response_error(record):
            continue
        data = json.loads(parse_qs(record.get("body") or "").get("data", ["{}"])[0])
        result = ((record.get("json") or {}).get("data") or {}).get("queryResult")
        if not isinstance(result, dict) or not isinstance(result.get("detailList"), list):
            continue
        signature = data.get("tableName", "") + json.dumps(data.get("filters") or [], separators=(",", ":"), ensure_ascii=False)
        granularity = (data.get("time") or {}).get("granularity", "DAY")
        if granularity != "DAY":
            signature += "|" + granularity
        if replay.get('subwindow'):
            signature += '|' + replay['start'] + '|' + replay['end']
        page = int(replay.get("page") or 1)
        entry = state.setdefault(signature, {"nextPage": 1, "covered": 0, "complete": False})
        rows = pages.setdefault(signature, {})
        rows[page] = len(result["detailList"])
        # Empty/error responses must not skip a missing page on the next pass.
        cursor = 1
        while rows.get(cursor, 0) > 0:
            cursor += 1
        entry["nextPage"] = cursor
        entry["covered"] = sum(rows.get(i, 0) for i in range(1, cursor))
        total = result.get("totalRows")
        entry["complete"] = isinstance(total, (int, float)) and 1 in rows and entry["covered"] == total
    return state


def today_pst():
    from pacific_tz import pacific
    return dt.datetime.now(pacific()).date()


def week_selections(start, end, today):
    """[(week start Sunday, back)] for the PST Sunday-Saturday weeks touching start..end.
    Data advisor week selected=1 is the latest complete week (measured 2026-11-18: selected=1 -> Week 45 =
    2026-11-08..14, "update cycle every Tuesday"); selected=0 is the page default and returns the same week,
    so period jobs add selectedBase=1 (pages.json) to `back`. The latest complete week ends on the last
    Saturday before today. Weeks after it have no data yet and are skipped."""
    back_to_sat = (today.weekday() - 5) % 7 or 7
    latest_start = today - dt.timedelta(days=back_to_sat + 6)
    ws = start - dt.timedelta(days=(start.weekday() + 1) % 7)
    out = []
    while ws <= end:
        back = (latest_start - ws).days // 7
        if back >= 0:
            out.append((ws, back))
        ws += dt.timedelta(days=7)
    return out


def _json_of(record):
    if "json" in record:
        return record["json"]
    try:
        return json.loads(record.get("text") or "null")
    except ValueError:
        return None


def range_state(records):
    """range_resume over records that may hold raw text (fresh capture) or parsed json (from file)."""
    return range_resume([{**r, "json": _json_of(r)} for r in records])


def _table_sig(t):
    sig = t["table"] + json.dumps(t.get("filters") or [], separators=(",", ":"), ensure_ascii=False)
    if t.get("contractKey"):  # same table served for different sub-tabs (tagType, diagnosis type)
        sig += "|" + t["contractKey"]
    return sig + ("|" + t["granularity"] if t.get("granularity", "DAY") != "DAY" else "")


def _days(a):
    d, out = a.start_d, []
    while d <= a.end_d:
        out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def incomplete_ranges(state, pg, a):
    """Check the single HTTP collector's date windows and pagination state."""
    sigs = {k for k, v in state.items() if not v["complete"]}
    for t in range_tables(pg, a):
        sig = _table_sig(t)
        if t.get('requestDays'):
            for offset in range(0, (a.end_d-a.start_d).days+1, t['requestDays']):
                ws = a.start_d + dt.timedelta(days=offset)
                we = min(a.end_d, ws + dt.timedelta(days=t['requestDays']-1))
                sub = sig + '|' + ws.isoformat() + '|' + we.isoformat()
                if not (state.get(sub) or {}).get('complete'):
                    sigs.add(sub)
        elif not (state.get(sig) or {}).get("complete"):
            sigs.add(sig)
    return sigs


_HTTP_SESSIONS = {}

def run_capture(pg, acc, a, previous, resume_state=None):
    from http_session import TransportSession
    from http_collect import collect
    key = (acc["asideAccount"], acc["loginId"], a.transport, a.config)
    if key not in _HTTP_SESSIONS:
        _HTTP_SESSIONS[key] = TransportSession(acc, aside_exe(), login, a.transport, a.config)
    state = resume_state if resume_state is not None else range_state(previous)
    return collect(pg, a, _HTTP_SESSIONS[key], state)


ASIDE_FALLBACKS = ("~/.local/bin/aside", "/opt/homebrew/bin/aside", "/usr/local/bin/aside")


def aside_exe(env=None, which=shutil.which, exists=os.path.isfile):
    """Full path of the aside command (Windows npm installs aside.cmd, which needs the exact path).
    ALIBABA_SELLER_ASIDE overrides; then PATH; then the usual install spots, because agent and
    launchd shells often start without ~/.local/bin on PATH."""
    env = os.environ if env is None else env
    if env.get("ALIBABA_SELLER_ASIDE"):
        return env["ALIBABA_SELLER_ASIDE"]
    found = which("aside")
    if found:
        return found
    for cand in ASIDE_FALLBACKS:
        full = os.path.expanduser(cand)
        if exists(full):
            return full
    return "aside"


def login(acc):
    """Keychain password -> this process -> Aside stdin -> password box. Never printed or saved."""
    svc, user = acc.get("keychainService"), acc.get("keychainAccount")
    if not svc or not user:
        return "no_keychain_config"
    try:
        pw = secret_store.get_secret(svc, user)
    except secret_store.KeychainTimeout as e:
        return "keychain_timeout: %s" % e
    except secret_store.StoreError as e:
        return "secret_store_error: %s" % e
    if not pw:
        return "keychain_item_missing"
    with open(os.path.join(HERE, "login.js"), encoding="utf-8") as fh:
        src = fh.read().replace("__PARAMS__", json.dumps({"email": user, "pw": pw, "loginId": acc["loginId"]}))
    try:
        command = "await eval(%s)\n" % json.dumps("(async () => {\n" + src + "\n})()")
        # Wrapper heartbeat children may hold inherited output pipes; wait only for the wrapper.
        import tempfile
        with tempfile.TemporaryFile(mode='w+', encoding='utf-8') as stream:
            proc = subprocess.run(aside_command(aside_exe(), acc["asideAccount"]), input=command, stdout=stream, stderr=stream, text=True, timeout=2000)
            stream.seek(0)
            text = stream.read().replace(pw, "***")
    except subprocess.TimeoutExpired:
        return "aside_login_timeout"
    finally:
        del src, command, pw
    line = next((l for l in text.splitlines() if l.startswith("STATUS ")), "")
    return line[7:] if line else "aside_failed: " + text.strip()[-200:]


# -- post-processing -------------------------------------------------------------
def jparse(text):
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        m = re.match(r"^[\w$.]+\(([\s\S]*)\)\s*;?\s*$", text.strip())
        if m:
            try:
                return json.loads(m.group(1))
            except ValueError:
                return None
    return None


def object_arrays(o, path="$", depth=0):
    """Yield (path, list_of_dicts) for every array of objects in o."""
    if depth > 8:
        return
    if isinstance(o, list):
        if o and all(isinstance(x, dict) for x in o):
            yield path, o
        for i, x in enumerate(o[:1]):
            yield from object_arrays(x, path + "[0]", depth + 1)
    elif isinstance(o, dict):
        for k, v in o.items():
            yield from object_arrays(v, path + "." + k, depth + 1)


def flatten(row):
    out = {}
    for k, v in row.items():
        out[k] = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
    return out


def slug(s, n=60):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("_")[:n] or "x"


def range_tables(pg, a):
    # A generated contract states every body itself and http_collect replays those jobs; the plain
    # table assembly below only applies to hand-written pages.json contracts.
    tables = [] if getattr(a, "skip_tables", False) or isinstance(pg.get("rangeReplay"), dict) else pg.get("rangeTables") or []
    want = {x.strip() for x in (a.tables or "").split(",") if x.strip()}
    # The CLI plans a generated contract as one `all` table: its bodies already cover every sub-tab.
    if "all" in want:
        want = set()
    selected = [t for t in tables if t["key"] in want] if want else tables
    seeds = getattr(a, "seeds", [])
    out = []
    for t in selected:
        if seeds and t.get("seedFilter"):
            for seed in seeds:
                out.append({**t, "key": t["key"] + ".seed." + seed,
                            "filters": [{**f, "value": seed} if f["field"] == t["seedFilter"] else dict(f) for f in t["filters"]]})
        else:
            out.append(t)
    # A generated contract outside the requested range (diagnosis serves only its own span) is not a
    # partial capture: the report explains the gap instead of failing the run.
    return [t for t in out if not t.get("windowStart") or t["windowStart"] <= a.end_d.isoformat()]


def page_meta(pg, a):
    """What a cached page was fetched with, so the CLI can reuse it only for the same request."""
    meta = {"fetchedAt": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "granularity": a.granularity}
    meta["requests"] = [] if a.skip_requests else [x["tag"] for x in pg.get("requests", []) if not a.requests or x["tag"] in a.requests.split(",")]
    meta["requestsFiltered"] = bool(a.requests or a.skip_requests)
    if pg.get("extra"):
        meta["extras"] = [] if a.skip_extras else [x["tag"] for x in pg["extra"] if not a.extras or x["tag"] in a.extras.split(",")]
        meta["extrasFiltered"] = bool(a.extras or a.skip_extras)
    if pg.get("rangeTables"):
        meta["rangeTables"] = [t["key"] for t in range_tables(pg, a)]
        meta["rangeTablesFiltered"] = bool(a.tables)
    if pg["key"] == "keyword-index":
        meta.update({"seeds": a.seeds, "nd": a.kw_nd, "kwPages": a.kw_pages})
    return meta


def write_page(res, out_dir):
    """raw/<page>.jsonl = every record as captured. tables/<page>/<name>.csv = every array of
    objects; arrays from the pages of one replay (same tag/table + path) go into one CSV."""
    key = res.get("key") or "page"
    files, endpoints, groups = [], {}, {}
    raw_path = os.path.join(out_dir, "raw", key + ".jsonl")
    os.makedirs(os.path.dirname(raw_path), exist_ok=True)
    with open(raw_path, "w", encoding="utf-8") as fh:
        for r in res.get("records", []):
            j = jparse(r.get("text"))
            line = {k: r.get(k) for k in ("seq", "via", "method", "url", "reqContentType", "body", "status", "ct", "truncated", "replay", "error")}
            if j is not None:
                line["json"] = j
            else:
                line["text"] = r.get("text")
            fh.write(REDACT_JSON.sub(r"\1***", REDACT.sub(r"\1***", json.dumps(line, ensure_ascii=False))) + "\n")
            ep = (r.get("method") or "") + " " + (r.get("url") or "").split("?")[0]
            endpoints[ep] = endpoints.get(ep, 0) + 1
            if j is None:
                continue
            rp = r.get("replay") or {}
            label = rp.get("tag") or rp.get("table")
            if label and rp.get("kind") == "range":
                label = "range-" + label
            if not label:
                m = re.search(r"[?&]iName=([^&]+)", r.get("url") or "") or re.search(r"(?:^|&)iName=([^&]+)", r.get("body") or "")
                label = "%04d-%s" % (r.get("seq", 0), (m.group(1) if m else ep.split("/")[-1]))
                if rp.get("kind") == "page":
                    label = "page-" + label
            for path, rows in object_arrays(j):
                g = groups.setdefault((slug(label, 70), slug(path, 60)), [])
                for row in rows:
                    g.append({"_seq": r.get("seq"), "_page": rp.get("page", 1), **flatten(row)})
    tdir = os.path.join(out_dir, "tables", key)
    for (label, path), rows in groups.items():
        os.makedirs(tdir, exist_ok=True)
        cols = []
        for row in rows:
            for c in row:
                if c not in cols:
                    cols.append(c)
        tp = os.path.join(tdir, "%s__%s.csv" % (label, path))
        with open(tp, "w", newline="", encoding="utf-8") as tf:
            w = csv.DictWriter(tf, fieldnames=cols)
            w.writeheader()
            for row in rows:
                w.writerow({c: (REDACT_JSON.sub(r"\1***", REDACT.sub(r"\1***", v)) if isinstance(v, str) else v) for c, v in row.items()})
        files.append(tp)
    files.append(raw_path)
    summary = {"key": key, "url": res.get("url"), "finalUrl": res.get("finalUrl"), "status": res.get("status"),
               "records": len(res.get("records", [])), "replays": sum(1 for r in res.get("records", []) if r.get("replay")),
               "tables": len(groups), "endpoints": endpoints, "coverage": res.get("coverage", []), "metrics": res.get("metrics", {}),
               "notes": res.get("notes", []) + ([res["detail"]] if res.get("detail") else [])}
    return summary, files


def scan(paths):
    hits = []
    for p in paths:
        with open(p, errors="ignore", encoding="utf-8") as fh:
            t = fh.read()
        hits += ["%s:%s" % (os.path.relpath(p), r.pattern[:10]) for r in SECRET_RES if r.search(t)]
    return hits


MANIFEST_SUM_METRICS = ('collectionTabOpens', 'refreshTabOpens', 'httpRequests', 'asideCalls',
                        'cookieRefreshes', 'replBatches', 'elapsedSeconds')


def valid_manifest_page(page):
    """Whether a cached page has the minimum schema needed by merge and aggregation."""
    if not isinstance(page, dict) or not isinstance(page.get("key"), str) or not page["key"]:
        return False
    if not isinstance(page.get("status"), str):
        return False
    if any(not isinstance(page.get(field), int) or isinstance(page[field], bool) or page[field] < 0
           for field in ("records", "replays", "tables")):
        return False
    metrics = page.get("metrics", {})
    if not isinstance(metrics, dict):
        return False
    return all(key not in metrics or
               (isinstance(metrics[key], (int, float)) and not isinstance(metrics[key], bool))
               for key in MANIFEST_SUM_METRICS)


def main(argv=None):
    a = parse_args(argv if argv is not None else sys.argv[1:])
    pages = load_pages()
    if a.generated:
        import ads_segments
        # Bodies state their own window (ads_segments.command), so the requested range is all this needs.
        pages = [ads_segments.command(a.generated, a.start_d, a.end_d, a.category_id)]
    if a.list_pages:
        for pg in pages:
            print("%-28s %s%s" % (pg["key"], pg["url"], "  (ads range replay)" if pg.get("rangeReplay") else ""))
        return 0
    if not a.account:
        raise SystemExit("--account is required")
    try:
        acc = load_account(a.config, a.account)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        auth_reasons.emit("account_config_unreadable", a.account)
        return EXIT_ACCOUNT
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        auth_reasons.emit("account_not_configured", a.account)
        return EXIT_ACCOUNT
    if not isinstance(acc, dict):
        auth_reasons.emit("account_config_unreadable", a.account)
        return EXIT_ACCOUNT
    # Cookie-backed reads and plain browser imports do not need credentials.
    # Reject unusable credential sources only when this invocation will sign in.
    if a.login or a.sign_in:
        source = auth_reasons.credential_source(acc)
        if source == "saved_login_selector":
            auth_reasons.emit("login_selector_unsupported", a.account)
            return EXIT_ACCOUNT
        unsupported = auth_reasons.unsupported(acc)
        if unsupported:
            auth_reasons.emit("credential_source_unsupported", a.account, unsupported)
            return EXIT_ACCOUNT
    if a.login:
        st = login(acc)
        print(json.dumps({"account": a.account, "login": st}, ensure_ascii=False))
        if st in ("signed_in", "already_signed_in"):
            return 0
        reason = ("credential_store_locked" if st.startswith("keychain_timeout") else
                  "credential_ref_missing" if st == "no_keychain_config" else
                  "saved_credential_absent" if st == "keychain_item_missing" else "unknown_auth")
        auth_reasons.emit(reason, a.account)
        return 69 if reason == "credential_store_locked" else 1
    if a.browser_login:
        try:
            if a.sign_in and a.browser_login == "aside":
                raise secret_store.StoreError("--sign-in 仅适用于 --browser chrome|edge")
            rec = cookie_store.capture(acc, a.browser_login, a.profile, a.via_cdp, udd=a.user_data_dir, signin=a.sign_in)
        except secret_store.KeychainTimeout as e:
            print("错误：%s" % e, file=sys.stderr)
            auth_reasons.emit("credential_store_locked", a.account)
            return e.code
        except secret_store.StoreError as e:
            print("错误：%s" % e, file=sys.stderr)
            auth_reasons.emit(getattr(e, "auth_reason", "unknown_auth"), a.account)
            return e.code
        print(json.dumps({"account": a.account, "login": "saved", **cookie_store.summary(rec)}, ensure_ascii=False))
        return 0
    if a.session_status:
        try:
            st = cookie_store.session_status(acc)
        except secret_store.StoreError as e:
            print("错误：%s" % e, file=sys.stderr)
            return e.code
        print(json.dumps({"account": a.account, **st}, ensure_ascii=False))
        return {"valid": 0, "expired": EXIT_SESSION, "none": EXIT_SESSION, "wrong_account": EXIT_ACCOUNT}.get(st["session"], 1)
    want = None if a.pages == "all" else {k.strip() for k in a.pages.split(",") if k.strip()}
    if want:
        unknown = want - {p["key"] for p in pages}
        if unknown:
            raise SystemExit("unknown page keys: %s (see --list-pages)" % ", ".join(sorted(unknown)))
        pages = [p for p in pages if p["key"] in want]
    else:
        # Parameterized discovery commands are opt-in; a generic dump has no keyword/category intent.
        pages = [p for p in pages if not p.get('discovery')]
    for pg in pages:
        if pg.get('discovery'):
            from discovery import validate_options
            try:
                validate_options(pg['discovery'], json.loads(a.discovery_options))
            except ValueError as exc:
                raise SystemExit(str(exc)) from None
    if not a.seeds:
        skipped = [p["key"] for p in pages if p.get("seedOnly")]
        pages = [p for p in pages if not p.get("seedOnly")]
        if skipped and want:
            print("%-28s %-15s（无种子：--seeds 'a|b'）" % (skipped[0], "skipped"), flush=True)
    base = acc.get("outDir") or os.path.expanduser("~/30_Assets/%s/seller-report" % a.account)
    out_dir = a.out or os.path.join(base, "sellercentral-raw-%s" % a.end_d.isoformat())
    os.makedirs(out_dir, exist_ok=True)
    manifest = {"account": a.account, "start": a.start_d.isoformat(), "end": a.end_d.isoformat(),
                "generatedAt": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "pages": []}
    files, code = [], 0
    existing_manifest = None
    prior_manifest = None
    prior_manifest_path = os.path.join(out_dir, "manifest.json")
    manifest_problem = None
    discarded_manifest_pages = 0
    if os.path.isfile(prior_manifest_path):
        try:
            with open(prior_manifest_path, encoding="utf-8") as fh:
                candidate = json.load(fh)
            if not isinstance(candidate, dict):
                manifest_problem = "resume manifest must be a JSON object"
            elif not isinstance(candidate.get("pages"), list):
                manifest_problem = "resume manifest pages must be a list"
            else:
                cached_pages = candidate["pages"]
                candidate["pages"] = [page for page in cached_pages if valid_manifest_page(page)]
                discarded_manifest_pages += len(cached_pages) - len(candidate["pages"])
                if (candidate.get("start"), candidate.get("end")) == (a.start_d.isoformat(), a.end_d.isoformat()):
                    existing_manifest = candidate
                else:
                    manifest_problem = "resume range differs from existing dump; choose a separate output folder"
        except (OSError, ValueError):
            manifest_problem = "resume manifest is unreadable or invalid JSON"
    if a.resume and manifest_problem:
        reusable_raw = any(os.path.isfile(os.path.join(out_dir, "raw", pg["key"] + ".jsonl"))
                           for pg in pages)
        if reusable_raw:
            print(manifest_problem, file=sys.stderr)
            return 1
        # With no cache to reuse, the manifest cannot contribute any progress.  Ignore a broken or
        # differently ranged one and restore the fresh-collection behavior.
    if a.resume:
        prior_manifest = existing_manifest
    def mark_remaining_not_attempted(page_index):
        for pending in pages[page_index + 1:]:
            summary = {"key": pending["key"], "status": "not_attempted", "records": 0,
                       "replays": 0, "tables": 0, "metrics": {}}
            summary.update(page_meta(pending, a))
            manifest["pages"].append(summary)
            print("%-28s %-15s 未尝试 (not_attempted)" %
                  (pending["key"], "not_attempted"), flush=True)
    for page_index, pg in enumerate(pages):
        previous = []
        prior_path = os.path.join(out_dir, "raw", pg["key"] + ".jsonl")
        if a.resume and os.path.isfile(prior_path):
            with open(prior_path, encoding="utf-8") as fh:
                previous = [json.loads(line) for line in fh if line.strip()]
        res = run_capture(pg, acc, a, previous)
        if pg.get('discovery'):
            for note in res.get('notes', []):
                print(note, file=sys.stderr)
        if pg.get("rangeReplay") and res.get("status") == "ok":
            # The capture has a ~105 s budget; big tables stop short. Keep what it got and rerun from
            # the next page until every range table reaches totalRows (or a run adds nothing).
            got = previous + res.get("records", [])
            for n in range(1, max(1, a.max_passes)):
                state = range_state(got)
                left = incomplete_ranges(state, pg, a)
                if not left:
                    break
                covered = sum(v["covered"] for v in state.values())
                print("%-28s %-15s pass=%d tables_left=%d rows=%d" % (pg["key"], "continue", n + 1, len(left), covered), flush=True)
                more = run_capture(pg, acc, a, got, resume_state=state)
                if more.get("status") != "ok":
                    if more.get("status") in ("login_expired", "bot_blocked"):
                        res["status"] = more["status"]
                    break
                got += more.get("records", [])
                if sum(v["covered"] for v in range_state(got).values()) <= covered:
                    break
            res["records"] = got[len(previous):]
        if previous:
            for record in previous:
                if "json" in record:
                    record["text"] = json.dumps(record.pop("json"), ensure_ascii=False)
            res["records"] = previous + res.get("records", [])
            for index, record in enumerate(res["records"]):
                record["seq"] = index
        st = res.get("status")
        if pg.get("adsExtra") and st != "ok":
            for note in res.get("notes", []):
                print(note, file=sys.stderr)
        if st != "ok" and not res.get("records") and os.path.exists(prior_path):
            print("%s %s; existing cache preserved" % (pg["key"], st), flush=True)
            return EXIT_ACCOUNT if st == "wrong_account" else EXIT_SESSION if st == "session_expired_or_captcha" else 3 if pg.get("rangeReplay") or pg.get("operationLogs") else 5
        summary, fs = write_page(res, out_dir)
        summary.update(page_meta(pg, a))
        if pg.get("rangeReplay"):
            recs = res.get("records", [])
            short = incomplete_ranges(range_state(recs), pg, a)
            summary["rangeIncomplete"] = len(short)
            if short:
                code = code or 3
                print("%-28s %-15s range tables short of totalRows: %d (rerun continues them)" % (pg["key"], "incomplete", len(short)), flush=True)
        manifest["pages"].append(summary)
        files += fs
        print("%-28s %-15s records=%s replays=%s tables=%s" % (pg["key"], st, summary["records"], summary["replays"], summary["tables"]), flush=True)
        if st != "ok":
            code = code or (3 if pg.get("rangeReplay") or pg.get("operationLogs") else 5)
        if st in AUTH_INTERRUPTION_EXITS:
            code = AUTH_INTERRUPTION_EXITS[st]
            mark_remaining_not_attempted(page_index)
            break
        if st != "ok":  # a runner that died (aside_failed, chrome_failed, ...) is a failure, not an empty page
            print("%s: %s %s" % (pg["key"], st, res.get("detail") or ""), file=sys.stderr)
            for note in res.get('notes', []):
                print(note, file=sys.stderr)
            code = code or 1
    mp = prior_manifest_path
    merge_manifest = prior_manifest if a.resume else existing_manifest
    if merge_manifest:  # rerun of some pages into an existing folder: keep valid cached page entries
        done = {p["key"] for p in manifest["pages"]}
        retained = [p for p in merge_manifest["pages"]
                    if valid_manifest_page(p)
                    if p.get("key") not in done
                    and (not a.resume or p.get("status") != "ok"
                         or os.path.isfile(os.path.join(out_dir, "raw", str(p.get("key")) + ".jsonl")))]
        manifest["pages"] = retained + manifest["pages"]
    if discarded_manifest_pages:
        print("ignored %d invalid manifest page entries" % discarded_manifest_pages, file=sys.stderr)
    manifest['metrics'] = {
        key: sum(value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0
                 for page in manifest['pages']
                 for value in [page.get('metrics', {}).get(key, 0)])
        for key in MANIFEST_SUM_METRICS
    }
    manifest['transport'] = sorted({
        value if isinstance(value, str) else a.transport
        for page in manifest['pages']
        for value in [page.get('metrics', {}).get('transport', a.transport)]
    })
    # Keep the previous resume point intact until the new manifest closes successfully.
    tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=out_dir, delete=False)
    try:
        with tmp as fh:
            json.dump(manifest, fh, ensure_ascii=False, indent=1)
        os.replace(tmp.name, mp)
    finally:
        try:
            os.unlink(tmp.name)
        except FileNotFoundError:
            pass
    files.append(mp)
    hits = scan(files)
    if hits:
        for f in files:
            os.remove(f)
        print("ABORT: token-like strings found, outputs removed: %s" % ", ".join(hits[:10]), file=sys.stderr)
        return EXIT_SECRET
    print(json.dumps({"out": out_dir, "pages": len(manifest["pages"]),
                      "ok": sum(1 for p in manifest["pages"] if p["status"] == "ok"),
                      "records": sum(p["records"] for p in manifest["pages"]),
                      "tables": sum(p["tables"] for p in manifest["pages"])}, ensure_ascii=False))
    if os.path.exists(os.path.join(out_dir, "raw", "inquiries.jsonl")):
        import inquiry_attribution
        inquiry_attribution.main([out_dir])
    stop = {"session_expired": "session expired -> alibaba-data login, then rerun",
            "session_expired_or_captcha": "session expired or captcha -> open Seller Central in a browser to check, then rerun",
            "wrong_account": "the browser is signed in to a different seller than loginId -> sign in as loginId, then rerun",
            "login_expired": "saved login cookies expired, still expired after one re-read from the source browser"
                             " -> sign in to Seller Central in that browser, then alibaba-data login --browser ...",
            "saved_cookie_unavailable": "no saved login cookies -> alibaba-data login --browser ..., then rerun",
            "bot_blocked": "Alibaba answered with a bot check (slider/captcha) also in an off-screen window"
                           " -> rerun later, or renew login"}
    if code and st in stop:
        print(stop[st], file=sys.stderr)
        auth_reasons.emit({"session_expired": "session_expired", "session_expired_or_captcha": "session_expired",
                           "wrong_account": "wrong_account", "login_expired": "session_expired",
                           "saved_cookie_unavailable": "no_browser_session",
                           "bot_blocked": "challenge_required"}.get(st, "unknown_auth"), a.account)
    return code


if __name__ == "__main__":
    sys.exit(main())
