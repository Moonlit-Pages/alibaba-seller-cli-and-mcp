#!/usr/bin/env python3
"""Stable, non-secret authentication failure contract shared by CLI and MCP."""
import json
import os

# AUTH_REASONS_JSON_BEGIN
AUTH_REASONS = {
    "account_not_configured": {"exit": 3, "next": "在accounts.json中注册帐户密钥"},
    "account_config_unreadable": {"exit": 3, "next": "检查accounts.json和JSON/account对象格式的读取权限"},
    "credential_ref_missing": {"exit": 3, "next": "设置 keychainService 和 keychainAccount"},
    "saved_credential_absent": {"exit": 3, "next": "将帐户凭据保存到 OS 钥匙串"},
    "credential_store_locked": {"exit": 69, "next": "解锁钥匙串并再次运行"},
    "credential_source_unsupported": {"exit": 3, "next": "使用钥匙串或 browser_session 源重置帐户"},
    "login_selector_unsupported": {"exit": 3, "next": "此 CLI 无法调用“保存登录”选择器 — 请参阅钥匙串 在浏览器中注册或登录卖家中心后，登录 --browser"},
    "no_browser_session": {"exit": 3, "next": "在支持的浏览器中登录卖家中心并保存会话。"},
    "multiple_sessions": {"exit": 64, "next": "选择一个登录配置文件用作 --profile"},
    "wrong_account": {"exit": 3, "next": "使用与设置的loginId相同的卖家再次登录"},
    "session_expired": {"exit": 2, "next": "它可能是验证码 - 在浏览器中打开卖家中心，检查，再次登录，然后再次保存 cookie。"},
    "challenge_required": {"exit": 5, "next": "在浏览器中完成验证码、滑块和两步身份验证"},
    "unknown_auth": {"exit": 1, "next": "保留 stderr 详细信息并将其传递给支持人员"}
}
# AUTH_REASONS_JSON_END

CHUN_NEXT = "Chun ERP 存储帐户仅传递到仅限所有者的 IPC 路径 (chun erp account-reveal --ipc)，并且不链接到此 CLI。"


def next_action(reason, source=None):
    if reason == "credential_source_unsupported" and source and "chun-erp" in source:
        return CHUN_NEXT
    return AUTH_REASONS.get(reason, AUTH_REASONS["unknown_auth"])["next"]


def record(reason, account, source=None):
    return {"auth_reason": reason if reason in AUTH_REASONS else "unknown_auth",
            "account": account or "", "next": next_action(reason, source)}


def emit(reason, account, source=None, stream=None):
    import sys
    print(json.dumps(record(reason, account, source), ensure_ascii=False),
          file=stream or sys.stderr)


def credential_source(acc):
    source = str(acc.get("credentialSource") or "keychain")
    refs = (str(acc.get("keychainService") or ""), str(acc.get("keychainAccount") or ""))
    selector = next((x for x in refs if x.startswith("browser-saved-login:")), "")
    if selector:
        return "saved_login_selector"
    legacy = next((x for x in refs if x.startswith(("chun-erp:", "vault:"))), "")
    return ("unsupported:" + legacy.split(":", 1)[0]) if legacy else source


def unsupported(acc):
    source = credential_source(acc)
    return source if source.startswith("unsupported:") or source not in ("keychain", "browser_session", "saved_login_selector") else None


def cookie_files(account, cookie_dir=None):
    root = cookie_dir or os.environ.get("ALIBABA_SELLER_COOKIE_DIR") or os.path.expanduser("~/.aliops-ops/seller-report/cookies")
    return [os.path.join(root, account + ext) for ext in (".bin", ".json")]
