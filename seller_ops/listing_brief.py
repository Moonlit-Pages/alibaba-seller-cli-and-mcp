"""Schema-driven product bundle validation and draft payload assembly.

This module adapts the MIT-licensed schema/value helpers from
YoTro/alibaba-seller-mcp (see THIRD_PARTY_NOTICES.md).  Unlike that project's
Anthropic-backed brief flow, this entry point is intentionally deterministic:
the caller supplies the professional facts and copy, and this module maps them
onto the category's own publish schema.  Local image upload and AI copywriting
are not performed here yet; main images must be existing photo-bank references.

The only remote-writing helper in this module is the schema.add.draft request
built by `build_publish_request`; callers must go through Listing.brief_draft and
its confirmation/idempotency boundary.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from .icbu_schema import build_value_xml, describe_schema, parse_item_schema
from .icbu_text import clean_title, enforce_length
from .icbu_values import (
    MAX_ATTR_NAME_LEN,
    MAX_ATTR_VALUE_LEN,
    MAX_COMPANY_DESC_LEN,
    MAX_FAQ_ANSWER_LEN,
    MAX_FAQ_COUNT,
    MAX_FAQ_QUESTION_LEN,
    MAX_HIGHLIGHTS_LEN,
    ascii_attr,
    build_cat_props,
    build_ladder_period,
    build_sale_props,
    build_skus,
    clip_body,
    clip_text,
    deaccent,
    image_value,
    missing_required_cat_props,
    missing_required_sale_props,
    option_code,
)


class BriefError(Exception):
    """Invalid brief input; mapped to a ListingError by Listing wrappers."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


KNOWN_BRIEF_KEYS = frozenset({
    "brief", "product_name", "brand", "model", "category_id", "language",
    "publish_type", "version", "product_desc_type", "content", "facts",
    "sale_props", "sku_code_prefix", "price", "lead_time", "sale_type",
    "images", "detail_gallery", "group", "product_group", "instructions", "photobank_group_id",
    "features", "keywords", "company_intro",
})
KNOWN_CONTENT_KEYS = frozenset({
    "title", "highlights", "company_intro", "attributes", "faqs",
})
DEFAULT_VERSION = "trade.1.1"
DEFAULT_PRODUCT_DESC_TYPE = "4"  # 经济简装型; never use the premium type 5 by default
IMAGE_URL = re.compile(r"^(?:https?:)?//", re.I)


def _did_you_mean(name: str, candidates) -> str:
    match = difflib.get_close_matches(str(name).lower(), [str(c).lower() for c in candidates], n=1, cutoff=0.7)
    if not match:
        return ""
    actual = next((c for c in candidates if str(c).lower() == match[0]), match[0])
    return f" (did you mean {actual!r}?)"


def _keys_for_child(child) -> set[str]:
    fid = child.id.lower()
    keys = {fid, fid[2:] if fid.startswith("p-") else fid}
    if child.name:
        keys.add(child.name.strip().lower())
    return keys


def _resolve_option(schema_fields, field_id: str, value, warnings: list[str]) -> str:
    sf = next((field for field in schema_fields if field.id == field_id), None)
    code = option_code(schema_fields, field_id, value)
    if sf is not None and sf.options and code not in {str(item.get("value")) for item in sf.options}:
        names = ", ".join(str(item.get("displayName")) for item in sf.options[:8])
        warnings.append(f"{field_id}: {value!r} is not an allowed option (examples: {names})")
    return code


def _stringify(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def validate_schema_token(value: str, name: str) -> str:
    text = str(value)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", text):
        raise BriefError("invalid_" + name, f"{name} must be 1-32 letters, digits, underscore, dot or hyphen characters")
    return text


def normalize_brief(brief: dict[str, Any], schema_fields: list) -> dict[str, Any]:
    """Return validated fields/XML plus warnings and missing-required metrics."""
    if not isinstance(brief, dict):
        raise BriefError("invalid_brief", "brief must be a JSON object")
    warnings: list[str] = []
    for key in brief:
        if key not in KNOWN_BRIEF_KEYS:
            warnings.append(f"unknown brief key {key!r}{_did_you_mean(key, KNOWN_BRIEF_KEYS)}")

    content = brief.get("content") or {}
    if not isinstance(content, dict):
        raise BriefError("invalid_content", "content must be an object")
    for key in content:
        if key not in KNOWN_CONTENT_KEYS:
            warnings.append(f"unknown content key {key!r}{_did_you_mean(key, KNOWN_CONTENT_KEYS)}")

    fields: dict[str, Any] = {}
    icbu = next((field for field in schema_fields if field.id == "icbuCatProp"), None)
    sale = next((field for field in schema_fields if field.id == "saleProp"), None)

    # Title/body copy.  Manual facts only: no automatically generated claims.
    title = content.get("title")
    if isinstance(title, str) and title.strip():
        cleaned = clean_title(title)
        normalized = enforce_length(cleaned)
        if normalized != title.strip():
            warnings.append("content.title was normalized to the platform title rules")
        fields["productTitle"] = normalized
    highlights = content.get("highlights")
    if isinstance(highlights, str) and highlights.strip():
        fields["textDesc"] = clip_body(deaccent(highlights), MAX_HIGHLIGHTS_LEN)
    company_intro = content.get("company_intro") or brief.get("company_intro")
    if isinstance(company_intro, str) and company_intro.strip():
        fields["companyDesc"] = clip_body(deaccent(company_intro), MAX_COMPANY_DESC_LEN)
    faqs = content.get("faqs") or []
    if faqs:
        if not isinstance(faqs, list):
            raise BriefError("invalid_faqs", "content.faqs must be an array")
        rows = []
        for item in faqs[:MAX_FAQ_COUNT]:
            if not isinstance(item, dict) or not item.get("question"):
                continue
            rows.append({
                "question": clip_text(deaccent(str(item["question"])), MAX_FAQ_QUESTION_LEN),
                "answers": clip_body(deaccent(str(item.get("answer") or item.get("answers") or "")), MAX_FAQ_ANSWER_LEN),
            })
        if rows:
            fields["companyFaqDesc"] = rows
    attrs = content.get("attributes") or []
    if attrs:
        if not isinstance(attrs, list):
            raise BriefError("invalid_attributes", "content.attributes must be an array")
        custom: dict[str, Any] = {}
        for item in attrs[:30]:
            if not isinstance(item, dict):
                continue
            name = ascii_attr(item.get("name", ""))
            value = ascii_attr(item.get("value", ""))
            if name and value:
                custom[f"customMoreProperty_{len(custom)}"] = {
                    "propName": clip_text(name, MAX_ATTR_NAME_LEN),
                    "valueName": clip_text(value, MAX_ATTR_VALUE_LEN),
                }
        if custom:
            fields["customMoreProperty"] = custom
    if brief.get("product_desc_type") is not None:
        fields["productDescType"] = _resolve_option(
            schema_fields, "productDescType", brief["product_desc_type"], warnings
        )
    elif any(field.id == "productDescType" for field in schema_fields):
        fields["productDescType"] = DEFAULT_PRODUCT_DESC_TYPE

    # Category attributes and sales properties.  Unknown fact keys are reported
    # instead of silently dropped; a Color-like key placed in facts is moved to
    # sale_props when the category schema defines it there.
    facts = brief.get("facts") or {}
    if not isinstance(facts, dict):
        raise BriefError("invalid_facts", "facts must be an object")
    sale_props = dict(brief.get("sale_props") or {})
    if not isinstance(brief.get("sale_props") or {}, dict):
        raise BriefError("invalid_sale_props", "sale_props must be an object")
    sale_names = [_keys_for_child(child) for child in (sale.children if sale else [])]
    cat_children = list(icbu.children) if icbu else []
    cat_keys = set().union(*(_keys_for_child(child) for child in cat_children)) if cat_children else set()
    sale_key_set = set().union(*sale_names) if sale_names else set()
    known_fact_keys = cat_keys | sale_key_set
    fact_attributes: dict[str, Any] = {}
    for key, value in facts.items():
        lookup = str(key).strip().lower()
        if lookup not in known_fact_keys:
            warnings.append(
                f"facts key {key!r} matches no attribute of this category"
                + _did_you_mean(key, [child.name for child in cat_children if child.name] + [child.name for child in (sale.children if sale else []) if child.name])
            )
            continue
        if lookup in sale_key_set and lookup not in cat_keys:
            if all(str(k).strip().lower() != lookup for k in sale_props):
                sale_props[key] = value
        else:
            fact_attributes[key] = value
    if icbu is not None and fact_attributes:
        cat_props = build_cat_props(icbu, fact_attributes)
        if cat_props:
            fields["icbuCatProp"] = cat_props
    if sale is not None and sale_props:
        built_sale = build_sale_props(sale, sale_props)
        if built_sale:
            fields["saleProp"] = built_sale
        prefix = brief.get("sku_code_prefix") or brief.get("model")
        if prefix:
            skus = build_skus(sale, sale_props, str(prefix))
            if skus:
                fields["sku"] = skus

    # Price, MOQ, ladder and trading unit.  No defaults: every commitment comes
    # from the seller's brief or remains visibly missing.
    price = brief.get("price")
    if price is not None and not isinstance(price, dict):
        raise BriefError("invalid_price", "price must be an object")
    price = price or {}
    fields["saleType"] = _resolve_option(schema_fields, "saleType", brief.get("sale_type", "normal"), warnings)
    if price.get("unit") is not None:
        fields["priceUnit"] = _resolve_option(schema_fields, "priceUnit", price["unit"], warnings)
    if price.get("moq") is not None:
        try:
            moq = int(price["moq"])
            if moq < 1:
                raise ValueError
        except (TypeError, ValueError):
            raise BriefError("invalid_price", "price.moq must be a positive integer") from None
        fields["minOrderQuantity"] = moq
    tiers = price.get("tiers") or []
    if tiers:
        if not isinstance(tiers, list) or len(tiers) > 4:
            raise BriefError("invalid_price", "price.tiers must contain at most 4 [quantity, price] pairs")
        ladder: dict[str, Any] = {}
        for index, tier in enumerate(tiers):
            if not isinstance(tier, (list, tuple)) or len(tier) != 2:
                raise BriefError("invalid_price", "each price tier must be [quantity, price]")
            try:
                quantity = int(tier[0])
                amount = Decimal(str(tier[1]))
                if quantity < 1 or amount < 0:
                    raise InvalidOperation
            except (TypeError, ValueError, InvalidOperation):
                raise BriefError("invalid_price", "price tiers need a positive quantity and a non-negative price") from None
            ladder[f"ladderPrice_{index}"] = {"quantity": quantity, "price": str(amount)}
        fields["ladderPrice"] = ladder
        fields["scPrice"] = "1"
    else:
        warnings.append("no price tiers provided (price.tiers); ladderPrice is missing")

    lead_time = brief.get("lead_time")
    if lead_time:
        if not isinstance(lead_time, list) or len(lead_time) > 3:
            raise BriefError("invalid_lead_time", "lead_time must contain at most 3 [quantity, days] pairs")
        for pair in lead_time:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise BriefError("invalid_lead_time", "each lead_time entry must be [quantity, days]")
            try:
                if int(pair[0]) < 1 or int(pair[1]) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise BriefError("invalid_lead_time", "lead_time values must be non-negative integers, with quantity at least 1") from None
        fields["ladderPeriod"] = build_ladder_period(lead_time)
    else:
        warnings.append("lead_time is required; no default shipping commitment is allowed")

    group = brief.get("group")
    if group is not None:
        if isinstance(group, dict):
            fields["productGroup"] = group
        elif str(group).isdigit():
            fields["productGroup"] = {"first_group_id": str(group)}
        else:
            warnings.append("group is not a numeric id or group map; productGroup was skipped")
    elif isinstance(brief.get("product_group"), dict):
        fields["productGroup"] = brief["product_group"]

    # Images: existing photo-bank refs, or {path: ...} local refs. A local ref
    # stays pending during preview (no upload on a dry run); Listing.brief_draft
    # resolves it through the allowlisted upload boundary before final validation.
    images = brief.get("images") or {}
    if not isinstance(images, dict):
        raise BriefError("invalid_images", "images must be an object")
    for key in images:
        if key not in {"main", "detail"}:
            warnings.append(f"unknown images key {key!r}{_did_you_mean(key, ('main', 'detail'))}")
    main_images = images.get("main") or []
    if not isinstance(main_images, list) or len(main_images) > 6:
        raise BriefError("invalid_main_images", "images.main must contain at most 6 image references")
    sc_images: dict[str, Any] = {}
    pending_media: list[dict[str, Any]] = []
    for index, ref in enumerate(main_images):
        if isinstance(ref, dict) and ref.get("path") and not ref.get("file_id"):
            pending_media.append({"kind": "main", "index": index, "path": str(ref["path"])})
            continue
        if not isinstance(ref, dict) or not str(ref.get("file_id") or "").strip() or not str(ref.get("url") or "").strip():
            raise BriefError(
                "invalid_main_image",
                "each images.main item must be {file_id, url} from the Alibaba photo bank or {path} for local auto-upload",
            )
        sc_images[f"scImages_{index}"] = image_value({"file_id": str(ref["file_id"]), "url": str(ref["url"])})
    if sc_images:
        fields["scImages"] = sc_images
        if len(sc_images) < 4:
            warnings.append(f"only {len(sc_images)} main images supplied; Alibaba recommends 4-6")
    detail_images = images.get("detail") or []
    if not isinstance(detail_images, list) or len(detail_images) > 30:
        raise BriefError("invalid_detail_images", "images.detail must contain at most 30 image URLs")
    detail_urls: list[str] = []
    for index, ref in enumerate(detail_images):
        if isinstance(ref, dict):
            if ref.get("path") and not ref.get("url"):
                pending_media.append({"kind": "detail", "index": index, "path": str(ref["path"])})
                continue
            ref = ref.get("url")
        if not isinstance(ref, str) or not IMAGE_URL.match(ref.strip()):
            raise BriefError(
                "invalid_detail_image",
                "images.detail entries must be hosted https URLs or {path} for local auto-upload",
            )
        detail_urls.append(ref.strip())
    if detail_urls:
        detail_field = next((field for field in schema_fields if field.id == "detailImage"), None)
        gallery_field = next((child for child in (detail_field.children if detail_field else []) if child.id == "gallery"), None)
        gallery = option_code([gallery_field], "gallery", brief.get("detail_gallery", "300")) if gallery_field else str(brief.get("detail_gallery", "300"))
        if gallery_field and gallery_field.options and gallery not in {str(item.get("value")) for item in gallery_field.options}:
            warnings.append(f"detail_gallery: {brief.get('detail_gallery')!r} is not an allowed gallery option")
        fields["detailImage"] = [{
            "gallery": gallery,
            "images": [{"imageURL": url} for url in detail_urls],
        }]

    # Required coverage comes from the actual category schema.
    missing: list[str] = []
    for field in schema_fields:
        if field.required and field.id not in fields and field.id not in missing:
            missing.append(field.id)
    for name in missing_required_cat_props(schema_fields, fields) + missing_required_sale_props(schema_fields, fields):
        if name not in missing:
            missing.append(name)
    if any(field.id == "ladderPeriod" for field in schema_fields) and not fields.get("ladderPeriod"):
        if "ladderPeriod" not in missing:
            missing.append("ladderPeriod")

    xml = build_value_xml(schema_fields, fields)
    return {
        "fields": fields,
        "xml": xml,
        "xml_sha256": hashlib.sha256(xml.encode("utf-8")).hexdigest(),
        "xml_length": len(xml),
        "fields_filled": sorted(fields),
        "missing_required": missing,
        "warnings": warnings,
        "pending_media": pending_media,
        "ready_for_draft": not missing and not pending_media,
        "title": fields.get("productTitle"),
    }


def normalized_request(brief: dict[str, Any], assembled: dict[str, Any]) -> dict[str, Any]:
    """The exact schema.add request object shared by preview and draft."""
    category_id = str(brief["category_id"])
    language = validate_schema_token(brief.get("language", "en_US"), "language")
    publish_type = validate_schema_token(brief.get("publish_type", "default"), "publish_type")
    version = validate_schema_token(brief.get("version", DEFAULT_VERSION), "version")
    return {
        "publish_type": publish_type,
        "xml": assembled["xml"],
        "cat_id": category_id,
        "language": language,
        "version": version,
    }


def build_preview(brief: dict[str, Any], schema_fields: list, schema_meta: dict[str, Any]) -> dict[str, Any]:
    """Build a full preview result without making any remote write."""
    assembled = normalize_brief(brief, schema_fields)
    request = normalized_request(brief, assembled)
    return {
        "category_id": str(brief["category_id"]),
        "language": request["language"],
        "publish_type": request["publish_type"],
        "version": request["version"],
        "title": assembled["title"],
        "fields_filled": assembled["fields_filled"],
        "missing_required": assembled["missing_required"],
        "warnings": assembled["warnings"],
        "pending_media": assembled["pending_media"],
        "ready_for_draft": assembled["ready_for_draft"],
        "xml_length": assembled["xml_length"],
        "xml_sha256": assembled["xml_sha256"],
        "xml": assembled["xml"],
        "request_preview": request,
        "field_values": assembled["fields"],
        "schema_field_count": schema_meta.get("field_count"),
        "schema_required_attributes": schema_meta.get("required_attributes", []),
    }


def schema_summary(xml: str, *, include_all: bool = False) -> dict[str, Any]:
    summary = describe_schema(xml, include_all=include_all)
    fields = parse_item_schema(xml)
    icbu = next((field for field in fields if field.id == "icbuCatProp"), None)
    sale = next((field for field in fields if field.id == "saleProp"), None)
    summary["required_attributes"] = [child.name or child.id for child in (icbu.children if icbu else []) if child.required]
    summary["required_sale_properties"] = [child.name or child.id for child in (sale.children if sale else []) if child.required]
    return summary


# ── readback parsing for schema.render.draft ───────────────────────────────────
def _value_of(element):
    if element is None:
        return None
    return {"text": element.text or "", "attrs": dict(element.attrib)}


def readback_values(xml_text: str) -> dict[str, Any]:
    """Extract the saved values from a rendered draft itemSchema.

    `icbu_schema.parse_item_schema` only retains field metadata, so it cannot
    verify what the draft actually stored.  This small reader understands the
    value containers emitted by the same builder (and tolerated by the gateway):
    value, values, complex-value, complex-values.
    """
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(xml_text)
    except Exception as error:
        raise BriefError("invalid_schema_xml", f"render.draft did not return valid itemSchema XML: {type(error).__name__}") from None

    def scalar(el):
        raw = _value_of(el.find("./value"))
        if raw is None:
            return None
        return {"value": raw["text"], **({"attrs": raw["attrs"]} if raw["attrs"] else {})}

    def field_value(el):
        values = el.findall("./values/value")
        if values:
            return [{"value": value.text or "", **({"attrs": dict(value.attrib)} if value.attrib else {})} for value in values]
        complexes = el.findall("./complex-values")
        if complexes:
            return [_complex_value(item) for item in complexes]
        complex_value = el.find("./complex-value")
        if complex_value is not None:
            return _complex_value(complex_value)
        return scalar(el)

    def _complex_value(el):
        out = {}
        for child in el.findall("./field"):
            out[child.get("id", "")] = field_value(child)
        return out

    out: dict[str, Any] = {}
    for field in root.findall("./field"):
        if field.get("type") == "label":
            continue
        out[field.get("id", "")] = field_value(field)
    return out


def describe_readback(xml_text: str) -> dict[str, Any]:
    values = readback_values(xml_text)
    sc = values.get("scImages")
    di = values.get("detailImage")
    main_count = len(sc) if isinstance(sc, dict) else 0
    detail_count = 0
    if isinstance(di, list):
        for group in di:
            images = group.get("images") if isinstance(group, dict) else None
            if isinstance(images, list):
                detail_count += len(images)
    return {
        "fields_present": sorted(values),
        "title": (values.get("productTitle") or {}).get("value") if isinstance(values.get("productTitle"), dict) else None,
        "price_unit": (values.get("priceUnit") or {}).get("value") if isinstance(values.get("priceUnit"), dict) else None,
        "sale_type": (values.get("saleType") or {}).get("value") if isinstance(values.get("saleType"), dict) else None,
        "sc_price": (values.get("scPrice") or {}).get("value") if isinstance(values.get("scPrice"), dict) else None,
        "main_images": main_count,
        "detail_images": detail_count,
        "values": values,
    }
