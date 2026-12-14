"""Local deterministic listing-media tools backed by YoTro's MIT renderer.

No network calls and no model calls happen here.  Specs are validated with the
strict Pydantic contract first; referenced photos are confined to the calling
Listing's tenant-owned roots before any output directory is created.

For Chinese specs, callers can opt into a locally installed CJK font via
``cjk=True`` or auto-detection.  The repository ships only Inter (OFL); no CJK
font binary is redistributed.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .rendering import Assets, DetailSpec, prepare_main_images, render_spec
from .rendering import fonts as render_fonts

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")


class MediaError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _validation_message(error: Exception) -> str:
    errors = getattr(error, "errors", lambda: [])()
    rows = []
    for row in errors[:8]:
        location = ".".join(str(part) for part in row.get("loc", ()))
        rows.append(f"{location}: {row.get('msg', 'invalid')}")
    return "; ".join(rows) or str(error)[:800]


def validate_detail_spec(spec: dict[str, Any]) -> DetailSpec:
    if not isinstance(spec, dict):
        raise MediaError("invalid_detail_spec", "detail spec must be a JSON object")
    try:
        return DetailSpec.model_validate(spec)
    except Exception as error:
        if error.__class__.__name__ == "ValidationError":
            raise MediaError("invalid_detail_spec", _validation_message(error)) from None
        raise


def validate_assets(assets: dict[str, Any]) -> Assets:
    if not isinstance(assets, dict):
        raise MediaError("invalid_assets", "assets must be an object with hero/side/scenes")
    try:
        return Assets.model_validate(assets)
    except Exception as error:
        if error.__class__.__name__ == "ValidationError":
            raise MediaError("invalid_assets", _validation_message(error)) from None
        raise


def _text_chars(spec: DetailSpec) -> list[str]:
    """Every customer-visible character in a spec (for CJK/glyph checks)."""
    raw = json.dumps(spec.model_dump(exclude_none=True), ensure_ascii=False)
    return list(raw)


def _cjk_font_pair() -> tuple[Path, Path]:
    regular = os.environ.get("ALIBABA_CJK_FONT") or os.environ.get("DETAIL_CJK_FONT")
    bold = os.environ.get("ALIBABA_CJK_FONT_BOLD") or os.environ.get("DETAIL_CJK_FONT_BOLD")
    if not regular and os.name == "nt":
        candidate = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "msyh.ttc"
        if candidate.is_file():
            regular = str(candidate)
            bold = str(candidate.with_name("msyhbd.ttc")) if candidate.with_name("msyhbd.ttc").is_file() else regular
    if not regular or not Path(regular).is_file():
        raise MediaError(
            "cjk_font_missing",
            "Chinese text needs a local CJK-capable font. Set ALIBABA_CJK_FONT (and optionally "
            "ALIBABA_CJK_FONT_BOLD) to a licensed TTF/TTC, e.g. Noto Sans CJK SC or Microsoft YaHei.",
        )
    if not bold or not Path(bold).is_file():
        bold = regular
    return Path(regular), Path(bold)


def _cmap_for(font_path: Path) -> dict[int, str]:
    try:
        from fontTools.ttLib import TTCollection, TTFont
    except Exception as error:
        raise MediaError("fonttools_missing", "fontTools is required for CJK glyph coverage checks") from error
    if font_path.suffix.lower() == ".ttc":
        collection = TTCollection(str(font_path))
        if not collection.fonts:
            raise MediaError("cjk_font_unreadable", f"no faces found in {font_path.name}")
        return collection.fonts[0].getBestCmap() or {}
    font = TTFont(str(font_path), fontNumber=0)
    return font.getBestCmap() or {}


def missing_glyphs(spec: DetailSpec, font_path: Path) -> list[str]:
    """Characters with Unicode letter/number categories absent from the font."""
    cmap = _cmap_for(font_path)
    missing = set()
    for char in _text_chars(spec):
        if ord(char) < 32 or char.isspace() or char in '"{}[]:,._-/\\\'|()<>':
            continue
        # The serialized JSON includes ASCII field names and syntax; only test
        # text-bearing characters (letters and numbers in any script).
        if unicodedata.category(char)[0] not in ("L", "N"):
            continue
        if ord(char) not in cmap:
            missing.add(char)
    return sorted(missing)


@contextmanager
def _cjk_font_context(regular: Path, bold: Path):
    keys = ("DETAIL_CJK_FONT", "DETAIL_CJK_FONT_BOLD")
    previous = {key: os.environ.get(key) for key in keys}
    os.environ["DETAIL_CJK_FONT"] = str(regular)
    os.environ["DETAIL_CJK_FONT_BOLD"] = str(bold)
    render_fonts.clear_font_cache()
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        render_fonts.clear_font_cache()


def describe_images(paths: list[Path]) -> list[dict[str, Any]]:
    from PIL import Image, UnidentifiedImageError
    rows = []
    for path in paths:
        try:
            with Image.open(path) as image:
                width, height = image.size
                fmt = image.format or path.suffix.lstrip(".").upper()
        except (OSError, UnidentifiedImageError) as error:
            raise MediaError("rendered_image_unreadable", f"{path.name}: {type(error).__name__}") from error
        rows.append({"file": path.name, "path": str(path), "width": width, "height": height,
                     "bytes": path.stat().st_size, "format": fmt})
    return rows


def render_detail(spec: dict[str, Any], out_dir: Path, *, base_dir: Path,
                  allowed_roots: list[Path], cjk: Any = "auto") -> dict[str, Any]:
    """Validate + render all detail pages into ``out_dir`` as JPEG files."""
    model = validate_detail_spec(spec)
    visible = "".join(_text_chars(model))
    needs_cjk = bool(_CJK_RE.search(visible))
    used_font = None
    if cjk is False:
        pass  # explicit opt-out; missing CJK glyphs are the caller's choice
    elif needs_cjk or cjk is True:
        regular, bold = _cjk_font_pair()
        missing = missing_glyphs(model, regular)
        if missing:
            raise MediaError("font_missing_glyph", "local CJK font lacks glyphs for: " + " ".join(missing[:40]))
        used_font = str(regular)
    with (_cjk_font_context(*_cjk_font_pair()) if used_font else _null_context()):
        outputs = render_spec(model, out_dir, base_dir=base_dir, allowed_roots=allowed_roots)
    rows = describe_images(outputs)
    return {
        "output_dir": str(out_dir), "images": rows, "page_count": len(rows),
        "cjk_font": used_font, "cjk_text_detected": needs_cjk,
        "total_bytes": sum(row["bytes"] for row in rows),
    }


def prepare_main(assets: dict[str, Any], out_dir: Path, *, base_dir: Path,
                 allowed_roots: list[Path]) -> dict[str, Any]:
    """Build deterministic 1000x1000/ratio main images from local product photos."""
    model = validate_assets(assets)
    outputs = prepare_main_images(model, out_dir, base_dir=base_dir, allowed_roots=allowed_roots)
    rows = describe_images(outputs)
    return {"output_dir": str(out_dir), "images": rows, "image_count": len(rows),
            "total_bytes": sum(row["bytes"] for row in rows)}


@contextmanager
def _null_context():
    yield
