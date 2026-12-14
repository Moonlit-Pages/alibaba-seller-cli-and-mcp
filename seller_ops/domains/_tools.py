"""Helpers for declaring one domain's CLI and MCP tool table."""


def tool(name, service, description, required=(), read_only=False, optional_confirm=False, optional=()):
    """Build a domain tool declaration."""
    properties = {"company_id": {"type": "string", "description": "tenant company id"}}
    properties.update({key: {"description": key} for key in required})
    properties.update({key: {"description": key} for key in optional})
    required_fields = ["company_id", *required]
    if not read_only:
        # Most writes require literal true. Preview-capable operations accept
        # either boolean and safely default to false when it is omitted.
        properties["confirm"] = {"type": "boolean"}
        if not optional_confirm:
            properties["confirm"]["const"] = True
            required_fields.append("confirm")
    return {
        "name": name,
        "service": service,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required_fields,
            "additionalProperties": True,
        },
        "readOnly": read_only,
    }
