#!/usr/bin/env python3
"""Strict Vietnamese Voiceover (TTS) Guard for NEWWAY Broadcast v3.0.

Enforces broadcast-grade Vietnamese narration standards for OmniVoice:
1. ZERO bare Arabic digits [0-9] inside `tts` (every number must be spelled in Vietnamese words).
2. ZERO digit-by-digit reading errors (e.g., "hai bốn tám bốn năm" for 24.845,
   "bốn năm đến sáu ngàn" for 4.500-6.000, "mười hai không" for 12.000).
3. Vietnamese decimal/fraction/range reading conventions ("phẩy", "phần tư", "từ ... đến ...").
4. Smooth brand phrasing (e.g., "ba con cò" lowercase continuous, never "Ba Con Cò" or "ba... con cò").
5. Standard international maritime/trade pronunciation:
   - TEU MUST be read as "tiu" (NEVER "TEU" or "Tê E U").
   - Raw English/chemical acronyms (GRDP, USD, USTR, NPK, DAP, KCl, EU, FOB, CIF, FEU) flagged in `tts`.
6. Geographic narration check: if a slide's visual references a province/city/country/region,
   its `tts` narration MUST voice that geographic location.
7. OPSEC check: 0% NWL shipment/operational leaks (internal vessels, IMO/MMSI, B/L, booking,
   ISO 6346 container serials, NWL customer/contract/internal cost, PII, secrets); public ocean
   carriers in market news / technical citations are allowed.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Tuple

try:
    import opsec_guard
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import opsec_guard

# ---------- Vietnamese Number-to-Words Helpers ----------

DIGITS_VI = ["không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín"]


def _read_three_digits(n: int, full: bool = False) -> str:
    h, rem = divmod(n, 100)
    t, u = divmod(rem, 10)
    out: List[str] = []
    if h > 0 or full:
        out.append(f"{DIGITS_VI[h]} trăm")
        if t == 0 and u > 0:
            out.append("lẻ")
    if t > 1:
        out.append(f"{DIGITS_VI[t]} mươi")
        if u == 1:
            out.append("mốt")
        elif u == 4:
            out.append("bốn")
        elif u == 5:
            out.append("lăm")
        elif u > 0:
            out.append(DIGITS_VI[u])
    elif t == 1:
        out.append("mười")
        if u == 5:
            out.append("lăm")
        elif u > 0:
            out.append(DIGITS_VI[u])
    elif u > 0:
        out.append(DIGITS_VI[u])
    return " ".join(out)


def vn_int_to_words(n: int, thousand_word: str = "ngàn") -> str:
    """Convert non-negative integer to natural Vietnamese broadcast words.

    Examples:
      24845 -> "hai mươi bốn ngàn, tám trăm bốn mươi lăm"
      4500  -> "bốn ngàn năm trăm"
      12000 -> "mười hai ngàn"
      500   -> "năm trăm"
    """
    if n < 0:
        return "âm " + vn_int_to_words(-n, thousand_word=thousand_word)
    if n == 0:
        return "không"
    units = ["", thousand_word, "triệu", "tỷ"]
    groups: List[int] = []
    x = n
    while x > 0:
        groups.append(x % 1000)
        x //= 1000
    parts: List[str] = []
    for idx in range(len(groups) - 1, -1, -1):
        g = groups[idx]
        if g == 0:
            continue
        is_highest = idx == len(groups) - 1
        chunk = _read_three_digits(g, full=not is_highest)
        unit = units[idx] if idx < len(units) else f"{thousand_word} tỷ"
        parts.append(f"{chunk} {unit}".strip())
    # Insert gentle broadcast comma between >=10.000 thousands group and non-zero hundreds
    # so OmniVoice never slurs long 5+ digit numbers like 24.845.
    if len(parts) >= 2 and groups[1] >= 10 and groups[0] > 0:
        return parts[0] + ", " + " ".join(parts[1:])
    return " ".join(parts)


def vn_decimal_to_words(raw: str, thousand_word: str = "ngàn") -> str:
    """Convert Vietnamese decimal string like '1,07' or '357,5' to words.

    '1,07' -> 'một phẩy không bảy'
    '357,5' -> 'ba trăm năm mươi bảy phẩy năm'
    """
    s = raw.strip().replace(".", "") if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", raw.strip()) else raw.strip()
    if "," in s:
        int_s, frac_s = s.split(",", 1)
    elif "." in s:
        int_s, frac_s = s.split(".", 1)
    else:
        return vn_int_to_words(int(s), thousand_word=thousand_word)
    int_words = vn_int_to_words(int(int_s), thousand_word=thousand_word)
    # Leading zero in decimal fraction ('07') is read digit-by-digit ('không bảy');
    # otherwise 2-digit values like '25' can be read 'hai mươi lăm' or 'hai lăm'.
    if frac_s.startswith("0") or len(frac_s) == 1:
        frac_words = " ".join(DIGITS_VI[int(c)] for c in frac_s)
    elif len(frac_s) == 2:
        frac_words = _read_three_digits(int(frac_s), full=False)
    else:
        frac_words = " ".join(DIGITS_VI[int(c)] for c in frac_s)
    # Empirically verified on k2-fsa/OmniVoice (DEC_PROBE_V31B): OmniVoice drops rare 'phẩy'
    # before 'phần trăm' (e.g. '2,7%' -> 'hai bảy'), whereas phonetic 'phảy' renders 100% crisp,
    # natural Vietnamese 'phẩy' across all digits & units without artificial comma pauses.
    return f"{int_words} phảy {frac_words}"


def vn_fraction_to_words(raw: str) -> str:
    """Convert fraction like '3/4' -> 'ba phần tư', '2/3' -> 'hai phần ba'."""
    m = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", raw)
    if not m:
        raise ValueError(f"Invalid fraction: {raw}")
    num, den = int(m.group(1)), int(m.group(2))
    num_w = vn_int_to_words(num)
    den_w = "tư" if den == 4 else vn_int_to_words(den)
    return f"{num_w} phần {den_w}"


def vn_range_to_words(low_raw: str, high_raw: str, thousand_word: str = "ngàn") -> str:
    """Convert Vietnamese numeric range like ('4', '500') or ('4.500', '6.000').

    Handles shorthand ranges like '4-500' -> 'từ bốn trăm đến năm trăm'.
    """
    lo = int(low_raw.replace(".", "").strip())
    hi = int(high_raw.replace(".", "").strip())
    if lo < 10 and hi >= 100 and hi % 100 == 0 and lo < hi // 100:
        lo *= 100
    elif lo < 100 and hi >= 1000 and hi % 1000 == 0 and lo < hi // 1000:
        lo *= 1000
    lo_w = vn_int_to_words(lo, thousand_word=thousand_word)
    hi_w = vn_int_to_words(hi, thousand_word=thousand_word)
    sep = ", đến " if lo >= 1000 else " đến "
    return f"từ {lo_w}{sep}{hi_w}"


# ---------- Audit Rules ----------

OPSEC_PATTERNS = [
    r"\bM\s*/\s*V\b",
    r"\bM\.V\.",
    r"\bMV\s+[A-Z]",
    r"\bm/v\b",
    r"\btàu\s+[A-Z]{2,}",
]

# Raw acronyms forbidden in Vietnamese TTS (must be expanded or phoneticized)
FORBIDDEN_TTS_ACRONYMS = {
    r"\bTEU\b": 'đọc là "tiu" (không viết TEU)',
    r"\bTê\s+E\s+U\b": 'đọc là "tiu" theo chuẩn thương mại quốc tế (không đọc "Tê E U")',
    r"\bGRDP\b": 'đọc rõ "tổng sản phẩm trên địa bàn"',
    r"\bUSD\b": 'đọc rõ "đô la Mỹ"',
    r"\bUSTR\b": 'đọc rõ "Đại diện Thương mại Hoa Kỳ"',
    r"\bNPK\b": 'đọc là "nờ pê ka"',
    r"\bDAP\b": 'đọc là "đê a pê"',
    r"\bKCl\b": 'đọc là "ka li clo rua"',
    r"\bEU\b": 'đọc là "Liên minh châu Âu"',
    r"\bFEU\b": 'đọc là "ép i u" hoặc "công ten nơ bốn mươi phít"',
    r"\bFOB\b": 'đọc là "ép ô bê"',
    r"\bCIF\b": 'đọc là "xi ai ép"',
    r"\bTP\.?\s*HCM\b": 'đọc rõ "Thành phố Hồ Chí Minh"',
    r"\bĐBSCL\b": 'đọc rõ "Đồng bằng sông Cửu Long"',
    r"\bKKT\b": 'đọc rõ "khu kinh tế"',
}

# Brand phrases that cause artificial TTS pauses if capitalized or punctuated
BRAND_TTS_TRAPS = [
    (r"\bBa\s+Con\s+Cò\b", 'Viết thường liền mạch "ba con cò" trong tts để OmniVoice không ngắt quãng "ba... con cò"'),
    (r"\bba[\.,…\s]{2,}con\s+cò\b", 'Không đặt dấu chấm/phẩy giữa "ba con cò" trong tts'),
]

# Detect suspicious digit-by-digit Vietnamese reading (e.g. "hai bốn tám bốn năm", "mười hai không", "bốn năm đến sáu ngàn")
SINGLE_DIGITS = r"(?:không|một|hai|ba|bốn|tư|năm|sáu|bảy|tám|chín)"
DIGIT_SLUR_PATTERNS = [
    (
        re.compile(rf"\b{SINGLE_DIGITS}\s+{SINGLE_DIGITS}\s+{SINGLE_DIGITS}\b", re.I),
        "Nghi đọc số tách từng chữ số (vd: 'hai bốn tám') — phải đọc đầy đủ hàng ngàn/trăm/mươi",
    ),
    (
        re.compile(rf"\b(?:mười\s+{SINGLE_DIGITS}|{SINGLE_DIGITS})\s+không\s+(?:đến|tới|ngàn|nghìn)\b", re.I),
        "Nghi đọc lỗi 'mười hai không' / '<số> không' — phải đọc đúng hàng ngàn (vd: 'mười hai ngàn')",
    ),
    (
        re.compile(rf"\b{SINGLE_DIGITS}\s+{SINGLE_DIGITS}\s+(?:đến|tới)\s+{SINGLE_DIGITS}\s+(?:ngàn|nghìn)\b", re.I),
        "Nghi đọc thiếu hàng ngàn (vd: 'bốn năm đến sáu ngàn') — phải đọc 'từ bốn ngàn năm trăm đến sáu ngàn'",
    ),
]

# Known geographic anchors: (canonical_name, visual_regex, tts_accept_regex)
GEO_ANCHORS: List[Tuple[str, re.Pattern, re.Pattern]] = [
    ("TP. Hồ Chí Minh", re.compile(r"\b(?:TP\.?\s*HCM|TP\.?\s*Hồ Chí Minh|Thành phố Hồ Chí Minh|Sài Gòn)\b", re.I),
     re.compile(r"(?:thành phố hồ chí minh|sài gòn)", re.I)),
    ("Khánh Hòa / Vân Phong", re.compile(r"\b(?:Khánh Hòa|Vân Phong)\b", re.I),
     re.compile(r"(?:khánh hòa|vân phong)", re.I)),
    ("Hải Phòng / Lạch Huyện", re.compile(r"\b(?:Hải Phòng|Lạch Huyện)\b", re.I),
     re.compile(r"(?:hải phòng|lạch huyện)", re.I)),
    ("Tây Nam Bộ / ĐBSCL", re.compile(r"\b(?:Tây Nam Bộ|ĐBSCL|Đồng bằng sông Cửu Long|Miền Tây)\b", re.I),
     re.compile(r"(?:tây nam bộ|đồng bằng sông cửu long|miền tây)", re.I)),
    ("Miền Bắc", re.compile(r"\bMiền Bắc\b", re.I),
     re.compile(r"miền bắc", re.I)),
    ("Ninh Bình", re.compile(r"\bNinh Bình\b", re.I),
     re.compile(r"ninh bình", re.I)),
    ("Cà Mau", re.compile(r"\bCà Mau\b", re.I),
     re.compile(r"cà mau", re.I)),
    ("Phú Mỹ", re.compile(r"\bPhú Mỹ\b", re.I),
     re.compile(r"phú mỹ", re.I)),
    ("Hà Bắc", re.compile(r"\bHà Bắc\b", re.I),
     re.compile(r"hà bắc", re.I)),
    ("Đình Vũ", re.compile(r"\bĐình Vũ\b", re.I),
     re.compile(r"đình vũ", re.I)),
    ("Ấn Độ", re.compile(r"\bẤn Độ\b", re.I),
     re.compile(r"ấn độ", re.I)),
    ("Hoa Kỳ / Mỹ", re.compile(r"\b(?:Hoa Kỳ|Mỹ|USTR)\b", re.I),
     re.compile(r"(?:hoa kỳ|mỹ)", re.I)),
    ("Trung Quốc", re.compile(r"\bTrung Quốc\b", re.I),
     re.compile(r"trung quốc", re.I)),
    ("Dung Quất", re.compile(r"\bDung Quất\b", re.I),
     re.compile(r"dung quất", re.I)),
    ("Đà Nẵng", re.compile(r"\bĐà Nẵng\b", re.I),
     re.compile(r"đà nẵng", re.I)),
    ("Cần Thơ", re.compile(r"\bCần Thơ\b", re.I),
     re.compile(r"cần thơ", re.I)),
    ("Cái Mép", re.compile(r"\bCái Mép\b", re.I),
     re.compile(r"cái mép", re.I)),
]


def _slide_visual_text(sl: Dict[str, Any]) -> str:
    """Collect visible text fields of a slide (excluding parts/URLs) to check geo anchors."""
    chunks: List[str] = []
    for k in ("kicker", "headline", "highlight", "sub", "table_title", "publisher", "article_title", "quote", "verdict", "tagline"):
        v = sl.get(k)
        if isinstance(v, str):
            chunks.append(v)
    for k in ("chips", "bullets", "rows", "stats", "steps", "events", "left_items", "right_items"):
        arr = sl.get(k)
        if isinstance(arr, list):
            for it in arr:
                if isinstance(it, dict):
                    for vk in ("name", "label", "text", "title", "note"):
                        if isinstance(it.get(vk), str):
                            chunks.append(it[vk])
    return " ".join(chunks)


def audit_tts_line(tts: str, slide_idx: int, part_idx: int) -> Tuple[List[str], List[str]]:
    """Audit a single TTS line. Returns (errors, warnings)."""
    errors: List[str] = []
    warnings: List[str] = []
    loc = f"slide[{slide_idx}].parts[{part_idx}]"

    # 1. ZERO bare digits [0-9]
    digits = re.findall(r"\d+(?:[.,/\-–]\d+)*%?", tts)
    if digits:
        errors.append(f"{loc}: phát hiện chữ số chưa chuyển sang chữ viết trong tts: {digits}")

    # 2. ZERO digit-by-digit slurring
    for pat, msg in DIGIT_SLUR_PATTERNS:
        m = pat.search(tts)
        if m:
            errors.append(f"{loc}: {msg} (khớp: {m.group(0)!r})")

    # 3. Brand continuous phrasing traps (e.g. "Ba Con Cò")
    for pat_s, msg in BRAND_TTS_TRAPS:
        m = re.search(pat_s, tts)
        if m:
            errors.append(f"{loc}: {msg} (khớp: {m.group(0)!r})")

    # 4. Forbidden trade/maritime acronyms (TEU -> tiu, etc.)
    for pat_s, hint in FORBIDDEN_TTS_ACRONYMS.items():
        m = re.search(pat_s, tts, flags=re.I if pat_s.startswith(r"\bTê") else 0)
        if m:
            errors.append(f"{loc}: thuật ngữ {m.group(0)!r} chưa chuẩn hóa TTS — {hint}")

    # 5. Suspicious raw "%" or "/" in TTS
    if "%" in tts:
        errors.append(f"{loc}: còn ký tự '%' trong tts — phải viết 'phần trăm'")
    if re.search(r"\b\w+/\w+\b", tts):
        errors.append(f"{loc}: còn dấu '/' trong tts — phải đọc rõ (vd: 'phần tư', 'trên mỗi', 'ngày ... tháng ...')")

    # 5b. Empirically verified on k2-fsa/OmniVoice (DEC_PROBE_V31B): rare 'phẩy' gets dropped
    # before 'phần trăm' ('2,7%' -> 'hai bảy'), whereas phonetic 'phảy' pronounces 100% crisp.
    m_dec = re.search(r"\bphẩy\b", tts, re.I)
    if m_dec:
        errors.append(
            f"{loc}: dùng 'phảy' thay vì {m_dec.group(0)!r} trong tts (vd: 'hai phảy bảy phần trăm') để OmniVoice phát âm rõ 100% không nuốt chữ"
        )

    # 6. OPSEC (fail-closed: NWL shipment & internal operational leaks; public ocean carriers allowed)
    for finding in opsec_guard.audit_text(tts, field_path=f"{loc}.tts"):
        errors.append(finding["message"])

    return errors, warnings


def audit_spec(spec: Dict[str, Any], require_geo: bool = True) -> Dict[str, Any]:
    """Audit an entire reel.json spec for strict Vietnamese Broadcast TTS rules."""
    errors: List[str] = []
    warnings: List[str] = []

    slides = spec.get("slides") or []
    for si, sl in enumerate(slides, 1):
        tts_all: List[str] = []
        for pi, p in enumerate(sl.get("parts") or [], 1):
            tts = str(p.get("tts") or "")
            tts_all.append(tts)
            e, w = audit_tts_line(tts, si, pi)
            errors.extend(e)
            warnings.extend(w)

        # Geographic narration check per slide (skip pure CTA slide)
        if sl.get("type") != "cta":
            vis = _slide_visual_text(sl)
            joined_tts = " ".join(tts_all)
            # Check primary geographic anchor in kicker/headline/table_title
            primary_vis = " ".join(str(sl.get(k) or "") for k in ("kicker", "headline", "highlight", "table_title"))
            for geo_name, vis_re, tts_re in GEO_ANCHORS:
                if vis_re.search(primary_vis) and not tts_re.search(joined_tts):
                    msg = f"slide[{si}]: hiển thị địa danh {geo_name!r} nhưng lời đọc tts không nhắc tên địa danh này"
                    if require_geo:
                        errors.append(msg)
                    else:
                        warnings.append(msg)
                elif vis_re.search(vis) and not tts_re.search(joined_tts):
                    warnings.append(f"slide[{si}]: nội dung thẻ nhắc địa danh {geo_name!r} nhưng tts chưa đọc tên địa danh")

    # Full fail-closed OPSEC audit across all display/metadata fields (footer, source_note, slides, etc.)
    opsec_res = opsec_guard.audit_spec(spec)
    for finding in opsec_res["findings"]:
        # Avoid duplicate errors for slide[i].parts[j].tts already checked in audit_tts_line
        if re.fullmatch(r"slides\[\d+\]\.parts\[\d+\]\.tts", str(finding.get("field") or "")):
            continue
        errors.append(finding["message"])

    return {
        "pass": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }


def _run_self_tests() -> int:
    assert vn_int_to_words(24845) == "hai mươi bốn ngàn, tám trăm bốn mươi lăm", vn_int_to_words(24845)
    assert vn_int_to_words(4500) == "bốn ngàn năm trăm", vn_int_to_words(4500)
    assert vn_int_to_words(12000) == "mười hai ngàn", vn_int_to_words(12000)
    assert vn_decimal_to_words("1,07") == "một phảy không bảy", vn_decimal_to_words("1,07")
    assert vn_decimal_to_words("357,5") == "ba trăm năm mươi bảy phảy năm", vn_decimal_to_words("357,5")
    assert vn_fraction_to_words("3/4") == "ba phần tư", vn_fraction_to_words("3/4")
    assert vn_range_to_words("4", "500") == "từ bốn trăm đến năm trăm", vn_range_to_words("4", "500")
    assert vn_range_to_words("4.500", "6.000") == "từ bốn ngàn năm trăm, đến sáu ngàn", vn_range_to_words("4.500", "6.000")
    assert vn_range_to_words("12.000", "18.000") == "từ mười hai ngàn, đến mười tám ngàn", vn_range_to_words("12.000", "18.000")

    bad_spec = {
        "slides": [
            {
                "type": "stats",
                "kicker": "Hải Phòng · Lạch Huyện",
                "headline": "Lạch Huyện",
                "parts": [
                    {"display": "24.845 tỷ, 12.000-18.000 TEU", "tts": "Hai bốn tám bốn năm tỷ, mười hai không đến mười tám ngàn Tê E U."},
                    {"display": "NPK Ba Con Cò 2,7%", "tts": "Nờ Pê Ka Ba Con Cò giảm hai phẩy bảy phần trăm."},
                ],
            }
        ]
    }
    res = audit_spec(bad_spec, require_geo=True)
    assert not res["pass"]
    assert res["error_count"] >= 5, res

    good_spec = {
        "source_note": opsec_guard.NEUTRAL_SOURCE_NOTE_VI,
        "slides": [
            {
                "type": "stats",
                "kicker": "Hải Phòng · Lạch Huyện",
                "headline": "Lạch Huyện",
                "parts": [
                    {
                        "display": "Tại Hải Phòng, Lạch Huyện vốn 24.845 tỷ, đón tàu container 12.000–18.000 TEU.",
                        "tts": "Tại thành phố Hải Phòng, cảng Lạch Huyện tổng vốn hai mươi bốn ngàn, tám trăm bốn mươi lăm tỷ đồng, đón tàu container từ mười hai ngàn, đến mười tám ngàn tiu.",
                    },
                    {
                        "display": "NPK 20-20-15 Ba Con Cò giảm 2,7% đạt 3/4 sản lượng.",
                        "tts": "Phân hỗn hợp nờ pê ka hiệu ba con cò giảm hai phảy bảy phần trăm, đạt ba phần tư sản lượng.",
                    },
                ],
            }
        ]
    }
    res_ok = audit_spec(good_spec, require_geo=True)
    assert res_ok["pass"], res_ok

    # Public ocean carrier citations in market news / technical guides MUST PASS
    ok_carrier = {
        "source_note": "Source: Maersk Market Update & MSC Shipping (maersk.com)",
        "slides": good_spec["slides"],
    }
    res_carrier = audit_spec(ok_carrier, require_geo=False)
    assert res_carrier["pass"], res_carrier

    # NWL shipment & internal operational leaks MUST FAIL CLOSED
    bad_opsec_cases = [
        {"source_note": "Báo cáo xếp dỡ M/V Pacific Glory", "slides": good_spec["slides"]},
        {"source_note": "IMO 9876543 · MMSI 123456789", "slides": good_spec["slides"]},
        {"source_note": "B/L No: NWL-2026-001", "slides": good_spec["slides"]},
        {"source_note": "Container MSCU1234567 đã hạ bãi", "slides": good_spec["slides"]},
        {"footer": "Khách hàng: Công ty ABC · Giá vốn nội bộ", "slides": good_spec["slides"]},
    ]
    for leak_case in bad_opsec_cases:
        res_leak = audit_spec(leak_case, require_geo=False)
        assert not res_leak["pass"] and any("OPSEC" in e for e in res_leak["errors"]), (leak_case, res_leak)

    print("VN_TTS_GUARD_SELF_TEST: ALL PASS")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("spec", nargs="?", help="Path to reel.json")
    ap.add_argument("--no-require-geo", action="store_true", help="Downgrade missing geo anchor to warning")
    ap.add_argument("--json", action="store_true", help="Print JSON result")
    ap.add_argument("--self-test", action="store_true", help="Run built-in unit tests")
    a = ap.parse_args()
    if a.self_test:
        sys.exit(_run_self_tests())
    if not a.spec:
        ap.error("spec path required unless --self-test")
    raw = json.loads(Path(a.spec).read_text(encoding="utf-8-sig"))
    res = audit_spec(raw, require_geo=not a.no_require_geo)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for e in res["errors"]:
            print(f"TTS_ERROR: {e}", file=sys.stderr)
        for w in res["warnings"]:
            print(f"TTS_WARN: {w}", file=sys.stderr)
        print(f"TTS_GUARD: {'PASS' if res['pass'] else 'FAIL'} errors={res['error_count']} warnings={res['warning_count']}")
    sys.exit(0 if res["pass"] else 1)


if __name__ == "__main__":
    main()
