"""MCP registration generated exclusively from domain tool tables."""

from .domains import DOMAINS
from .service import call


OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "ok": {"type": "boolean"},
        "result": {},
        "error": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "message": {"type": "string"},
                "retryable": {"type": "boolean"},
            },
            "required": ["code", "message"],
        },
    },
    "required": ["ok"],
}


def definitions():
    """Return MCP definitions with stable <domain>_<command> names."""
    result = []
    for domain, tools in DOMAINS.items():
        for spec in tools:
            annotations = {"readOnlyHint": bool(spec["readOnly"])}
            if spec["readOnly"]:
                annotations.update({"idempotentHint": True, "destructiveHint": False})
            else:
                # Conservative hints: until a write operation has an explicit
                # stability proof, tell clients it may overwrite data and retry
                # is not assumed idempotent.
                annotations.update({"destructiveHint": True, "idempotentHint": False})
            result.append(
                {
                    "name": domain + "_" + spec["name"],
                    "title": f"{domain.replace('_', ' ').title()} · {spec['name'].replace('_', ' ')}",
                    "description": spec["description"],
                    "inputSchema": spec["inputSchema"],
                    "annotations": annotations,
                    "outputSchema": OUTPUT_SCHEMA,
                }
            )
    return result


def execute(tool_name, arguments, mcp=False):
    """Resolve an MCP name through its domain declaration and call service."""
    for domain, tools in DOMAINS.items():
        prefix = domain + "_"
        if tool_name.startswith(prefix):
            local = tool_name[len(prefix) :]
            spec = next((item for item in tools if item["name"] == local), None)
            if spec:
                return call(
                    spec["service"],
                    arguments,
                    {
                        "tool_name": tool_name,
                        "area": domain,
                        "access": "read" if spec["readOnly"] else "write",
                        "mcp": bool(mcp),
                    },
                )
    return {
        "ok": False,
        "error": {
            "code": "unknown_operation",
            "message": tool_name,
            "retryable": False,
        },
    }
