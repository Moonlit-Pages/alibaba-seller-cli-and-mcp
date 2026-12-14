"""Notification channel operations."""

from ._tools import tool

TOOLS = [
    tool("channel_add", "channel_add", "Add channel", ("name",)),
    tool("channel_get", "channel_get", "Get channel", ("channel_id",), True),
    tool("channel_list", "channel_list", "List channels", read_only=True),
    tool("channel_test", "channel_test", "Test mock channel", ("channel_id",)),
    tool(
        "send",
        "notify_send",
        "Send mock notification",
        ("channel_id", "event_type", "case_id", "idempotency_key"),
    ),
    tool("log", "notify_log", "Notification log", read_only=True),
]

# Notifications accept only the public contract; in particular callers cannot
# smuggle an arbitrary message body through JSON Schema additional properties.
for _spec in TOOLS:
    if _spec["name"] == "send":
        _spec["inputSchema"]["additionalProperties"] = False
