#!/usr/bin/env python3
"""Pure VM Muse 0%-Browser Broadcast Renderer (Pillow + FFmpeg, chunked per slide).

Replaces headless-browser rendering on low-RAM Muse VMs (< 400 MiB RSS target):
- Supports all 8 template pillars (`TPL_01_NEWS_INSIGHT` through `TPL_08_FIELD_OPS_CAPABILITY`)
- Supports all 17 slide types (`hero`, `press_cutout`, `price_table`, `freight_chart`,
  `bar_ranking`, `versus`, `timeline`, `quote_alert`, `container_2d_spec`,
  `incoterm_flow_2d`, `customs_flow_schema`, `roi_comparison_2d`, `hud_field_checklist`,
  `stats`, `bullets`, `steps`, `cta`) and all 4 sub-themes (`market_orange`,
  `breaking_red`, `macro_gold`, `emerald_growth`)
- Enforces `vn_tts_guard.py` and fail-closed `broll_registry.py` (`MAX_USES=1`)
- Broadcast v3.1 monotonic single-pass zero-bounce highlight + word-synced karaoke
- Chunked per-slide FFmpeg encoding, EBU R128 sidechain BGM mix (-14.0 LUFS),
  4-panel QA grid (`_qa_grid.png`), end-frame thumbnail (`_thumb.jpg`), `scripts/qa.py`,
  post-QA registry recording, manifest output, and Drive upload hook (0% VPS storage).
"""
from __future__ import annotations

import argparse
import base64
import gc
import gzip
import hashlib
import json
import math
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import broll_registry  # noqa: E402
from display_format import (  # noqa: E402
    compact_display_label,
    format_usd_display,
    make_cue,
    norm_vi,
    normalize_spec_display,
)
import mix_broadcast_audio  # noqa: E402
import opsec_guard  # noqa: E402
import vn_tts_guard  # noqa: E402

WIDTH = 1080
HEIGHT = 1920
FPS = 30
TARGET_LUFS = -14.0
USER_AGENT = "NEWWAY-VM-Renderer/3.1"

TEMPLATE_PILLARS: dict[str, dict[str, str]] = {
    "TPL_01_NEWS_INSIGHT": {"mode": "video_broll", "theme": "market_orange", "bgm": "news_cnn"},
    "TPL_02_FERTILISER_NEWS": {"mode": "video_broll", "theme": "emerald_growth", "bgm": "market_pulse"},
    "TPL_03_LOGISTICS_INSIGHT": {"mode": "video_broll", "theme": "market_orange", "bgm": "news_cnn"},
    "TPL_04_LOGISTICS_KNOWLEDGE_2D": {"mode": "blueprint_2d", "theme": "market_orange", "bgm": "news_cnn"},
    "TPL_05_TRADE_KNOWLEDGE_2D": {"mode": "blueprint_2d", "theme": "macro_gold", "bgm": "news_cnn"},
    "TPL_06_CUSTOMS_LEGAL_2D": {"mode": "blueprint_2d", "theme": "breaking_red", "bgm": "breaking_news"},
    "TPL_07_CASE_STUDY_ROI_2D": {"mode": "blueprint_2d", "theme": "emerald_growth", "bgm": "market_pulse"},
    "TPL_08_FIELD_OPS_CAPABILITY": {"mode": "blueprint_2d", "theme": "market_orange", "bgm": "news_cnn"},
}

SLIDE_TYPES = (
    "hero",
    "press_cutout",
    "price_table",
    "freight_chart",
    "bar_ranking",
    "versus",
    "timeline",
    "quote_alert",
    "container_2d_spec",
    "incoterm_flow_2d",
    "customs_flow_schema",
    "roi_comparison_2d",
    "hud_field_checklist",
    "stats",
    "bullets",
    "steps",
    "cta",
)

THEMES: dict[str, dict[str, Any]] = {
    "market_orange": {
        "accent": (255, 107, 26),
        "accent_bright": (255, 140, 66),
        "amber": (251, 191, 36),
        "emerald": (16, 185, 129),
        "emerald_bright": (52, 211, 153),
        "sky": (56, 189, 248),
        "rose": (251, 113, 133),
        "ink": (248, 250, 252),
        "ink_dim": (203, 213, 225),
        "ink_mute": (148, 163, 184),
        "card": (7, 18, 30, 216),
        "card_strong": (5, 13, 23, 240),
        "line": (148, 163, 184, 68),
        "glow": (255, 107, 26, 70),
        "pill_bg": (255, 107, 26, 56),
        "pill_border": (255, 107, 26, 160),
        "kicker_ink": (255, 216, 190),
        "pulse": (255, 140, 66),
    },
    "breaking_red": {
        "accent": (255, 46, 76),
        "accent_bright": (255, 99, 125),
        "amber": (251, 191, 36),
        "emerald": (16, 185, 129),
        "emerald_bright": (52, 211, 153),
        "sky": (56, 189, 248),
        "rose": (255, 99, 125),
        "ink": (248, 250, 252),
        "ink_dim": (203, 213, 225),
        "ink_mute": (148, 163, 184),
        "card": (12, 16, 28, 222),
        "card_strong": (8, 12, 22, 242),
        "line": (148, 163, 184, 68),
        "glow": (255, 46, 76, 78),
        "pill_bg": (255, 46, 76, 58),
        "pill_border": (255, 99, 125, 178),
        "kicker_ink": (254, 205, 211),
        "pulse": (255, 99, 125),
    },
    "macro_gold": {
        "accent": (245, 158, 11),
        "accent_bright": (251, 191, 36),
        "amber": (253, 224, 71),
        "emerald": (16, 185, 129),
        "emerald_bright": (52, 211, 153),
        "sky": (56, 189, 248),
        "rose": (251, 113, 133),
        "ink": (248, 250, 252),
        "ink_dim": (203, 213, 225),
        "ink_mute": (148, 163, 184),
        "card": (10, 18, 30, 220),
        "card_strong": (7, 13, 24, 242),
        "line": (148, 163, 184, 68),
        "glow": (245, 158, 11, 74),
        "pill_bg": (245, 158, 11, 58),
        "pill_border": (251, 191, 36, 178),
        "kicker_ink": (254, 240, 138),
        "pulse": (251, 191, 36),
    },
    "emerald_growth": {
        "accent": (16, 185, 129),
        "accent_bright": (52, 211, 153),
        "amber": (56, 189, 248),
        "emerald": (16, 185, 129),
        "emerald_bright": (52, 211, 153),
        "sky": (56, 189, 248),
        "rose": (251, 113, 133),
        "ink": (248, 250, 252),
        "ink_dim": (203, 213, 225),
        "ink_mute": (148, 163, 184),
        "card": (6, 20, 26, 220),
        "card_strong": (4, 15, 21, 242),
        "line": (148, 163, 184, 68),
        "glow": (16, 185, 129, 74),
        "pill_bg": (16, 185, 129, 58),
        "pill_border": (52, 211, 153, 178),
        "kicker_ink": (167, 243, 208),
        "pulse": (52, 211, 153),
    },
}

_SAFE_EMOJI_MAP = {
    "✓": "[OK]",
    "✔": "[OK]",
    "☑": "[OK]",
    "✗": "[X]",
    "✘": "[X]",
    "📦": "[SP]",
    "📰": "[TIN]",
    "🎥": "[LIVE]",
    "⏱": "▸",
    "💡": "⚡",
    "🛡": "▸",
    "🚢": "▸",
    "🚛": "▸",
    "📊": "▸",
    "🔥": "⚡",
}

_SUPPORTED_MONO_SYMBOLS = set("▲▼→•▸⚡⚠≡↗+-")


def configure_tmp_dir(tmp_dir: str | Path | None = None) -> Path:
    """Resolve and configure TMPDIR outside system tmpfs."""
    raw = str(tmp_dir) if tmp_dir else os.environ.get("TMPDIR", "").strip()
    path = (Path(raw) if raw else Path.home() / ".cache" / "nw_media" / "tmp").expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(path)
    os.environ["TEMP"] = str(path)
    os.environ["TMP"] = str(path)
    tempfile.tempdir = str(path)
    return path


def get_peak_rss_mib() -> float:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return round(rss / (1024.0 * 1024.0), 2)
    return round(rss / 1024.0, 2)


def sanitize_text_for_font(text: Any) -> str:
    """Replace unsupported color emojis / missing glyphs with clean ASCII/verified symbols."""
    s = str(text or "")
    for k, v in _SAFE_EMOJI_MAP.items():
        s = s.replace(k, v)
    out_chars: list[str] = []
    for ch in s:
        if ch in _SUPPORTED_MONO_SYMBOLS or ord(ch) < 0x2600:
            out_chars.append(ch)
        elif unicodedata.category(ch) == "So":
            continue
        else:
            out_chars.append(ch)
    return re.sub(r"\s{2,}", " ", "".join(out_chars)).strip()


def unwrap_rich_spec(raw: dict[str, Any]) -> dict[str, Any]:
    """Decode `_tpl_gz_b64` embedded rich spec if present, preserving top-level fields."""
    spec = dict(raw)
    tpl_gz = spec.get("_tpl_gz_b64")
    if isinstance(tpl_gz, str) and len(tpl_gz) >= 20:
        try:
            html = gzip.decompress(base64.b64decode(tpl_gz)).decode("utf-8", errors="ignore")
            m = re.search(r"window\.__RICH_SPEC\s*=\s*(\{.*?\});\s*</script>", html, re.S)
            if m:
                rich = json.loads(m.group(1).replace("<\\/", "</"))
                if isinstance(rich, dict):
                    for k, v in rich.items():
                        if k == "slides" and isinstance(v, list) and v:
                            spec["slides"] = v
                        elif k not in spec or not spec[k]:
                            spec[k] = v
        except Exception:
            pass
    return spec


def resolve_template_pillar(spec: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """Resolve template pillar ID and rendering mode (`video_broll` vs `blueprint_2d`)."""
    tpl_id = str(spec.get("template_id") or spec.get("_template_id") or "TPL_01_NEWS_INSIGHT").strip()
    upper = tpl_id.upper()
    if upper in TEMPLATE_PILLARS:
        return upper, TEMPLATE_PILLARS[upper]
    for pid, meta in TEMPLATE_PILLARS.items():
        if upper.startswith(pid[:6]):
            return pid, meta
    if upper.endswith("_2D") or any(
        tag in upper for tag in ("CUSTOMS", "INCOTERM", "CONTAINER", "ROI", "FIELD_OPS", "KNOWLEDGE", "TRADE")
    ):
        return tpl_id, {"mode": "blueprint_2d", "theme": "market_orange", "bgm": "news_cnn"}
    return tpl_id, {"mode": "video_broll", "theme": "market_orange", "bgm": "news_cnn"}


def detect_theme(spec: dict[str, Any]) -> str:
    """Detect effective Broadcast v3.1 theme from spec or pillar defaults."""
    explicit = str(spec.get("theme") or "auto").strip()
    if explicit in THEMES:
        return explicit
    slides = spec.get("slides") or []
    s0 = slides[0] if slides and isinstance(slides[0], dict) else {}
    blob = (str(spec.get("title") or "") + " " + str(s0.get("kicker") or "") + " " + str(s0.get("headline") or "")).lower()
    if re.search(r"(cảnh báo|khẩn|xung đột|căng thẳng|thuế quan|cấm vận|đứt gãy|khủng hoảng|biển đỏ|tắc nghẽn|phạt|hải quan|vi phạm)", blob):
        return "breaking_red"
    if re.search(r"(tỷ giá|lãi suất|fed|ngân hàng|vàng|dầu|năng lượng|vĩ mô|lạm phát|cpi|tài chính|tín nhiệm|incoterm)", blob):
        return "macro_gold"
    if re.search(r"(tăng trưởng|kỷ lục|xuất siêu|xanh|esg|tối ưu|tiết kiệm|bứt phá|roi|case study|phân bón|nông nghiệp)", blob):
        return "emerald_growth"
    _, pillar = resolve_template_pillar(spec)
    return pillar.get("theme", "market_orange")


def resolve_bgm_path(spec: dict[str, Any], repo_root: Path = REPO_ROOT) -> tuple[str, Path | None]:
    mood = str(spec.get("bgm_mood") or "auto").strip().lower()
    if mood == "none":
        return "none", None
    if mood not in ("news_cnn", "market_pulse", "breaking_news"):
        tpl_id, pillar = resolve_template_pillar(spec)
        theme = detect_theme(spec)
        if "FERTILISER" in tpl_id or "TPL_02" in tpl_id or "TPL_07" in tpl_id:
            mood = "market_pulse"
        elif theme == "breaking_red":
            mood = "breaking_news"
        else:
            mood = pillar.get("bgm", "news_cnn")
    p = repo_root / "assets" / "bgm" / f"{mood}.mp3"
    return (mood, p) if p.is_file() else ("none", None)


# ---------- Monotonic Single-Pass Highlight & Karaoke Logic ----------


def compute_word_timeline(slide_timing: dict[str, Any]) -> list[dict[str, Any]]:
    stream: list[dict[str, Any]] = []
    for pi, part in enumerate(slide_timing.get("parts") or []):
        disp = format_usd_display(part.get("display") or "")
        words = [w for w in disp.split() if w]
        weights = [max(2, len(re.sub(r"[^\w]", "", w)) + 1) for w in words]
        tot = sum(weights) or 1
        st_s = float(part["start_s"])
        sp = max(0.001, float(part["speech_end_s"]) - st_s)
        acc = 0
        for w, wt in zip(words, weights):
            t0 = st_s + (acc / tot) * sp
            acc += wt
            t1 = st_s + (acc / tot) * sp
            for tok in norm_vi(w).split():
                if tok:
                    stream.append({"norm": tok, "start_s": t0, "end_s": t1, "partIdx": pi + 1})
    return stream


def find_phrase_time_after(stream: list[dict[str, Any]], phrase: str, min_time: float) -> float:
    toks = norm_vi(phrase).split()
    if not toks:
        return -1.0
    limit = len(stream) - len(toks) + 1
    for i in range(max(0, limit)):
        if stream[i]["start_s"] < min_time:
            continue
        if all(stream[i + j]["norm"] == toks[j] for j in range(len(toks))):
            return float(stream[i]["start_s"])
    return -1.0


def get_focusable_cues(slide: dict[str, Any]) -> list[str]:
    typ = slide.get("type", "bullets")
    if typ == "hero":
        return [make_cue(c.get("cue"), c.get("name"), c.get("label")) for c in (slide.get("chips") or [])]
    if typ == "press_cutout":
        bullets = slide.get("bullets") or []
        if bullets:
            return [make_cue(b.get("cue"), b.get("text"), b.get("note")) for b in bullets]
        return [make_cue(slide.get("cue"), slide.get("article_title"), slide.get("quote"))]
    if typ == "price_table":
        return [make_cue(r.get("cue"), r.get("name"), r.get("brand"), r.get("note")) for r in (slide.get("rows") or [])]
    if typ in ("freight_chart", "bar_ranking"):
        return [make_cue(b.get("cue"), b.get("route") or b.get("name"), b.get("note")) for b in (slide.get("bars") or [])]
    if typ == "versus":
        return [
            make_cue(slide.get("left_cue"), slide.get("left_title"), slide.get("left_tag")),
            make_cue(slide.get("right_cue"), slide.get("right_title"), slide.get("right_tag")),
        ]
    if typ == "timeline":
        return [make_cue(ev.get("cue"), ev.get("time"), ev.get("title"), ev.get("note")) for ev in (slide.get("events") or [])]
    if typ == "quote_alert":
        return [make_cue(slide.get("cue"), slide.get("org"), slide.get("quote"))]
    if typ == "container_2d_spec":
        items = slide.get("specs") or slide.get("rows") or slide.get("bullets") or []
        return [make_cue(x.get("cue"), x.get("label") or x.get("name") or x.get("text"), x.get("value")) for x in items]
    if typ == "incoterm_flow_2d":
        items = slide.get("stages") or slide.get("steps") or slide.get("nodes") or []
        return [make_cue(x.get("cue"), x.get("code") or x.get("title"), x.get("owner"), x.get("note")) for x in items]
    if typ == "customs_flow_schema":
        items = slide.get("nodes") or slide.get("lanes") or slide.get("steps") or []
        return [make_cue(x.get("cue"), x.get("title") or x.get("lane"), x.get("code"), x.get("note")) for x in items]
    if typ == "roi_comparison_2d":
        items = slide.get("metrics") or slide.get("rows") or slide.get("stats") or []
        return [make_cue(x.get("cue"), x.get("label") or x.get("name"), x.get("after"), x.get("delta")) for x in items]
    if typ == "hud_field_checklist":
        items = slide.get("checks") or slide.get("items") or slide.get("bullets") or []
        return [make_cue(x.get("cue"), x.get("text") or x.get("title"), x.get("status"), x.get("note")) for x in items]
    if typ == "stats":
        return [make_cue(x.get("cue"), x.get("label"), x.get("value"), x.get("note")) for x in (slide.get("stats") or [])]
    if typ == "steps":
        return [make_cue(x.get("cue"), x.get("title"), x.get("note")) for x in (slide.get("steps") or [])]
    if typ == "cta":
        return []
    return [make_cue(b.get("cue"), b.get("text"), b.get("note")) for b in (slide.get("bullets") or [])]


def compute_slide_schedule(slide: dict[str, Any], slide_timing: dict[str, Any]) -> list[float]:
    """Broadcast v3.1 strictly monotonic single-pass schedule [t_0, ..., t_{M-1}]."""
    cues_list = get_focusable_cues(slide)
    m = len(cues_list)
    if m == 0:
        return []
    st = float(slide_timing["start_s"])
    en = float(slide_timing["end_s"])
    if m == 1:
        return [st]

    stream = compute_word_timeline(slide_timing)
    raw: list[float | None] = [None] * m
    raw[0] = st
    cursor = st + 0.25

    cues0 = [c.strip() for c in cues_list[0].split("|") if c.strip()]
    first0 = -1.0
    for cue in cues0:
        h0 = find_phrase_time_after(stream, cue, st)
        if h0 >= 0 and (first0 < 0 or h0 < first0):
            first0 = h0
    if first0 >= 0 and first0 < st + (en - st) * 0.65:
        cursor = first0 + 0.12

    for k in range(1, m):
        cues = [c.strip() for c in cues_list[k].split("|") if c.strip()]
        best_t = -1.0
        for cue in cues:
            hit_t = find_phrase_time_after(stream, cue, cursor)
            if hit_t >= 0 and (best_t < 0 or hit_t < best_t):
                best_t = hit_t
        if best_t >= 0 and best_t < en - 0.30:
            raw[k] = best_t
            cursor = best_t + 0.12

    for k in range(1, m):
        if raw[k] is not None:
            continue
        r_idx = k + 1
        while r_idx < m and raw[r_idx] is None:
            r_idx += 1
        left_t = float(raw[k - 1])  # type: ignore[arg-type]
        right_t = float(raw[r_idx]) if r_idx < m else max(left_t + 0.8, en - 0.8)  # type: ignore[arg-type]
        span = r_idx - (k - 1)
        raw[k] = left_t + ((right_t - left_t) / span)

    sched = [st]
    for k in range(1, m):
        min_allowed = sched[k - 1] + 0.35
        max_allowed = max(min_allowed, en - 0.25 * (m - k))
        sched.append(min(max_allowed, max(min_allowed, float(raw[k]))))  # type: ignore[arg-type]
    return sched


def active_focus_at(sched: list[float], t: float) -> int:
    if not sched:
        return 0
    idx = 0
    for k, ts in enumerate(sched):
        if t >= ts - 1e-6:
            idx = k
    return idx


def is_silent_cta_slide(slide: dict[str, Any], slide_timing: dict[str, Any] | None = None) -> bool:
    """Return True when a CTA slide runs in Silent CTA mode (no voiceover / no karaoke box)."""
    if slide.get("type") != "cta":
        return False
    if slide.get("silent"):
        return True
    if slide_timing is not None:
        return bool(slide_timing.get("silent")) or not bool(slide_timing.get("parts"))
    return not bool(slide.get("parts"))


def karaoke_state_at(timings: dict[str, Any], t: float) -> tuple[str, list[str], int]:
    slides = timings.get("slides") or []
    for sl in slides:
        if "start_s" in sl and "end_s" in sl:
            if float(sl["start_s"]) <= t < float(sl["end_s"]) and (sl.get("silent") or not (sl.get("parts") or [])):
                return "", [], 0
    all_parts = [p for sl in slides for p in (sl.get("parts") or [])]
    if not all_parts:
        return "", [], 0
    part = None
    for p in all_parts:
        if float(p["start_s"]) <= t < float(p["end_s"]):
            part = p
            break
    if part is None:
        part = all_parts[0] if t < float(all_parts[0]["start_s"]) else all_parts[-1]

    disp = format_usd_display(part.get("display") or "")
    words = [w for w in disp.split() if w]
    weights = [max(2, len(re.sub(r"[^\w]", "", w)) + 1) for w in words]
    tot = sum(weights) or 1
    sp = max(0.001, float(part["speech_end_s"]) - float(part["start_s"]))
    prog01 = min(1.0, max(0.0, (t - float(part["start_s"])) / sp))

    acc = 0.0
    active = max(0, len(words) - 1)
    for i, wt in enumerate(weights):
        acc += wt / tot
        if prog01 < acc:
            active = i
            break
    if t >= float(part["speech_end_s"]):
        active = len(words)
    return str(part["start_s"]), words, active


# ---------- Fonts, Assets & Drawing Helpers ----------


class AssetPack:
    """Bundled font, logo, and thumbnail cache for pure-Pillow rendering."""

    def __init__(self, template_dir: Path = REPO_ROOT / "templates" / "nw_reel_v2", work_dir: Path | None = None):
        self.template_dir = template_dir
        self.fonts_dir = template_dir / "assets" / "fonts"
        self.work_dir = work_dir
        self._font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
        self._thumb_cache: dict[str, Image.Image | None] = {}
        self.logo_dark = self._load_logo("logo-dark.png")
        self.logo_short = self._load_logo("logo-short.png")

    def _load_logo(self, name: str) -> Image.Image | None:
        p = self.template_dir / "assets" / name
        if p.is_file():
            try:
                return Image.open(p).convert("RGBA")
            except Exception:
                return None
        return None

    def font(self, family: str, weight: int, size: int) -> ImageFont.FreeTypeFont:
        key = (f"{family}-{weight}", size)
        if key not in self._font_cache:
            fname = f"{family}-{weight}.ttf"
            fpath = self.fonts_dir / fname
            if not fpath.is_file():
                raise FileNotFoundError(f"Missing bundled font: {fpath}")
            self._font_cache[key] = ImageFont.truetype(str(fpath), size=size)
        return self._font_cache[key]

    def sans(self, weight: int, size: int) -> ImageFont.FreeTypeFont:
        return self.font("BeVietnamPro", weight, size)

    def mono(self, weight: int, size: int) -> ImageFont.FreeTypeFont:
        return self.font("JetBrainsMono", weight, size)

    def load_thumb(self, raw_ref: str, size: tuple[int, int]) -> Image.Image | None:
        ref = str(raw_ref or "").strip()
        if not ref:
            return None
        key = f"{ref}@{size[0]}x{size[1]}"
        if key in self._thumb_cache:
            return self._thumb_cache[key]
        local_p: Path | None = None
        if re.match(r"^https?://", ref, re.I) and self.work_dir is not None:
            digest = hashlib.sha256(ref.encode("utf-8")).hexdigest()[:16]
            dl_p = self.work_dir / f"thumb_{digest}.bin"
            if not dl_p.is_file():
                subprocess.run(
                    ["curl", "-fsSL", "--max-time", "20", "-A", USER_AGENT, "-o", str(dl_p), ref],
                    capture_output=True,
                )
            if dl_p.is_file() and dl_p.stat().st_size > 128:
                local_p = dl_p
        else:
            cand = Path(ref)
            if not cand.is_absolute():
                cand = (self.template_dir / ref) if (self.template_dir / ref).is_file() else (REPO_ROOT / ref)
            if cand.is_file():
                local_p = cand

        im_out: Image.Image | None = None
        if local_p is not None:
            try:
                im = Image.open(local_p).convert("RGBA")
                im.thumbnail(size, Image.Resampling.LANCZOS)
                im_out = im
            except Exception:
                im_out = None
        self._thumb_cache[key] = im_out
        return im_out


def _text_w(font: ImageFont.FreeTypeFont, txt: str) -> float:
    return float(font.getlength(txt))


def _mixed_text_w(text: str, sans_font: ImageFont.FreeTypeFont, mono_font: ImageFont.FreeTypeFont) -> float:
    clean = sanitize_text_for_font(text)
    if not clean:
        return 0.0
    total = 0.0
    buf = ""
    is_sym = False
    for ch in clean:
        ch_sym = ch in _SUPPORTED_MONO_SYMBOLS
        if buf and ch_sym != is_sym:
            total += _text_w(mono_font if is_sym else sans_font, buf)
            buf = ""
        is_sym = ch_sym
        buf += ch
    if buf:
        total += _text_w(mono_font if is_sym else sans_font, buf)
    return total


def fit_font_single_line(
    text: Any,
    assets: AssetPack,
    family: str = "BeVietnamPro",
    weight: int = 800,
    max_size: int = 40,
    min_size: int = 18,
    max_w: int = 900,
    step: int = 1,
) -> tuple[ImageFont.FreeTypeFont, int]:
    """Shrink font size smoothly down to `min_size` so `text` fits on one line within `max_w`."""
    clean = sanitize_text_for_font(text)
    lo = min(max_size, min_size)
    sz = max_size
    mono_w = 700 if weight >= 700 else 600
    while sz > lo:
        f_main = assets.font(family, weight, sz)
        if family == "BeVietnamPro":
            w = _mixed_text_w(clean, f_main, assets.mono(mono_w, sz))
        else:
            w = _text_w(f_main, clean)
        if w <= max_w:
            return f_main, sz
        sz = max(lo, sz - max(1, step))
    return assets.font(family, weight, lo), lo


def wrap_text(txt: Any, font: ImageFont.FreeTypeFont, max_w: int, max_lines: int = 4) -> list[str]:
    clean = sanitize_text_for_font(txt)
    if not clean:
        return []
    words = clean.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if _text_w(font, cand) <= max_w:
            cur = cand
        else:
            if cur:
                lines.append(cur)
                if len(lines) >= max_lines:
                    last = lines[-1]
                    while len(last) > 4 and _text_w(font, last + "...") > max_w:
                        last = last[:-1].rstrip()
                    lines[-1] = last + "..."
                    return lines
            cur = w
    if cur:
        lines.append(cur)
    return lines[:max_lines]


def draw_lines(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    lines: list[str],
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, ...],
    line_h: int,
    anchor_right: bool = False,
) -> int:
    x, y = xy
    for ln in lines:
        lx = int(x - _text_w(font, ln)) if anchor_right else x
        draw.text((lx, y), ln, font=font, fill=fill)
        y += line_h
    return y


def draw_mixed_text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    sans_font: ImageFont.FreeTypeFont,
    mono_font: ImageFont.FreeTypeFont,
    fill: tuple[int, ...],
) -> None:
    """Draw text switching to JetBrainsMono for arrow/symbol glyphs unavailable in BeVietnamPro."""
    x, y = float(xy[0]), float(xy[1])
    clean = sanitize_text_for_font(text)
    buf = ""
    is_sym = False

    def _flush(segment: str, sym_mode: bool) -> None:
        nonlocal x
        if not segment:
            return
        f = mono_font if sym_mode else sans_font
        draw.text((int(round(x)), int(round(y))), segment, font=f, fill=fill)
        x += _text_w(f, segment)

    for ch in clean:
        ch_sym = ch in _SUPPORTED_MONO_SYMBOLS
        if buf and ch_sym != is_sym:
            _flush(buf, is_sym)
            buf = ""
        is_sym = ch_sym
        buf += ch
    _flush(buf, is_sym)


def draw_pill(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    mono_font: ImageFont.FreeTypeFont,
    fill: tuple[int, ...],
    border: tuple[int, ...],
    ink: tuple[int, ...],
    pad_x: int = 20,
    pad_y: int = 10,
) -> tuple[int, int, int, int]:
    clean = sanitize_text_for_font(text)
    tw = int(math.ceil(max(_text_w(font, clean), _text_w(mono_font, clean))))
    bbox = font.getbbox("Ag")
    th = max(22, bbox[3] - bbox[1])
    x0, y0 = xy
    x1 = x0 + tw + pad_x * 2
    y1 = y0 + th + pad_y * 2
    draw.rounded_rectangle((x0, y0, x1, y1), radius=(y1 - y0) // 2, fill=fill, outline=border, width=2)
    draw_mixed_text(draw, (x0 + pad_x, y0 + pad_y - 2), clean, font, mono_font, ink)
    return x0, y0, x1, y1


def trend_colors_and_text(trend: str, label: str, theme: dict[str, Any]) -> tuple[tuple[int, ...], tuple[int, ...], str]:
    t = str(trend or "").lower()
    if t == "up":
        txt = label or "▲ tăng"
        return theme["rose"], (251, 113, 133, 52), txt
    if t == "down":
        txt = label or "▼ giảm"
        return theme["emerald_bright"], (52, 211, 153, 52), txt
    txt = label or "→ đi ngang"
    return theme["sky"], (56, 189, 248, 46), txt


def draw_card(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    theme: dict[str, Any],
    is_active: bool = False,
    dim_sibling: bool = False,
    radius: int = 26,
    fill_override: tuple[int, ...] | None = None,
    border_override: tuple[int, ...] | None = None,
) -> None:
    x0, y0, x1, y1 = box
    if is_active:
        p_rgb = theme["pulse"]
        fill = (min(255, p_rgb[0] // 4 + 8), min(255, p_rgb[1] // 4 + 16), min(255, p_rgb[2] // 4 + 26), 232)
        border = (*p_rgb, 255)
        draw.rounded_rectangle((x0 - 4, y0 - 4, x1 + 4, y1 + 4), radius=radius + 3, outline=(*p_rgb, 90), width=4)
        draw.rounded_rectangle((x0, y0, x1, y1), radius=radius, fill=fill, outline=border, width=3)
        draw.rounded_rectangle((x0 + 3, y0 + 10, x0 + 11, y1 - 10), radius=4, fill=(*p_rgb, 255))
    else:
        fill = fill_override or theme["card"]
        if dim_sibling:
            fill = (max(0, fill[0] - 2), max(0, fill[1] - 4), max(0, fill[2] - 6), max(170, fill[3] - 18))
        border = border_override or theme["line"]
        draw.rounded_rectangle((x0, y0, x1, y1), radius=radius, fill=fill, outline=border, width=2)


def draw_icon_badge(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    size: int,
    icon_text: str,
    theme: dict[str, Any],
    assets: AssetPack,
    is_active: bool = False,
    check_style: bool = False,
) -> None:
    r = size // 2
    x0, y0, x1, y1 = cx - r, cy - r, cx + r, cy + r
    fill = (*theme["pulse"], 72) if is_active else theme["pill_bg"]
    border = (*theme["pulse"], 240) if is_active else theme["pill_border"]
    draw.rounded_rectangle((x0, y0, x1, y1), radius=16, fill=fill, outline=border, width=2)

    raw = str(icon_text or "").strip()
    if check_style or raw in ("✓", "✔", "☑"):
        col = theme["emerald_bright"]
        draw.line([(cx - 12, cy + 1), (cx - 3, cy + 11), (cx + 13, cy - 10)], fill=col, width=5)
        return
    clean = sanitize_text_for_font(raw) or "•"
    if len(clean) > 3:
        clean = clean[:3]
    f = assets.mono(700, 26)
    tw = _text_w(f, clean)
    draw.text((int(cx - tw / 2), cy - 16), clean, font=f, fill=theme["accent_bright"])


def build_blueprint_backdrop(theme_name: str) -> Image.Image:
    """Create crisp 1080x1920 2D engineering blueprint backdrop for TPL_04..08."""
    theme = THEMES.get(theme_name, THEMES["market_orange"])
    img = Image.new("RGBA", (WIDTH, HEIGHT), (5, 13, 21, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    # Subtle vertical tone shift + upper-right theme glow
    for y in range(0, HEIGHT, 4):
        frac = y / HEIGHT
        glow_a = int(38 * max(0.0, 1.0 - frac * 1.45))
        draw.rectangle((0, y, WIDTH, y + 4), fill=(theme["accent"][0], theme["accent"][1], theme["accent"][2], glow_a // 3))

    # 64px engineering grid + 256px major grid
    for x in range(0, WIDTH, 64):
        major = (x % 256) == 0
        col = (148, 163, 184, 28 if major else 12)
        draw.line([(x, 0), (x, HEIGHT)], fill=col, width=1)
    for y in range(0, HEIGHT, 64):
        major = (y % 256) == 0
        col = (148, 163, 184, 28 if major else 12)
        draw.line([(0, y), (WIDTH, y)], fill=col, width=1)

    # CAD frame border + corner registration reticles
    p_col = (*theme["pulse"], 120)
    draw.rectangle((24, 24, WIDTH - 24, HEIGHT - 24), outline=(148, 163, 184, 38), width=1)
    for cx, cy, dx, dy in ((32, 32, 1, 1), (WIDTH - 32, 32, -1, 1), (32, HEIGHT - 32, 1, -1), (WIDTH - 32, HEIGHT - 32, -1, -1)):
        draw.line([(cx, cy), (cx + dx * 42, cy)], fill=p_col, width=3)
        draw.line([(cx, cy), (cx, cy + dy * 42)], fill=p_col, width=3)
    return img


def build_scrim_layer(theme: dict[str, Any], bg_darken: float = 0.58) -> Image.Image:
    """Create broadcast gradient scrim matching `.shade` in index.html."""
    scrim = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(scrim, "RGBA")
    d = min(0.85, max(0.25, float(bg_darken)))
    step = 8
    for y in range(0, HEIGHT, step):
        p = y / HEIGHT
        if p < 0.20:
            a = d + 0.24 - (0.38 * (p / 0.20))
        elif p < 0.56:
            a = (d - 0.14) + (0.08 * ((p - 0.20) / 0.36))
        elif p < 0.80:
            a = (d - 0.06) + (0.36 * ((p - 0.56) / 0.24))
        else:
            a = (d + 0.30) + ((0.96 - (d + 0.30)) * ((p - 0.80) / 0.20))
        alpha = int(max(0, min(246, round(a * 255))))
        draw.rectangle((0, y, WIDTH, min(HEIGHT, y + step)), fill=(3, 9, 15, alpha))
    return scrim


# ---------- Individual Slide Body Renderers ----------


def _draw_slide_title_block(
    draw: ImageDraw.ImageDraw,
    slide: dict[str, Any],
    theme: dict[str, Any],
    assets: AssetPack,
    y: int,
    hero_mode: bool = False,
) -> int:
    kicker = sanitize_text_for_font(format_usd_display(slide.get("kicker") or "Bản tin NEWWAY"))
    _, _, _, ky1 = draw_pill(
        draw,
        (64, y),
        kicker.upper(),
        assets.mono(700, 24),
        assets.mono(700, 24),
        theme["pill_bg"],
        theme["pill_border"],
        theme["kicker_ink"],
        pad_x=20,
        pad_y=9,
    )
    y = ky1 + 18

    headline = sanitize_text_for_font(format_usd_display(slide.get("headline") or ""))
    highlight = sanitize_text_for_font(format_usd_display(slide.get("highlight") or ""))

    if hero_mode:
        h_txt = headline.upper()
        f_h, sz_h = fit_font_single_line(h_txt, assets, "BeVietnamPro", 900, max_size=78, min_size=38, max_w=948)
        draw_mixed_text(draw, (64, y), h_txt, f_h, assets.mono(700, sz_h), theme["ink"])
        y += int(sz_h * 1.15)
        if highlight:
            hl_parts = [p for p in re.split(r"(?<=,)\s+", highlight) if p] or [highlight]
            for part in hl_parts:
                p_up = part.upper()
                f_hl, sz_hl = fit_font_single_line(p_up, assets, "BeVietnamPro", 900, max_size=78, min_size=38, max_w=948)
                draw_mixed_text(draw, (64, y), p_up, f_hl, assets.mono(700, sz_hl), theme["accent_bright"])
                y += int(sz_hl * 1.15)
        sub = sanitize_text_for_font(format_usd_display(slide.get("sub") or ""))
        if sub:
            y += 6
            f_sub = assets.sans(600, 36)
            y = draw_lines(draw, (64, y), wrap_text(sub, f_sub, 948, max_lines=2), f_sub, theme["ink_dim"], 46)
        return y + 18

    f_h, sz_h = fit_font_single_line(headline, assets, "BeVietnamPro", 900, max_size=64, min_size=34, max_w=948)
    draw_mixed_text(draw, (64, y), headline, f_h, assets.mono(700, sz_h), theme["ink"])
    y += int(sz_h * 1.18)
    if highlight:
        f_hl, sz_hl = fit_font_single_line(highlight, assets, "BeVietnamPro", 900, max_size=64, min_size=34, max_w=948)
        draw_mixed_text(draw, (64, y), highlight, f_hl, assets.mono(700, sz_hl), theme["accent_bright"])
        y += int(sz_hl * 1.18)
    return y + 16


def _render_hero(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=230, hero_mode=True)
    chips = slide.get("chips") or []
    cx, cy = 64, y + 12
    f_chip = assets.sans(800, 36)
    f_tr = assets.mono(700, 26)
    for i, ch in enumerate(chips):
        is_act = i == active_idx
        dim = len(chips) > 1 and not is_act
        name = sanitize_text_for_font(format_usd_display(ch.get("name") or ""))
        tr_col, tr_bg, tr_txt = trend_colors_and_text(
            ch.get("trend", ""), sanitize_text_for_font(format_usd_display(ch.get("label") or "")), theme
        )
        nw = int(_text_w(f_chip, name))
        tw = int(max(_text_w(f_tr, tr_txt), _text_w(assets.sans(700, 26), tr_txt))) + 24 if ch.get("trend") or ch.get("label") else 0
        chip_w = min(952, nw + tw + (64 if tw else 48))
        chip_h = 84
        if cx + chip_w > 1016 and cx > 64:
            cx = 64
            cy += chip_h + 18
        draw_card(draw, (cx, cy, cx + chip_w, cy + chip_h), theme, is_active=is_act, dim_sibling=dim, radius=20)
        draw.text((cx + 24, cy + 20), name, font=f_chip, fill=theme["ink"])
        if tw:
            bx0 = cx + 24 + nw + 14
            draw.rounded_rectangle((bx0, cy + 16, bx0 + tw, cy + chip_h - 16), radius=12, fill=tr_bg)
            draw_mixed_text(draw, (bx0 + 12, cy + 24), tr_txt, assets.sans(700, 26), f_tr, tr_col)
        cx += chip_w + 18


def _render_bullets(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=176)
    badge = slide.get("badge")
    if isinstance(badge, dict) and (badge.get("label") or badge.get("value")):
        draw_card(draw, (64, y, 1016, y + 92), theme, radius=22)
        val_txt = sanitize_text_for_font(format_usd_display(badge.get("value") or ""))
        f_bv, _ = fit_font_single_line(val_txt, assets, "BeVietnamPro", 900, max_size=38, min_size=24, max_w=360)
        val_w = _text_w(f_bv, val_txt)
        lbl_max_w = max(240, int(988 - val_w - 92 - 20))
        lbl_txt = sanitize_text_for_font(format_usd_display(badge.get("label") or "")).upper()
        f_bl, _ = fit_font_single_line(lbl_txt, assets, "JetBrainsMono", 700, max_size=23, min_size=16, max_w=lbl_max_w)
        draw.text((92, y + 30), lbl_txt, font=f_bl, fill=theme["ink_mute"])
        draw.text((int(988 - val_w), y + 22), val_txt, font=f_bv, fill=theme["sky"])
        y += 110

    items = slide.get("bullets") or []
    f_t = assets.sans(700, 33)
    f_n = assets.sans(500, 25)
    for i, b in enumerate(items):
        is_act = i == active_idx
        dim = len(items) > 1 and not is_act
        t_lines = wrap_text(format_usd_display(b.get("text") or ""), f_t, 800, max_lines=2)
        n_lines = wrap_text(format_usd_display(b.get("note") or ""), f_n, 800, max_lines=2)
        row_h = max(108, 36 + len(t_lines) * 42 + (len(n_lines) * 32 + 6 if n_lines else 0))
        if y + row_h > 1440:
            break
        draw_card(draw, (64, y, 1016, y + row_h), theme, is_active=is_act, dim_sibling=dim, radius=24)
        draw_icon_badge(draw, 120, y + 54, 58, b.get("icon") or "•", theme, assets, is_active=is_act)
        ty = draw_lines(draw, (172, y + 20), t_lines, f_t, theme["ink"], 42)
        if n_lines:
            draw_lines(draw, (172, ty + 4), n_lines, f_n, theme["ink_mute"], 32)
        y += row_h + 18


def _render_price_table(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=168)
    rows = slide.get("rows") or []
    has_thumbs = any(r.get("thumb_url") for r in rows)

    table_top = y
    head_h = 70
    row_h = 118 if has_thumbs else 128
    max_rows = min(len(rows), 5 if has_thumbs else 6)
    table_h = head_h + max_rows * row_h
    draw_card(draw, (64, table_top, 1016, table_top + table_h), theme, radius=26)

    # Table header bar
    draw.rounded_rectangle((66, table_top + 2, 1014, table_top + head_h), radius=24, fill=theme["pill_bg"])
    unit_txt = sanitize_text_for_font(format_usd_display(slide.get("unit") or ""))
    f_u, _ = fit_font_single_line(unit_txt, assets, "JetBrainsMono", 600, max_size=22, min_size=16, max_w=360)
    uw = _text_w(f_u, unit_txt)
    tbl_title = sanitize_text_for_font(format_usd_display(slide.get("table_title") or "Bảng giá"))
    f_tt, _ = fit_font_single_line(tbl_title, assets, "BeVietnamPro", 800, max_size=30, min_size=20, max_w=max(240, int(990 - uw - 92 - 20)))
    draw.text((92, table_top + 18), tbl_title, font=f_tt, fill=theme["ink"])
    draw.text((int(990 - uw), table_top + 22), unit_txt, font=f_u, fill=theme["ink_mute"])

    ry = table_top + head_h
    for i, r in enumerate(rows[:max_rows]):
        is_act = i == active_idx
        if is_act:
            p_rgb = theme["pulse"]
            draw.rectangle((66, ry, 1014, ry + row_h), fill=(p_rgb[0], p_rgb[1], p_rgb[2], 54))
            draw.rectangle((66, ry + 6, 75, ry + row_h - 6), fill=(*p_rgb, 255))
        draw.line([(84, ry + row_h), (996, ry + row_h)], fill=theme["line"], width=1)

        nx = 92
        if has_thumbs:
            tx0, ty0 = 88, ry + 12
            draw.rounded_rectangle((tx0, ty0, tx0 + 78, ty0 + 92), radius=12, fill=(255, 255, 255, 245), outline=(*theme["pulse"], 255) if is_act else (255, 255, 255, 110), width=3 if is_act else 1)
            th = assets.load_thumb(str(r.get("thumb_url") or ""), (68, 82))
            if th is not None:
                px = tx0 + (78 - th.width) // 2
                py = ty0 + (92 - th.height) // 2
                canvas.alpha_composite(th, (px, py))
            else:
                draw.text((tx0 + 18, ty0 + 30), "SP", font=assets.mono(700, 24), fill=(15, 23, 42, 255))
            nx = 186

        # Trend badge on far right, price to its left (never wraps)
        has_tr = bool(r.get("trend") or r.get("label"))
        bx0 = 992
        if has_tr:
            tr_col, tr_bg, tr_txt = trend_colors_and_text(
                r.get("trend", ""), sanitize_text_for_font(format_usd_display(r.get("label") or "")), theme
            )
            f_tr_s, sz_tr = fit_font_single_line(tr_txt, assets, "BeVietnamPro", 700, max_size=22, min_size=15, max_w=210)
            f_tr_m = assets.mono(700, sz_tr)
            tw = int(math.ceil(_mixed_text_w(tr_txt, f_tr_s, f_tr_m))) + 24
            bx0 = 992 - tw
            draw.rounded_rectangle((bx0, ry + 36, 992, ry + 78), radius=12, fill=tr_bg)
            draw_mixed_text(draw, (bx0 + 12, ry + 43), tr_txt, f_tr_s, f_tr_m, tr_col)
            price_right = bx0 - 16
        else:
            price_right = 992

        pr_txt = sanitize_text_for_font(format_usd_display(r.get("price") or ""))
        f_price, _ = fit_font_single_line(pr_txt, assets, "JetBrainsMono", 700, max_size=32, min_size=21, max_w=230)
        pw = _text_w(f_price, pr_txt)
        pr_x = int(price_right - pw)
        draw.text((pr_x, ry + 36), pr_txt, font=f_price, fill=(255, 255, 255, 255))

        left_max_w = max(200, pr_x - nx - 18)
        name_txt = sanitize_text_for_font(compact_display_label(r.get("name") or ""))
        f_name, sz_nm = fit_font_single_line(name_txt, assets, "BeVietnamPro", 800, max_size=31, min_size=20, max_w=left_max_w)
        draw_mixed_text(draw, (nx, ry + 20), name_txt, f_name, assets.mono(700, sz_nm), theme["ink"])
        sub_txt = sanitize_text_for_font(format_usd_display(r.get("note") or r.get("brand") or ""))
        if sub_txt:
            f_note, sz_nt = fit_font_single_line(sub_txt, assets, "BeVietnamPro", 600, max_size=22, min_size=16, max_w=left_max_w)
            draw_mixed_text(draw, (nx, ry + 64), sub_txt, f_note, assets.mono(600, sz_nt), theme["ink_mute"])
        ry += row_h

    # Synchronized Live Product Spotlight Card when thumbs exist
    if has_thumbs and rows:
        act = rows[min(active_idx, len(rows) - 1)]
        sy = table_top + table_h + 20
        sh = 188
        if sy + sh <= 1455:
            p_rgb = theme["pulse"]
            draw.rounded_rectangle((64, sy, 1016, sy + sh), radius=26, fill=(7, 22, 36, 240), outline=(*p_rgb, 255), width=3)
            # Spotlight image box
            ix0, iy0 = 88, sy + 16
            draw.rounded_rectangle((ix0, iy0, ix0 + 136, iy0 + 156), radius=18, fill=(255, 255, 255, 250), outline=(*p_rgb, 255), width=2)
            th_big = assets.load_thumb(str(act.get("thumb_url") or ""), (120, 140))
            if th_big is not None:
                canvas.alpha_composite(th_big, (ix0 + (136 - th_big.width) // 2, iy0 + (156 - th_big.height) // 2))
            else:
                draw.text((ix0 + 36, iy0 + 58), "NEWWAY", font=assets.mono(700, 18), fill=(15, 23, 42, 255))

            pr_big = sanitize_text_for_font(format_usd_display(act.get("price") or ""))
            f_pb, _ = fit_font_single_line(pr_big, assets, "JetBrainsMono", 700, max_size=42, min_size=26, max_w=260)
            pb_w = _text_w(f_pb, pr_big)
            draw.text((int(990 - pb_w), sy + 48), pr_big, font=f_pb, fill=(*p_rgb, 255))

            u_s = sanitize_text_for_font(format_usd_display(unit_txt or "đồng / bao 50 kg"))
            f_pu, _ = fit_font_single_line(u_s, assets, "JetBrainsMono", 600, max_size=20, min_size=15, max_w=260)
            pu_w = _text_w(f_pu, u_s)
            draw.text((int(990 - pu_w), sy + 108), u_s, font=f_pu, fill=theme["ink_mute"])

            spot_left_max = max(240, int(min(990 - pb_w, 990 - pu_w) - 250 - 20))
            # Dot + live label
            draw.ellipse((250, sy + 30, 262, sy + 42), fill=(*p_rgb, 255))
            draw.text((274, sy + 22), "ĐANG ĐIỂM GIÁ THỰC TẾ", font=assets.mono(700, 20), fill=theme["amber"])
            sp_name = sanitize_text_for_font(compact_display_label(act.get("name") or ""))
            f_sn, sz_sn = fit_font_single_line(sp_name, assets, "BeVietnamPro", 900, max_size=34, min_size=21, max_w=spot_left_max)
            draw_mixed_text(draw, (250, sy + 56), sp_name, f_sn, assets.mono(700, sz_sn), theme["ink"])
            sub_s = sanitize_text_for_font(format_usd_display(act.get("brand") or act.get("note") or slide.get("table_title") or ""))
            if sub_s:
                f_ss, sz_ss = fit_font_single_line(sub_s, assets, "BeVietnamPro", 600, max_size=24, min_size=16, max_w=spot_left_max)
                draw_mixed_text(draw, (250, sy + 106), sub_s, f_ss, assets.mono(600, sz_ss), theme["ink_dim"])


def _render_stats(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=184)
    stats = slide.get("stats") or []
    for i, st in enumerate(stats):
        is_act = i == active_idx
        dim = len(stats) > 1 and not is_act
        box_h = 196
        if y + box_h > 1440:
            break
        draw_card(draw, (64, y, 1016, y + box_h), theme, is_active=is_act, dim_sibling=dim, radius=28)

        val_txt = sanitize_text_for_font(format_usd_display(st.get("value") or ""))
        f_val, _ = fit_font_single_line(val_txt, assets, "JetBrainsMono", 700, max_size=72, min_size=42, max_w=420)
        val_x = int(984 - _text_w(f_val, val_txt))
        draw.text((val_x, y + 26), val_txt, font=f_val, fill=theme["ink"])

        unit_txt = sanitize_text_for_font(format_usd_display(st.get("unit") or ""))
        delta_txt = sanitize_text_for_font(format_usd_display(st.get("delta") or ""))
        right_x = 984
        if delta_txt:
            d_col, d_bg, d_str = trend_colors_and_text(st.get("dir", "flat"), delta_txt, theme)
            f_ds, sz_ds = fit_font_single_line(d_str, assets, "BeVietnamPro", 700, max_size=26, min_size=17, max_w=240)
            f_dm = assets.mono(700, sz_ds)
            dw = int(math.ceil(_mixed_text_w(d_str, f_ds, f_dm))) + 24
            draw.rounded_rectangle((right_x - dw, y + 118, right_x, y + 162), radius=12, fill=d_bg)
            draw_mixed_text(draw, (right_x - dw + 12, y + 124), d_str, f_ds, f_dm, d_col)
            right_x -= dw + 18
        meta_left_x = right_x
        if unit_txt:
            f_un, _ = fit_font_single_line(unit_txt, assets, "JetBrainsMono", 600, max_size=24, min_size=17, max_w=260)
            meta_left_x = int(right_x - _text_w(f_un, unit_txt))
            draw.text((meta_left_x, y + 126), unit_txt, font=f_un, fill=theme["ink_mute"])

        left_max_w = max(280, min(val_x, meta_left_x) - 100 - 24)
        lbl_txt = sanitize_text_for_font(format_usd_display(st.get("label") or ""))
        f_lbl, sz_lbl = fit_font_single_line(lbl_txt, assets, "BeVietnamPro", 800, max_size=38, min_size=22, max_w=left_max_w)
        draw_mixed_text(draw, (100, y + 36), lbl_txt, f_lbl, assets.mono(700, sz_lbl), theme["ink"])
        note_txt = sanitize_text_for_font(format_usd_display(st.get("note") or ""))
        if note_txt:
            f_nt, _ = fit_font_single_line(note_txt, assets, "JetBrainsMono", 600, max_size=23, min_size=16, max_w=left_max_w)
            draw.text((100, y + 102), note_txt, font=f_nt, fill=theme["ink_mute"])
        y += box_h + 22


def _render_steps(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=180)
    steps = slide.get("steps") or []
    f_t = assets.sans(800, 36)
    f_n = assets.sans(500, 26)
    for i, sp in enumerate(steps):
        is_act = i == active_idx
        dim = len(steps) > 1 and not is_act
        t_lines = wrap_text(format_usd_display(sp.get("title") or ""), f_t, 770, max_lines=2)
        n_lines = wrap_text(format_usd_display(sp.get("note") or ""), f_n, 770, max_lines=2)
        box_h = max(124, 38 + len(t_lines) * 44 + (len(n_lines) * 34 + 6 if n_lines else 0))
        if y + box_h > 1440:
            break
        draw_card(draw, (64, y, 1016, y + box_h), theme, is_active=is_act, dim_sibling=dim, radius=26)
        cy = y + box_h // 2
        draw.ellipse((94, cy - 36, 166, cy + 36), fill=(16, 185, 129, 64 if is_act else 42), outline=(*theme["emerald_bright"], 220), width=2)
        num_s = f"{i + 1:02d}"
        f_num = assets.mono(700, 30)
        draw.text((int(130 - _text_w(f_num, num_s) / 2), cy - 18), num_s, font=f_num, fill=theme["emerald_bright"])
        ty = draw_lines(draw, (194, y + 22), t_lines, f_t, theme["ink"], 44)
        if n_lines:
            draw_lines(draw, (194, ty + 4), n_lines, f_n, theme["ink_mute"], 34)
        y += box_h + 18


def _render_freight_or_ranking(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int, ranked: bool) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=176)
    bars = slide.get("bars") or []
    card_top = y
    card_h = min(1430 - card_top, 100 + len(bars) * 165)
    draw_card(draw, (64, card_top, 1016, card_top + card_h), theme, radius=28)

    u_txt = sanitize_text_for_font(format_usd_display(slide.get("unit") or ""))
    f_u, _ = fit_font_single_line(u_txt, assets, "JetBrainsMono", 700, max_size=23, min_size=16, max_w=340)
    uw = _text_w(f_u, u_txt)
    c_title = sanitize_text_for_font(format_usd_display(slide.get("chart_title") or "Chỉ số tuyến vận tải")).upper()
    f_ct, _ = fit_font_single_line(c_title, assets, "JetBrainsMono", 700, max_size=23, min_size=16, max_w=max(240, int(984 - uw - 96 - 20)))
    draw.text((96, card_top + 28), c_title, font=f_ct, fill=theme["ink_mute"])
    draw.text((int(984 - uw), card_top + 28), u_txt, font=f_u, fill=theme["ink_mute"])

    by = card_top + 82
    for i, b in enumerate(bars):
        is_act = i == active_idx
        dim = len(bars) > 1 and not is_act
        row_h = 142
        if by + row_h > card_top + card_h - 14:
            break
        draw_card(draw, (90, by, 990, by + row_h), theme, is_active=is_act, dim_sibling=dim, radius=20)

        has_tr = bool(b.get("trend") or b.get("label"))
        pill_x0 = 966
        if has_tr:
            tr_col, tr_bg, tr_txt = trend_colors_and_text(
                b.get("trend", ""), sanitize_text_for_font(format_usd_display(b.get("label") or "")), theme
            )
            f_trs, sz_tr = fit_font_single_line(tr_txt, assets, "BeVietnamPro", 700, max_size=21, min_size=15, max_w=210)
            f_trm = assets.mono(700, sz_tr)
            tw = int(math.ceil(_mixed_text_w(tr_txt, f_trs, f_trm))) + 22
            pill_x0 = 966 - tw
            draw.rounded_rectangle((pill_x0, by + 22, 966, by + 60), radius=10, fill=tr_bg)
            draw_mixed_text(draw, (pill_x0 + 11, by + 28), tr_txt, f_trs, f_trm, tr_col)
            rate_right = pill_x0 - 16
        else:
            rate_right = 966

        rate = sanitize_text_for_font(format_usd_display(b.get("rate") or b.get("value") or ""))
        f_rt, _ = fit_font_single_line(rate, assets, "JetBrainsMono", 700, max_size=34, min_size=21, max_w=240)
        rate_x = int(rate_right - _text_w(f_rt, rate))
        draw.text((rate_x, by + 20), rate, font=f_rt, fill=theme["sky"])

        left_max_w = max(220, rate_x - 116 - 20)
        prefix = f"#{i + 1:02d}  " if ranked else ""
        route = prefix + sanitize_text_for_font(compact_display_label(b.get("route") or b.get("name") or ""))
        f_route, sz_r = fit_font_single_line(route, assets, "BeVietnamPro", 800, max_size=32, min_size=20, max_w=left_max_w)
        draw_mixed_text(draw, (116, by + 18), route, f_route, assets.mono(700, sz_r), theme["ink"])
        note_txt = sanitize_text_for_font(format_usd_display(b.get("note") or ""))
        if note_txt:
            f_note, sz_n = fit_font_single_line(note_txt, assets, "BeVietnamPro", 500, max_size=22, min_size=16, max_w=left_max_w)
            draw_mixed_text(draw, (116, by + 58), note_txt, f_note, assets.mono(600, sz_n), theme["ink_mute"])

        pct = max(12, min(100, int(b.get("pct") or 70)))
        draw.rounded_rectangle((116, by + 98, 966, by + 116), radius=9, fill=(255, 255, 255, 28))
        fill_w = max(24, int((966 - 116) * (pct / 100.0)))
        bar_col = theme["pulse"] if is_act else theme["sky"]
        draw.rounded_rectangle((116, by + 98, 116 + fill_w, by + 116), radius=9, fill=(*bar_col, 255))
        by += row_h + 18


def _render_press_cutout(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=176)
    card_top = y
    draw_card(draw, (64, card_top, 1016, 1410), theme, radius=30)
    cy = card_top + 28
    draw.text((98, cy), "[TIN]  " + sanitize_text_for_font(format_usd_display(slide.get("publisher") or "Bản tin Thị trường")).upper(), font=assets.mono(700, 24), fill=theme["accent_bright"])
    dt_txt = sanitize_text_for_font(format_usd_display(slide.get("pub_date") or ""))
    if dt_txt:
        f_dt = assets.mono(600, 22)
        dw = int(_text_w(f_dt, dt_txt)) + 28
        draw.rounded_rectangle((982 - dw, cy - 6, 982, cy + 34), radius=16, fill=(255, 255, 255, 20))
        draw.text((982 - dw + 14, cy + 1), dt_txt, font=f_dt, fill=theme["ink_mute"])
    cy += 52
    draw.line([(98, cy), (982, cy)], fill=theme["line"], width=2)
    cy += 22

    art_title = sanitize_text_for_font(format_usd_display(slide.get("article_title") or slide.get("headline") or ""))
    f_art = assets.sans(800, 38)
    cy = draw_lines(draw, (98, cy), wrap_text(f'"{art_title}"', f_art, 884, 3), f_art, theme["ink"], 48) + 18

    quote = sanitize_text_for_font(format_usd_display(slide.get("quote") or ""))
    if quote:
        f_q = assets.sans(700, 32)
        qlines = wrap_text(quote, f_q, 830, 4)
        qh = len(qlines) * 42 + 32
        draw.rounded_rectangle((98, cy, 982, cy + qh), radius=16, fill=(251, 191, 36, 36))
        draw.rectangle((98, cy, 106, cy + qh), fill=(*theme["amber"], 255))
        draw_lines(draw, (128, cy + 16), qlines, f_q, (254, 240, 138), 42)
        cy += qh + 22

    for i, b in enumerate(slide.get("bullets") or []):
        is_act = i == active_idx
        f_bt = assets.sans(700, 31)
        blines = wrap_text(format_usd_display(b.get("text") or ""), f_bt, 760, 2)
        bh = max(84, len(blines) * 40 + 28)
        if cy + bh > 1390:
            break
        draw_card(draw, (96, cy, 984, cy + bh), theme, is_active=is_act, radius=18)
        draw_icon_badge(draw, 140, cy + bh // 2, 50, b.get("icon") or "▸", theme, assets, is_active=is_act)
        draw_lines(draw, (182, cy + 16), blines, f_bt, theme["ink"], 40)
        cy += bh + 14


def _render_versus(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=176)
    col_top = y
    col_h = 840
    cols = [
        (64, 526, slide.get("left_tag") or "KỊCH BẢN A", slide.get("left_title") or "Trước điều chỉnh", slide.get("left_items") or [], theme["rose"], (38, 14, 22, 225), 0),
        (554, 1016, slide.get("right_tag") or "KỊCH BẢN B", slide.get("right_title") or "Xu hướng mới", slide.get("right_items") or [], theme["emerald_bright"], (8, 30, 26, 225), 1),
    ]
    for x0, x1, tag, title, items, title_col, bg_fill, idx in cols:
        is_act = idx == active_idx
        draw_card(draw, (x0, col_top, x1, col_top + col_h), theme, is_active=is_act, dim_sibling=(not is_act), radius=26, fill_override=bg_fill, border_override=(*title_col, 175))
        draw_pill(draw, (x0 + 26, col_top + 26), tag, assets.mono(700, 20), assets.mono(700, 20), (255, 255, 255, 24), (*title_col, 140), theme["ink"], pad_x=14, pad_y=6)
        cy = col_top + 86
        f_ct = assets.mono(700, 28)
        cy = draw_lines(draw, (x0 + 26, cy), wrap_text(title.upper(), f_ct, x1 - x0 - 52, 2), f_ct, title_col, 36) + 18
        f_it = assets.sans(700, 30)
        f_in = assets.sans(500, 23)
        for item in items:
            cy = draw_lines(draw, (x0 + 26, cy), wrap_text("• " + sanitize_text_for_font(format_usd_display(item.get("text") or "")), f_it, x1 - x0 - 52, 3), f_it, theme["ink"], 38)
            if item.get("note"):
                cy = draw_lines(draw, (x0 + 44, cy + 4), wrap_text(format_usd_display(item.get("note") or ""), f_in, x1 - x0 - 70, 2), f_in, theme["ink_dim"], 30)
            cy += 16

    verdict = sanitize_text_for_font(format_usd_display(slide.get("verdict") or ""))
    if verdict and col_top + col_h + 120 <= 1445:
        vy = col_top + col_h + 20
        draw_card(draw, (64, vy, 1016, vy + 104), theme, radius=22)
        draw_mixed_text(draw, (92, vy + 32), "⚡ Kết luận: " + wrap_text(verdict, assets.sans(700, 28), 760, 1)[0], assets.sans(700, 28), assets.mono(700, 28), (254, 240, 138))


def _render_timeline(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=176)
    events = slide.get("events") or []
    line_top = y + 26
    line_bot = min(1410, y + max(180, len(events) * 190))
    draw.line([(92, line_top), (92, line_bot)], fill=(*theme["accent_bright"], 220), width=5)

    for i, ev in enumerate(events):
        is_act = i == active_idx
        dim = len(events) > 1 and not is_act
        f_t = assets.sans(800, 34)
        f_n = assets.sans(500, 26)
        tl = wrap_text(format_usd_display(ev.get("title") or ""), f_t, 820, 2)
        nl = wrap_text(format_usd_display(ev.get("note") or ""), f_n, 820, 2)
        bh = max(132, 68 + len(tl) * 42 + (len(nl) * 34 + 6 if nl else 0))
        if y + bh > 1445:
            break
        draw.ellipse((80, y + 36, 104, y + 60), fill=(*theme["pulse"], 255) if is_act else (5, 13, 21, 255), outline=theme["ink"] if is_act else theme["ink_mute"], width=4)
        draw_card(draw, (128, y, 1016, y + bh), theme, is_active=is_act, dim_sibling=dim, radius=24)
        draw_mixed_text(draw, (158, y + 20), "▸ " + sanitize_text_for_font(format_usd_display(ev.get("time") or "")), assets.sans(700, 24), assets.mono(700, 24), theme["amber"])
        ty = draw_lines(draw, (158, y + 58), tl, f_t, theme["ink"], 42)
        if nl:
            draw_lines(draw, (158, ty + 4), nl, f_n, theme["ink_dim"], 34)
        y += bh + 18


def _render_quote_alert(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=180)
    card_top = y
    draw_card(draw, (64, card_top, 1016, 1410), theme, is_active=True, radius=30)
    cy = card_top + 32
    draw.text((104, cy), sanitize_text_for_font(format_usd_display(slide.get("org") or "TỔ CHỨC QUỐC TẾ")).upper(), font=assets.mono(700, 24), fill=theme["ink_mute"])
    al = sanitize_text_for_font(format_usd_display(slide.get("alert_level") or "TIÊU ĐIỂM"))
    draw_pill(draw, (760, cy - 8), al, assets.mono(700, 22), assets.mono(700, 22), (251, 113, 133, 52), (*theme["rose"], 180), theme["rose"], pad_x=16, pad_y=6)
    cy += 70
    draw.text((104, cy - 16), '"', font=assets.sans(900, 96), fill=(*theme["accent_bright"], 150))
    cy += 64
    f_q = assets.sans(800, 38)
    cy = draw_lines(draw, (104, cy), wrap_text(format_usd_display(slide.get("quote") or ""), f_q, 860, 6), f_q, theme["ink"], 50) + 28
    draw.line([(104, cy), (976, cy)], fill=theme["line"], width=2)
    cy += 22
    draw.text((104, cy), sanitize_text_for_font(format_usd_display(slide.get("speaker") or "Phân tích Thị trường")), font=assets.sans(800, 30), fill=theme["amber"])
    cy += 48
    impact = sanitize_text_for_font(format_usd_display(slide.get("impact") or ""))
    if impact:
        f_im = assets.sans(700, 28)
        ilines = wrap_text("⚡ Hàm ý: " + impact, f_im, 820, 3)
        ih = len(ilines) * 38 + 30
        draw.rounded_rectangle((104, cy + 12, 976, cy + 12 + ih), radius=16, fill=(251, 191, 36, 36))
        draw.rectangle((104, cy + 12, 112, cy + 12 + ih), fill=(*theme["amber"], 255))
        draw_lines(draw, (132, cy + 26), ilines, f_im, (254, 240, 138), 38)


def _render_container_2d_spec(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=170)
    # 2D CAD container schematic box
    cad_x0, cad_y0, cad_x1, cad_y1 = 64, y, 1016, y + 360
    draw_card(draw, (cad_x0, cad_y0, cad_x1, cad_y1), theme, radius=24, fill_override=theme["card_strong"])
    ctype = sanitize_text_for_font(slide.get("container_type") or "40' HIGH CUBE DRY (2D CAD)")
    draw.text((94, cad_y0 + 20), ctype.upper(), font=assets.mono(700, 23), fill=theme["accent_bright"])

    # Container 2D wireframe inside CAD box
    bx0, by0, bx1, by1 = 170, cad_y0 + 78, 910, cad_y0 + 276
    p_rgb = theme["pulse"]
    draw.rectangle((bx0, by0, bx1, by1), fill=(*p_rgb, 24), outline=(*p_rgb, 230), width=3)
    for rx in range(bx0 + 38, bx1 - 24, 38):
        draw.line([(rx, by0 + 10), (rx, by1 - 10)], fill=(*p_rgb, 85), width=2)
    # Dimension callout arrows
    dims = slide.get("dims") if isinstance(slide.get("dims"), dict) else {}
    len_lbl = sanitize_text_for_font(dims.get("length") or "L: 12.03m")
    h_lbl = sanitize_text_for_font(dims.get("height") or "H: 2.69m")
    draw.line([(bx0, by1 + 26), (bx1, by1 + 26)], fill=theme["sky"], width=3)
    draw.text((540 - int(_text_w(assets.mono(700, 22), len_lbl) / 2), by1 + 34), len_lbl, font=assets.mono(700, 22), fill=theme["sky"])
    draw.line([(bx0 - 32, by0), (bx0 - 32, by1)], fill=theme["amber"], width=3)
    draw.text((80, (by0 + by1) // 2 - 14), h_lbl, font=assets.mono(700, 20), fill=theme["amber"])

    y = cad_y1 + 20
    items = slide.get("specs") or slide.get("rows") or slide.get("bullets") or []
    for i, sp in enumerate(items):
        is_act = i == active_idx
        dim = len(items) > 1 and not is_act
        bh = 120
        if y + bh > 1445:
            break
        draw_card(draw, (64, y, 1016, y + bh), theme, is_active=is_act, dim_sibling=dim, radius=22)
        lbl = sanitize_text_for_font(format_usd_display(sp.get("label") or sp.get("name") or sp.get("text") or ""))
        note = sanitize_text_for_font(format_usd_display(sp.get("note") or ""))
        val = sanitize_text_for_font(format_usd_display(sp.get("value") or sp.get("price") or ""))
        f_v, _ = fit_font_single_line(val, assets, "JetBrainsMono", 700, max_size=36, min_size=22, max_w=280)
        val_x = int(984 - _text_w(f_v, val))
        left_w = max(240, val_x - 96 - 18)
        f_lbl, _ = fit_font_single_line(lbl, assets, "BeVietnamPro", 800, max_size=32, min_size=20, max_w=left_w)
        draw.text((96, y + 24), lbl, font=f_lbl, fill=theme["ink"])
        if note:
            f_nt, _ = fit_font_single_line(note, assets, "BeVietnamPro", 500, max_size=23, min_size=16, max_w=left_w)
            draw.text((96, y + 70), note, font=f_nt, fill=theme["ink_mute"])
        draw.text((val_x, y + 38), val, font=f_v, fill=theme["accent_bright"])
        y += bh + 16


def _render_incoterm_flow_2d(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=170)
    # 2D Incoterms Seller -> Buyer transfer bar
    draw_card(draw, (64, y, 1016, y + 210), theme, radius=24, fill_override=theme["card_strong"])
    term = sanitize_text_for_font(slide.get("incoterm") or "CIF / FOB 2020").upper()
    draw.text((94, y + 20), f"2D RISK & COST TRANSFER  •  {term}", font=assets.mono(700, 22), fill=theme["amber"])
    stages = slide.get("stages") or slide.get("steps") or slide.get("nodes") or []
    n = max(2, min(5, len(stages) or 4))
    bar_x0, bar_x1, bar_y = 100, 980, y + 110
    step_w = (bar_x1 - bar_x0) // n
    for k in range(n):
        sx0 = bar_x0 + k * step_w
        sx1 = sx0 + step_w - 14
        is_seller = k < max(1, n // 2)
        col = theme["accent_bright"] if is_seller else theme["sky"]
        is_act = k == active_idx
        draw.rounded_rectangle((sx0, bar_y - 22, sx1, bar_y + 22), radius=12, fill=(*col, 210 if is_act else 70), outline=(*col, 255), width=3 if is_act else 1)
        code = sanitize_text_for_font((stages[k].get("code") or stages[k].get("title") or f"S{k + 1}") if k < len(stages) else f"S{k + 1}")
        draw.text((sx0 + 12, bar_y - 12), wrap_text(code, assets.mono(700, 18), sx1 - sx0 - 20, 1)[0], font=assets.mono(700, 18), fill=theme["ink"])
    draw.text((100, y + 158), "NGƯỜI BÁN CHỊU RỦI RO / CƯỚC", font=assets.mono(600, 19), fill=theme["accent_bright"])
    r_lbl = "NGƯỜI MUA TIẾP NHẬN"
    draw.text((int(980 - _text_w(assets.mono(600, 19), r_lbl)), y + 158), r_lbl, font=assets.mono(600, 19), fill=theme["sky"])

    y += 232
    for i, st in enumerate(stages):
        is_act = i == active_idx
        dim = len(stages) > 1 and not is_act
        bh = 136
        if y + bh > 1445:
            break
        draw_card(draw, (64, y, 1016, y + bh), theme, is_active=is_act, dim_sibling=dim, radius=22)
        title = sanitize_text_for_font(format_usd_display(st.get("title") or st.get("code") or ""))
        owner = sanitize_text_for_font(format_usd_display(st.get("owner") or ""))
        note = sanitize_text_for_font(format_usd_display(st.get("note") or ""))
        draw.text((96, y + 22), wrap_text(title, assets.sans(800, 32), 620, 1)[0], font=assets.sans(800, 32), fill=theme["ink"])
        if owner:
            f_ow = assets.mono(700, 21)
            ow = int(_text_w(f_ow, owner)) + 24
            draw.rounded_rectangle((988 - ow, y + 20, 988, y + 58), radius=12, fill=theme["pill_bg"], outline=theme["pill_border"], width=1)
            draw.text((988 - ow + 12, y + 27), owner, font=f_ow, fill=theme["kicker_ink"])
        if note:
            draw.text((96, y + 76), wrap_text(note, assets.sans(500, 24), 880, 1)[0], font=assets.sans(500, 24), fill=theme["ink_dim"])
        y += bh + 16


def _render_customs_flow_schema(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=170)
    nodes = slide.get("nodes") or slide.get("lanes") or slide.get("steps") or []
    lane_colors = {
        "xanh": theme["emerald_bright"],
        "green": theme["emerald_bright"],
        "vang": theme["amber"],
        "yellow": theme["amber"],
        "do": theme["rose"],
        "red": theme["rose"],
    }
    for i, nd in enumerate(nodes):
        is_act = i == active_idx
        dim = len(nodes) > 1 and not is_act
        title = sanitize_text_for_font(format_usd_display(nd.get("title") or nd.get("lane") or ""))
        code = sanitize_text_for_font(format_usd_display(nd.get("code") or nd.get("status") or f"BƯỚC {i + 1:02d}"))
        note = sanitize_text_for_font(format_usd_display(nd.get("note") or ""))
        n_lines = wrap_text(note, assets.sans(500, 25), 820, 2)
        bh = max(142, 86 + len(n_lines) * 34)
        if y + bh > 1435:
            break
        draw_card(draw, (64, y, 1016, y + bh), theme, is_active=is_act, dim_sibling=dim, radius=24)
        l_norm = norm_vi(title + " " + code)
        badge_col = next((c for k, c in lane_colors.items() if k in l_norm), theme["accent_bright"])
        draw_pill(draw, (96, y + 20), code.upper(), assets.mono(700, 20), assets.mono(700, 20), (*badge_col, 42), (*badge_col, 200), badge_col, pad_x=14, pad_y=6)
        draw.text((290, y + 22), wrap_text(title, assets.sans(800, 33), 690, 1)[0], font=assets.sans(800, 33), fill=theme["ink"])
        if n_lines:
            draw_lines(draw, (96, y + 78), n_lines, assets.sans(500, 25), theme["ink_dim"], 34)
        y += bh
        if i < len(nodes) - 1 and y + 36 < 1435:
            draw.line([(540, y + 2), (540, y + 26)], fill=theme["accent_bright"], width=4)
            draw.polygon([(530, y + 20), (550, y + 20), (540, y + 32)], fill=theme["accent_bright"])
            y += 34


def _render_roi_comparison_2d(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=170)
    # Big ROI / Savings KPI Card
    roi_val = sanitize_text_for_font(format_usd_display(slide.get("roi_pct") or slide.get("savings_label") or "-22% CHI PHÍ"))
    draw_card(draw, (64, y, 1016, y + 172), theme, is_active=True, radius=26)
    draw.text((98, y + 26), "HIỆU QUẢ TỐI ƯU VẬN TẢI 2D ROI", font=assets.mono(700, 22), fill=theme["amber"])
    draw.text((98, y + 72), wrap_text(roi_val, assets.sans(900, 56), 880, 1)[0], font=assets.sans(900, 56), fill=theme["emerald_bright"])
    y += 196

    rows = slide.get("metrics") or slide.get("rows") or slide.get("stats") or []
    for i, r in enumerate(rows):
        is_act = i == active_idx
        dim = len(rows) > 1 and not is_act
        bh = 178
        if y + bh > 1445:
            break
        draw_card(draw, (64, y, 1016, y + bh), theme, is_active=is_act, dim_sibling=dim, radius=24)
        lbl = sanitize_text_for_font(format_usd_display(r.get("label") or r.get("name") or ""))
        before = sanitize_text_for_font(format_usd_display(r.get("before") or "Truyền thống"))
        after = sanitize_text_for_font(format_usd_display(r.get("after") or r.get("value") or "NEWWAY"))
        delta = sanitize_text_for_font(format_usd_display(r.get("delta") or r.get("note") or ""))
        draw.text((96, y + 20), wrap_text(lbl, assets.sans(800, 32), 620, 1)[0], font=assets.sans(800, 32), fill=theme["ink"])
        if delta:
            f_dl = assets.mono(700, 24)
            draw.text((int(984 - _text_w(f_dl, delta)), y + 24), delta, font=f_dl, fill=theme["emerald_bright"])
        # Dual 2D bars
        draw.rounded_rectangle((96, y + 74, 720, y + 100), radius=10, fill=(251, 113, 133, 175))
        draw.text((740, y + 72), wrap_text(before, assets.mono(600, 21), 245, 1)[0], font=assets.mono(600, 21), fill=theme["rose"])
        draw.rounded_rectangle((96, y + 118, 540, y + 146), radius=10, fill=(52, 211, 153, 220))
        draw.text((560, y + 116), wrap_text(after, assets.mono(700, 22), 420, 1)[0], font=assets.mono(700, 22), fill=theme["emerald_bright"])
        y += bh + 18


def _render_hud_field_checklist(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, active_idx: int) -> None:
    y = _draw_slide_title_block(draw, slide, theme, assets, y=170)
    # Tactical HUD telemetry banner
    hud_code = sanitize_text_for_font(slide.get("hud_code") or "FIELD OPS HUD • SOP CHECKLIST")
    draw_card(draw, (64, y, 1016, y + 76), theme, radius=18, fill_override=theme["card_strong"], border_override=(*theme["pulse"], 180))
    draw.text((92, y + 22), hud_code.upper(), font=assets.mono(700, 22), fill=theme["sky"])
    y += 96

    items = slide.get("checks") or slide.get("items") or slide.get("bullets") or []
    for i, it in enumerate(items):
        is_act = i == active_idx
        dim = len(items) > 1 and not is_act
        title = sanitize_text_for_font(format_usd_display(it.get("text") or it.get("title") or ""))
        note = sanitize_text_for_font(format_usd_display(it.get("note") or ""))
        status = sanitize_text_for_font(format_usd_display(it.get("status") or ("VERIFIED" if is_act else "READY")))
        tl = wrap_text(title, assets.sans(800, 33), 650, 2)
        nl = wrap_text(note, assets.sans(500, 24), 650, 1)
        bh = max(118, 42 + len(tl) * 40 + (34 if nl else 0))
        if y + bh > 1445:
            break
        draw_card(draw, (64, y, 1016, y + bh), theme, is_active=is_act, dim_sibling=dim, radius=22)
        draw_icon_badge(draw, 118, y + bh // 2, 54, "✓", theme, assets, is_active=is_act, check_style=True)
        ty = draw_lines(draw, (166, y + 20), tl, assets.sans(800, 33), theme["ink"], 40)
        if nl:
            draw_lines(draw, (166, ty + 4), nl, assets.sans(500, 24), theme["ink_mute"], 32)
        f_st = assets.mono(700, 20)
        sw = int(_text_w(f_st, status)) + 24
        draw.rounded_rectangle((988 - sw, y + 24, 988, y + 60), radius=12, fill=(52, 211, 153, 50), outline=(*theme["emerald_bright"], 180), width=1)
        draw.text((988 - sw + 12, y + 30), status, font=f_st, fill=theme["emerald_bright"])
        y += bh + 16


def _render_cta(canvas: Image.Image, draw: ImageDraw.ImageDraw, slide: dict[str, Any], theme: dict[str, Any], assets: AssetPack, follow_on: bool) -> None:
    cx0, cy0, cx1, cy1 = 64, 380, 1016, 1220
    draw_card(draw, (cx0, cy0, cx1, cy1), theme, radius=32)
    y = cy0 + 70
    if assets.logo_dark is not None:
        logo = assets.logo_dark.copy()
        target_h = 104
        target_w = int(logo.width * (target_h / logo.height))
        logo = logo.resize((target_w, target_h), Image.Resampling.LANCZOS)
        canvas.alpha_composite(logo, ((WIDTH - target_w) // 2, y))
    y += 148

    f_tag = assets.sans(700, 34)
    for ln in wrap_text(format_usd_display(slide.get("tagline") or "Vận tải đa phương thức NEWWAY Logistics"), f_tag, 840, 3):
        tw = _text_w(f_tag, ln)
        draw.text((int((WIDTH - tw) / 2), y), ln, font=f_tag, fill=theme["ink_dim"])
        y += 48
    y += 28

    btn_w, btn_h = 370, 88
    bx0, by0 = (WIDTH - btn_w) // 2, y
    btn_fill = (*theme["emerald"], 255) if follow_on else (*theme["accent"], 255)
    draw.rounded_rectangle((bx0, by0, bx0 + btn_w, by0 + btn_h), radius=44, fill=btn_fill)
    btn_txt = "Following" if follow_on else "Follow +"
    f_btn = assets.sans(800, 38)
    bw = _text_w(f_btn, btn_txt)
    if follow_on:
        draw.text((int(WIDTH / 2 - bw / 2 - 14), by0 + 21), btn_txt, font=f_btn, fill=(255, 255, 255, 255))
        ck_x = int(WIDTH / 2 + bw / 2 + 4)
        ck_y = by0 + 44
        draw.line([(ck_x - 10, ck_y + 2), (ck_x - 2, ck_y + 11), (ck_x + 12, ck_y - 9)], fill=(255, 255, 255, 255), width=5)
    else:
        draw.text((int((WIDTH - bw) / 2), by0 + 21), btn_txt, font=f_btn, fill=(255, 255, 255, 255))
    y = by0 + btn_h + 44

    note = sanitize_text_for_font(format_usd_display(slide.get("note") or ""))
    if note:
        f_nt = assets.sans(500, 26)
        for ln in wrap_text(note, f_nt, 840, 3):
            nw = _text_w(f_nt, ln)
            draw.text((int((WIDTH - nw) / 2), y), ln, font=f_nt, fill=theme["ink_mute"])
            y += 38


_SLIDE_RENDERERS = {
    "hero": _render_hero,
    "bullets": _render_bullets,
    "price_table": _render_price_table,
    "stats": _render_stats,
    "steps": _render_steps,
    "freight_chart": lambda c, d, s, th, a, idx: _render_freight_or_ranking(c, d, s, th, a, idx, ranked=False),
    "bar_ranking": lambda c, d, s, th, a, idx: _render_freight_or_ranking(c, d, s, th, a, idx, ranked=True),
    "press_cutout": _render_press_cutout,
    "versus": _render_versus,
    "timeline": _render_timeline,
    "quote_alert": _render_quote_alert,
    "container_2d_spec": _render_container_2d_spec,
    "incoterm_flow_2d": _render_incoterm_flow_2d,
    "customs_flow_schema": _render_customs_flow_schema,
    "roi_comparison_2d": _render_roi_comparison_2d,
    "hud_field_checklist": _render_hud_field_checklist,
}


def render_static_overlay(
    spec: dict[str, Any],
    slide_idx: int,
    active_focus_idx: int,
    assets: AssetPack,
    follow_on: bool = False,
    include_scrim: bool = True,
) -> Image.Image:
    """Render static RGBA overlay (scrim + header + slide cards + source) for one focus state."""
    slides = spec["slides"]
    slide = slides[slide_idx]
    theme_name = slide.get("theme") if slide.get("theme") in THEMES else detect_theme(spec)
    theme = THEMES[theme_name]

    if include_scrim:
        darken = slide.get("bg_darken", spec.get("bg_darken", 0.58))
        canvas = build_scrim_layer(theme, bg_darken=float(darken))
    else:
        canvas = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas, "RGBA")

    # Header (logo + @handle pill)
    if assets.logo_dark is not None:
        logo = assets.logo_dark.copy()
        lh = 58
        lw = int(logo.width * (lh / logo.height))
        logo = logo.resize((lw, lh), Image.Resampling.LANCZOS)
        canvas.alpha_composite(logo, (64, 68))

    handle = sanitize_text_for_font(spec.get("handle") or "newwaylogisticsjsc")
    f_pill = assets.mono(700, 22)
    pw = int(_text_w(f_pill, handle)) + 64
    px0, py0, px1, py1 = 1016 - pw, 70, 1016, 122
    draw.rounded_rectangle((px0, py0, px1, py1), radius=26, fill=(6, 15, 26, 206), outline=theme["line"], width=2)
    draw.ellipse((px0 + 20, py0 + 20, px0 + 32, py0 + 32), fill=(*theme["accent"], 255))
    draw.text((px0 + 44, py0 + 13), handle, font=f_pill, fill=theme["ink_dim"])

    # Slide body
    typ = str(slide.get("type") or "bullets")
    if typ == "cta":
        _render_cta(canvas, draw, slide, theme, assets, follow_on=follow_on)
    else:
        renderer = _SLIDE_RENDERERS.get(typ, _render_bullets)
        renderer(canvas, draw, slide, theme, assets, active_focus_idx)

    # Source footer
    src_note = sanitize_text_for_font(format_usd_display(spec.get("source_note") or ""))
    if src_note:
        f_src = assets.mono(600, 21)
        lines = wrap_text(src_note, f_src, 960, 1)
        if lines:
            sw = _text_w(f_src, lines[0])
            draw.text((int((WIDTH - sw) / 2), 1786), lines[0], font=f_src, fill=(203, 213, 225, 196))

    return canvas


def paint_karaoke_and_progress(
    base_overlay: Image.Image,
    words: list[str],
    active_word_idx: int,
    progress01: float,
    theme_name: str,
    assets: AssetPack,
    *,
    show_karaoke: bool = True,
) -> Image.Image:
    """Clone cached static overlay and paint word-synced karaoke box + progress bar."""
    theme = THEMES.get(theme_name, THEMES["market_orange"])
    frame = base_overlay.copy()
    draw = ImageDraw.Draw(frame, "RGBA")

    if show_karaoke:
        # Karaoke card
        kx0, ky0, kx1, ky1 = 56, 1488, 1024, 1708
        draw.rounded_rectangle((kx0, ky0, kx1, ky1), radius=30, fill=(4, 11, 19, 226), outline=(255, 255, 255, 42), width=2)

        f_k = assets.sans(800, 42)
        max_line_w = 880
        space_w = _text_w(f_k, " ")
        wrapped: list[list[tuple[int, str, float]]] = []
        cur_line: list[tuple[int, str, float]] = []
        cur_w = 0.0
        for idx, raw_w in enumerate(words):
            w = sanitize_text_for_font(raw_w)
            ww = _text_w(f_k, w)
            add_w = ww if not cur_line else (space_w + ww)
            if cur_line and cur_w + add_w > max_line_w:
                wrapped.append(cur_line)
                cur_line = [(idx, w, ww)]
                cur_w = ww
            else:
                cur_line.append((idx, w, ww))
                cur_w += add_w
        if cur_line:
            wrapped.append(cur_line)
        wrapped = wrapped[:3]

        line_h = 58
        total_h = len(wrapped) * line_h
        start_y = ky0 + (ky1 - ky0 - total_h) // 2
        for row_idx, row_words in enumerate(wrapped):
            row_w = sum(item[2] for item in row_words) + space_w * max(0, len(row_words) - 1)
            wx = (WIDTH - row_w) / 2.0
            wy = start_y + row_idx * line_h
            for wi, wtxt, ww in row_words:
                if wi == active_word_idx:
                    draw.rounded_rectangle((int(wx - 4), int(wy + 34), int(wx + ww + 4), int(wy + 49)), radius=4, fill=(*theme["accent"], 255))
                    col = (255, 255, 255, 255)
                elif wi < active_word_idx:
                    col = (248, 250, 252, 255)
                else:
                    col = (248, 250, 252, 145)
                draw.text((int(wx), int(wy)), wtxt, font=f_k, fill=col)
                wx += ww + space_w

    # Progress bar
    px0, py0, px1, py1 = 56, 1740, 1024, 1750
    draw.rounded_rectangle((px0, py0, px1, py1), radius=5, fill=(255, 255, 255, 34))
    p = max(0.0, min(1.0, float(progress01)))
    if p > 0.0:
        fw = max(12, int((px1 - px0) * p))
        draw.rounded_rectangle((px0, py0, px0 + fw, py1), radius=5, fill=(*theme["accent"], 255))

    return frame


def render_slide_frame(
    spec: dict[str, Any],
    slide_idx: int,
    active_focus_idx: int = 0,
    karaoke_state: tuple[list[str], int] | None = None,
    progress01: float = 0.5,
    assets: AssetPack | None = None,
    follow_on: bool = False,
    slide_timing: dict[str, Any] | None = None,
) -> Image.Image:
    """Convenience single-frame renderer (composited over 2D blueprint or dark slate)."""
    pack = assets or AssetPack()
    spec_disp, _ = normalize_spec_display(spec)
    slide = spec_disp["slides"][slide_idx]
    theme_name = slide.get("theme")
    if theme_name not in THEMES:
        theme_name = detect_theme(spec_disp)
    bg = build_blueprint_backdrop(theme_name)
    ov = render_static_overlay(spec_disp, slide_idx, active_focus_idx, pack, follow_on=follow_on, include_scrim=True)
    silent_cta = is_silent_cta_slide(slide, slide_timing)
    if silent_cta:
        words, active_w = [], 0
    elif karaoke_state is None:
        parts = slide.get("parts") or []
        disp = str(parts[0].get("display") or parts[0].get("tts") or "") if parts else ""
        words = disp.split()
        active_w = min(len(words) - 1, 2) if words else 0
    else:
        words, active_w = karaoke_state
    ov_full = paint_karaoke_and_progress(
        ov,
        words,
        active_w,
        progress01,
        theme_name,
        pack,
        show_karaoke=not silent_cta,
    )
    return Image.alpha_composite(bg, ov_full).convert("RGB")


# ---------- Video Preparation & Chunked Slide Rendering ----------


def _run_cmd(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-900:]}")
    return proc


def _prepare_slide_bg(
    slide: dict[str, Any],
    slide_idx: int,
    slide_dur: float,
    pillar_mode: str,
    theme_name: str,
    slide_tmp: Path,
    repo_root: Path = REPO_ROOT,
) -> tuple[Path, bool, str]:
    """Prepare slide backdrop (`(path, is_video, sha256)`). Computes SHA-256 on B-roll."""
    bg_video = str(slide.get("bg_video") or "").strip()
    if bg_video:
        raw_vid = slide_tmp / f"raw_broll_{slide_idx:02d}.mp4"
        if re.match(r"^https?://", bg_video, re.I):
            _run_cmd(["curl", "-fsSL", "--retry", "3", "--retry-delay", "2", "--max-time", "60", "-A", USER_AGENT, "-o", str(raw_vid), bg_video], timeout=90)
        else:
            local_v = Path(bg_video[7:] if bg_video.lower().startswith("file://") else bg_video)
            if not local_v.is_absolute():
                local_v = (repo_root / local_v).resolve()
            if not local_v.is_file():
                raise FileNotFoundError(f"Slide {slide_idx + 1} local bg_video not found: {local_v}")
            shutil.copy2(local_v, raw_vid)

        sha = broll_registry.compute_file_sha256(raw_vid)
        pr = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nk=1:nw=1", str(raw_vid)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        src_dur = 5.0
        try:
            d = float((pr.stdout or "").strip())
            if d > 0.2:
                src_dur = d
        except Exception:
            pass
        loop_n = max(0, math.ceil((slide_dur + 0.3) / src_dur) - 1)
        norm_vid = slide_tmp / f"norm_bg_{slide_idx:02d}.mp4"
        cmd = ["ffmpeg", "-v", "error", "-y"]
        if loop_n > 0:
            cmd += ["-stream_loop", str(loop_n)]
        cmd += [
            "-i",
            str(raw_vid),
            "-vf",
            f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,crop={WIDTH}:{HEIGHT},setsar=1,fps={FPS}",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-threads",
            "2",
            "-t",
            f"{slide_dur:.4f}",
            str(norm_vid),
        ]
        _run_cmd(cmd, timeout=180)
        raw_vid.unlink(missing_ok=True)
        return norm_vid, True, sha

    bg_png = slide_tmp / f"bg_{slide_idx:02d}.png"
    if pillar_mode == "blueprint_2d" and not slide.get("bg_url"):
        build_blueprint_backdrop(theme_name).convert("RGB").save(bg_png)
        return bg_png, False, ""

    bg_url = str(slide.get("bg_url") or "").strip()
    if bg_url:
        raw_img = slide_tmp / f"raw_img_{slide_idx:02d}"
        if re.match(r"^https?://", bg_url, re.I):
            _run_cmd(["curl", "-fsSL", "--max-time", "30", "-A", USER_AGENT, "-o", str(raw_img), bg_url], timeout=45)
        else:
            local_i = Path(bg_url[7:] if bg_url.lower().startswith("file://") else bg_url)
            if not local_i.is_absolute():
                local_i = (repo_root / local_i).resolve()
            shutil.copy2(local_i, raw_img)
        sha = broll_registry.compute_file_sha256(raw_img)
        _run_cmd(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(raw_img),
                "-vf",
                f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,crop={WIDTH}:{HEIGHT},setsar=1",
                "-frames:v",
                "1",
                str(bg_png),
            ],
            timeout=30,
        )
        raw_img.unlink(missing_ok=True)
        return bg_png, False, sha

    fallback = repo_root / "templates" / "nw_reel_v2" / "assets" / "bg" / f"{slide.get('bg') or 'port_aerial'}.jpg"
    if fallback.is_file():
        im = Image.open(fallback).convert("RGB")
        scale = max(WIDTH / im.width, HEIGHT / im.height)
        nw, nh = int(round(im.width * scale)), int(round(im.height * scale))
        im = im.resize((nw, nh), Image.Resampling.LANCZOS)
        left = (nw - WIDTH) // 2
        top = (nh - HEIGHT) // 2
        im.crop((left, top, left + WIDTH, top + HEIGHT)).save(bg_png)
    else:
        build_blueprint_backdrop(theme_name).convert("RGB").save(bg_png)
    return bg_png, False, ""


def _collect_slide_event_times(
    slide: dict[str, Any],
    slide_timing: dict[str, Any],
    sched: list[float],
    st: float,
    en: float,
) -> list[float]:
    """Build sorted keyframe timestamps covering highlight transitions + karaoke words + CTA."""
    pts: set[float] = {round(st, 4)}
    for ts in sched:
        if st < ts < en - 0.03:
            pts.add(round(ts, 4))

    for part in slide_timing.get("parts") or []:
        p_st = float(part["start_s"])
        p_se = float(part["speech_end_s"])
        words = [w for w in str(part.get("display") or "").split() if w]
        weights = [max(2, len(re.sub(r"[^\w]", "", w)) + 1) for w in words]
        tot = sum(weights) or 1
        sp = max(0.001, p_se - p_st)
        acc = 0.0
        for wt in weights:
            ts = p_st + (acc / tot) * sp
            if st < ts < en - 0.03:
                pts.add(round(ts, 4))
            acc += wt
        if st < p_se < en - 0.03:
            pts.add(round(p_se, 4))

    if slide.get("type") == "cta":
        follow_t = st + (en - st) * 0.58
        if st < follow_t < en - 0.03:
            pts.add(round(follow_t, 4))

    ordered = sorted(pts)
    # Coalesce events closer than 1 frame (1/30s)
    dedup: list[float] = []
    for t in ordered:
        if not dedup or (t - dedup[-1]) >= (0.9 / FPS):
            dedup.append(t)
    return dedup


def _render_slide_chunk(
    spec: dict[str, Any],
    timings: dict[str, Any],
    slide_idx: int,
    pillar_mode: str,
    global_theme: str,
    assets: AssetPack,
    work_dir: Path,
    out_slide_mp4: Path,
    repo_root: Path = REPO_ROOT,
) -> str:
    """Render one slide cleanly in an isolated temp folder and free memory immediately."""
    slide = spec["slides"][slide_idx]
    sl_t = timings["slides"][slide_idx]
    st = float(sl_t["start_s"])
    en = float(sl_t["end_s"])
    total_s = float(timings["total_s"])
    f_start = int(round(st * FPS))
    f_end = int(round(en * FPS))
    n_frames = max(1, f_end - f_start)
    slide_dur = n_frames / FPS
    theme_name = slide.get("theme") if slide.get("theme") in THEMES else global_theme

    slide_tmp = work_dir / f"slide_tmp_{slide_idx:02d}"
    slide_tmp.mkdir(parents=True, exist_ok=True)
    try:
        bg_path, is_video_bg, sha = _prepare_slide_bg(
            slide, slide_idx, slide_dur, pillar_mode, theme_name, slide_tmp, repo_root=repo_root
        )
        sched = compute_slide_schedule(slide, sl_t)
        events = _collect_slide_event_times(slide, sl_t, sched, st, en)

        static_cache: dict[tuple[int, bool], Image.Image] = {}
        ov_entries: list[tuple[Path, float]] = []
        silent_cta = is_silent_cta_slide(slide, sl_t)
        for k, ev_t in enumerate(events):
            next_t = events[k + 1] if k + 1 < len(events) else en
            dur_k = max(1.0 / FPS, next_t - ev_t)
            focus_idx = active_focus_at(sched, ev_t + 0.002)
            follow_on = slide.get("type") == "cta" and ((ev_t - st) / max(0.001, en - st)) > 0.58
            cache_key = (focus_idx, follow_on)
            if cache_key not in static_cache:
                static_cache[cache_key] = render_static_overlay(
                    spec, slide_idx, focus_idx, assets, follow_on=follow_on, include_scrim=True
                )
            if silent_cta:
                words, act_w = [], 0
            else:
                _, words, act_w = karaoke_state_at(timings, ev_t + 0.002)
            prog01 = min(1.0, max(0.0, ev_t / max(0.001, total_s)))
            ov_img = paint_karaoke_and_progress(
                static_cache[cache_key],
                words,
                act_w,
                prog01,
                theme_name,
                assets,
                show_karaoke=not silent_cta,
            )
            ov_path = slide_tmp / f"ov_{k:04d}.png"
            ov_img.save(ov_path, format="PNG", compress_level=1)
            ov_entries.append((ov_path, dur_k))

        concat_txt = slide_tmp / "ov_concat.txt"
        lines = ["ffconcat version 1.0"]
        for ov_p, dur_k in ov_entries:
            lines.append(f"file '{ov_p.as_posix()}'")
            lines.append(f"duration {dur_k:.6f}")
        lines.append(f"file '{ov_entries[-1][0].as_posix()}'")
        concat_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")

        bg_input = ["-i", str(bg_path)] if is_video_bg else ["-loop", "1", "-framerate", str(FPS), "-t", f"{slide_dur:.6f}", "-i", str(bg_path)]
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            *bg_input,
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_txt),
            "-filter_complex",
            f"[0:v]fps={FPS},format=yuv420p[bg];[1:v]fps={FPS},format=rgba,tpad=stop_mode=clone:stop_duration=0.5[ov];[bg][ov]overlay=0:0:shortest=1,format=yuv420p[out]",
            "-map",
            "[out]",
            "-r",
            str(FPS),
            "-frames:v",
            str(n_frames),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-video_track_timescale",
            "30000",
            "-threads",
            "2",
            str(out_slide_mp4),
        ]
        _run_cmd(cmd, timeout=240)
        static_cache.clear()
        return sha
    finally:
        shutil.rmtree(slide_tmp, ignore_errors=True)
        gc.collect()


# ---------- QA Grid, Thumbnail & Upload Hooks ----------


def generate_qa_grid_and_thumb(
    mp4_path: Path,
    duration_s: float,
    qa_grid_path: Path,
    thumb_path: Path,
    assets: AssetPack,
    work_dir: Path,
) -> None:
    """Sample 25%, 50%, 75%, and end-frame to build `_qa_grid.png` and `_thumb.jpg`."""
    end_t = max(0.0, duration_s - 0.15)
    samples = [
        ("25%", max(0.0, duration_s * 0.25)),
        ("50%", max(0.0, duration_s * 0.50)),
        ("75%", max(0.0, duration_s * 0.75)),
        ("END", end_t),
    ]
    grid = Image.new("RGB", (WIDTH, HEIGHT), (5, 13, 21))
    draw = ImageDraw.Draw(grid)
    f_lbl = assets.mono(700, 22)

    panel_w, panel_h = WIDTH // 2, HEIGHT // 2
    positions = [(0, 0), (panel_w, 0), (0, panel_h), (panel_w, panel_h)]

    for idx, ((tag, ts), (gx, gy)) in enumerate(zip(samples, positions)):
        shot_p = work_dir / f"qa_panel_{idx}.png"
        _run_cmd(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-ss",
                f"{ts:.3f}",
                "-i",
                str(mp4_path),
                "-frames:v",
                "1",
                str(shot_p),
            ],
            timeout=30,
        )
        im = Image.open(shot_p).convert("RGB")
        if tag == "END":
            thumb_path.parent.mkdir(parents=True, exist_ok=True)
            im.save(thumb_path, format="JPEG", quality=92)
        panel = im.resize((panel_w, panel_h), Image.Resampling.LANCZOS)
        grid.paste(panel, (gx, gy))
        lbl = f"{tag} (t={ts:.2f}s)"
        lw = int(_text_w(f_lbl, lbl)) + 24
        draw.rectangle((gx + 12, gy + 12, gx + 12 + lw, gy + 48), fill=(5, 13, 21))
        draw.text((gx + 24, gy + 18), lbl, font=f_lbl, fill=(255, 140, 66))
        shot_p.unlink(missing_ok=True)

    # Grid separator lines
    draw.line([(panel_w, 0), (panel_w, HEIGHT)], fill=(255, 107, 26), width=2)
    draw.line([(0, panel_h), (WIDTH, panel_h)], fill=(255, 107, 26), width=2)
    qa_grid_path.parent.mkdir(parents=True, exist_ok=True)
    grid.save(qa_grid_path, format="PNG")


def run_qa_gate(
    mp4_path: Path,
    duration_s: float,
    qa_json_path: Path,
    *,
    spec_path: Path | None = None,
) -> dict[str, Any]:
    cmd = [
        sys.executable,
        str(SCRIPTS_DIR / "qa.py"),
        "video",
        str(mp4_path),
        "--width",
        str(WIDTH),
        "--height",
        str(HEIGHT),
        "--fps",
        str(FPS),
        "--duration",
        f"{duration_s:.3f}",
        "--require-audio",
        "--lufs",
        str(TARGET_LUFS),
        "--lufs-tol",
        "1.5",
        "--out",
        str(qa_json_path),
    ]
    if spec_path is not None and spec_path.is_file():
        cmd.extend(["--spec", str(spec_path)])
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if qa_json_path.is_file():
        qa = json.loads(qa_json_path.read_text(encoding="utf-8"))
        if proc.returncode != 0:
            qa["pass"] = False
        return qa
    raise RuntimeError(f"qa.py failed without JSON output: {proc.stderr[-500:]}")


def run_upload_hook(
    hook: str,
    artifacts: list[tuple[Path, str]],
    reel_id: str,
    folder_id: str = "",
    repo_root: Path = REPO_ROOT,
) -> list[dict[str, Any]]:
    """Upload finished outputs to Google Drive (`results_uploader`, `rclone`, or `gdrive_cli`)."""
    results: list[dict[str, Any]] = []
    if hook == "none":
        return results

    for fpath, mime in artifacts:
        if not fpath.is_file():
            continue
        if hook == "results_uploader":
            cmd = ["bash", str(repo_root / "scripts" / "gha_upload_to_results.sh"), str(fpath), mime, f"VM_{reel_id}_{fpath.name}"]
        elif hook == "rclone":
            cmd = ["bash", str(repo_root / "scripts" / "drive.sh"), "upload", str(fpath), f"{reel_id}/{fpath.name}"]
        elif hook == "gdrive_cli":
            if not folder_id:
                raise ValueError("--upload-folder-id is required for --upload-hook gdrive_cli")
            cmd = ["gdrive", "mutate", "upload", str(fpath), "--parent", folder_id, "--mime-type", mime]
        else:
            raise ValueError(f"Unsupported upload hook: {hook}")

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        results.append(
            {
                "file": fpath.name,
                "hook": hook,
                "ok": proc.returncode == 0,
                "stdout": proc.stdout.strip()[-300:],
                "stderr": proc.stderr.strip()[-300:],
            }
        )
    return results


# ---------- End-to-End VM Render Entrypoint ----------


def render_reel_vm(
    spec_raw: dict[str, Any],
    timings: dict[str, Any],
    voice_wav: Path,
    out_dir: Path,
    *,
    registry_path: Path | None = None,
    tmp_dir: str | Path | None = None,
    skip_tts_guard: bool = False,
    upload_hook: str = "none",
    upload_folder_id: str = "",
    purge_local_after_upload: bool = False,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Render full 1080x1920 @ 30fps broadcast MP4 + QA grid + thumb + QA + registry record."""
    t_start = time.perf_counter()
    resolved_tmp = configure_tmp_dir(tmp_dir)

    spec = unwrap_rich_spec(spec_raw)
    # Fail-closed OPSEC lint ALWAYS runs (cannot be bypassed by --skip-tts-guard)
    opsec_guard.enforce_spec_opsec(spec)
    slides = spec.get("slides") or []
    if not slides:
        raise ValueError("Spec contains no slides")
    if len(timings.get("slides") or []) != len(slides):
        raise ValueError("Timings slide count does not match spec slide count")

    if not skip_tts_guard:
        guard = vn_tts_guard.audit_spec(spec, require_geo=False)
        if not guard["pass"]:
            raise ValueError("VN_TTS_GUARD_FAILED: " + " | ".join(guard["errors"]))

    # Fail-closed B-roll check BEFORE rendering
    reg_obj = None
    if registry_path is not None:
        reg_obj = broll_registry.load_registry(registry_path, allow_missing=False)
        pre_check = broll_registry.check_spec_unique(spec, reg_obj)
        if not pre_check["pass"]:
            raise broll_registry.RegistryConflictError("; ".join(pre_check["errors"]))

    spec, timings = normalize_spec_display(spec, timings)
    assert timings is not None

    reel_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(spec.get("reel_id") or "VM_REEL"))
    tpl_id, pillar = resolve_template_pillar(spec)
    theme_name = detect_theme(spec)
    bgm_mood, bgm_path = resolve_bgm_path(spec, repo_root=repo_root)
    total_s = float(timings["total_s"])

    out_dir.mkdir(parents=True, exist_ok=True)
    mp4_path = out_dir / f"{reel_id}__reels.mp4"
    qa_grid_path = out_dir / f"{reel_id}__qa_grid.png"
    thumb_path = out_dir / f"{reel_id}__thumb.jpg"
    qa_json_path = out_dir / f"{reel_id}__qa.json"
    manifest_path = out_dir / f"{reel_id}__manifest.json"

    sha256_by_slide: dict[int, str] = {}
    with tempfile.TemporaryDirectory(prefix="nw_vm_render_", dir=str(resolved_tmp)) as td:
        work_dir = Path(td)
        assets = AssetPack(template_dir=repo_root / "templates" / "nw_reel_v2", work_dir=work_dir)
        slide_mp4s: list[Path] = []
        for idx in range(len(slides)):
            s_mp4 = work_dir / f"slide_{idx:02d}.mp4"
            sha = _render_slide_chunk(
                spec,
                timings,
                idx,
                pillar["mode"],
                theme_name,
                assets,
                work_dir,
                s_mp4,
                repo_root=repo_root,
            )
            if sha:
                sha256_by_slide[idx + 1] = sha
            slide_mp4s.append(s_mp4)

        # Re-check SHA-256 uniqueness on materialized B-roll BEFORE finalizing/recording
        if reg_obj is not None and sha256_by_slide:
            post_sha_check = broll_registry.check_spec_unique(spec, reg_obj, sha256_by_slide=sha256_by_slide)
            if not post_sha_check["pass"]:
                raise broll_registry.RegistryConflictError("; ".join(post_sha_check["errors"]))

        concat_file = work_dir / "slides.txt"
        concat_file.write_text("".join(f"file '{p.as_posix()}'\n" for p in slide_mp4s), encoding="utf-8")
        silent_mp4 = work_dir / "silent.mp4"
        _run_cmd(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file), "-c", "copy", str(silent_mp4)], timeout=180)
        for p in slide_mp4s:
            p.unlink(missing_ok=True)

        audio_master = work_dir / "audio_master.wav"
        mix_info = mix_broadcast_audio.mix_broadcast(
            voice_wav,
            bgm_path,
            total_s,
            audio_master,
            target_lufs=TARGET_LUFS,
            bgm_rel_db=-10.5,
        )

        _run_cmd(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(silent_mp4),
                "-i",
                str(audio_master),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "libx264",
                "-profile:v",
                "high",
                "-level:v",
                "4.2",
                "-pix_fmt",
                "yuv420p",
                "-crf",
                "23",
                "-maxrate",
                "2100k",
                "-bufsize",
                "4200k",
                "-preset",
                "medium",
                "-t",
                f"{total_s:.4f}",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-movflags",
                "+faststart",
                str(mp4_path),
            ],
            timeout=240,
        )

        if mp4_path.stat().st_size > 34_000_000:
            v_kbps = max(900, int((31 * 8 * 1024) / max(1.0, total_s) - 196))
            _run_cmd(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    "-i",
                    str(silent_mp4),
                    "-i",
                    str(audio_master),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-c:v",
                    "libx264",
                    "-profile:v",
                    "high",
                    "-level:v",
                    "4.2",
                    "-pix_fmt",
                    "yuv420p",
                    "-b:v",
                    f"{v_kbps}k",
                    "-maxrate",
                    f"{v_kbps + 300}k",
                    "-bufsize",
                    f"{v_kbps * 2}k",
                    "-preset",
                    "medium",
                    "-t",
                    f"{total_s:.4f}",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-movflags",
                    "+faststart",
                    str(mp4_path),
                ],
                timeout=240,
            )

        generate_qa_grid_and_thumb(mp4_path, total_s, qa_grid_path, thumb_path, assets, work_dir)
        qa_spec_path = work_dir / "qa_spec.json"
        qa_spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        qa_result = run_qa_gate(mp4_path, total_s, qa_json_path, spec_path=qa_spec_path)
    qa_passed = bool(qa_result.get("pass"))

    registry_record = None
    if registry_path is not None and qa_passed:
        registry_record = broll_registry.record_spec_usage(
            spec,
            registry_path,
            qa_passed=True,
            sha256_by_slide=sha256_by_slide,
            task_id=reel_id,
            ephemeral_purged=True,
        )

    media_entries = broll_registry.extract_spec_media(spec, sha256_by_slide=sha256_by_slide)
    lifecycle_rows = broll_registry.format_media_lifecycle_rows(
        spec,
        entries=media_entries,
        task_id=reel_id,
        qa_verdict="PASS" if qa_passed else "FAIL",
        ephemeral_status="PURGED_0MB_VPS",
    )

    render_sec = round(time.perf_counter() - t_start, 3)
    manifest: dict[str, Any] = {
        "schema": "nw-vm-render-manifest-v1",
        "reel_id": reel_id,
        "template_id": tpl_id,
        "pillar_mode": pillar["mode"],
        "theme": theme_name,
        "bgm_mood": bgm_mood,
        "renderer": "pillow_ffmpeg_vm",
        "browser_engine": "none",
        "duration_s": round(total_s, 3),
        "render_sec": render_sec,
        "peak_rss_mib": get_peak_rss_mib(),
        "audio_mix": mix_info,
        "qa": qa_result,
        "registry_record": registry_record,
        "media_lifecycle_headers": broll_registry.MEDIA_LIFECYCLE_HEADERS,
        "media_lifecycle_rows": lifecycle_rows,
        "artifacts": {
            "mp4": {"path": str(mp4_path), "bytes": mp4_path.stat().st_size, "sha256": broll_registry.compute_file_sha256(mp4_path)},
            "qa_grid": {"path": str(qa_grid_path), "bytes": qa_grid_path.stat().st_size},
            "thumb": {"path": str(thumb_path), "bytes": thumb_path.stat().st_size},
            "qa_json": {"path": str(qa_json_path), "bytes": qa_json_path.stat().st_size},
            "manifest": {"path": str(manifest_path)},
        },
        "upload": [],
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    upload_results = run_upload_hook(
        upload_hook,
        [
            (mp4_path, "video/mp4"),
            (qa_grid_path, "image/png"),
            (thumb_path, "image/jpeg"),
            (qa_json_path, "application/json"),
            (manifest_path, "application/json"),
        ],
        reel_id=reel_id,
        folder_id=upload_folder_id,
        repo_root=repo_root,
    )
    if upload_results:
        manifest["upload"] = upload_results
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if purge_local_after_upload and upload_hook != "none" and upload_results and all(u["ok"] for u in upload_results):
        for p in (mp4_path, qa_grid_path, thumb_path, qa_json_path, manifest_path):
            p.unlink(missing_ok=True)
        manifest["local_purged"] = True

    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description="Pure VM Muse 0%-Browser Broadcast Renderer")
    ap.add_argument("--spec", required=True, help="Path to reel.json")
    ap.add_argument("--timings", required=True, help="Path to timings.json")
    ap.add_argument("--voice", required=True, help="Path to 48kHz/24kHz voice WAV")
    ap.add_argument("--out-dir", required=True, help="Output directory")
    ap.add_argument("--registry", default="", help="Optional MEDIA_USAGE_REGISTRY.json (fail-closed MAX_USES=1)")
    ap.add_argument("--tmp-dir", default="", help="Custom TMPDIR outside system tmpfs")
    ap.add_argument("--skip-tts-guard", action="store_true", help="Skip vn_tts_guard pre-flight check")
    ap.add_argument("--upload-hook", default="none", choices=["none", "results_uploader", "rclone", "gdrive_cli"])
    ap.add_argument("--upload-folder-id", default="", help="Drive folder ID when --upload-hook gdrive_cli")
    ap.add_argument("--purge-local-after-upload", action="store_true", help="Remove local files once 100%% uploaded to Drive")
    a = ap.parse_args()

    spec_raw = json.loads(Path(a.spec).read_text(encoding="utf-8-sig"))
    timings = json.loads(Path(a.timings).read_text(encoding="utf-8-sig"))
    res = render_reel_vm(
        spec_raw,
        timings,
        Path(a.voice),
        Path(a.out_dir),
        registry_path=Path(a.registry) if a.registry else None,
        tmp_dir=a.tmp_dir or None,
        skip_tts_guard=a.skip_tts_guard,
        upload_hook=a.upload_hook,
        upload_folder_id=a.upload_folder_id,
        purge_local_after_upload=a.purge_local_after_upload,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if not res["qa"]["pass"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
