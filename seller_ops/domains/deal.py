"""Order-draft and quotation operations."""

from ._tools import tool

TOOLS = [
    tool(
        "order_create",
        "order_draft_create",
        "Create order draft",
        (
            "case_id",
            "items",
            "shipping_fee",
            "incoterm",
            "valid_until",
            "idempotency_key",
        ),
    ),
    tool("order_get", "order_draft_get", "Get order draft", ("order_id",), True),
    tool("order_list", "order_draft_list", "List order drafts", read_only=True),
    tool("order_confirm", "order_confirm", "Record an internal confirmed order", ("order_id", "confirmed_at", "source", "idempotency_key")),
    tool(
        "quote_create",
        "quote_create",
        "Create quote",
        ("order_id", "valid_until", "idempotency_key"),
    ),
    tool("quote_get", "quote_get", "Get quote", ("quote_id",), True),
    tool("quote_list", "quote_list", "List quotes", read_only=True),
    tool(
        "official_status", "official_status", "Official adapter status", read_only=True
    ),
]
