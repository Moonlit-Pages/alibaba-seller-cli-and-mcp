"""Pure normalizers for the read-only ICBU catalog/video OpenAPI methods."""

from __future__ import annotations

from typing import Any


def _bool(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return value


def normalize_category_attributes(cat_id: str, body: dict[str, Any]) -> dict[str, Any]:
    attrs = []
    for source in body.get("attributes") or []:
        if not isinstance(source, dict):
            continue
        attr = dict(source)
        for key in ("required", "sku_attribute", "customize_image", "customize_value", "car_model"):
            if key in attr:
                attr[key] = _bool(attr[key])
        values = []
        for raw in attr.get("attribute_values") or []:
            if not isinstance(raw, dict):
                continue
            value = dict(raw)
            if "sku_value" in value:
                value["sku_value"] = _bool(value["sku_value"])
            values.append(value)
        attr["attribute_values"] = values
        attrs.append(attr)
    required = [
        attr.get("en_name") for attr in attrs
        if attr.get("required") and str(attr.get("parent_attr_id")) in ("-1", "None")
    ]
    return {"cat_id": str(cat_id), "count": len(attrs),
            "required": [name for name in required if name], "attributes": attrs}


def normalize_group(body: dict[str, Any]) -> dict[str, Any]:
    group = body.get("product_group") or {}
    children = [
        {"group_id": child.get("group_id"), "group_name": child.get("group_name")}
        for child in (group.get("children_group") or []) if isinstance(child, dict)
    ]
    return {
        "group_id": group.get("group_id"), "group_name": group.get("group_name"),
        "parent_id": group.get("parent_id"), "parent_id2": group.get("parent_id2"),
        "children_id_list": group.get("children_id_list"), "children": children,
    }


def normalize_video_page(body: dict[str, Any]) -> dict[str, Any]:
    result = body.get("result") or {}
    model = result.get("model") if isinstance(result, dict) else {}
    model = model if isinstance(model, dict) else {}
    rows = []
    keep = ("id", "video_id", "title", "status", "duration", "video_width", "video_height",
            "cover_url", "video_url", "file_size", "related_product_count", "publish_time")
    for source in model.get("list") or []:
        if isinstance(source, dict):
            rows.append({key: source.get(key) for key in keep if key in source})
    return {
        "total_count": model.get("total_count"), "current_page": model.get("current_page"),
        "page_size": model.get("page_size"), "count": len(rows), "videos": rows,
    }


def normalize_video_relations(body: dict[str, Any]) -> dict[str, Any]:
    result = body.get("result") or {}
    model = result.get("model") if isinstance(result, dict) else []
    product_ids = []
    for item in model or []:
        if isinstance(item, dict) and item.get("product_id"):
            product_ids.append(item["product_id"])
    return {"product_ids": product_ids, "msg_code": result.get("msg_code"),
            "msg_info": result.get("msg_info")}


def product_id_transform(payload: dict[str, Any], action: str) -> str:
    if action == "encrypt":
        return str(payload.get("secret_id") or payload.get("secretId") or "")
    value = payload.get("id")
    if value is None:
        value = payload.get("product_id") or payload.get("productId")
    return str(value) if value is not None else ""
