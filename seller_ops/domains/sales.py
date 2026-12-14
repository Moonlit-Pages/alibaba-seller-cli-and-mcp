"""Inquiry response, case, reply, and run operations."""

from ._tools import tool

TOOLS = [
    tool(
        "ingest",
        "case_ingest",
        "Ingest inquiry",
        ("inquiry_id", "cid", "message_id", "sender", "timestamp", "body"),
    ),
    tool("case_get", "case_get", "Get case", ("case_id",), True),
    tool("case_list", "case_list", "List cases", read_only=True),
    tool("case_timeline", "case_timeline", "Case timeline", ("case_id",), True),
    tool(
        "fields_define",
        "field_define",
        "Define extraction field",
        ("key", "label", "question", "patterns"),
    ),
    tool("fields_get", "case_extract", "Get extracted fields", ("case_id",), True),
    tool("reply_draft", "reply_draft", "Draft reply", ("case_id",), True),
    tool(
        "reply_send",
        "reply_send",
        "Send or preview reply",
        ("case_id", "text", "idempotency_key"),
    ),
    tool("doc_send", "doc_send", "Send or preview document", ("case_id", "doc_id")),
    tool("run_event", "flow_run_event", "Run event", ("event",)),
    tool("run_get", "run_get", "Get run", ("run_id",), True),
    tool("run_list", "run_list", "List runs", read_only=True),
    tool("board", "ops_board", "查询操作板（值屏蔽）", read_only=True),
    tool("case_position", "case_position", "门在气流中的位置", ("case_id",), True),
    tool("watch", "sales_watch", "增量查询源一次性监控", ("source",)),
]
