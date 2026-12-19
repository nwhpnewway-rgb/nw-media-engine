#!/usr/bin/env python3
"""NEWWAY Reel v2 / Broadcast v3.0 builder — script spec (reel.json) -> TTS shards -> timings -> HyperFrames project.

Sub-commands
  shards      : split the spec's karaoke parts into N TTS shard files (one part per line) + parts.json
  assemble    : join per-part WAVs (chunk_XX.wav) with natural pauses -> raw voice WAV + timings.json
  fake-timings: estimate timings from text length (local preview without TTS)
  build       : copy templates/nw_reel_v2, download & normalize ephemeral motion B-roll videos
                (`bg_video`), unique photos (`bg_url`), and brand/bag thumbnails (`thumb_url`) into
                local `assets/` (0 MB on GDrive), statically inject `<video data-start data-duration>`
                for deterministic 30fps HyperFrames rendering, and write `bgm_config.json`.
"""
import argparse
import base64
import gzip
import html as html_lib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from display_format import (  # noqa: E402
    compact_display_label,
    estimate_single_line_px,
    format_usd_display,
    make_cue,
    norm_vi,
    normalize_spec_display,
)
import opsec_guard  # noqa: E402

SR = 24000
FPS = 30
LEAD_IN = 0.20     # silence before first sentence
INTRA = 0.28       # pause between the 2 parts of one slide
INTER = 0.50       # pause at slide change
TAIL = 1.40        # hold on the CTA after the last word
XF = 0.45          # crossfade duration between slides

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def load_spec(path):
    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    assert spec.get("slides"), "spec has no slides"
    for i, s in enumerate(spec["slides"], 1):
        is_silent_cta = s.get("type") == "cta" and bool(s.get("silent"))
        parts = s.get("parts")
        if is_silent_cta:
            if parts is None:
                s["parts"] = []
                parts = []
            assert isinstance(parts, list) and len(parts) == 0, f"slide {i}: silent cta must have empty parts"
        else:
            assert parts, f"slide {i} has no parts"
        for p in parts:
            assert p.get("display") and p.get("tts"), f"slide {i}: part needs display + tts"
            assert "\n" not in p["tts"], "tts must be single-line"
    return spec


def flat_parts(spec):
    out = []
    for si, s in enumerate(spec["slides"]):
        for pi, p in enumerate(s.get("parts") or []):
            out.append({"index": len(out), "slide": si, "part": pi, "display": p["display"].strip(), "tts": p["tts"].strip()})
    return out


def cmd_shards(a):
    spec = load_spec(a.spec)
    parts = flat_parts(spec)
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    n = max(1, min(a.shards, len(parts)))
    # balance by characters (greedy, contiguous blocks keep order simple)
    total = sum(len(p["tts"]) for p in parts)
    target = total / n
    shards, cur, acc = [], [], 0
    for p in parts:
        if cur and acc + len(p["tts"]) / 2 > target * (len(shards) + 1) and len(shards) < n - 1:
            shards.append(cur)
            cur = []
        cur.append(p)
        acc += len(p["tts"])
    shards.append(cur)
    manifest = []
    for k, sh in enumerate(shards):
        (out / f"shard_{k}.txt").write_text("\n".join(p["tts"] for p in sh) + "\n", encoding="utf-8")
        manifest.append({"shard": k, "offset": sh[0]["index"], "count": len(sh), "chars": sum(len(p["tts"]) for p in sh)})
    (out / "parts.json").write_text(json.dumps({"parts": parts, "shards": manifest}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False))
    # matrix helper for GitHub Actions
    print("MATRIX=" + json.dumps([m["shard"] for m in manifest]))


def read_pcm16(path):
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == SR and w.getnchannels() == 1 and w.getsampwidth() == 2, f"{path}: need 24k mono s16"
        return w.readframes(w.getnframes())


def build_timings(spec, durations):
    """durations[i] = speech seconds of flat part i -> timings dict (all seconds)."""
    parts = flat_parts(spec)
    t = LEAD_IN
    slides = []
    k = 0
    n_sl = len(spec["slides"])
    for si, s in enumerate(spec["slides"]):
        st = 0.0 if si == 0 else t
        sl_parts = s.get("parts") or []
        if s.get("type") == "cta" and not sl_parts:
            raw_h = s.get("hold_s")
            hold = max(1.5, min(5.0, float(2.8 if (raw_h is None or raw_h == "") else raw_h)))
            t = st + hold
            slides.append({"start_s": round(st, 3), "end_s": round(t, 3), "parts": [], "silent": True})
            continue
        plist = []
        for pi, _ in enumerate(sl_parts):
            d = durations[k]
            p_start = t
            speech_end = t + d
            last_in_slide = pi == len(sl_parts) - 1
            pause = (TAIL if si == n_sl - 1 else INTER) if last_in_slide else INTRA
            t = speech_end + pause
            plist.append({"start_s": round(p_start, 3), "speech_end_s": round(speech_end, 3), "end_s": round(t, 3),
                          "display": format_usd_display(parts[k]["display"])})
            k += 1
        slides.append({"start_s": round(st, 3), "end_s": round(t, 3), "parts": plist})
    total = math.ceil(t * FPS) / FPS
    slides[-1]["end_s"] = round(total, 3)
    if slides[-1]["parts"]:
        slides[-1]["parts"][-1]["end_s"] = round(total, 3)
    return {"fps": FPS, "total_s": round(total, 3), "lead_in": LEAD_IN, "intra": INTRA, "inter": INTER, "tail": TAIL,
            "slides": slides}


def cmd_assemble(a):
    spec = load_spec(a.spec)
    parts = flat_parts(spec)
    cdir = Path(a.chunks_dir)
    pcms = [read_pcm16(cdir / f"chunk_{p['index']:02d}.wav") for p in parts]
    durs = [len(x) / 2 / SR for x in pcms]
    tm = build_timings(spec, durs)
    buf = bytearray()
    k = 0
    for s in tm["slides"]:
        for p in s.get("parts") or []:
            pos = int(round(p["start_s"] * SR)) * 2
            if len(buf) < pos:
                buf.extend(b"\x00" * (pos - len(buf)))
            buf.extend(pcms[k])
            k += 1
    end = int(round(tm["total_s"] * SR)) * 2
    buf.extend(b"\x00" * max(0, end - len(buf)))
    del buf[end:]
    with wave.open(a.out_wav, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(bytes(buf))
    tm["speech_s"] = round(sum(durs), 3)
    tm["part_durations_s"] = [round(d, 3) for d in durs]
    Path(a.out_timings).write_text(json.dumps(tm, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"total_s": tm["total_s"], "speech_s": tm["speech_s"], "parts": len(durs)}))


def cmd_fake(a):
    spec = load_spec(a.spec)
    durs = [max(2.0, len(p["tts"]) / a.cps) for p in flat_parts(spec)]
    tm = build_timings(spec, durs)
    tm["estimated"] = True
    Path(a.out_timings).write_text(json.dumps(tm, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"total_s": tm["total_s"]}))


# ---------- Broadcast v3.0 Ephemeral Media Downloader & Static HTML Video Injector ----------

RICH_SPEC_RE = re.compile(r"(<script>\s*window\.__RICH_SPEC\s*=\s*)(\{.*?\})(\s*;\s*</script>)", re.S)


def _extract_rich_spec(html_text):
    m = RICH_SPEC_RE.search(html_text)
    if not m:
        return None, None
    try:
        return json.loads(m.group(2)), m
    except Exception as e:
        print(f"WARN: failed to parse window.__RICH_SPEC: {e}")
        return None, None


def _curl_download(url, dst_path, timeout=45):
    proc = subprocess.run(
        ["curl", "-fsSL", "--retry", "3", "--retry-delay", "2", "--max-time", str(timeout),
         "-A", UA, "-o", str(dst_path), url],
        capture_output=True, text=True,
    )
    return proc.returncode == 0 and dst_path.exists() and dst_path.stat().st_size > 1024


def _prep_video_broll(idx, url, target_dur, bg_dir, tmp_dir):
    raw_mp4 = tmp_dir / f"raw_vid_{idx:02d}.mp4"
    out_mp4 = bg_dir / f"vid_{idx:02d}.mp4"
    out_poster = bg_dir / f"vid_{idx:02d}_poster.jpg"
    try:
        if not _curl_download(url, raw_mp4, timeout=50):
            print(f"WARN: slide {idx} bg_video download failed: {url}")
            return None, None
        clip_len = round(max(2.0, target_dur + 0.75), 3)
        # Probe source duration so we only loop a finite number of times (NEVER infinite -stream_loop -1)
        src_dur = 10.0
        pr = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nk=1:nw=1", str(raw_mp4)],
            capture_output=True, text=True, timeout=15,
        )
        try:
            d_val = float((pr.stdout or "").strip())
            if d_val > 0.5:
                src_dur = d_val
        except Exception:
            pass
        loop_n = max(0, math.ceil((clip_len + 0.5) / src_dur) - 1)
        # Normalize to 720x1280 @ 30fps (matches native 720p B-roll height, ultra-fast transcode & low Chromium RSS),
        # dense keyframes (-g 15) for deterministic HyperFrames seeking, muted (-an)
        cmd = ["ffmpeg", "-v", "error", "-y"]
        if loop_n > 0:
            cmd += ["-stream_loop", str(loop_n)]
        cmd += [
            "-i", str(raw_mp4),
            "-vf", "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,setsar=1,fps=30",
            "-an", "-c:v", "libx264", "-preset", "superfast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-g", "15", "-threads", "2", "-movflags", "+faststart",
            "-t", str(clip_len),
            str(out_mp4),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or not out_mp4.exists() or out_mp4.stat().st_size < 4096:
            print(f"WARN: slide {idx} bg_video transcode failed: {r.stderr[:240]}")
            return None, None
        subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-ss", "0.2", "-i", str(out_mp4),
            "-frames:v", "1", "-q:v", "4", str(out_poster),
        ], capture_output=True, text=True, timeout=20)
        return f"assets/bg/{out_mp4.name}", (f"assets/bg/{out_poster.name}" if out_poster.exists() else None)
    except Exception as e:
        print(f"WARN: slide {idx} bg_video error: {e}")
        return None, None
    finally:
        if raw_mp4.exists():
            raw_mp4.unlink(missing_ok=True)


def _prep_bg_image(idx, url, bg_dir, tmp_dir):
    raw_img = tmp_dir / f"raw_img_{idx:02d}"
    out_jpg = bg_dir / f"img_{idx:02d}.jpg"
    try:
        if not _curl_download(url, raw_img, timeout=30):
            print(f"WARN: slide {idx} bg_url download failed: {url}")
            return None
        r = subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-i", str(raw_img),
            "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1",
            "-frames:v", "1", "-q:v", "3", str(out_jpg),
        ], capture_output=True, text=True, timeout=30)
        if r.returncode != 0 or not out_jpg.exists() or out_jpg.stat().st_size < 2048:
            print(f"WARN: slide {idx} bg_url convert failed: {r.stderr[:200]}")
            return None
        return f"assets/bg/{out_jpg.name}"
    except Exception as e:
        print(f"WARN: slide {idx} bg_url error: {e}")
        return None
    finally:
        if raw_img.exists():
            raw_img.unlink(missing_ok=True)


def _prep_thumb_image(si, ri, url, thumbs_dir, tmp_dir):
    raw_img = tmp_dir / f"raw_th_{si:02d}_{ri:02d}"
    out_png = thumbs_dir / f"thumb_{si:02d}_{ri:02d}.png"
    try:
        if not _curl_download(url, raw_img, timeout=25):
            print(f"WARN: slide {si} row {ri} thumb_url download failed: {url}")
            return None
        r = subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-i", str(raw_img),
            "-vf", "scale=260:300:force_original_aspect_ratio=decrease",
            "-frames:v", "1", str(out_png),
        ], capture_output=True, text=True, timeout=25)
        if r.returncode != 0 or not out_png.exists() or out_png.stat().st_size < 512:
            print(f"WARN: slide {si} row {ri} thumb_url convert failed: {r.stderr[:200]}")
            return None
        return f"assets/thumbs/{out_png.name}"
    except Exception as e:
        print(f"WARN: slide {si} row {ri} thumb_url error: {e}")
        return None
    finally:
        if raw_img.exists():
            raw_img.unlink(missing_ok=True)


def _resolve_bgm_config(spec, rich_spec):
    active = rich_spec or spec
    mood = str(active.get("bgm_mood") or spec.get("bgm_mood") or "auto").strip().lower()
    if mood == "none":
        return {"bgm_enabled": False, "bgm_mood": "none", "bgm_path": ""}
    if mood not in ("news_cnn", "market_pulse", "breaking_news"):
        tpl_id = str(active.get("template_id") or active.get("_template_id") or spec.get("_template_id") or "").upper()
        theme = str(active.get("theme") or spec.get("theme") or "").lower()
        if "FERTILISER" in tpl_id or "TPL_02" in tpl_id:
            mood = "market_pulse"
        elif theme == "breaking_red":
            mood = "breaking_news"
        else:
            mood = "news_cnn"
    return {"bgm_enabled": True, "bgm_mood": mood, "bgm_path": f"assets/bgm/{mood}.mp3"}


# ---------- Broadcast v3.1 Static Slide HTML Builder (Pre-baked Typography & USD Format) ----------

_TREND_TXT = {"flat": "→ đi ngang", "up": "▲ tăng", "down": "▼ giảm"}


def _esc(val):
    return html_lib.escape("" if val is None else str(val), quote=True)


def _trend_badge_html(trend, label):
    t = str(trend or "").strip()
    lbl = format_usd_display(label) if label else ""
    cls = t or ("flat" if lbl else "")
    if not cls:
        return ""
    txt = lbl or _TREND_TXT.get(cls, cls)
    return f'<span class="trend {_esc(cls)}">{_esc(txt)}</span>'


def _fit_attrs(text, max_px, min_px, max_width_px, uppercase=False):
    init_px = estimate_single_line_px(text, max_px, min_px, max_width_px, uppercase=uppercase)
    return (
        f'data-fit-line="1" data-fit-max="{max_px}" data-fit-min="{min_px}" '
        f'data-fit-init="{init_px}" style="font-size:{init_px}px"'
    )


def _render_headline_html(s, is_hero=False):
    cls = "headline" if is_hero else "headline md"
    max_px, min_px = (94, 38) if is_hero else (74, 34)
    line_cls = "hline h1line" if is_hero else "hline"
    head_txt = format_usd_display(s.get("headline") or "")
    lines = [
        f'<span class="{line_cls}" {_fit_attrs(head_txt, max_px, min_px, 952, uppercase=is_hero)}>'
        f'{_esc(head_txt)}</span>'
    ]
    hl_raw = format_usd_display(s.get("highlight") or "")
    if hl_raw:
        hl_parts = [p for p in re.split(r"(?<=,)\s+", hl_raw) if p] if is_hero else [hl_raw]
        for p in hl_parts:
            lines.append(
                f'<span class="{line_cls} hl" {_fit_attrs(p, max_px, min_px, 952, uppercase=is_hero)}>'
                f'{_esc(p)}</span>'
            )
    return f'<div class="{cls}">{"".join(lines)}</div>'


def _split_viewport_html(s):
    if s.get("bg_mode") != "split_screen" and not s.get("split_screen"):
        return ""
    fb = f"assets/bg/{s.get('bg') or 'port_aerial'}.jpg"
    src = s.get("bg_poster") or s.get("bg_url") or fb
    cap = format_usd_display(s.get("bg_caption") or s.get("publisher") or s.get("kicker") or "NEWWAY VISUAL FEED")
    return (
        '<div class="split-viewport">'
        f'<img src="{_esc(src)}" crossorigin="anonymous" referrerpolicy="no-referrer" loading="eager" decoding="sync" '
        f'onerror="this.onerror=null;this.src=\'{_esc(fb)}\';" alt="" />'
        f'<div class="split-badge"><span>🎥 {_esc(cap)}</span><span>LIVE FEED</span></div>'
        '</div>'
    )


def _render_freight_chart_html(s):
    bars = s.get("bars") or []
    rows_html = []
    for idx, b in enumerate(bars):
        route_txt = compact_display_label(b.get("route") or b.get("name") or "")
        note_txt = format_usd_display(b.get("note") or "")
        rate_txt = format_usd_display(b.get("rate") or b.get("value") or "")
        cue = make_cue(b.get("cue"), b.get("route") or b.get("name"), b.get("note"))
        part_num = b.get("part") or (1 if idx == 0 else 2)
        pct = float(b.get("pct") or 70)
        note_html = (
            f'<div class="fbar-note" {_fit_attrs(note_txt, 23, 16, 560)}>{_esc(note_txt)}</div>'
            if note_txt else ""
        )
        rows_html.append(
            f'<div class="fbar-row focusable" data-part="{part_num}" data-cue="{_esc(cue)}">'
            '<div class="fbar-head">'
            '<div class="fbar-left">'
            f'<div class="fbar-route" {_fit_attrs(route_txt, 34, 20, 560)}>{_esc(route_txt)}</div>'
            f'{note_html}'
            '</div>'
            f'<div class="fbar-right"><span class="fbar-rate">{_esc(rate_txt)}</span>{_trend_badge_html(b.get("trend") or "", b.get("label") or "")}</div>'
            '</div>'
            f'<div class="fbar-track"><div class="fbar-fill" style="width:{pct:g}%"></div></div>'
            '</div>'
        )
    chart_title = format_usd_display(s.get("chart_title") or "Biến động theo tuyến / mặt hàng")
    unit = format_usd_display(s.get("unit") or "Đơn vị")
    return (
        f'<div class="kicker">{_esc(format_usd_display(s.get("kicker") or "Biểu đồ Xếp hạng & Chỉ số"))}</div>'
        f'{_render_headline_html(s, is_hero=False)}'
        '<div class="card fchart">'
        f'<div class="badge-row"><span class="badge-label">{_esc(chart_title)}</span>'
        f'<span class="badge-label" style="white-space:nowrap;flex-shrink:0;">{_esc(unit)}</span></div>'
        f'{"".join(rows_html)}'
        '</div>'
    )


def _note_html(val, tag="small", cls=""):
    if not val:
        return ""
    cls_attr = f' class="{cls}"' if cls else ""
    return f"<{tag}{cls_attr}>{_esc(format_usd_display(val))}</{tag}>"


def _bullets_html(items):
    half = math.ceil(len(items) / 2) if items else 0
    return "".join(
        f'<div class="bullet focusable" data-part="{b.get("part") or (1 if idx < half else 2)}" '
        f'data-cue="{_esc(make_cue(b.get("cue"), b.get("text"), b.get("note")))}">'
        f'<span class="ico">{_esc(b.get("icon") or "•")}</span>'
        f'<div>{_esc(format_usd_display(b.get("text") or ""))}'
        f'{_note_html(b.get("note"))}</div></div>'
        for idx, b in enumerate(items)
    )


def render_slides_html(spec):
    """Render pre-baked Broadcast v3.1 `<section class="slide">` markup for HyperFrames."""
    spec_disp, _ = normalize_spec_display(spec)
    slides_out = []
    bullets_counter = 0

    for s in spec_disp.get("slides") or []:
        typ = str(s.get("type") or "bullets")
        classes = "slide" + (" cta" if typ == "cta" else "") + (" top" if s.get("align") == "top" else "")
        attrs = [f'class="{classes}"']
        if s.get("theme") and s.get("theme") != "auto":
            attrs.append(f'data-slide-theme="{_esc(s["theme"])}"')
        if isinstance(s.get("bg_darken"), (int, float)):
            attrs.append(f'data-bg-darken="{s["bg_darken"]}"')

        if typ == "hero":
            chips = s.get("chips") or []
            half = math.ceil(len(chips) / 2) if chips else 0
            chips_html = "".join(
                f'<div class="chip focusable" data-part="{c.get("part") or (1 if idx < half else 2)}" '
                f'data-cue="{_esc(make_cue(c.get("cue"), c.get("name"), c.get("label")))}">'
                f'{_esc(format_usd_display(c.get("name") or ""))} {_trend_badge_html(c.get("trend") or "", c.get("label") or "")}</div>'
                for idx, c in enumerate(chips)
            )
            sub_html = f'<div class="sub">{_esc(format_usd_display(s["sub"]))}</div>' if s.get("sub") else ""
            body = (
                f'<div class="kicker">{_esc(format_usd_display(s.get("kicker") or ""))}</div>'
                f'{_render_headline_html(s, is_hero=True)}'
                f'{sub_html}'
                f'<div class="chips">{chips_html}</div>'
            )
        elif typ == "press_cutout":
            bullets = s.get("bullets") or []
            b_html = f'<div class="bullets">{_bullets_html(bullets)}</div>' if bullets else ""
            quote_html = f'<div class="press-quote">{_esc(format_usd_display(s["quote"]))}</div>' if s.get("quote") else ""
            body = (
                f'{_split_viewport_html(s)}'
                f'<div class="kicker">{_esc(format_usd_display(s.get("kicker") or "Điểm báo thị trường"))}</div>'
                f'{_render_headline_html(s, is_hero=False)}'
                '<div class="press-wrap"><div class="press-card">'
                '<div class="press-top">'
                f'<span class="press-pub">{_esc(format_usd_display(s.get("publisher") or "Bản tin Phân tích Thị trường"))}</span>'
                f'<span class="press-date">{_esc(format_usd_display(s.get("pub_date") or "Cập nhật mới nhất"))}</span>'
                '</div>'
                f'<div class="press-title">“{_esc(format_usd_display(s.get("article_title") or s.get("headline") or ""))}”</div>'
                f'{quote_html}{b_html}'
                '</div></div>'
            )
        elif typ == "versus":
            l_items = "".join(
                f'<div class="vs-item">• {_esc(format_usd_display(x.get("text") or ""))}'
                f'{_note_html(x.get("note"))}</div>'
                for x in (s.get("left_items") or [])
            )
            r_items = "".join(
                f'<div class="vs-item">• {_esc(format_usd_display(x.get("text") or ""))}'
                f'{_note_html(x.get("note"))}</div>'
                for x in (s.get("right_items") or [])
            )
            verdict_html = (
                f'<div class="card" style="padding:20px 26px;border-color:var(--theme-pill-border);'
                f'font-weight:700;font-size:31px;color:#fef08a;">⚡ Kết luận: {_esc(format_usd_display(s["verdict"]))}</div>'
                if s.get("verdict") else ""
            )
            body = (
                f'{_split_viewport_html(s)}'
                f'<div class="kicker">{_esc(format_usd_display(s.get("kicker") or "Đối chiếu 2 kịch bản"))}</div>'
                f'{_render_headline_html(s, is_hero=False)}'
                '<div class="vs-wrap">'
                f'<div class="vs-col left focusable" data-part="1" data-cue="{_esc(make_cue(s.get("left_cue"), s.get("left_title"), s.get("left_tag")))}">'
                f'<span class="vs-tag">{_esc(format_usd_display(s.get("left_tag") or "GÓC NHÌN A"))}</span>'
                f'<h3>{_esc(format_usd_display(s.get("left_title") or "Trước điều chỉnh"))}</h3>{l_items}</div>'
                f'<div class="vs-col right focusable" data-part="2" data-cue="{_esc(make_cue(s.get("right_cue"), s.get("right_title"), s.get("right_tag")))}">'
                f'<span class="vs-tag">{_esc(format_usd_display(s.get("right_tag") or "GÓC NHÌN B"))}</span>'
                f'<h3>{_esc(format_usd_display(s.get("right_title") or "Xu hướng mới"))}</h3>{r_items}</div>'
                f'</div>{verdict_html}'
            )
        elif typ == "timeline":
            evs = s.get("events") or []
            half = math.ceil(len(evs) / 2) if evs else 0
            ev_html = "".join(
                f'<div class="tl-node focusable" data-part="{ev.get("part") or (1 if idx < half else 2)}" '
                f'data-cue="{_esc(make_cue(ev.get("cue"), ev.get("time"), ev.get("title"), ev.get("note")))}">'
                f'<div class="tl-head"><span class="tl-time">⏱ {_esc(format_usd_display(ev.get("time") or ""))}</span>'
                f'{_trend_badge_html(ev.get("trend") or "", "")}</div>'
                f'<div class="tl-title">{_esc(format_usd_display(ev.get("title") or ""))}</div>'
                f'{_note_html(ev.get("note"), tag="div", cls="tl-note")}</div>'
                for idx, ev in enumerate(evs)
            )
            body = (
                f'<div class="kicker">{_esc(format_usd_display(s.get("kicker") or "Diễn biến theo dòng thời gian"))}</div>'
                f'{_render_headline_html(s, is_hero=False)}'
                f'<div class="tl-list">{ev_html}</div>'
            )
        elif typ in ("freight_chart", "bar_ranking"):
            body = _render_freight_chart_html(s)
        elif typ == "quote_alert":
            impact_html = (
                f'<div class="q-impact">💡 Hàm ý cho Doanh nghiệp: {_esc(format_usd_display(s["impact"]))}</div>'
                if s.get("impact") else ""
            )
            body = (
                f'{_split_viewport_html(s)}'
                f'<div class="kicker">{_esc(format_usd_display(s.get("kicker") or "Nhận định & Cảnh báo Chuyên gia"))}</div>'
                f'{_render_headline_html(s, is_hero=False)}'
                '<div class="q-card focusable" data-part="1">'
                f'<div class="badge-row"><span class="badge-label">{_esc(format_usd_display(s.get("org") or "TỔ CHỨC QUỐC TẾ"))}</span>'
                f'<span class="trend up">{_esc(format_usd_display(s.get("alert_level") or "TIÊU ĐIỂM"))}</span></div>'
                '<div class="q-mark">“</div>'
                f'<div class="q-text">{_esc(format_usd_display(s.get("quote") or ""))}</div>'
                f'<div class="q-meta"><div class="q-speaker">{_esc(format_usd_display(s.get("speaker") or "Báo cáo Phân tích Thị trường"))}'
                f'<small>{_esc(format_usd_display(s.get("org") or ""))}</small></div></div>'
                f'{impact_html}</div>'
            )
        elif typ == "price_table":
            rows = s.get("rows") or []
            has_thumbs = any(bool(r.get("thumb_url")) for r in rows)
            first = rows[0] if rows else {}
            name_max_w = 440 if has_thumbs else 540
            half = math.ceil(len(rows) / 2) if rows else 0
            rows_html = []
            for idx, r in enumerate(rows):
                r_name = compact_display_label(r.get("name") or "")
                r_note = format_usd_display(r.get("note") or "")
                r_sub = format_usd_display(r.get("brand") or r.get("note") or s.get("table_title") or "")
                r_price = format_usd_display(r.get("price") or "")
                thumb_cell = ""
                if has_thumbs:
                    tu = r.get("thumb_url") or ""
                    thumb_inner = (
                        f'<img src="{_esc(tu)}" crossorigin="anonymous" loading="eager" decoding="sync" alt="" />'
                        if tu else "<span>📦</span>"
                    )
                    thumb_cell = f'<div class="pthumb">{thumb_inner}</div>'
                note_div = (
                    f'<div class="pname-note" {_fit_attrs(r_note, 23, 16, name_max_w)}>{_esc(r_note)}</div>'
                    if r_note else ""
                )
                rows_html.append(
                    f'<div class="prow focusable" data-part="{r.get("part") or (1 if idx < half else 2)}" '
                    f'data-cue="{_esc(make_cue(r.get("cue"), r.get("name"), r.get("brand"), r.get("note")))}" '
                    f'data-thumb="{_esc(r.get("thumb_url") or "")}" '
                    f'data-title="{_esc(r_name)}" data-sub="{_esc(r_sub)}" data-price="{_esc(r_price)}">'
                    f'{thumb_cell}'
                    f'<div class="pname"><div class="pname-main" {_fit_attrs(r_name, 35, 20, name_max_w)}>{_esc(r_name)}</div>{note_div}</div>'
                    f'<div class="prow-right"><div class="pval">{_esc(r_price)}</div>'
                    f'{_trend_badge_html(r.get("trend") or "", r.get("label") or "")}</div></div>'
                )
            spot_html = ""
            if has_thumbs:
                f_name = compact_display_label(first.get("name") or "")
                f_sub = format_usd_display(first.get("brand") or first.get("note") or s.get("table_title") or "")
                f_price = format_usd_display(first.get("price") or "")
                f_unit = format_usd_display(s.get("unit") or "đồng / bao 50 kg")
                spot_html = (
                    '<div class="card bag-spotlight" data-spotlight="1">'
                    f'<div class="bs-img-wrap"><img class="bs-img" src="{_esc(first.get("thumb_url") or "")}" '
                    'crossorigin="anonymous" loading="eager" decoding="sync" alt="" /></div>'
                    '<div class="bs-info">'
                    '<div class="bs-kicker"><span class="bs-dot"></span>ĐANG ĐIỂM GIÁ THỰC TẾ</div>'
                    f'<div class="bs-name" {_fit_attrs(f_name, 38, 22, 460)}>{_esc(f_name)}</div>'
                    f'<div class="bs-sub" {_fit_attrs(f_sub, 25, 17, 460)}>{_esc(f_sub)}</div>'
                    '</div>'
                    f'<div class="bs-price-box"><div class="bs-price">{_esc(f_price)}</div>'
                    f'<div class="bs-unit">{_esc(f_unit)}</div></div></div>'
                )
            body = (
                f'<div class="kicker">{_esc(format_usd_display(s.get("kicker") or ""))}</div>'
                f'{_render_headline_html(s, is_hero=False)}'
                f'<div class="card ptable{" has-thumbs" if has_thumbs else ""}">'
                f'<div class="phead"><b>{_esc(format_usd_display(s.get("table_title") or "Bảng giá"))}</b>'
                f'<span>{_esc(format_usd_display(s.get("unit") or ""))}</span></div>'
                f'{"".join(rows_html)}</div>{spot_html}'
            )
        elif typ == "stats":
            st_items = s.get("stats") or []
            st_html = []
            for idx, x in enumerate(st_items):
                lbl = format_usd_display(x.get("label") or "")
                note = format_usd_display(x.get("note") or "")
                val = format_usd_display(x.get("value") or "")
                unit = format_usd_display(x.get("unit") or "")
                delta = format_usd_display(x.get("delta") or "")
                note_div = f'<div class="slabel-note" {_fit_attrs(note, 23, 16, 520)}>{_esc(note)}</div>' if note else ""
                unit_html = f'<i class="sval-unit">{_esc(unit)}</i>' if unit else ""
                delta_html = (
                    f'<span class="delta trend {_esc(x.get("dir") or "flat")}">{_esc(delta)}</span>'
                    if delta else ""
                )
                st_html.append(
                    f'<div class="card stat focusable" data-part="{x.get("part") or (1 if idx == 0 else 2)}" '
                    f'data-cue="{_esc(make_cue(x.get("cue"), x.get("label"), x.get("value"), x.get("note")))}">'
                    f'<div class="slabel"><div class="slabel-main" {_fit_attrs(lbl, 40, 24, 520)}>{_esc(lbl)}</div>{note_div}</div>'
                    f'<div class="sval"><b>{_esc(val)}</b><div class="sval-meta">{unit_html}{delta_html}</div></div></div>'
                )
            body = (
                f'<div class="kicker">{_esc(format_usd_display(s.get("kicker") or ""))}</div>'
                f'{_render_headline_html(s, is_hero=False)}'
                f'<div class="stats">{"".join(st_html)}</div>'
            )
        elif typ == "steps":
            steps = s.get("steps") or []
            half = math.ceil(len(steps) / 2) if steps else 0
            steps_html = "".join(
                f'<div class="card step focusable" data-step="{idx}" '
                f'data-part="{x.get("part") or (1 if idx < half else 2)}" '
                f'data-cue="{_esc(make_cue(x.get("cue"), x.get("title"), x.get("note")))}">'
                f'<span class="num">{idx + 1:02d}</span>'
                f'<div>{_esc(format_usd_display(x.get("title") or ""))}'
                f'{_note_html(x.get("note"))}</div></div>'
                for idx, x in enumerate(steps)
            )
            body = (
                f'<div class="kicker">{_esc(format_usd_display(s.get("kicker") or ""))}</div>'
                f'{_render_headline_html(s, is_hero=False)}'
                f'<div class="steps">{steps_html}</div>'
            )
        elif typ == "cta":
            note_html = f'<div class="note">{_esc(format_usd_display(s["note"]))}</div>' if s.get("note") else ""
            body = (
                '<div class="card"><img src="assets/logo-dark.png" alt="NEWWAY" />'
                f'<div class="tag">{_esc(format_usd_display(s.get("tagline") or ""))}</div>'
                '<div class="follow" id="follow">Follow +</div>'
                f'{note_html}</div>'
            )
        else:
            bullets_counter += 1
            items = s.get("bullets") or []
            mode = s.get("layout") or ("split" if (bullets_counter % 3 == 2 and len(items) == 2) else "cards")
            half = math.ceil(len(items) / 2) if items else 0
            if mode == "timeline":
                items_html = "".join(
                    f'<div class="tl-node bullet focusable" data-part="{b.get("part") or (1 if idx < half else 2)}" '
                    f'data-cue="{_esc(make_cue(b.get("cue"), b.get("text"), b.get("note")))}">'
                    f'<div class="tl-title">{_esc((b.get("icon") + " ") if b.get("icon") and b.get("icon") != "•" else "")}'
                    f'{_esc(format_usd_display(b.get("text") or ""))}</div>'
                    f'{_note_html(b.get("note"), tag="div", cls="tl-note")}</div>'
                    for idx, b in enumerate(items)
                )
                body = (
                    f'{_split_viewport_html(s)}'
                    f'<div class="kicker">{_esc(format_usd_display(s.get("kicker") or ""))}</div>'
                    f'{_render_headline_html(s, is_hero=False)}'
                    f'<div class="tl-list">{items_html}</div>'
                )
            else:
                badge = s.get("badge")
                badge_html = ""
                if isinstance(badge, dict):
                    badge_html = (
                        f'<div class="card badge-row"><span class="badge-label">{_esc(format_usd_display(badge.get("label") or ""))}</span>'
                        f'<span class="badge-value">{_esc(format_usd_display(badge.get("value") or ""))}</span></div>'
                    )
                items_html = _bullets_html(items)
                body = (
                    f'{_split_viewport_html(s)}'
                    f'<div class="kicker">{_esc(format_usd_display(s.get("kicker") or ""))}</div>'
                    f'{_render_headline_html(s, is_hero=False)}'
                    f'{badge_html}'
                    f'<div class="card bullets{" grid-2" if mode == "split" else ""}">{items_html}</div>'
                )

        slides_out.append(f'<section {" ".join(attrs)}>{body}</section>')
    return "\n      ".join(slides_out)


def cmd_build(a):
    spec = load_spec(a.spec)
    tm = json.loads(Path(a.timings).read_text(encoding="utf-8"))
    assert len(tm["slides"]) == len(spec["slides"]), "timings/spec slide count mismatch"
    tpl, out = Path(a.template), Path(a.out_dir)
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(tpl, out, ignore=shutil.ignore_patterns("bg"))
    bg_dir = out / "assets" / "bg"
    thumbs_dir = out / "assets" / "thumbs"
    bg_dir.mkdir(parents=True, exist_ok=True)
    thumbs_dir.mkdir(parents=True, exist_ok=True)

    # Copy fallback repo JPEGs for every slide
    for s in spec["slides"]:
        src = tpl / "assets" / "bg" / f"{s['bg']}.jpg"
        assert src.exists(), f"missing background {src}"
        shutil.copy2(src, bg_dir / src.name)

    html = (out / "index.html").read_text(encoding="utf-8")
    tpl_gz_b64 = spec.pop("_tpl_gz_b64", None)
    if tpl_gz_b64:
        try:
            html = gzip.decompress(base64.b64decode(tpl_gz_b64)).decode("utf-8")
        except Exception as e:
            print(f"WARN: _tpl_gz_b64 decode fallback: {e}")

    spec_disp, tm_disp = normalize_spec_display(spec, tm)
    opsec_guard.enforce_spec_opsec(spec_disp)
    rich_spec, rich_match = _extract_rich_spec(html)
    if isinstance(rich_spec, dict):
        rich_spec, _ = normalize_spec_display(rich_spec)
        opsec_guard.enforce_spec_opsec(rich_spec)
    active_slides = (
        rich_spec.get("slides")
        if isinstance(rich_spec, dict) and rich_spec.get("slides")
        else spec_disp["slides"]
    )
    total_s = float(tm_disp["total_s"])
    video_count = 0
    thumb_count = 0
    static_bg_divs = []

    with tempfile.TemporaryDirectory(prefix="nw_media_") as td:
        tmp_dir = Path(td)

        # Prepare ephemeral downloads in parallel (zero bytes left on GDrive!)
        vid_jobs = {}
        img_jobs = {}
        thumb_jobs = {}

        if not getattr(a, "skip_media_dl", False):
            with ThreadPoolExecutor(max_workers=2) as ex:
                for i, s in enumerate(active_slides):
                    sl_t = tm_disp["slides"][i]
                    st = float(sl_t["start_s"])
                    en = float(sl_t["end_s"])
                    v_start = 0.0 if i == 0 else round(max(0.0, st - 0.25), 3)
                    v_dur = round(min(total_s + 0.15, en + 0.35) - v_start, 3)

                    bg_vid = s.get("bg_video") or (spec_disp["slides"][i].get("bg_video") if i < len(spec_disp["slides"]) else "")
                    bg_url = s.get("bg_url") or (spec_disp["slides"][i].get("bg_url") if i < len(spec_disp["slides"]) else "")

                    if isinstance(bg_vid, str) and bg_vid.startswith(("http://", "https://")):
                        vid_jobs[i] = (ex.submit(_prep_video_broll, i, bg_vid, v_dur, bg_dir, tmp_dir), v_start, v_dur)
                    if isinstance(bg_url, str) and bg_url.startswith(("http://", "https://")):
                        img_jobs[i] = ex.submit(_prep_bg_image, i, bg_url, bg_dir, tmp_dir)

                    for ri, row in enumerate(s.get("rows") or []):
                        tu = row.get("thumb_url")
                        if isinstance(tu, str) and tu.startswith(("http://", "https://")):
                            thumb_jobs[(i, ri)] = ex.submit(_prep_thumb_image, i, ri, tu, thumbs_dir, tmp_dir)

                # Collect video & image results
                for i, s in enumerate(active_slides):
                    fallback_jpg = f"assets/bg/{s.get('bg') or spec_disp['slides'][i].get('bg') or 'port_aerial'}.jpg"
                    local_vid, local_poster = None, None
                    v_start, v_dur = 0.0, 4.0
                    if i in vid_jobs:
                        fut, v_start, v_dur = vid_jobs[i]
                        local_vid, local_poster = fut.result()
                    local_img = img_jobs[i].result() if i in img_jobs else None

                    if local_vid:
                        video_count += 1
                        s["bg_video"] = local_vid
                        if i < len(spec_disp["slides"]):
                            spec_disp["slides"][i]["bg_video"] = local_vid
                        if local_poster:
                            s["bg_poster"] = local_poster
                        if local_img:
                            s["bg_url"] = local_img
                            if i < len(spec_disp["slides"]):
                                spec_disp["slides"][i]["bg_url"] = local_img
                        poster_attr = html_lib.escape(local_poster or local_img or fallback_jpg, quote=True)
                        static_bg_divs.append(
                            f'<div class="bg is-video" data-slide-bg="{i}">'
                            f'<video src="{html_lib.escape(local_vid, quote=True)}" poster="{poster_attr}" '
                            f'data-start="{v_start:.3f}" data-duration="{v_dur:.3f}" muted playsinline preload="auto"></video>'
                            f'</div>'
                        )
                    elif local_img:
                        s["bg_url"] = local_img
                        if i < len(spec_disp["slides"]):
                            spec_disp["slides"][i]["bg_url"] = local_img
                        static_bg_divs.append(
                            f'<div class="bg is-image" data-slide-bg="{i}">'
                            f'<img src="{html_lib.escape(local_img, quote=True)}" loading="eager" decoding="sync" alt="" />'
                            f'</div>'
                        )
                    else:
                        static_bg_divs.append(
                            f'<div class="bg is-image" data-slide-bg="{i}">'
                            f'<img src="{html_lib.escape(fallback_jpg, quote=True)}" loading="eager" decoding="sync" alt="" />'
                            f'</div>'
                        )

                # Collect brand bag thumbnail results
                for (si, ri), fut in thumb_jobs.items():
                    local_th = fut.result()
                    if local_th:
                        thumb_count += 1
                        active_slides[si]["rows"][ri]["thumb_url"] = local_th
                        if si < len(spec_disp["slides"]) and ri < len(spec_disp["slides"][si].get("rows") or []):
                            spec_disp["slides"][si]["rows"][ri]["thumb_url"] = local_th

    # Re-serialize updated rich_spec back into HTML so JS reads local asset paths
    if isinstance(rich_spec, dict) and rich_match:
        new_rich_json = json.dumps(rich_spec, ensure_ascii=False).replace("</", "<\\/")
        html = html[:rich_match.start(2)] + new_rich_json + html[rich_match.end(2):]

    # Statically inject <div id="bgs" data-prebaked="1">...</div> so HyperFrames registers every <video data-start> natively
    if static_bg_divs and '<div id="bgs"></div>' in html:
        bgs_markup = '<div id="bgs" data-prebaked="1">\n      ' + "\n      ".join(static_bg_divs) + "\n    </div>"
        html = html.replace('<div id="bgs"></div>', bgs_markup, 1)

    # Statically inject pre-baked slides with international USD prefix & single-line fit hints
    if '<div id="slides"></div>' in html and "slideWrap.dataset.prebaked" in html:
        render_src = rich_spec if (isinstance(rich_spec, dict) and rich_spec.get("slides")) else spec_disp
        slides_markup = '<div id="slides" data-prebaked="1">\n      ' + render_slides_html(render_src) + "\n    </div>"
        html = html.replace('<div id="slides"></div>', slides_markup, 1)

    html = html.replace("__DURATION__", f"{tm_disp['total_s']}")
    (out / "index.html").write_text(html, encoding="utf-8")

    data = {"spec": spec_disp, "timings": tm_disp}
    (out / "reel-data.js").write_text("window.__REEL = " + json.dumps(data, ensure_ascii=False) + ";\n", encoding="utf-8")

    bgm_cfg = _resolve_bgm_config(spec_disp, rich_spec)
    (out / "bgm_config.json").write_text(json.dumps(bgm_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({
        "out": str(out),
        "duration": tm_disp["total_s"],
        "video_slides": video_count,
        "brand_thumbs": thumb_count,
        "bgm_mood": bgm_cfg["bgm_mood"],
    }))


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("shards"); p.add_argument("--spec", required=True); p.add_argument("--shards", type=int, default=4); p.add_argument("--out-dir", required=True)
    p = sp.add_parser("assemble"); p.add_argument("--spec", required=True); p.add_argument("--chunks-dir", required=True); p.add_argument("--out-wav", required=True); p.add_argument("--out-timings", required=True)
    p = sp.add_parser("fake-timings"); p.add_argument("--spec", required=True); p.add_argument("--cps", type=float, default=15.0); p.add_argument("--out-timings", required=True)
    p = sp.add_parser("build"); p.add_argument("--spec", required=True); p.add_argument("--timings", required=True); p.add_argument("--template", default="templates/nw_reel_v2"); p.add_argument("--out-dir", required=True); p.add_argument("--skip-media-dl", action="store_true")
    a = ap.parse_args()
    {"shards": cmd_shards, "assemble": cmd_assemble, "fake-timings": cmd_fake, "build": cmd_build}[a.cmd](a)


if __name__ == "__main__":
    main()
