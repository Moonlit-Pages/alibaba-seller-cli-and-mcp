"""Idempotency fingerprint utilities."""

import hashlib
import json


def fingerprint(payload):
    """Return a stable SHA-256 fingerprint for a JSON payload."""
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(encoded.encode()).hexdigest()
