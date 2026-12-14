"""Deterministic flow definitions, branching, and validation helpers."""

KINDS = {
    "condition",
    "send_document",
    "ask_missing",
    "wait_for_reply",
    "create_order_draft",
    "create_quote",
    "notify",
    "assign",
    "follow_up",
}


def validate(flow):
    """Validate kinds, branch targets, and branch cycles."""
    errors = []
    steps = flow.get("steps", [])
    ids = [step.get("id") for step in steps]
    if len(set(ids)) != len(ids):
        errors.append({"step": None, "message": "duplicate id"})
    graph = {step.get("id"): ([steps[index + 1].get("id")] if index + 1 < len(steps) else []) for index, step in enumerate(steps)}
    for step in steps:
        step_id = step.get("id")
        if step.get("kind") not in KINDS:
            errors.append({"step": step_id, "message": "unknown kind"})
        if step.get("kind") == "condition":
            config = step.get("config", {})
            targets = [config.get("then"), config.get("else")]
            # With no explicit else target, a failed condition falls through to
            # the following step.  That edge is just as real for cycle checks.
            fallthrough = graph.get(step_id, [])
            graph[step_id] = [target for target in targets if target]
            if not config.get("else"):
                graph[step_id].extend(fallthrough)
            for target in targets:
                if target and target not in ids:
                    errors.append(
                        {"step": step_id, "message": "unknown branch target: " + target}
                    )

    visiting = set()
    visited = set()

    def visit(node):
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        cyclic = any(visit(target) for target in graph.get(node, []))
        visiting.remove(node)
        visited.add(node)
        return cyclic

    if any(visit(node) for node in graph if node not in visited):
        errors.append({"step": None, "message": "branch cycle"})
    return {"valid": not errors, "errors": errors}


def condition_matches(config, case, fields):
    """Evaluate supported condition predicates with AND semantics."""
    rules = config.get("when", config.get("condition", config))
    body = " ".join(case.get("message_bodies", [])).lower()
    keywords = rules.get("inquiry_type") or rules.get("keywords")
    if keywords:
        values = [keywords] if isinstance(keywords, str) else keywords
        if not any(value.lower() in body for value in values):
            return False
    if rules.get("country") and fields.get("country") != rules["country"]:
        return False
    product_id = rules.get("product_id")
    if product_id and product_id not in case.get("product_ids", []):
        return False
    if any(not fields.get(key) for key in rules.get("field_present", [])):
        return False
    if any(fields.get(key) for key in rules.get("field_absent", [])):
        return False
    return True
