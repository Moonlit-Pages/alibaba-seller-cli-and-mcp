"""Company setup and private document operations."""

from ._tools import tool

TOOLS = [
    tool("company_init", "company_init", "Initialize a company"),
    tool("company_get", "company_get", "Get company setup", read_only=True),
    tool("docs_add", "doc_add", "Add a private document", ("file", "kind", "title")),
    tool("docs_list", "doc_list", "List private documents", read_only=True),
    tool("docs_get", "doc_get", "Get a private document", ("doc_id",), True),
    tool("docs_remove", "doc_remove", "Remove a private document", ("doc_id",)),
    tool("status", "setup_status", "各设置阶段状态及堵塞查询", read_only=True),
    tool("check", "setup_check", "重新验证设置步骤", ("stage",)),
    tool("pricelist_set", "pricelist_set", "数量段价目表登记", ("items",)),
    tool("pricelist_get", "pricelist_get", "价格表查询", read_only=True),
]
