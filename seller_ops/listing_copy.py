"""AI copywriters for seller listings, backed by any OpenAI-compatible chat API.

Provider configuration is read only from environment variables and is never
written to disk or returned:
  ALIBABA_COPY_API_BASE   e.g. https://api.deepseek.com/v1
  ALIBABA_COPY_API_KEY    bearer key; without it generation is disabled
  ALIBABA_COPY_MODEL      default deepseek-chat
  ALIBABA_COPY_TOKEN_BUDGET  optional soft total-token budget for the local log
  ALIBABA_COPY_MAX_TOKENS    optional response cap (default 8000)

The prompt wording is adapted from YoTro/alibaba-seller-mcp's MIT code.  We do
not import Anthropic: DeepSeek, OpenAI, Qwen and other chat-completions services
work through the same small HTTP boundary.  Generated text is a draft for human
review; only facts supplied in the input are allowed.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any

from .icbu_text import enforce_length, normalize_title, validate_title
from .listing_copy_prompts import (
    DETAIL_SPEC_SYSTEM,
    PRODUCT_DETAIL_SYSTEM,
    PRODUCT_DETAIL_VERSIONS,
)
from .rendering.spec import PagesOnly


class CopyError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


ENV_NAMES = ["ALIBABA_COPY_API_BASE", "ALIBABA_COPY_API_KEY", "ALIBABA_COPY_MODEL"]
DEFAULT_DETAIL_VERSION = "lite"


def provider_status() -> dict[str, Any]:
    base = os.environ.get("ALIBABA_COPY_API_BASE", "https://api.deepseek.com/v1").rstrip("/")
    model = os.environ.get("ALIBABA_COPY_MODEL", "deepseek-chat")
    configured = bool(os.environ.get("ALIBABA_COPY_API_KEY")) and bool(base)
    return {
        "configured": configured,
        "provider": "openai-compatible chat completions",
        "base_url": base,
        "model": model,
        "api_key_present": bool(os.environ.get("ALIBABA_COPY_API_KEY")),
        "required_env": ENV_NAMES,
        "budget_env": "ALIBABA_COPY_TOKEN_BUDGET",
    }


def extract_json(text: str) -> dict[str, Any] | None:
    """Tolerate fences/prose around the model's JSON object."""
    candidate = text.strip()
    if "```" in candidate:
        for part in candidate.split("```"):
            part = part.strip()
            if part.lower().startswith("json"):
                candidate = part[4:].strip()
                break
            if part.startswith("{"):
                candidate = part
                break
    start, end = candidate.find("{"), candidate.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None
    try:
        value = json.loads(candidate[start:end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _chat(system: str, user: str, *, max_tokens: int = 8000, retry_note: str = "") -> tuple[str, dict[str, int]]:
    status = provider_status()
    if not status["configured"]:
        raise CopyError(
            "ai_not_configured",
            "Set ALIBABA_COPY_API_KEY and ALIBABA_COPY_API_BASE (optional ALIBABA_COPY_MODEL) in the environment before generating copy.",
        )
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    payload = {
        "model": status["model"],
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    request = urllib.request.Request(
        status["base_url"] + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + os.environ.get("ALIBABA_COPY_API_KEY", ""),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "alibaba-seller-ops/copy-generator",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = error.read().decode("utf-8", "replace")
            parsed = json.loads(detail)
            detail = str(parsed.get("error", {}).get("message") or parsed.get("message") or detail)
        except Exception:
            pass
        raise CopyError("ai_api_error", f"copy API returned HTTP {error.code}: {detail[:300]}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise CopyError("ai_unavailable", f"copy API request failed: {type(error).__name__}") from error
    try:
        body = json.loads(raw.decode("utf-8"))
        choices = body.get("choices") or []
        text = (choices[0].get("message") or {}).get("content") if choices else None
        usage = body.get("usage") or {}
        if not isinstance(text, str) or not text.strip():
            raise CopyError("ai_empty_response", "copy API returned no message content")
        return text.strip(), {
            "input_tokens": int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("completion_tokens") or usage.get("output_tokens") or 0),
        }
    except CopyError:
        raise
    except Exception as error:
        raise CopyError("ai_bad_response", f"copy API returned an unexpected response: {type(error).__name__}") from error


def _facts_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2)[:12000]


def _clip(value: Any, limit: int) -> tuple[str, bool]:
    text = str(value or "").strip()
    return (text[:limit], len(text) > limit)


def _validate_product_content(data: dict[str, Any], version: str, detail_image_count: int,
                              brands: list[str] | None) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    content: dict[str, Any] = {}
    if not isinstance(data.get("title"), str) or not data["title"].strip():
        raise CopyError("ai_invalid_content", "generated copy is missing a title")
    title = normalize_title(data["title"], brands=brands)
    title = enforce_length(title)
    title_problems = validate_title(title)
    if title_problems:
        warnings.extend(title_problems)
    content["title"] = title
    for key, limit in (("highlights", 2000), ("company_intro", 2000)):
        if isinstance(data.get(key), str):
            text, clipped = _clip(data[key], limit)
            if clipped:
                warnings.append(f"{key} was truncated to {limit} characters")
            content[key] = text
    raw_modules = data.get("modules") or []
    modules = []
    if isinstance(raw_modules, list):
        for raw in raw_modules:
            if not isinstance(raw, dict):
                continue
            kind = raw.get("type")
            if kind == "text" and isinstance(raw.get("text"), str) and raw["text"].strip():
                text, clipped = _clip(raw["text"], 2000)
                if clipped:
                    warnings.append("a text module was truncated to 2000 characters")
                modules.append({**{k: raw[k] for k in ("section",) if k in raw}, "type": "text", "text": text})
            elif kind == "image":
                try:
                    slot = int(raw.get("image_slot"))
                except (TypeError, ValueError):
                    continue
                if slot < 0 or slot >= detail_image_count:
                    warnings.append(f"image_slot {slot} is outside the {detail_image_count} available detail image(s); module dropped")
                    continue
                gallery = str(raw.get("gallery") or "300")
                if gallery not in {"200", "300", "350"}:
                    gallery = "300"
                caption, clipped = _clip(raw.get("caption"), 500)
                if clipped:
                    warnings.append("an image caption was truncated to 500 characters")
                modules.append({"type": "image", **{k: raw[k] for k in ("section",) if k in raw},
                                "gallery": gallery, "image_slot": slot, "caption": caption})
    content["modules"] = modules[:10]
    raw_attrs = data.get("attributes") or []
    attrs = []
    if isinstance(raw_attrs, list):
        for raw in raw_attrs[:30]:
            if not isinstance(raw, dict):
                continue
            name, clipped_name = _clip(raw.get("name"), 30)
            value, clipped_value = _clip(raw.get("value"), 70)
            if clipped_name or clipped_value:
                warnings.append("an attribute was truncated to the 30/70-character limits")
            if name and value:
                attrs.append({"name": name, "value": value})
    content["attributes"] = attrs
    raw_keywords = data.get("keywords") or []
    if isinstance(raw_keywords, list):
        content["keywords"] = [str(k).strip()[:80] for k in raw_keywords[:15] if str(k).strip()]
    raw_faqs = data.get("faqs") or []
    faqs = []
    if isinstance(raw_faqs, list):
        for raw in raw_faqs[:8]:
            if not isinstance(raw, dict):
                continue
            question, clipped_q = _clip(raw.get("question"), 150)
            answer, clipped_a = _clip(raw.get("answer"), 500)
            if clipped_q or clipped_a:
                warnings.append("a FAQ was truncated to the 150/500-character limits")
            if question and answer:
                faqs.append({"question": question, "answer": answer})
    content["faqs"] = faqs
    content["detail_version"] = version
    warnings.append("AI-generated copy: verify every fact against the seller's records before creating a draft or publishing.")
    return content, warnings


def generate_product_detail(payload: dict[str, Any], *, max_tokens: int | None = None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise CopyError("invalid_payload", "payload must be an object")
    name = str(payload.get("product_name") or "").strip()
    if not name:
        raise CopyError("product_name_required", "payload.product_name is required")
    version = str(payload.get("detail_version") or DEFAULT_DETAIL_VERSION)
    if version not in PRODUCT_DETAIL_VERSIONS:
        raise CopyError("invalid_detail_version", "detail_version must be premium, lite or general")
    facts = payload.get("facts") or payload.get("brief") or ""
    features = payload.get("features") or []
    keywords = payload.get("keywords") or []
    detail_image_count = max(0, int(payload.get("detail_image_count") or 0))
    brands = payload.get("brands") or ([payload["brand"]] if payload.get("brand") else None)
    user = (
        f"Product: {name}\nBrand: {payload.get('brand') or '(none)'}\n"
        f"Seller-supplied facts (the only allowed factual basis):\n{_facts_text(facts)}\n"
        f"Key features explicitly supplied: {', '.join(map(str, features)) if features else '(none provided)'}\n"
        f"Target keywords: {', '.join(map(str, keywords)) if keywords else '(none)'}\n"
        f"Target buyers: {payload.get('target_market') or 'global B2B buyers'}\n"
        f"Tone: {payload.get('tone') or 'professional'}\n"
        f"Language: {payload.get('language') or 'English'}\n"
        f"Seller has {detail_image_count} detail image(s) available (image_slot 0..{max(detail_image_count - 1, 0)}).\n"
        f"Detail version to produce: {PRODUCT_DETAIL_VERSIONS[version]}\n"
    )
    if payload.get("extra_instructions"):
        user += f"\nAdditional instructions: {payload['extra_instructions']}\n"
    text, usage = _chat(PRODUCT_DETAIL_SYSTEM, user, max_tokens=max_tokens or int(os.environ.get("ALIBABA_COPY_MAX_TOKENS", "8000")))
    data = extract_json(text)
    if data is None:
        raise CopyError("ai_invalid_json", "model response did not contain a JSON object; no copy was accepted")
    content, warnings = _validate_product_content(data, version, detail_image_count, brands)
    return {"kind": "product_detail", "model": provider_status()["model"],
            "content": content, "warnings": warnings, "usage": usage, "review_required": True}


def generate_detail_spec(payload: dict[str, Any], *, max_tokens: int | None = None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise CopyError("invalid_payload", "payload must be an object")
    name = str(payload.get("product_name") or "").strip()
    if not name:
        raise CopyError("product_name_required", "payload.product_name is required")
    facts = payload.get("facts") or payload.get("brief") or ""
    features = payload.get("features") or []
    scene_captions = payload.get("scene_captions") or []
    user = (
        f"Brand: {payload.get('brand') or '(none — do not print a brand)'}\nProduct: {name}\n"
        f"Model: {payload.get('model') or '(none)'}\n"
        f"Seller-supplied facts (the only allowed factual basis):\n{_facts_text(facts)}\n"
        f"Key features explicitly supplied: {', '.join(map(str, features)) if features else '(none provided)'}\n"
        f"OEM/ODM offer: {payload.get('oem_odm') or '(not offered — omit the oem_odm page)'}\n"
        f"Photos available: hero render yes; side render {'yes' if payload.get('has_side_render', True) else 'no'}; "
        f"scene photos: {', '.join(map(str, scene_captions)) if scene_captions else 'none (omit the scenes page)'}\n"
        f"Language: {payload.get('language') or 'English'}\n"
    )
    if payload.get("extra_instructions"):
        user += f"Additional instructions: {payload['extra_instructions']}\n"
    usage = {"input_tokens": 0, "output_tokens": 0}
    last_error = ""
    text = ""
    for attempt in range(2):
        text, reported = _chat(DETAIL_SPEC_SYSTEM, user, max_tokens=max_tokens or int(os.environ.get("ALIBABA_COPY_MAX_TOKENS", "8000")))
        usage["input_tokens"] += reported["input_tokens"]
        usage["output_tokens"] += reported["output_tokens"]
        data = extract_json(text)
        try:
            if data is None:
                raise ValueError("no JSON object in model response")
            pages = PagesOnly.model_validate(data)
            return {"kind": "detail_spec", "model": provider_status()["model"],
                    "pages": [page.model_dump(exclude_none=True) for page in pages.pages],
                    "usage": usage, "attempts": attempt + 1, "review_required": True,
                    "warnings": ["AI-generated detail spec: verify every factual statement and image slot before rendering or publishing."]}
        except Exception as error:
            last_error = str(error)
            if attempt == 0:
                user = user + "\n\nYour previous JSON was rejected by the strict spec validator:\n" + last_error[:3000] + "\nReturn only the corrected JSON object."
    raise CopyError("ai_invalid_detail_spec", "detail spec still invalid after one retry: " + last_error[:800])
