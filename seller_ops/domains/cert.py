"""Read-only certification placeholders."""

from ._tools import tool

TOOLS = [tool("list", "cert_list", "List unverified certifications", read_only=True)]
