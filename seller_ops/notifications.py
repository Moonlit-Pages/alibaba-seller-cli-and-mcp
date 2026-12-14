"""Safe Slack/Telegram transports with an injectable, file-backed test adapter."""

import json
import os
from pathlib import Path
from urllib import request, error


class TransportError(Exception):
    def __init__(self, code, retryable=False, ambiguous=False, retry_after=None):
        self.code = str(code)
        self.retryable = retryable
        self.ambiguous = ambiguous
        self.retry_after = retry_after
        super().__init__(self.code)


def secret_label(reference):
    """Return only the non-secret reference scheme and identifier."""
    if not reference:
        return None
    scheme, separator, name = str(reference).partition(":")
    if not separator or scheme != "env" or not name.startswith("SELLER_OPS_SECRET_"):
        raise ValueError("secret_ref must use env:SELLER_OPS_SECRET_*")
    return {"kind": scheme, "name": name}


def resolve_secret(reference):
    label = secret_label(reference)
    if label["kind"] == "env":
        return os.environ.get(label["name"])
    raise ValueError("keychain resolution is not available in this environment")


def _fake(payload):
    """Use the file-backed, test-only transport selected by the environment."""
    path = os.environ.get("SELLER_OPS_NOTIFY_FAKE")
    if not path:
        return None
    if os.environ.get("SELLER_OPS_NOTIFY_LIVE") == "1":
        raise TransportError("fake_and_live_conflict")
    source = Path(path)
    state_path = source.parent / ".notify-fake-state.json"
    log_path = source.parent / "sent.jsonl"
    plan = json.loads(source.read_text())
    states = json.loads(state_path.read_text()) if state_path.exists() else {}
    channel = payload["kind"]
    index = int(states.get(channel, 0))
    responses = plan.get(channel, plan.get("responses", [{"status": 200}]))
    response = responses[min(index, len(responses) - 1)]
    states[channel] = index + 1
    state_path.write_text(json.dumps(states, sort_keys=True))
    status = int(response.get("status", 200))
    if response.get("timeout"):
        raise TransportError("timeout", ambiguous=True)
    if status >= 400:
        raise TransportError(str(status), status == 429 or status >= 500, retry_after=response.get("retry_after"))
    # Test-only evidence deliberately records no target, token, or message body.
    with log_path.open("a") as stream:
        stream.write(json.dumps({"channel": channel, "attempt": index + 1, "redacted_body_length": len(payload["message"])}, ensure_ascii=False) + "\n")
    return {"status": status}


def send(channel, message, timeout=10):
    """Deliver, fake, or safely mock one message without exposing credentials."""
    payload = {"kind": channel["kind"], "target": channel.get("target"), "message": message}
    fake = _fake(payload)
    if fake is not None:
        return fake
    if os.environ.get("SELLER_OPS_NOTIFY_LIVE") != "1" or channel["kind"] == "mock":
        return {"status": 200, "mock": True}
    secret = resolve_secret(channel.get("secret_ref"))
    if not secret:
        raise TransportError("secret_unavailable")
    if channel["kind"] == "slack":
        url = secret if channel["target"] == "incoming_webhook" else "https://slack.com/api/chat.postMessage"
        data = {"text": message}
        headers = {"Content-Type": "application/json"}
        if channel["target"] != "incoming_webhook":
            data["channel"] = channel["target"]
            headers["Authorization"] = "Bearer " + secret
    else:
        url = "https://api.telegram.org/bot" + secret + "/sendMessage"
        data = {"chat_id": channel["target"], "text": message}
        headers = {"Content-Type": "application/json"}
    try:
        with request.urlopen(request.Request(url, json.dumps(data).encode(), headers), timeout=timeout) as response:
            return {"status": response.status}
    except error.HTTPError as exc:
        raise TransportError(str(exc.code), exc.code == 429 or exc.code >= 500) from None
    except (TimeoutError, error.URLError):
        raise TransportError("timeout", ambiguous=True) from None
