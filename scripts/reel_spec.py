#!/usr/bin/env python3
"""Strict validator / sanitizer for nw-reel-v2 / Broadcast v3.0 scripts.

The spec arrives from outside the repo (Drive -> Apps Script bridge -> repository_dispatch), so it is
treated as untrusted DATA: only whitelisted keys survive, every string is length-capped and stripped of
control characters, enums are forced to known values and unknown backgrounds fall back to the library.

v3.0 Broadcast upgrades:
- Preserves optional motion B-roll (`bg_video`), unique stock photo (`bg_url`), `bg_mode`, `bg_caption`
- Preserves per-row brand/bag thumbnails (`rows[*].thumb_url`, `rows[*].brand`) and live sync `cue`
- Preserves top-level `bgm_mood` (`news_cnn` | `market_pulse` | `breaking_news` | `none` | `auto`),
  `bg_darken`, `theme`, `solution_angle`
- Enforces strict Vietnamese Broadcast TTS rules via `vn_tts_guard.py` (0% bare digits in `tts`,
  TEU -> "tiu", smooth brand phrasing "ba con cò", 0% digit-by-digit slurring, 0% OPSEC vessel names).

Usage:  python3 scripts/reel_spec.py IN.json OUT.json [--reel-id ID]
Exit 0 = OK (OUT written, warnings on stderr) · exit 1 = rejected (reasons on stderr).
"""
import json
import math
import re
import sys
from pathlib import Path

try:
    import opsec_guard
    import vn_tts_guard
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import opsec_guard
    import vn_tts_guard

BG_LIBRARY = [
    "port_aerial", "fertilizer_granules", "bulk_deck_bags", "ship_unloading_crane", "container_terminal",
    "barge_tug", "trucks_highway", "port_cranes_sunset", "barges_river", "barge_bridge",
]
SLIDE_TYPES = {
    "hero", "bullets", "price_table", "stats", "steps", "cta",
    "press_cutout", "versus", "timeline", "quote_alert", "freight_chart", "bar_ranking",
}
TRENDS = {"flat", "up", "down"}
VOICES = {"vi_male_nhat_phong", "vi_female_mai", "en_male_adam", "en_female_claire"}
BGM_MOODS = {"auto", "news_cnn", "market_pulse", "breaking_news", "none"}
THEMES = {"auto", "market_orange", "breaking_red", "macro_gold", "emerald_growth"}

MIN_SLIDES, MAX_SLIDES = 4, 10
MAX_PARTS_PER_SLIDE = 3
MIN_TTS_CHARS, MAX_TTS_CHARS = 700, 2800      # ~19 chars/s  ->  ~40 s .. ~145 s of speech
MAX_PART_CHARS = 280

# OPSEC: no vessel names in media. Reject the common vessel markers outright.
OPSEC_PATTERNS = [r"\bM\s*/\s*V\b", r"\bM\.V\.", r"\bMV\s+[A-Z]", r"\bm/v\b", r"\btàu\s+[A-Z]{2,}"]

CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


class Reject(Exception):
    pass


def s(v, cap, field, warn, required=False):
    if v is None or v == "":
        if required:
            raise Reject(f"thiếu trường bắt buộc: {field}")
        return ""
    if not isinstance(v, (str, int, float)):
        raise Reject(f"{field} phải là chuỗi")
    t = CTRL.sub("", str(v)).replace("\n", " ").strip()
    t = re.sub(r"\s{2,}", " ", t)
    if len(t) > cap:
        warn.append(f"{field}: cắt còn {cap} ký tự")
        t = t[:cap].rstrip()
    return t


def safe_url(v, field, warn):
    u = s(v, 420, field, warn)
    if u and not re.match(r"^https?://[^\s<>'\"]+$", u):
        warn.append(f"{field}: URL không hợp lệ -> bỏ qua")
        return ""
    return u


def enum(v, allowed, default):
    return v if v in allowed else default


def lst(v, cap_n, field, warn):
    if v is None:
        return []
    if not isinstance(v, list):
        raise Reject(f"{field} phải là danh sách")
    if len(v) > cap_n:
        warn.append(f"{field}: chỉ giữ {cap_n} mục đầu")
    return [x for x in v[:cap_n] if isinstance(x, dict)]


def sanitize(raw, reel_id=None):
    warn = []
    if not isinstance(raw, dict):
        raise Reject("reel.json phải là một object JSON")

    # Fail-closed OPSEC lint BEFORE key whitelisting so leaks in footer/credits/caption/slide/etc. are rejected
    raw_opsec = opsec_guard.audit_spec(raw)
    if not raw_opsec["pass"]:
        raise Reject("OPSEC: " + " | ".join(raw_opsec["errors"][:4]))

    if raw.get("schema") != "nw-reel-v2":
        raise Reject('schema phải là "nw-reel-v2"')
    rid = reel_id or raw.get("reel_id", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,64}", str(rid)):
        raise Reject("reel_id chỉ gồm A-Z a-z 0-9 _ - (3-64 ký tự)")

    out = {
        "schema": "nw-reel-v2",
        "reel_id": rid,
        "title": s(raw.get("title"), 96, "title", warn, required=True),
        "handle": "newwaylogisticsjsc",     # fixed brand handle, not taken from the script
        "voice": enum(raw.get("voice"), VOICES, "vi_male_nhat_phong"),
        "source_note": s(raw.get("source_note"), 120, "source_note", warn),
        "sources": [],
        "slides": [],
    }
    if raw.get("bgm_mood"):
        out["bgm_mood"] = enum(raw.get("bgm_mood"), BGM_MOODS, "auto")
    if raw.get("theme"):
        out["theme"] = enum(raw.get("theme"), THEMES, "auto")
    if isinstance(raw.get("bg_darken"), (int, float)):
        out["bg_darken"] = round(min(0.85, max(0.25, float(raw["bg_darken"]))), 2)
    if raw.get("solution_angle"):
        out["solution_angle"] = s(raw.get("solution_angle"), 48, "solution_angle", warn)
    if raw.get("template_id") and re.fullmatch(r"[A-Za-z0-9_-]{3,64}", str(raw.get("template_id"))):
        out["template_id"] = str(raw["template_id"])

    for i, src in enumerate(lst(raw.get("sources"), 12, "sources", warn)):
        url = s(src.get("url"), 300, f"sources[{i}].url", warn)
        if url and not re.match(r"https?://", url):
            url = ""
        out["sources"].append({"name": s(src.get("name"), 140, f"sources[{i}].name", warn), "url": url})
    if len(out["sources"]) < 2:
        warn.append("ít hơn 2 nguồn — nên có >= 3 nguồn kiểm chứng")

    slides = raw.get("slides")
    if not isinstance(slides, list) or not (MIN_SLIDES <= len(slides) <= MAX_SLIDES):
        raise Reject(f"cần {MIN_SLIDES}-{MAX_SLIDES} slide")

    used_bg = []
    total_tts = 0
    for i, sl in enumerate(slides, 1):
        if not isinstance(sl, dict):
            raise Reject(f"slide {i} không hợp lệ")
        f = f"slides[{i}]"
        typ = sl.get("type")
        if typ not in SLIDE_TYPES:
            raise Reject(f"{f}.type phải thuộc {sorted(SLIDE_TYPES)}")
        bg = sl.get("bg")
        if bg not in BG_LIBRARY:
            bg = next((b for b in BG_LIBRARY if b not in used_bg), BG_LIBRARY[(i - 1) % len(BG_LIBRARY)])
            warn.append(f"{f}.bg không có trong thư viện -> dùng {bg}")
        used_bg.append(bg)
        o = {"type": typ, "bg": bg}
        if sl.get("align") == "top":
            o["align"] = "top"
        if sl.get("theme") in THEMES:
            o["theme"] = sl["theme"]
        bg_vid = safe_url(sl.get("bg_video"), f"{f}.bg_video", warn)
        if bg_vid:
            o["bg_video"] = bg_vid
        bg_u = safe_url(sl.get("bg_url"), f"{f}.bg_url", warn)
        if bg_u:
            o["bg_url"] = bg_u
        if sl.get("bg_mode"):
            o["bg_mode"] = s(sl.get("bg_mode"), 28, f"{f}.bg_mode", warn)
        if sl.get("bg_caption"):
            o["bg_caption"] = s(sl.get("bg_caption"), 60, f"{f}.bg_caption", warn)
        if isinstance(sl.get("bg_darken"), (int, float)):
            o["bg_darken"] = round(min(0.85, max(0.25, float(sl["bg_darken"]))), 2)

        if typ != "cta":
            o["kicker"] = s(sl.get("kicker"), 54, f"{f}.kicker", warn)
            o["headline"] = s(sl.get("headline"), 64, f"{f}.headline", warn, required=True)
            o["highlight"] = s(sl.get("highlight"), 52, f"{f}.highlight", warn)
        if typ == "hero":
            o["sub"] = s(sl.get("sub"), 110, f"{f}.sub", warn)
            chips = []
            for c in lst(sl.get("chips"), 4, f"{f}.chips", warn):
                ch = {"name": s(c.get("name"), 20, f"{f}.chips.name", warn),
                      "trend": enum(c.get("trend"), TRENDS, ""),
                      "label": s(c.get("label"), 26, f"{f}.chips.label", warn)}
                if c.get("cue"):
                    ch["cue"] = s(c.get("cue"), 80, f"{f}.chips.cue", warn)
                chips.append(ch)
            o["chips"] = chips
        elif typ == "bullets":
            b = sl.get("badge")
            if isinstance(b, dict):
                o["badge"] = {"label": s(b.get("label"), 42, f"{f}.badge.label", warn),
                              "value": s(b.get("value"), 22, f"{f}.badge.value", warn)}
            if sl.get("layout"):
                o["layout"] = s(sl.get("layout"), 16, f"{f}.layout", warn)
            bl = []
            for x in lst(sl.get("bullets"), 4, f"{f}.bullets", warn):
                item = {"icon": s(x.get("icon"), 3, f"{f}.icon", warn) or "•",
                        "text": s(x.get("text"), 96, f"{f}.bullets.text", warn, required=True),
                        "note": s(x.get("note"), 74, f"{f}.bullets.note", warn)}
                if isinstance(x.get("part"), int) and 1 <= x["part"] <= MAX_PARTS_PER_SLIDE:
                    item["part"] = x["part"]
                if x.get("cue"):
                    item["cue"] = s(x.get("cue"), 80, f"{f}.bullets.cue", warn)
                bl.append(item)
            o["bullets"] = bl
        elif typ == "price_table":
            o["table_title"] = s(sl.get("table_title"), 44, f"{f}.table_title", warn)
            o["unit"] = s(sl.get("unit"), 30, f"{f}.unit", warn)
            rows = []
            for r in lst(sl.get("rows"), 6, f"{f}.rows", warn):
                row = {"name": s(r.get("name"), 34, f"{f}.rows.name", warn, required=True),
                       "note": s(r.get("note"), 42, f"{f}.rows.note", warn),
                       "price": s(r.get("price"), 18, f"{f}.rows.price", warn, required=True),
                       "trend": enum(r.get("trend"), TRENDS, ""),
                       "label": s(r.get("label"), 20, f"{f}.rows.label", warn)}
                if isinstance(r.get("part"), int) and 0 <= r["part"] <= MAX_PARTS_PER_SLIDE:
                    row["part"] = r["part"]
                tu = safe_url(r.get("thumb_url"), f"{f}.rows.thumb_url", warn)
                if tu:
                    row["thumb_url"] = tu
                if r.get("brand"):
                    row["brand"] = s(r.get("brand"), 36, f"{f}.rows.brand", warn)
                if r.get("cue"):
                    row["cue"] = s(r.get("cue"), 80, f"{f}.rows.cue", warn)
                rows.append(row)
            if not rows:
                raise Reject(f"{f}: price_table cần ít nhất 1 dòng giá")
            o["rows"] = rows
        elif typ == "stats":
            sts = []
            for x in lst(sl.get("stats"), 3, f"{f}.stats", warn):
                st = {"label": s(x.get("label"), 32, f"{f}.stats.label", warn, required=True),
                      "note": s(x.get("note"), 44, f"{f}.stats.note", warn),
                      "value": s(x.get("value"), 12, f"{f}.stats.value", warn, required=True),
                      "unit": s(x.get("unit"), 16, f"{f}.stats.unit", warn),
                      "delta": s(x.get("delta"), 12, f"{f}.stats.delta", warn),
                      "dir": enum(x.get("dir"), TRENDS, "flat")}
                if isinstance(x.get("part"), int) and 1 <= x["part"] <= MAX_PARTS_PER_SLIDE:
                    st["part"] = x["part"]
                if x.get("cue"):
                    st["cue"] = s(x.get("cue"), 80, f"{f}.stats.cue", warn)
                sts.append(st)
            o["stats"] = sts
        elif typ == "steps":
            stp = []
            for x in lst(sl.get("steps"), 4, f"{f}.steps", warn):
                it = {"title": s(x.get("title"), 74, f"{f}.steps.title", warn, required=True),
                      "note": s(x.get("note"), 76, f"{f}.steps.note", warn)}
                if x.get("cue"):
                    it["cue"] = s(x.get("cue"), 80, f"{f}.steps.cue", warn)
                stp.append(it)
            o["steps"] = stp
        elif typ == "press_cutout":
            o["publisher"] = s(sl.get("publisher"), 54, f"{f}.publisher", warn)
            o["pub_date"] = s(sl.get("pub_date"), 32, f"{f}.pub_date", warn)
            o["article_title"] = s(sl.get("article_title"), 110, f"{f}.article_title", warn)
            o["quote"] = s(sl.get("quote"), 180, f"{f}.quote", warn)
            if sl.get("bullets"):
                o["bullets"] = [{"icon": s(x.get("icon"), 3, f"{f}.icon", warn) or "▸",
                                 "text": s(x.get("text"), 96, f"{f}.bullets.text", warn, required=True),
                                 "note": s(x.get("note"), 74, f"{f}.bullets.note", warn),
                                 **({"cue": s(x.get("cue"), 80, f"{f}.bullets.cue", warn)} if x.get("cue") else {})}
                                for x in lst(sl.get("bullets"), 4, f"{f}.bullets", warn)]
        elif typ == "versus":
            o["left_tag"] = s(sl.get("left_tag"), 28, f"{f}.left_tag", warn)
            o["left_title"] = s(sl.get("left_title"), 44, f"{f}.left_title", warn)
            o["right_tag"] = s(sl.get("right_tag"), 28, f"{f}.right_tag", warn)
            o["right_title"] = s(sl.get("right_title"), 44, f"{f}.right_title", warn)
            o["left_items"] = [{"text": s(x.get("text"), 80, f"{f}.left_items.text", warn, required=True),
                                "note": s(x.get("note"), 64, f"{f}.left_items.note", warn)}
                               for x in lst(sl.get("left_items"), 3, f"{f}.left_items", warn)]
            o["right_items"] = [{"text": s(x.get("text"), 80, f"{f}.right_items.text", warn, required=True),
                                 "note": s(x.get("note"), 64, f"{f}.right_items.note", warn)}
                                for x in lst(sl.get("right_items"), 3, f"{f}.right_items", warn)]
            o["verdict"] = s(sl.get("verdict"), 110, f"{f}.verdict", warn)
        elif typ == "timeline":
            evs = []
            for x in lst(sl.get("events"), 4, f"{f}.events", warn):
                ev = {"time": s(x.get("time"), 28, f"{f}.events.time", warn, required=True),
                      "title": s(x.get("title"), 76, f"{f}.events.title", warn, required=True),
                      "note": s(x.get("note"), 76, f"{f}.events.note", warn),
                      "trend": enum(x.get("trend"), TRENDS, "")}
                if x.get("cue"):
                    ev["cue"] = s(x.get("cue"), 80, f"{f}.events.cue", warn)
                evs.append(ev)
            o["events"] = evs
        elif typ == "quote_alert":
            o["org"] = s(sl.get("org"), 48, f"{f}.org", warn)
            o["alert_level"] = s(sl.get("alert_level"), 24, f"{f}.alert_level", warn)
            o["quote"] = s(sl.get("quote"), 180, f"{f}.quote", warn)
            o["speaker"] = s(sl.get("speaker"), 60, f"{f}.speaker", warn)
            o["impact"] = s(sl.get("impact"), 120, f"{f}.impact", warn)
        elif typ in ("freight_chart", "bar_ranking"):
            o["chart_title"] = s(sl.get("chart_title"), 48, f"{f}.chart_title", warn)
            o["unit"] = s(sl.get("unit"), 28, f"{f}.unit", warn)
            o["bars"] = [{"route": s(b.get("route") or b.get("name"), 40, f"{f}.bars.route", warn, required=True),
                          "note": s(b.get("note"), 44, f"{f}.bars.note", warn),
                          "rate": s(b.get("rate") or b.get("value"), 20, f"{f}.bars.rate", warn, required=True),
                          "pct": max(15, min(100, int(b.get("pct") or 70))),
                          "trend": enum(b.get("trend"), TRENDS, ""),
                          "label": s(b.get("label"), 20, f"{f}.bars.label", warn),
                          **({"cue": s(b.get("cue"), 80, f"{f}.bars.cue", warn)} if b.get("cue") else {})}
                         for b in lst(sl.get("bars"), 4, f"{f}.bars", warn)]
        elif typ == "cta":
            o["tagline"] = s(sl.get("tagline"), 120, f"{f}.tagline", warn)
            o["note"] = s(sl.get("note"), 100, f"{f}.note", warn)
            raw_silent = sl.get("silent")
            if raw_silent is not None:
                if bool(raw_silent):
                    o["silent"] = True
                elif isinstance(raw_silent, bool):
                    o["silent"] = False
            raw_hold = sl.get("hold_s")
            if raw_hold is not None:
                if isinstance(raw_hold, bool) or not isinstance(raw_hold, (int, float)):
                    raise Reject(f"{f}.hold_s phải là số (1.5-5.0)")
                hold_val = float(raw_hold)
                if not math.isfinite(hold_val):
                    raise Reject(f"{f}.hold_s phải là số hữu hạn (1.5-5.0)")
                o["hold_s"] = round(min(5.0, max(1.5, hold_val)), 3)
            elif o.get("silent"):
                o["hold_s"] = 2.8

        parts = sl.get("parts")
        if typ == "cta" and o.get("silent"):
            if parts is None or (isinstance(parts, list) and len(parts) == 0):
                o["parts"] = []
            else:
                raise Reject(f"{f}.parts phải rỗng khi cta có silent=true")
        else:
            if not isinstance(parts, list) or not (1 <= len(parts) <= MAX_PARTS_PER_SLIDE):
                raise Reject(f"{f}.parts cần 1-{MAX_PARTS_PER_SLIDE} câu")
            o["parts"] = []
            for j, p in enumerate(parts):
                if not isinstance(p, dict):
                    raise Reject(f"{f}.parts[{j}] không hợp lệ")
                d = s(p.get("display"), MAX_PART_CHARS, f"{f}.parts[{j}].display", warn, required=True)
                t = s(p.get("tts") or p.get("display"), MAX_PART_CHARS, f"{f}.parts[{j}].tts", warn, required=True)
                total_tts += len(t)
                o["parts"].append({"display": d, "tts": t})
        out["slides"].append(o)

    if out["slides"][-1]["type"] != "cta":
        warn.append("slide cuối nên là cta")
    if not (MIN_TTS_CHARS <= total_tts <= MAX_TTS_CHARS):
        raise Reject(f"tổng lời đọc {total_tts} ký tự, cần {MIN_TTS_CHARS}-{MAX_TTS_CHARS} (~60-140 giây)")

    san_opsec = opsec_guard.audit_spec(out)
    if not san_opsec["pass"]:
        raise Reject("OPSEC: " + " | ".join(san_opsec["errors"][:4]))

    # Broadcast v3.1: TPL_01 / TPL_02 / TPL_03 MUST use 100% motion video backgrounds (bg_video)
    tpl_eff = str(out.get("template_id") or raw.get("_template_id") or "").strip()
    if tpl_eff in {"TPL_01_NEWS_INSIGHT", "TPL_02_FERTILISER_NEWS", "TPL_03_LOGISTICS_INSIGHT"}:
        missing_vids = [idx for idx, sl in enumerate(out["slides"], 1) if not sl.get("bg_video")]
        if missing_vids:
            raise Reject(f"VIDEO_ONLY_POLICY: {tpl_eff} bắt buộc 100% nền video (bg_video) — thiếu ở slide {missing_vids}")

    # Strict Vietnamese Broadcast TTS audit (hard-reject digits, TEU/Tê E U, Ba Con Cò pauses, slurring, unpaused phẩy)
    tts_audit = vn_tts_guard.audit_spec(out, require_geo=False)
    for w in tts_audit["warnings"]:
        warn.append(f"TTS_GEO: {w}")
    if not tts_audit["pass"]:
        raise Reject("TTS_GUARD: " + " | ".join(tts_audit["errors"][:4]))

    tpl_gz = raw.get("_tpl_gz_b64")
    if isinstance(tpl_gz, str) and 20 <= len(tpl_gz) <= 180000 and re.fullmatch(r"[A-Za-z0-9+/=\s]+", tpl_gz):
        out["_tpl_gz_b64"] = re.sub(r"\s+", "", tpl_gz)
    tpl_id = raw.get("_template_id")
    if isinstance(tpl_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{3,64}", tpl_id):
        out["_template_id"] = tpl_id
    silent_hold_s = sum(
        float(sl.get("hold_s") or 2.8)
        for sl in out["slides"]
        if sl.get("type") == "cta" and sl.get("silent")
    )
    out["_meta"] = {
        "tts_chars": total_tts,
        "est_seconds": round(total_tts / 19 + 0.5 * len(out["slides"]) + 1.6 + silent_hold_s, 1),
    }
    return out, warn


def main():
    args = sys.argv[1:]
    rid = None
    if "--reel-id" in args:
        k = args.index("--reel-id")
        rid = args[k + 1]
        del args[k:k + 2]
    src, dst = args
    try:
        raw = json.loads(Path(src).read_text(encoding="utf-8-sig"))
        out, warn = sanitize(raw, rid)
    except (Reject, json.JSONDecodeError, ValueError) as e:
        print(f"SPEC_REJECTED: {e}", file=sys.stderr)
        sys.exit(1)
    for w in warn:
        print(f"SPEC_WARN: {w}", file=sys.stderr)
    Path(dst).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"SPEC_OK slides={len(out['slides'])} tts_chars={out['_meta']['tts_chars']} est_s={out['_meta']['est_seconds']}")


if __name__ == "__main__":
    main()
