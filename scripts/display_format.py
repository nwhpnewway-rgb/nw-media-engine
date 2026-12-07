#!/usr/bin/env python3
"""Shared Broadcast v3.1 display formatting and single-line typography helpers.

Provides one canonical implementation imported by both `scripts/reel_v2.py`
(HyperFrames HTML builder) and `scripts/vm_render_reel.py` (0%-browser Pillow
renderer) so USD formatting, compact chart/table labels, monotonic cue
extraction, and single-line sizing hints stay 100% consistent.

IMPORTANT: Formatting helpers in this module MUST ONLY be applied to visual
display fields (`display`, `rate`, `price`, `value`, `route`, `note`, etc.),
NEVER to `parts[*].tts`, which must remain pure Vietnamese spoken words for
`vn_tts_guard.py` and VieNeu-TTS.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from typing import Any

_STOP_WORDS = {
    "tai", "va", "cua", "cho", "voi", "trong", "theo", "moi", "tu", "den", "cac", "nhung",
    "ngay", "nam", "thang", "gia", "bao", "dong", "trieu", "nghin", "ngan", "phan", "bon",
    "mua", "vu", "luu", "y", "can", "lam", "gi", "xem", "nhanh",
}

_USD_RANGE_RE = re.compile(
    r"(?<![\w$])(?P<sign>[~≈]?)(?:(?:US\$|\$)\s*)?(?P<n1>\d+(?:[.,]\d+)*)"
    r"(?P<dash>\s*[–—]\s*|-)(?:(?:US\$|\$)\s*)?(?P<n2>\d+(?:[.,]\d+)*)"
    r"\s*(?:USD|US\$)(?![A-Za-zÀ-ỹ0-9])"
)

_USD_SUFFIX_RE = re.compile(
    r"(?<![\w$])(?P<sign>[+\-~≈]?)(?:(?:US\$|\$)\s*)?(?P<num>\d+(?:[.,]\d+)*)"
    r"\s*(?:USD|US\$)(?![A-Za-zÀ-ỹ0-9])"
)

_USD_PREFIX_RE = re.compile(
    r"(?<![\w])(?P<sign>[+\-~≈]?)(?:US\$|\$)\s*(?P<num>\d+(?:[.,]\d+)*)"
    r"(?P<scale>[KMBkmb]?)(?![A-Za-zÀ-ỹ0-9])"
)

_USD_WORD_PREFIX_RE = re.compile(
    r"(?<![\w/])(?P<sign>[+\-~≈]?)\bUSD\s+(?P<num>\d+(?:[.,]\d+)*)"
    r"(?![A-Za-zÀ-ỹ0-9])"
    r"(?!\s*(?:ft\b|m\b|km\b|kg\b|tấn\b|triệu\b|tỷ\b|ngàn\b|nghìn\b|%|/[A-Za-z0-9]))"
)

_TP_HCM_RE = re.compile(
    r"\b(?:thành\s+phố|tp\.?)\s*hồ\s+chí\s+minh\b|\btp\.?\s*hcm\b",
    re.IGNORECASE,
)

_SLIDE_TEXT_KEYS = (
    "kicker", "headline", "highlight", "sub", "table_title", "chart_title",
    "unit", "publisher", "article_title", "quote", "impact", "verdict",
    "tagline", "note", "left_title", "right_title", "left_tag", "right_tag",
    "roi_pct", "savings_label", "container_type", "incoterm", "hud_code",
    "alert_level", "speaker", "org", "bg_caption",
)

_SLIDE_ARRAY_TEXT_KEYS: dict[str, tuple[str, ...]] = {
    "chips": ("name", "label"),
    "bullets": ("text", "note"),
    "rows": ("name", "note", "brand", "price", "label"),
    "bars": ("route", "name", "note", "rate", "value", "label"),
    "stats": ("label", "note", "value", "unit", "delta"),
    "steps": ("title", "note"),
    "events": ("time", "title", "note"),
    "left_items": ("text", "note"),
    "right_items": ("text", "note"),
    "specs": ("label", "name", "text", "value", "price", "note"),
    "stages": ("code", "title", "owner", "note"),
    "nodes": ("code", "title", "lane", "status", "note"),
    "lanes": ("code", "title", "lane", "status", "note"),
    "metrics": ("label", "name", "before", "after", "value", "delta", "note"),
    "checks": ("text", "title", "status", "note"),
    "items": ("text", "title", "status", "note"),
}


def _format_usd_num(raw_num: str) -> str:
    """Normalize a numeric token into international comma-thousands / dot-decimal."""
    s = raw_num.strip()
    if not s:
        return s
    has_dot = "." in s
    has_comma = "," in s

    if has_dot and has_comma:
        last_dot = s.rfind(".")
        last_comma = s.rfind(",")
        if last_comma > last_dot:
            int_raw, frac = s[:last_comma].replace(".", ""), s[last_comma + 1:]
        else:
            int_raw, frac = s[:last_dot].replace(",", ""), s[last_dot + 1:]
        if int_raw.isdigit() and frac.isdigit():
            return f"{int(int_raw):,}.{frac}"
        return s

    if has_dot:
        parts = s.split(".")
        if len(parts) > 2 and parts[0].isdigit() and all(len(p) == 3 and p.isdigit() for p in parts[1:]):
            return f"{int(''.join(parts)):,}"
        if (
            len(parts) == 2
            and len(parts[1]) == 3
            and 1 <= len(parts[0]) <= 3
            and parts[0] != "0"
            and parts[0].isdigit()
            and parts[1].isdigit()
        ):
            return f"{int(parts[0] + parts[1]):,}"
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            return f"{int(parts[0]):,}.{parts[1]}"
        return s

    if has_comma:
        parts = s.split(",")
        if len(parts) > 2 and parts[0].isdigit() and all(len(p) == 3 and p.isdigit() for p in parts[1:]):
            return f"{int(''.join(parts)):,}"
        if (
            len(parts) == 2
            and len(parts[1]) == 3
            and 1 <= len(parts[0]) <= 3
            and parts[0] != "0"
            and parts[0].isdigit()
            and parts[1].isdigit()
        ):
            return f"{int(parts[0] + parts[1]):,}"
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            return f"{int(parts[0]):,}.{parts[1]}"
        return s

    if s.isdigit():
        return f"{int(s):,}"
    return s


def format_usd_display(text: Any) -> str:
    """Format explicit USD values with international leading `$` and comma thousands.

    Examples:
      "2.480 USD" -> "$2,480"
      "2,150 USD" -> "$2,150"
      "420 USD" -> "$420"
      "$2.480" -> "$2,480"
      "2.480,50 USD" -> "$2,480.50"
      "2,480.50 USD" -> "$2,480.50"
      "giữ ở 420 USD." -> "giữ ở $420."
      "quanh 2.480 USD mỗi container." -> "quanh $2,480 mỗi container."

    Leaves non-USD numbers ("2,4 triệu", "-18,5% chi phí", "+2,7%", "2,3 ngày")
    and unit/chart labels ("Cước tham chiếu (USD / 40ft)", "USD / container")
    untouched.
    """
    if text is None:
        return ""
    s = str(text)
    if not s or ("USD" not in s and "US$" not in s and "$" not in s):
        return s

    s = _USD_RANGE_RE.sub(
        lambda m: f"{m.group('sign')}${_format_usd_num(m.group('n1'))}{m.group('dash')}${_format_usd_num(m.group('n2'))}",
        s,
    )
    s = _USD_SUFFIX_RE.sub(
        lambda m: f"{m.group('sign')}${_format_usd_num(m.group('num'))}",
        s,
    )
    s = _USD_PREFIX_RE.sub(
        lambda m: f"{m.group('sign')}${_format_usd_num(m.group('num'))}{m.group('scale')}",
        s,
    )
    s = _USD_WORD_PREFIX_RE.sub(
        lambda m: f"{m.group('sign')}${_format_usd_num(m.group('num'))}",
        s,
    )
    return s


def compact_display_label(text: Any) -> str:
    """Compact long Vietnamese hub names for tight single-line chart/table labels.

    Applied ONLY to visual chart/table labels (never `tts`):
      - "TP. Hồ Chí Minh" / "Thành phố Hồ Chí Minh" -> "TP. HCM"
      - "->" -> " → "
      - Applies `format_usd_display(...)`
    """
    if text is None:
        return ""
    s = str(text).strip()
    if not s:
        return ""
    s = _TP_HCM_RE.sub("TP. HCM", s)
    s = re.sub(r"\s*->\s*", " → ", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return format_usd_display(s)


def estimate_single_line_px(
    text: Any,
    max_px: int,
    min_px: int,
    max_width_px: int,
    char_ratio: float = 0.56,
    uppercase: bool = False,
) -> int:
    """Estimate initial single-line font size in px, clamped to [min_px, max_px]."""
    raw = str(text or "").strip()
    if not raw or max_width_px <= 0:
        return max_px
    sample = raw.upper() if uppercase else raw
    eff_chars = 0.0
    for ch in sample:
        if ch in " \t.,:;'|!il1":
            eff_chars += 0.55
        elif ch in "WMĐ→—–":
            eff_chars += 1.15
        elif ch.isupper():
            eff_chars += 1.10
        else:
            eff_chars += 1.0
    est_at_max = max(1.0, eff_chars * char_ratio * max_px)
    if est_at_max <= max_width_px:
        return max_px
    scaled = int(max_px * (max_width_px / est_at_max) * 0.96)
    return max(min_px, min(max_px, scaled))


def norm_vi(text: Any) -> str:
    """Normalize Vietnamese text into lowercase ASCII tokens for cue matching."""
    s = unicodedata.normalize("NFD", str(text or ""))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.replace("đ", "d").replace("Đ", "d").lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def make_cue(explicit_cue: str | None, *fallbacks: Any) -> str:
    """Build pipe-separated normalized cues for monotonic single-pass highlighting."""
    if explicit_cue:
        toks = [norm_vi(x) for x in str(explicit_cue).split("|")]
        return "|".join(t for t in toks if t)
    raw = " ".join(str(f or "") for f in fallbacks if f)
    cleaned = norm_vi(raw)
    toks = [w for w in cleaned.split() if len(w) >= 2 and w not in _STOP_WORDS]
    cues: list[str] = []
    if cleaned and len(cleaned) <= 28:
        cues.append(cleaned)
    for i in range(min(len(toks), 4)):
        if i + 1 < len(toks):
            cues.append(f"{toks[i]} {toks[i + 1]}")
        if len(toks[i]) >= 3:
            cues.append(toks[i])
    seen: list[str] = []
    for c in cues:
        if c not in seen:
            seen.append(c)
    return "|".join(seen[:6])


def _normalize_slide_display(slide: dict[str, Any]) -> None:
    typ = str(slide.get("type") or "")
    for key in _SLIDE_TEXT_KEYS:
        if isinstance(slide.get(key), str):
            slide[key] = format_usd_display(slide[key])

    badge = slide.get("badge")
    if isinstance(badge, dict):
        for bk in ("label", "value"):
            if isinstance(badge.get(bk), str):
                badge[bk] = format_usd_display(badge[bk])

    dims = slide.get("dims")
    if isinstance(dims, dict):
        for dk in ("length", "height", "width"):
            if isinstance(dims.get(dk), str):
                dims[dk] = format_usd_display(dims[dk])

    for arr_key, fields in _SLIDE_ARRAY_TEXT_KEYS.items():
        arr = slide.get(arr_key)
        if not isinstance(arr, list):
            continue
        for item in arr:
            if not isinstance(item, dict):
                continue
            for fk in fields:
                if isinstance(item.get(fk), str):
                    item[fk] = format_usd_display(item[fk])
            if arr_key == "bars" and typ in ("freight_chart", "bar_ranking"):
                for rk in ("route", "name"):
                    if isinstance(item.get(rk), str):
                        item[rk] = compact_display_label(item[rk])
            elif arr_key == "rows" and typ == "price_table":
                if isinstance(item.get("name"), str):
                    item["name"] = compact_display_label(item["name"])

    parts = slide.get("parts")
    if isinstance(parts, list):
        for part in parts:
            if isinstance(part, dict) and isinstance(part.get("display"), str):
                part["display"] = format_usd_display(part["display"])


def normalize_spec_display(
    spec: dict[str, Any],
    timings: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Return deep copies `(spec_out, timings_out)` with normalized visual display fields.

    Applies `format_usd_display` across visual display fields and
    `compact_display_label` to chart/table row primary labels, while keeping
    `parts[*].tts`, URLs, cues, and metadata untouched.
    """
    spec_out = copy.deepcopy(spec)
    for top_key in ("title", "source_note"):
        if isinstance(spec_out.get(top_key), str):
            spec_out[top_key] = format_usd_display(spec_out[top_key])

    for sl in spec_out.get("slides") or []:
        if isinstance(sl, dict):
            _normalize_slide_display(sl)

    if timings is None:
        return spec_out, None

    timings_out = copy.deepcopy(timings)
    for sl_t in timings_out.get("slides") or []:
        if not isinstance(sl_t, dict):
            continue
        for part_t in sl_t.get("parts") or []:
            if isinstance(part_t, dict) and isinstance(part_t.get("display"), str):
                part_t["display"] = format_usd_display(part_t["display"])
    return spec_out, timings_out
