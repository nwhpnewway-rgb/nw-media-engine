#!/usr/bin/env python3
"""Fail-closed OPSEC Lint Guard for nw-media-engine (Broadcast v3.1 / TPL_01..TPL_08).

Policy (Anh Hoang clarification, 2026-12-19 09:03, Item #254 / NWL #253):
- ALLOWED: Public ocean carriers & their public domains (e.g., Maersk, MSC, CMA CGM,
  COSCO, Hapag-Lloyd, ONE, etc.) cited in market news (`TPL_03`) or technical guides
  (`TPL_04`). Neutral ISO references remain available as convenience constants.
- BLOCKED (fail-closed): All New Way Logistics (NWL) shipment and internal operational
  leaks across display/metadata fields (`footer`, `source_note`, `slide`, `slides`,
  `caption`, `subtitle`, `headline`, `title`, `credits`, `source`, `sources`, `text`,
  `display`, `tts`, etc.):
  1. Internal / specific vessel names (`M/V`, `M.V.`, `MV`, `S/S`, `Vessel:`, `Tàu: <name>`),
     preserving generic Vietnamese terms ("tàu container", "tàu biển", "tàu chở hàng",
     "chuyến tàu", "tàu container lạnh") and carrier phrases ("hãng tàu MSC").
  2. `IMO` 7-digit vessel numbers & `MMSI` 9-digit vessel identifiers.
  3. Real shipment identifiers: Bill of Lading (`B/L`, `BL No`, `HBL`, `MBL`, `Vận đơn số`),
     Booking numbers (`Booking No`, `BKG#`, `Số booking`), and real ISO 6346 container
     serial numbers (`[A-Z]{3}[UJZ]\\s*\\d{6}[\\s-]?\\d`).
  4. Internal NWL customer / contract / cost / margin leaks (`Hợp đồng số`, `Contract No`,
     `Khách hàng: <name>`, `Customer: <name>`, `Giá vốn nội bộ`, `Chi phí nội bộ`,
     `Lô hàng NWL`, `Invoice No` / `PO#` + ID), avoiding false positives on generic
     public market phrases ("giá cước tham khảo", "chi phí logistics",
     "khách hàng xuất nhập khẩu").
  5. Personal PII (email addresses, personal phone numbers) & secrets (`xoxb-`, `ghp_`,
     `PRIVATE KEY`, etc.).

Usage:
  python3 scripts/opsec_guard.py SPEC.json [--json]
  python3 scripts/opsec_guard.py --scan-repo [REPO_ROOT] [--json]
  python3 scripts/opsec_guard.py --self-test
"""
from __future__ import annotations

import argparse
import base64
import gzip
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

# Canonical approved neutral references (available for convenience; public carriers are also allowed)
NEUTRAL_SOURCE_NOTE_VI = "Nguồn: ISO 668 · ISO 1496-2 · Sổ tay Container Lạnh"
NEUTRAL_SOURCE_NOTE_EN = "Source: ISO 668 · ISO 1496-2 · Refrigerated Container Handbook"
NEUTRAL_SOURCE_NOTE_CTU_VI = "Nguồn: ISO 668 · Bộ quy tắc CTU Code"
NEUTRAL_SOURCE_NOTE_CTU_EN = "Source: ISO 668 · CTU Code"

# Priority display / metadata keys highlighted in spec audits (all nested strings are inspected fail-closed)
DISPLAY_FIELD_KEYS = frozenset(
    {
        "footer",
        "source_note",
        "slide",
        "slides",
        "caption",
        "subtitle",
        "headline",
        "highlight",
        "kicker",
        "title",
        "credits",
        "source",
        "sources",
        "text",
        "display",
        "tts",
        "note",
        "sub",
        "quote",
        "org",
        "speaker",
        "publisher",
        "article_title",
        "verdict",
        "tagline",
        "bg_caption",
        "bg_url",
        "bg_video",
        "thumb_url",
        "url",
        "name",
        "label",
        "route",
    }
)


class OPSECError(ValueError):
    """Raised when fail-closed OPSEC lint guard rejects a spec or artifact."""


# ---------- Compiled Rule Tables ----------
# Each entry: (rule_id, category, compiled_regex, description)

# Common non-vessel acronyms that may follow "tàu" in ALLCAPS (e.g., "tàu DAP", "tàu TEU", "tàu ISO")
_TAU_SAFE_ACRONYMS = (
    r"(?:TEU|FEU|ISO|CO2|CO₂|FCL|LCL|CIF|FOB|DDP|EXW|ETA|ETD|DEM|DET|HSSE|"
    r"VN|VND|USD|RO-RO|RORO|DAP|NPK|TACN|MAP|KCL|URE|SA|LNG|LPG|CNG)"
)
# Generic Vietnamese maritime nouns after "Tàu:" that are NOT proper vessel names
_TAU_COLON_GENERIC = (
    r"(?:container(?:\s+lạnh)?|biển|chở\s+hàng|hàng\s+rời|kéo|hỏa|thuyền|"
    r"nội\s+địa|quốc\s+tế|mẹ|con|dầu|khách|cá|lớn|chuyên\s+dụng)"
)

VESSEL_NAME_RULES: list[tuple[str, str, re.Pattern[str], str]] = [
    (
        "VESSEL_MV_SLASH",
        "vessel_name",
        re.compile(r"\bM\s*/\s*V\b|\bM\.V\.", re.IGNORECASE),
        "Motor Vessel prefix (M/V or M.V.)",
    ),
    (
        "VESSEL_MV_NAME",
        "vessel_name",
        re.compile(r"\bMV\s+[A-Z0-9][A-Za-z0-9\-]{1,}"),
        "Motor Vessel identifier (MV <VesselName>)",
    ),
    (
        "VESSEL_SS_PREFIX",
        "vessel_name",
        re.compile(r"\bS\s*/\s*S\b|\bS\.S\.", re.IGNORECASE),
        "Steamship vessel prefix (S/S or S.S.)",
    ),
    (
        "VESSEL_SS_NAME",
        "vessel_name",
        re.compile(r"\bSS\s+[A-Z][A-Za-z0-9\-]{2,}"),
        "Steamship vessel identifier (SS <VesselName>)",
    ),
    (
        "VESSEL_LABEL_EN",
        "vessel_name",
        re.compile(r"\bvessel(?:\s+name)?\s*[:#]\s*[A-Za-z0-9][^\n,;|]{1,}", re.IGNORECASE),
        "Labeled vessel name (Vessel: <name>)",
    ),
    (
        "VESSEL_LABEL_VI",
        "vessel_name",
        re.compile(
            rf"(?<!hãng\s)\b(?:tên\s+)?tàu\s*:\s*(?!{_TAU_COLON_GENERIC}\b)[^\s,;|]{{2,}}",
            re.IGNORECASE,
        ),
        "Labeled Vietnamese vessel name (Tàu: <proper name>)",
    ),
    (
        "VESSEL_TAU_ALLCAPS",
        "vessel_name",
        re.compile(rf"(?<![Hh]ãng\s)(?<![Đđ]ội\s)\b[Tt]àu\s+(?!{_TAU_SAFE_ACRONYMS}\b)[A-Z]{{2,}}\b"),
        "Vietnamese vessel marker followed by ALL-CAPS proper name",
    ),
]

VESSEL_ID_RULES: list[tuple[str, str, re.Pattern[str], str]] = [
    (
        "VESSEL_IMO_NUMBER",
        "vessel_id",
        re.compile(r"\bIMO[\s:#-]*\d{7}\b", re.IGNORECASE),
        "IMO 7-digit vessel identifier",
    ),
    (
        "VESSEL_MMSI_NUMBER",
        "vessel_id",
        re.compile(r"\bMMSI[\s:#-]*\d{9}\b", re.IGNORECASE),
        "MMSI 9-digit vessel identifier",
    ),
]

# Real shipment identifiers: B/L, HBL, MBL, Booking, ISO 6346 container serials
SHIPMENT_ID_RULES: list[tuple[str, str, re.Pattern[str], str]] = [
    (
        "SHIPMENT_BILL_OF_LADING",
        "shipment_id",
        re.compile(
            r"(?:"
            r"\b(?:(?:số\s+)?(?:b\s*/\s*l|bl|hbl|mbl|bill\s+of\s+lading|vận\s+đơn)"
            r"\s*(?:(?:no\.?|number|số)(?:\s*[:#])?|[:#])"
            r"|(?:số|mã)\s+(?:b\s*/\s*l|bl|hbl|mbl|vận\s+đơn)(?:\s*[:#])?)"
            r"\s*(?=[A-Za-z0-9\-_/]*\d)[A-Za-z0-9][A-Za-z0-9\-_/]{3,}"
            r"|"
            r"\b(?:b\s*/\s*l|hbl|mbl)\s+(?!20\d\d\b)"
            r"(?=[A-Za-z0-9\-_/]*\d)[A-Za-z0-9][A-Za-z0-9\-_/]{4,}"
            r")",
            re.IGNORECASE,
        ),
        "Bill of Lading identifier (B/L, BL No, HBL, MBL, Vận đơn số)",
    ),
    (
        "SHIPMENT_BOOKING_NUMBER",
        "shipment_id",
        re.compile(
            r"(?:"
            r"\b(?:(?:booking|bkg)\s*(?:(?:no\.?|number|số)(?:\s*[:#])?|[:#])"
            r"|(?:số|mã)\s+(?:booking|bkg)(?:\s*[:#])?)"
            r"\s*(?=[A-Za-z0-9\-_/]*\d)[A-Za-z0-9][A-Za-z0-9\-_/]{3,}"
            r"|"
            r"\bbkg\s+(?!20\d\d\b)(?=[A-Za-z0-9\-_/]*\d)[A-Za-z0-9][A-Za-z0-9\-_/]{4,}"
            r")",
            re.IGNORECASE,
        ),
        "Booking number identifier (Booking No, BKG#, Số booking)",
    ),
    (
        "SHIPMENT_ISO6346_CONTAINER",
        "shipment_id",
        re.compile(r"\b[A-Z]{3}[UJZ]\s*\d{6}[\s-]?\d\b"),
        "Real ISO 6346 container serial number",
    ),
]

# Internal NWL customer / contract / cost / margin / invoice / PO leaks
INTERNAL_OPS_RULES: list[tuple[str, str, re.Pattern[str], str]] = [
    (
        "OPS_CONTRACT_NUMBER",
        "internal_ops",
        re.compile(
            r"\b(?:hợp\s+đồng\s+số(?:\s*[:#])?|số\s+hợp\s+đồng(?:\s*[:#])?|"
            r"contract\s*(?:(?:no\.?|number)(?:\s*[:#])?|[:#]))"
            r"\s*(?=[A-Za-z0-9\-_/]*\d)[A-Za-z0-9][A-Za-z0-9\-_/]{2,}",
            re.IGNORECASE,
        ),
        "Internal contract number (Hợp đồng số / Contract No)",
    ),
    (
        "OPS_CUSTOMER_LABEL",
        "internal_ops",
        re.compile(
            r"\b(?:(?:tên\s+)?khách\s+hàng|customer(?:\s+name)?|consignee|shipper)"
            r"\s*[:#]\s*[^\n,;|]{2,}",
            re.IGNORECASE,
        ),
        "Labeled customer / consignee / shipper leak (Khách hàng: / Customer:)",
    ),
    (
        "OPS_INTERNAL_COST_MARGIN",
        "internal_ops",
        re.compile(
            r"\b(?:giá\s+vốn\s+nội\s+bộ|chi\s+phí\s+nội\s+bộ|"
            r"biên\s+lợi\s+nhuận\s+nội\s+bộ|lợi\s+nhuận\s+nội\s+bộ|"
            r"báo\s+giá\s+nội\s+bộ|internal\s+(?:cost|margin|pricing|rate\s+card))\b",
            re.IGNORECASE,
        ),
        "Internal NWL cost / margin / pricing leak",
    ),
    (
        "OPS_NWL_SHIPMENT",
        "internal_ops",
        re.compile(
            r"\b(?:lô\s+hàng\s+(?:của\s+)?(?:nwl|newway|new\s+way)|"
            r"nwl[\s\-_]+(?:shipment|lot|job|order|ref)\s*"
            r"(?:(?:no\.?|number|số)(?:\s*[:#])?|[:#-])?\s*"
            r"(?=[A-Za-z0-9\-_/]*\d)[A-Za-z0-9][A-Za-z0-9\-_/]{1,})\b",
            re.IGNORECASE,
        ),
        "Internal NWL shipment reference (Lô hàng NWL)",
    ),
    (
        "OPS_INVOICE_PO_NUMBER",
        "internal_ops",
        re.compile(
            r"\b(?:(?:invoice|inv)\s*(?:(?:no\.?|number)(?:\s*[:#])?|[:#])|"
            r"hóa\s+đơn\s+số(?:\s*[:#])?|số\s+hóa\s+đơn(?:\s*[:#])?|"
            r"(?:p\.?o\.?|purchase\s+order)\s*(?:(?:no\.?|number)(?:\s*[:#])?|[:#]))"
            r"\s*(?=[A-Za-z0-9\-_/]*\d)[A-Za-z0-9][A-Za-z0-9\-_/]{2,}",
            re.IGNORECASE,
        ),
        "Internal invoice or purchase order number (Invoice No / PO#)",
    ),
]

# Personal PII in display/metadata fields
PII_RULES: list[tuple[str, str, re.Pattern[str], str]] = [
    (
        "PII_EMAIL",
        "pii",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "Personal / internal email address in display or metadata field",
    ),
    (
        "PII_PHONE_VN",
        "pii",
        re.compile(
            r"(?:(?:\+?84|\(\+84\))[\s.\-]?[35789]\d{1,2}[\s.\-]?\d{3}[\s.\-]?\d{3,4}(?!\d)|"
            r"(?<![\d/A-Za-z])0[35789]\d[\s.\-]?\d{3}[\s.\-]?\d{4}(?!\d)|"
            r"(?<![\d/A-Za-z])0[35789]\d{2}[\s.\-]?\d{3}[\s.\-]?\d{3}(?!\d))"
        ),
        "Personal Vietnamese phone number in display or metadata field",
    ),
    (
        "PII_PHONE_LABELED",
        "pii",
        re.compile(
            r"\b(?:phone|tel|mobile|cell|zalo|whatsapp|hotline|sđt|điện\s+thoại)"
            r"\s*[:#]\s*\+?\d[\d\s.\-()]{7,}\d\b",
            re.IGNORECASE,
        ),
        "Labeled phone number in display or metadata field",
    ),
]

# Hardcoded secrets / credentials
SECRET_RULES: list[tuple[str, str, re.Pattern[str], str]] = [
    (
        "SECRET_SLACK_TOKEN",
        "secret",
        re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
        "Slack API token",
    ),
    (
        "SECRET_GITHUB_TOKEN",
        "secret",
        re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9]{20,})\b"),
        "GitHub personal access token",
    ),
    (
        "SECRET_GOOGLE_API_KEY",
        "secret",
        re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
        "Google API key",
    ),
    (
        "SECRET_OPENAI_KEY",
        "secret",
        re.compile(r"\bsk-[A-Za-z0-9]{24,}\b"),
        "OpenAI / API secret key",
    ),
    (
        "SECRET_AWS_KEY",
        "secret",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "AWS access key ID",
    ),
    (
        "SECRET_PRIVATE_KEY",
        "secret",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
        "PEM private key block",
    ),
]

ALL_RULES: list[tuple[str, str, re.Pattern[str], str]] = (
    VESSEL_NAME_RULES
    + VESSEL_ID_RULES
    + SHIPMENT_ID_RULES
    + INTERNAL_OPS_RULES
    + PII_RULES
    + SECRET_RULES
)

# Rules enforced on non-spec prose/code files (docs/*.md, scripts/*.py, bridge/*.gs) during repo scans
REPO_NON_SPEC_RULES: list[tuple[str, str, re.Pattern[str], str]] = (
    VESSEL_ID_RULES + SHIPMENT_ID_RULES + SECRET_RULES
)

_DATA_URI_RE = re.compile(r"data:[a-zA-Z0-9/+.-]+;base64,[A-Za-z0-9+/=\s]+")
_RICH_SPEC_RE = re.compile(r"window\.__RICH_SPEC\s*=\s*(\{.*?\});\s*</script>", re.S)


def audit_text(
    text: str,
    field_path: str = "",
    *,
    include_vessel_rules: bool = True,
    rules: list[tuple[str, str, re.Pattern[str], str]] | None = None,
    skip_rule_ids: set[str] | frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Inspect a single text string against OPSEC rules. Returns structured findings."""
    if not text:
        return []
    cleaned = _DATA_URI_RE.sub("", text)
    active_rules = rules if rules is not None else (ALL_RULES if include_vessel_rules else REPO_NON_SPEC_RULES)
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    loc_prefix = f"{field_path}: " if field_path else ""

    for rule_id, category, pat, desc in active_rules:
        if rule_id in skip_rule_ids:
            continue
        for m in pat.finditer(cleaned):
            matched = m.group(0).strip()
            key = (rule_id, matched.lower())
            if key in seen:
                continue
            seen.add(key)
            findings.append(
                {
                    "rule": rule_id,
                    "category": category,
                    "field": field_path or "<text>",
                    "match": matched,
                    "message": f"OPSEC [{rule_id}] {loc_prefix}{desc} (matched: {matched!r})",
                }
            )
    return findings


def _walk_spec(node: Any, path: str, findings: list[dict[str, Any]]) -> None:
    """Recursively inspect every string field in a JSON spec (fail-closed)."""
    if isinstance(node, dict):
        for k, v in node.items():
            key_s = str(k)
            child_path = f"{path}.{key_s}" if path else key_s
            if key_s == "_tpl_gz_b64" and isinstance(v, str) and len(v) >= 20:
                try:
                    html = gzip.decompress(base64.b64decode(v)).decode("utf-8", errors="ignore")
                except Exception:
                    continue
                m = _RICH_SPEC_RE.search(html)
                if m:
                    try:
                        rich = json.loads(m.group(1).replace("<\\/", "</"))
                        _walk_spec(rich, f"{child_path}.__RICH_SPEC", findings)
                    except Exception:
                        pass
                # Also inspect rendered HTML text outside scripts/base64 data URIs
                no_script = re.sub(r"<script\b[^>]*>.*?</script>", " ", html, flags=re.S | re.I)
                no_style = re.sub(r"<style\b[^>]*>.*?</style>", " ", no_script, flags=re.S | re.I)
                plain = re.sub(r"<[^>]+>", " ", no_style)
                findings.extend(audit_text(plain, field_path=f"{child_path}.html"))
                continue
            _walk_spec(v, child_path, findings)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            item_path = f"{path}[{idx}]" if path else f"[{idx}]"
            _walk_spec(item, item_path, findings)
    elif isinstance(node, str):
        findings.extend(audit_text(node, field_path=path))


def audit_spec(spec: Any) -> dict[str, Any]:
    """Fail-closed OPSEC audit of an entire reel/template JSON spec."""
    findings: list[dict[str, Any]] = []
    if not isinstance(spec, (dict, list)):
        if isinstance(spec, str):
            findings.extend(audit_text(spec, field_path="<root>"))
        else:
            findings.append(
                {
                    "rule": "OPSEC_INVALID_SPEC",
                    "category": "schema",
                    "field": "<root>",
                    "match": type(spec).__name__,
                    "message": f"OPSEC [OPSEC_INVALID_SPEC] expected dict/list spec, got {type(spec).__name__}",
                }
            )
    else:
        _walk_spec(spec, "", findings)

    errors = [f["message"] for f in findings]
    return {
        "pass": len(findings) == 0,
        "error_count": len(findings),
        "errors": errors,
        "findings": findings,
    }


def enforce_spec_opsec(spec: Any) -> None:
    """Raise `OPSECError` if `spec` contains any OPSEC violation (fail-closed)."""
    res = audit_spec(spec)
    if not res["pass"]:
        raise OPSECError(" | ".join(res["errors"][:6]))


# ---------- Repository-wide Template, Example & Default Scanner ----------

_REPO_TEXT_EXTS = {".json", ".html", ".css", ".js", ".md", ".txt", ".yml", ".yaml", ".gs", ".py", ".sh"}
_ZIP_TEXT_EXTS = {".json", ".html", ".css", ".js", ".md", ".txt"}
_FULL_OPSEC_PREFIXES = ("templates/", "reels/", "specs/", ".github/workflows/")
_SKIP_SCRIPT_FILES = {
    "scripts/opsec_guard.py",
    "scripts/vn_tts_guard.py",
    "scripts/reel_spec.py",
}


def scan_repo(repo_root: Path | str) -> dict[str, Any]:
    """Scan repository templates, examples, defaults, zip archives, docs, and workflows."""
    root = Path(repo_root).resolve()
    findings: list[dict[str, Any]] = []
    files_scanned = 0

    for path in sorted(root.rglob("*")):
        if not path.is_file() or ".git" in path.parts:
            continue
        rel = path.relative_to(root).as_posix()
        if path.name == "vendor_gsap.min.js":
            continue

        # Scan inside offline template zip archives (e.g. templates/nw2_template_offline_base.zip)
        if path.suffix.lower() == ".zip" and rel.startswith("templates/"):
            with zipfile.ZipFile(path, "r") as zf:
                for member in sorted(zf.namelist()):
                    if member.endswith("/") or member.endswith("vendor_gsap.min.js"):
                        continue
                    msuf = Path(member).suffix.lower()
                    if msuf not in _ZIP_TEXT_EXTS:
                        continue
                    files_scanned += 1
                    raw = zf.read(member).decode("utf-8", errors="ignore")
                    if msuf == ".json":
                        try:
                            obj = json.loads(raw)
                            res = audit_spec(obj)
                            for f in res["findings"]:
                                f["field"] = f"{rel}::{member}::{f['field']}"
                                f["message"] = f"OPSEC [{f['rule']}] {f['field']}: {f['match']!r}"
                                findings.append(f)
                            continue
                        except Exception:
                            pass
                    findings.extend(audit_text(raw, field_path=f"{rel}::{member}", include_vessel_rules=True))
            continue

        suf = path.suffix.lower()
        if suf not in _REPO_TEXT_EXTS:
            continue

        # Skip OPSEC guard definitions and unit test fixtures containing intentional negative strings
        if rel in _SKIP_SCRIPT_FILES or Path(rel).name.startswith("test_"):
            continue

        files_scanned += 1
        content = path.read_text(encoding="utf-8", errors="ignore")

        is_full_opsec = rel.startswith(_FULL_OPSEC_PREFIXES) or (rel.startswith("docs/") and suf == ".json")
        if is_full_opsec:
            if suf == ".json":
                try:
                    obj = json.loads(content)
                    res = audit_spec(obj)
                    for f in res["findings"]:
                        f["field"] = f"{rel}::{f['field']}"
                        f["message"] = f"OPSEC [{f['rule']}] {f['field']}: {f['match']!r}"
                        findings.append(f)
                    continue
                except Exception:
                    pass
            findings.extend(audit_text(content, field_path=rel, include_vessel_rules=True))
        else:
            # Docs prose, scripts, bridge, README: block real vessel/shipment IDs & hardcoded secrets
            findings.extend(audit_text(content, field_path=rel, include_vessel_rules=False))

    return {
        "pass": len(findings) == 0,
        "files_scanned": files_scanned,
        "error_count": len(findings),
        "errors": [f["message"] for f in findings],
        "findings": findings,
    }


def _run_self_tests() -> int:
    # 1. Public ocean carriers, neutral ISO references, and generic market/logistics terms MUST PASS
    ok_spec = {
        "title": "Bản tin cước biển & Hướng dẫn Container Lạnh ISO 1496-2",
        "source_note": "Nguồn: Maersk, MSC, CMA CGM, COSCO, Hapag-Lloyd, ONE (maersk.com / msc.com)",
        "footer": NEUTRAL_SOURCE_NOTE_VI,
        "credits": NEUTRAL_SOURCE_NOTE_EN,
        "slides": [
            {
                "type": "container_2d_spec",
                "headline": "Tàu container lạnh 40'HC và chuẩn ISO 668",
                "subtitle": "Giá cước tham khảo & chi phí logistics cho khách hàng xuất nhập khẩu",
                "text": (
                    "Hãng tàu MSC, Maersk, CMA CGM, COSCO, Hapag-Lloyd và Ocean Network Express "
                    "cập nhật lịch tàu container, tàu biển, tàu chở hàng, chuyến tàu và tàu container lạnh 20ft."
                ),
                "parts": [
                    {
                        "display": "Hãng tàu Maersk và MSC cập nhật giá cước tham khảo tuyến Á - Âu.",
                        "tts": "Hãng tàu cập nhật giá cước tham khảo và chi phí logistics cho khách hàng xuất nhập khẩu.",
                    }
                ],
            }
        ],
    }
    res_ok = audit_spec(ok_spec)
    assert res_ok["pass"], res_ok

    # 2. NWL shipment & internal operational leaks MUST FAIL CLOSED
    fake_slack = "-".join(["xoxb", "123456789012", "123456789012", "SyntheticTestToken"])
    fake_ghp = "_".join(["ghp", "A" * 36])
    fake_pem = " ".join(["-----BEGIN", "PRIVATE", "KEY-----"])
    bad_cases = [
        {"slides": [{"headline": "Vessel MV Star arriving at port"}]},
        {"slides": [{"text": "Lô hàng trên M/V Pacific Glory"}]},
        {"slides": [{"text": "Tàu: Hải Đăng 09 cập cảng"}]},
        {"slides": [{"text": "IMO 9876543"}]},
        {"source_note": "MMSI 123456789"},
        {"footer": "B/L No: NWL-2026-001"},
        {"slides": [{"caption": "HBL 2612001 / MBL MAEU998877"}]},
        {"slides": [{"text": "Booking No: BKG2612009"}]},
        {"slides": [{"text": "Số booking: 234567890"}]},
        {"slides": [{"text": "Container MSCU1234567 đã hạ bãi"}]},
        {"footer": "Hợp đồng số 12/2026/NWL"},
        {"source_note": "Contract No: NWL-2026-88"},
        {"slides": [{"text": "Khách hàng: Công ty TNHH Minh Phú"}]},
        {"slides": [{"text": "Customer: Acme Seafood Corp"}]},
        {"slides": [{"text": "Giá vốn nội bộ giảm nhẹ"}]},
        {"slides": [{"text": "Chi phí nội bộ tuyến Hải Phòng"}]},
        {"slides": [{"text": "Lô hàng NWL đang làm thủ tục"}]},
        {"slides": [{"text": "Invoice No: INV-2026-009 · PO# 45001234"}]},
        {"footer": "Contact ops@example-client.com"},
        {"footer": "Liên hệ 0912 345 678"},
        {"source_note": fake_slack},
        {"source_note": fake_ghp},
        {"slides": [{"text": fake_pem}]},
    ]
    for case in bad_cases:
        res_bad = audit_spec(case)
        assert not res_bad["pass"], f"Expected OPSEC rejection for {case!r}"

    print("OPSEC_GUARD_SELF_TEST: ALL PASS")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Fail-closed OPSEC Lint Guard (NWL shipments, vessels, IMO/MMSI, B/L, bookings, ISO 6346, PII, secrets)"
    )
    ap.add_argument("spec", nargs="?", help="Path to JSON spec file to audit")
    ap.add_argument("--scan-repo", nargs="?", const=".", help="Scan entire repository for OPSEC leaks")
    ap.add_argument("--json", action="store_true", help="Emit JSON output")
    ap.add_argument("--self-test", action="store_true", help="Run built-in self-tests")
    a = ap.parse_args()

    if a.self_test:
        sys.exit(_run_self_tests())

    if a.scan_repo is not None:
        res = scan_repo(Path(a.scan_repo))
    elif a.spec:
        raw = json.loads(Path(a.spec).read_text(encoding="utf-8-sig"))
        res = audit_spec(raw)
    else:
        ap.error("Provide a spec path, --scan-repo, or --self-test")

    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for err in res["errors"]:
            print(f"OPSEC_ERROR: {err}", file=sys.stderr)
        status = "PASS" if res["pass"] else "FAIL"
        extra = f" files_scanned={res['files_scanned']}" if "files_scanned" in res else ""
        print(f"OPSEC_GUARD: {status} errors={res['error_count']}{extra}")
    sys.exit(0 if res["pass"] else 1)


if __name__ == "__main__":
    main()
