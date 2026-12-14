"""Seller-center session from a browser's cookies: capture, encrypted storage, status, relogin.

Stored record (one per account key, never printed):
  {"v": 1, "source": {"browser": "chrome|edge|aside", "profile": "Default", "route": "sqlite|cdp|aside|live",
                      "userDataDir"?: dir, "signIn"?: true},
   "store": "keychain|file600|dpapi", "savedAt": iso, "cookies": [Cookie, ...]}
  keychain  macOS: ~/.aliops-ops/seller-report/cookies/<key>.bin = AES-256-GCM, key (32 random bytes) in
            the keychain item "alibaba-seller-cookies"/<key> (the JSON itself is too long for
            `security -i`, whose input line stops near 4 KB).
  file600   keychain did not answer (locked / no GUI session), or no keychain (Linux):
            <cookie dir>/<key>.json, plain JSON readable by the owner only (chmod 600).
  dpapi     Windows: %APPDATA%\\alibaba-seller-cli\\cookies\\<key>.bin = DPAPI (current user).
  Loading reads whichever file exists, the newest first.

Pipe-only CLI for a parent process (cookie values on stdout: never type these in a terminal):
  python3 cookie_store.py load <account key> [--config accounts.json]      # exit 2 when nothing is stored
  python3 cookie_store.py refresh <account key> [--config accounts.json]   # re-read the source browser first
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import unquote, urljoin, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aes  # noqa: E402
import browser_cookies as bc  # noqa: E402
import secret_store  # noqa: E402
import auth_reasons as ar  # noqa: E402
from secret_store import StoreError  # noqa: E402

SERVICE = "alibaba-seller-cookies"
# Session cookies Alibaba sets only for a signed-in member (httpOnly, so Aside's document.cookie never sees them).
LOGIN_COOKIES = {"cookie2", "xman_t", "xman_us_t"}
ISLOGIN_URL = "https://business.alibaba.com/index/isLogin"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
NOT_LOGIN = re.compile(r"(?i)not[_ ]?login|need[_ ]?login|session[_ ]?(?:expired|timeout)")


def auth_error(message, code, reason):
    error = bc.CookieError(message, code)
    error.auth_reason = reason
    return error


# -- storage --------------------------------------------------------------------------
def cookie_dir():
    if os.environ.get("ALIBABA_SELLER_COOKIE_DIR"):
        return os.environ["ALIBABA_SELLER_COOKIE_DIR"]
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
        return os.path.join(base, "alibaba-seller-cli", "cookies")
    return os.path.expanduser("~/.aliops-ops/seller-report/cookies")


def cookie_path(name, ext=".bin"):
    secret_store._check(name)
    return os.path.join(cookie_dir(), name + ext)


def _file_key(name, create):
    hexkey = secret_store.get_secret(SERVICE, name)
    if not hexkey and create:
        hexkey = os.urandom(32).hex()
        secret_store.set_secret(SERVICE, name, hexkey)
    return bytes.fromhex(hexkey) if hexkey else None


def _seal(name, data):
    if os.name == "nt":
        return b"DP1" + bc.dpapi_protect(data)
    nonce = os.urandom(12)
    return b"GC1" + nonce + aes.gcm_encrypt(_file_key(name, True), nonce, data)


def _unseal(name, blob):
    if blob[:3] == b"DP1":
        return bc.dpapi_unprotect(blob[3:])
    if blob[:3] == b"GC1":
        key = _file_key(name, False)
        if not key:
            raise StoreError("cookie 文件的密钥不在您的钥匙串中：登录 --browser 再次保存它")
        return aes.gcm_decrypt(key, blob[3:15], blob[15:])
    raise StoreError("不知道cookie文件格式")


def _write600(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def save(name, cookies, source):
    rec = {"v": 1, "source": source, "savedAt": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "cookies": cookies}
    if os.name == "nt" or sys.platform == "darwin":
        rec["store"] = "dpapi" if os.name == "nt" else "keychain"
        try:
            _write600(cookie_path(name), _seal(name, json.dumps(rec, ensure_ascii=False).encode("utf-8")))
            if os.path.exists(cookie_path(name, ".json")):
                os.remove(cookie_path(name, ".json"))
            return rec
        except secret_store.KeychainTimeout as e:
            print("%s\n→ 将 cookie 保存在只有您可以读取的文件中（权限 600）：%s" % (e, cookie_path(name, ".json")), file=sys.stderr)
    rec["store"] = "file600"
    fallback = cookie_path(name, ".json")
    # Linux has no supported OS secret-store backend. Make the security fallback
    # visible just as the macOS keychain-timeout path does, without printing values.
    if os.name != "nt" and sys.platform != "darwin":
        print("将 cookie 保存在只有您可以读取的文件中（权限 600）：%s" % fallback, file=sys.stderr)
    _write600(fallback, json.dumps(rec, ensure_ascii=False).encode("utf-8"))
    return rec


def load_record(name):
    """The newest stored record (.bin keychain/DPAPI, or .json file600) or None."""
    paths = sorted((p for p in (cookie_path(name), cookie_path(name, ".json")) if os.path.isfile(p)), key=os.path.getmtime, reverse=True)
    for i, path in enumerate(paths):
        with open(path, "rb") as fh:
            blob = fh.read()
        try:
            return json.loads(blob if path.endswith(".json") else _unseal(name, blob).decode("utf-8"))
        except secret_store.KeychainTimeout:
            if i + 1 == len(paths):
                raise
        except ValueError:
            if i + 1 == len(paths):
                raise StoreError("无法检索已保存的 cookie（密钥已更改？）：登录后再次保存 --browser")
    return None


# -- what the cookies say -------------------------------------------------------------
def alive(cookies, now=None):
    now = time.time() if now is None else now
    return [c for c in cookies if c.get("value") and (c.get("expires", -1) < 0 or c["expires"] > now)]


def identity(cookies, login_id, now=None):
    """'ok' | 'signed_out' (no live login cookie) | 'wrong_account' (loginId in no cookie value)."""
    live = alive(cookies, now)
    if not any(c["name"] in LOGIN_COOKIES for c in live):
        return "signed_out"
    blob = "\n".join(unquote(c["value"]).lower() for c in live)
    return "ok" if login_id.strip().lower() in blob else "wrong_account"


def cookie_header(cookies, url, now=None):
    u = urlparse(url)
    host, path = (u.hostname or "").lower(), u.path or "/"
    sent = []
    for c in alive(cookies, now):
        d = c["domain"].lower()
        if not (host == d.lstrip(".") or host.endswith("." + d.lstrip("."))):
            continue
        if not path.startswith(c.get("path") or "/") or (c.get("secure") and u.scheme != "https"):
            continue
        sent.append("%s=%s" % (c["name"], c["value"]))
    return "; ".join(sent)


def is_login_expired(final_url, status, text):
    host = (urlparse(final_url or "").hostname or "").lower()
    if host.startswith(("login.", "passport.")):
        return True
    return status == 401 or bool(NOT_LOGIN.search((text or "")[:4000]))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def http_get(url, cookie):
    """-> (final url, status, body text). One GET, redirects not followed (Location = final url)."""
    req = urllib.request.Request(url, headers={"Cookie": cookie, "User-Agent": UA, "Accept": "application/json, text/plain, */*",
                                               "Referer": "https://i.alibaba.com/"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=30) as r:
            return r.geturl(), r.status, r.read(200000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location")
        return (urljoin(url, loc) if loc else url), e.code, e.read(20000).decode("utf-8", "replace")


# -- capture --------------------------------------------------------------------------
def read_browser(browser, profile, via_cdp=False, udd=None):
    """-> (cookies, route). SQLite first; v20, a locked file or a keychain that does not answer
    falls back to CDP (the browser decrypts its own cookies). Aside has no CDP route."""
    if via_cdp and browser == "aside":
        raise bc.CookieError("Aside 没有 --via-cdp：允许钥匙串“Aside Safe Storage”，然后重试", 64)
    if via_cdp:
        return bc.read_via_cdp(browser, profile, udd), "cdp"
    try:
        return bc.read_profile(browser, profile, udd), "sqlite"
    except (bc.AppBoundError, bc.LockedError, secret_store.KeychainTimeout) as e:
        if browser == "aside":
            raise bc.CookieError("无法读取 Aside cookie 文件 (%s)：允许钥匙串“Aside Safe Storage”并重试" % e, 69) from None
        print("%s → 从浏览器接收为 CDP" % e, file=sys.stderr)
        return bc.read_via_cdp(browser, profile, udd), "cdp"


STATE_KO = {"ok": "有登录cookie，卖家匹配", "signed_out": "没有登录cookie", "wrong_account": "登录cookie存在，卖家不匹配"}


def choose_profile(browser, login_id, via_cdp=False, udd=None):
    """The one profile signed in as login_id -> (profile, cookies, route)."""
    found = []
    for p in bc.profiles(browser, udd):
        cookies, route = read_browser(browser, p, via_cdp, udd=udd)
        found.append((p, identity(cookies, login_id), cookies, route))
    ok = [f for f in found if f[1] == "ok"]
    listing = "\n".join("  %s: %s" % (p, STATE_KO[s]) for p, s, _, _ in found) or "  （没有带有 cookie 文件的配置文件）"
    if len(ok) > 1:
        raise auth_error("该卖家登录了多个个人资料：选择一个包含 --profile 的个人资料\n" + listing, 64, "multiple_sessions")
    if not ok:
        raise auth_error("%s 该卖家在任何个人资料中都没有登录：首先在该浏览器中登录卖家中心。\n%s"
                         % (bc.browser_spec(browser)["label"], listing), 3, "no_browser_session")
    return ok[0][0], ok[0][2], ok[0][3]


def profile_home():
    """Dedicated browser profiles for login --sign-in, one folder per account key."""
    if os.name == "nt":
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "alibaba-seller-cli", "chrome-profiles")
    return os.path.expanduser("~/.aliops-ops/seller-report/chrome-profiles")


SIGN_IN_KO = {
    "captcha": "登录时出现滑块和验证码（即使在一次拖动尝试后仍然存在）",
    "two_factor": "登录时需要两步验证码。",
    "still_on_login": "我输入了密码，但无法通过登录屏幕（密码已更改或额外确认）",
    "login_form_not_found": "我在登录屏幕上找不到电子邮件字段。",
    "password_box_not_found": "我在电子邮件的下一步中找不到密码字段。",
    "wrong_account": "登录卖家与账户设置不同 loginId",
}
CDP_RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cdp_runner.mjs")


def sign_in(acc, browser, run=None):
    """Sign the dedicated profile <profile_home>/<key> in with the keychain password: the real
    browser in an off-screen window, driven over CDP with engine/login.js. -> (user data dir, cookies
    the signed-in browser read out itself). The password goes keychain -> this process -> the runner's
    stdin -> the password box only; cookies come back on the runner's stdout pipe only."""
    secret_store._check(acc["name"])
    udd = os.path.join(profile_home(), acc["name"])
    os.makedirs(udd, mode=0o700, exist_ok=True)
    svc, user = acc.get("keychainService"), acc.get("keychainAccount")
    if not svc or not user:
        raise auth_error("账户设置中没有keychainService·keychainAccount（README步骤4）", 3, "credential_ref_missing")
    pw = secret_store.get_secret(svc, user)
    if not pw:
        raise auth_error("您的钥匙串中没有密码：查看您已设置的服务/帐户。", 3, "saved_credential_absent")
    with open(os.path.join(os.path.dirname(CDP_RUNNER), "login.js"), encoding="utf-8") as fh:
        stdin = json.dumps({"cookies": [], "script": fh.read().replace("__PARAMS__", json.dumps({"email": user, "pw": pw, "loginId": acc["loginId"], "dumpCookies": True}))})
    node = os.environ.get("ALIBABA_SELLER_NODE") or shutil.which("node") or "node"
    try:
        proc = (run or subprocess.run)([node, CDP_RUNNER, "--browser", browser, "--profile-dir", udd, "--timeout", "150000"],
                   input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=200)
        lines = ((proc.stdout or "") + (proc.stderr or "")).replace(pw, "***").splitlines()
    except subprocess.TimeoutExpired:
        lines = []
    finally:
        del pw, stdin
    dump = next((l[8:] for l in lines if l.startswith("COOKIES ")), None)
    text = "\n".join(l for l in lines if not l.startswith("COOKIES "))
    status = next((l[7:].strip() for l in text.splitlines() if l.startswith("STATUS ")), None)
    if not status and "BOTBLOCK " in text:
        status = "captcha"
    if status in ("signed_in", "already_signed_in"):
        if dump is None:
            raise bc.CookieError("我登录了，但是浏览器没有交出cookie。", 69)
        return udd, [bc.from_cdp(c) for c in json.loads(dump) if bc.is_alibaba(c.get("domain"))]
    if status:
        raise bc.CookieError("%s。在屏幕上显示配置文件（%s），直接传递，然后再次执行相同的命令。" % (SIGN_IN_KO.get(status, status), udd), 3)
    raise bc.CookieError("自动登录执行失败：%s" % (text.strip().splitlines() or ["无响应（超时）"])[-1][:200], 69)


def capture(acc, browser, profile=None, via_cdp=False, udd=None, signin=False):
    """Read the browser's cookies, check they are this seller's, store them. -> stored record.
    signin: sign the dedicated profile in (sign_in) and keep the cookies that browser read out itself."""
    if signin:
        (udd, cookies), profile, route = sign_in(acc, browser), "Default", "live"
    elif profile:
        cookies, route = read_browser(browser, profile, via_cdp, udd=udd)
    else:
        profile, cookies, route = choose_profile(browser, acc["loginId"], via_cdp, udd)
    state = identity(cookies, acc["loginId"])
    if state == "signed_out":
        raise auth_error("%s:%s 中没有卖家中心登录 cookie：首先在该浏览器中登录卖家中心。" % (browser, profile), 3, "no_browser_session")
    if state == "wrong_account":
        raise auth_error("%s：%s 以与帐户设置 loginId 不同的卖家身份登录" % (browser, profile), 3, "wrong_account")
    source = {"browser": browser, "profile": profile, "route": route}
    if udd:
        source["userDataDir"] = udd
    if signin:
        source["signIn"] = True
    return save(acc["name"], cookies, source)


def summary(rec):
    src = rec["source"]
    return {"cookies": len(rec["cookies"]), "domains": len({c["domain"].lstrip(".") for c in rec["cookies"]}),
            "source": "%s:%s" % (src["browser"], src["profile"]), "route": src["route"], "store": rec["store"], "savedAt": rec["savedAt"],
            **({"userDataDir": src["userDataDir"]} if src.get("userDataDir") else {}), **({"signIn": True} if src.get("signIn") else {})}


# -- contract used by the data commands -------------------------------------------------
def load_cookies(acc):
    rec = load_record(acc["name"])
    return rec["cookies"] if rec else None


def refresh_from_browser(acc):
    """Re-read the stored source. A --sign-in source opens its dedicated profile again, which renews
    a live session or signs in once more."""
    rec = load_record(acc["name"])
    src = (rec or {}).get("source")
    if not src:
        raise StoreError("无cookie来源：首次登录--account %s --browser chrome|edge|aside" % acc["name"])
    return capture(acc, src["browser"], src["profile"], via_cdp=src.get("route") == "cdp",
                   udd=src.get("userDataDir"), signin=bool(src.get("signIn")))["cookies"]


def refresh_read_only(acc):
    """Data transport refresh: read source cookies once, never launch/sign in a browser."""
    rec = load_record(acc['name'])
    src = (rec or {}).get('source') or {}
    if src.get('browser') not in ('chrome', 'edge'):
        raise StoreError("无法在没有选项卡的情况下重新读取 cookie； alibaba-data 登录 --browser chrome|edge 需要")
    cookies = bc.read_profile(src['browser'], src.get('profile', 'Default'), src.get('userDataDir'))
    if identity(cookies, acc['loginId']) != 'ok':
        raise StoreError("源浏览器登录 Cookie 过期/不匹配")
    # Use only RAM here; preserve the encrypted saved session until explicit login refresh.
    return cookies


def session_status(acc, fetch=None):
    """{"session": valid|expired|wrong_account|none|unknown, ...}: one read GET, no values."""
    out = {"session": "none", "checked_at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
    rec = load_record(acc["name"])
    if not rec:
        return out
    out.update(summary(rec))
    state = identity(rec["cookies"], acc["loginId"])
    if state != "ok":
        out["session"] = "expired" if state == "signed_out" else state
        return out
    final_url, status, text = (fetch or http_get)(ISLOGIN_URL, cookie_header(rec["cookies"], ISLOGIN_URL))
    out["http"] = status
    if is_login_expired(final_url, status, text):
        out["session"] = "expired"
        return out
    try:
        data = (json.loads(text).get("result") or {}).get("data")
    except (ValueError, AttributeError):
        data = None
    out["session"] = "valid" if data is True else "expired" if data is False else "unknown"
    return out


def main(argv):
    import argparse
    p = argparse.ArgumentParser(description="pipe-only: stored seller-center cookies as one JSON line")
    p.add_argument("op", choices=("load", "refresh"))
    p.add_argument("account")
    p.add_argument("--config", default=os.path.expanduser("~/.aliops-ops/seller-report/accounts.json"))
    p.add_argument("--read-only", action="store_true", help="refresh without browser launch or sign-in")
    a = p.parse_args(argv)
    if sys.stdout.isatty():
        print("这是仅管道命令（cookie 值不会打印在屏幕上）：状态为 alibaba-data 会话状态", file=sys.stderr)
        return 64
    import seller_central_raw
    acc = seller_central_raw.load_account(a.config, a.account)
    try:
        cookies = load_cookies(acc) if a.op == "load" else refresh_read_only(acc) if a.read_only else refresh_from_browser(acc)
    except StoreError as e:
        print("错误：%s" % e, file=sys.stderr)
        return 2 if type(e) is StoreError else e.code
    if not cookies:
        print("未保存 cookie：登录 --account %s --browser chrome|edge|aside" % a.account, file=sys.stderr)
        return 2
    sys.stdout.write(json.dumps(cookies, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
