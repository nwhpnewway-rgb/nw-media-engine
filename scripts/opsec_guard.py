#!/usr/bin/env python3
"""Fail-closed OPSEC Lint Guard for nw-media-engine (Broadcast v3.1 / TPL_01..TPL_08).

Prevents real ocean carrier / shipping line names & domains, internal/private vessel
names, and IMO (7-digit) / MMSI (9-digit) vessel identifiers from leaking into any
rendered video spec, template, example, default, or CI artifact.

Approved neutral technical references (Anh Hoang, Item #247 / NWL #250):
- VI (Reefer / TPL_04): "Nguồn: ISO 668 · ISO 1496-2 · Sổ tay Container Lạnh"
- EN (Reefer / TPL_04): "Source: ISO 668 · ISO 1496-2 · Refrigerated Container Handbook"
- Non-reefer / General: neutral ISO 668 / CTU Code references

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

# Canonical approved neutral references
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

OCEAN_CARRIER_RULES: list[tuple[str, str, re.Pattern[str], str]] = [
    # Maersk & subsidiaries (Hamburg Sud, Sealand, Safmarine)
    (
        "CARRIER_MAERSK",
        "ocean_carrier",
        re.compile(
            r"(?:\b(?:a\.?\s*p\.?\s*m[øo]ller[\s\-]*)?maersk\b|"
            r"\b(?:[a-z0-9-]+\.)*maersk(?:line|sealand)?\.(?:com|dk|net)\b|"
            r"\bhamburg[\s\-]+s[uü]d\b|\b(?:[a-z0-9-]+\.)*hamburgsud\.com\b|"
            r"\bsealand\s+maersk\b|\b(?:[a-z0-9-]+\.)*sealandmaersk\.com\b|\bsafmarine\b)",
            re.IGNORECASE,
        ),
        "Maersk / Maersk group ocean carrier reference",
    ),
    # MSC (Mediterranean Shipping Company) — avoid false positives on academic "MSc"
    (
        "CARRIER_MSC_PHRASE",
        "ocean_carrier",
        re.compile(
            r"(?:\bmediterranean\s+shipping(?:\s+company|\s+co\.?)?\b|"
            r"\b(?:[a-z0-9-]+\.)*msc\.(?:com|ch)\b|"
            r"\bmsc\s+(?:shipping|line|lines|container|containers|reefer|cargo|freight|mediterranean|logistics|maritime|guide|handbook)\b|"
            r"\b(?:hãng\s+tàu|carrier|shipping\s+line|nguồn|source)\s*:?\s*msc\b)",
            re.IGNORECASE,
        ),
        "MSC (Mediterranean Shipping Company) reference",
    ),
    (
        "CARRIER_MSC_CODE",
        "ocean_carrier",
        re.compile(r"\bMSC\b"),
        "MSC ocean carrier acronym",
    ),
    # CMA CGM & subsidiaries (APL, ANL, CNC)
    (
        "CARRIER_CMA_CGM",
        "ocean_carrier",
        re.compile(
            r"(?:\bcma[\s\-/]*cgm\b|\b(?:[a-z0-9-]+\.)*cma-?cgm\.com\b|"
            r"\b(?:[a-z0-9-]+\.)*apl\.com\b|\bapl\s+(?:shipping|line|lines|container|reefer)\b|"
            r"\b(?:[a-z0-9-]+\.)*anl\.com\.au\b|\banl\s+(?:shipping|container|line)\b|"
            r"\bcnc[\s\-]+line\b|\b(?:[a-z0-9-]+\.)*cnc-ebusiness\.com\b)",
            re.IGNORECASE,
        ),
        "CMA CGM group ocean carrier reference",
    ),
    # COSCO
    (
        "CARRIER_COSCO",
        "ocean_carrier",
        re.compile(
            r"(?:\bcosco(?:\s+shipping(?:\s+lines)?)?\b|"
            r"\b(?:[a-z0-9-]+\.)*coscoshipping\.com\b|\b(?:[a-z0-9-]+\.)*coscon\.com\b)",
            re.IGNORECASE,
        ),
        "COSCO Shipping ocean carrier reference",
    ),
    # Hapag-Lloyd
    (
        "CARRIER_HAPAG_LLOYD",
        "ocean_carrier",
        re.compile(
            r"(?:\bhapag[\s\-]*lloyd\b|\b(?:[a-z0-9-]+\.)*hapag-?lloyd\.com\b)",
            re.IGNORECASE,
        ),
        "Hapag-Lloyd ocean carrier reference",
    ),
    # ONE (Ocean Network Express) — NEVER match standalone English word "one" or prose "on one line"
    (
        "CARRIER_ONE",
        "ocean_carrier",
        re.compile(
            r"(?:\bocean\s+network\s+express\b|"
            r"\b(?:[a-z0-9-]+\.)*one-line\.com\b|"
            r"\bone-line\b|"
            r"(?<!on\s)(?<!in\s)\bone\s+line\b(?!\s+(?:of|within|at|with|per|max|fit|text|wrap|break))|"
            r"\bone\s+(?:shipping|container\s+line|reefer|maritime)\b|"
            r"\b(?:hãng\s+tàu|carrier|shipping\s+line|nguồn|source)\s*:?\s*one(?:\s+line)?\b)",
            re.IGNORECASE,
        ),
        "ONE (Ocean Network Express) carrier reference",
    ),
    # Evergreen
    (
        "CARRIER_EVERGREEN",
        "ocean_carrier",
        re.compile(
            r"(?:\bevergreen\b|\b(?:[a-z0-9-]+\.)*evergreen-(?:line|marine)\.com\b)",
            re.IGNORECASE,
        ),
        "Evergreen Marine ocean carrier reference",
    ),
    # HMM (Hyundai Merchant Marine) — avoid lowercase conversational "hmm"
    (
        "CARRIER_HMM_PHRASE",
        "ocean_carrier",
        re.compile(
            r"(?:\bhyundai\s+merchant\s+marine\b|"
            r"\b(?:[a-z0-9-]+\.)*hmm21\.com\b|"
            r"\bhmm\s+(?:shipping|line|lines|container|reefer|cargo|co\.?)\b|"
            r"\b(?:hãng\s+tàu|carrier|shipping\s+line|nguồn|source)\s*:?\s*hmm\b)",
            re.IGNORECASE,
        ),
        "HMM (Hyundai Merchant Marine) reference",
    ),
    (
        "CARRIER_HMM_CODE",
        "ocean_carrier",
        re.compile(r"\bHMM\b"),
        "HMM ocean carrier acronym",
    ),
    # Yang Ming
    (
        "CARRIER_YANG_MING",
        "ocean_carrier",
        re.compile(
            r"(?:\byang[\s\-]*ming\b|\b(?:[a-z0-9-]+\.)*yangming\.com\b|\b(?:[a-z0-9-]+\.)*yml\.com\.tw\b)",
            re.IGNORECASE,
        ),
        "Yang Ming ocean carrier reference",
    ),
    # ZIM
    (
        "CARRIER_ZIM_PHRASE",
        "ocean_carrier",
        re.compile(
            r"(?:\bzim\s+(?:integrated\s+shipping|shipping|line|lines|container|reefer|cargo)\b|"
            r"\b(?:[a-z0-9-]+\.)*zim\.com\b|"
            r"\b(?:hãng\s+tàu|carrier|shipping\s+line|nguồn|source)\s*:?\s*zim\b)",
            re.IGNORECASE,
        ),
        "ZIM ocean carrier reference",
    ),
    (
        "CARRIER_ZIM_CODE",
        "ocean_carrier",
        re.compile(r"\bZIM\b"),
        "ZIM ocean carrier acronym",
    ),
    # Wan Hai
    (
        "CARRIER_WAN_HAI",
        "ocean_carrier",
        re.compile(
            r"(?:\bwan[\s\-]*hai\b|\b(?:[a-z0-9-]+\.)*wanhai\.com\b)",
            re.IGNORECASE,
        ),
        "Wan Hai Lines ocean carrier reference",
    ),
    # PIL (Pacific International Lines) — separate code rule so Python `from PIL import` isn't flagged in .py scans
    (
        "CARRIER_PIL_PHRASE",
        "ocean_carrier",
        re.compile(
            r"(?:\bpacific\s+international\s+lines\b|"
            r"\b(?:[a-z0-9-]+\.)*pilship\.com\b|"
            r"\bpil\s+(?:shipping|line|lines|container|reefer|cargo|pacific)\b|"
            r"\b(?:hãng\s+tàu|carrier|shipping\s+line|nguồn|source)\s*:?\s*pil\b)",
            re.IGNORECASE,
        ),
        "PIL (Pacific International Lines) reference",
    ),
    (
        "CARRIER_PIL_CODE",
        "ocean_carrier",
        re.compile(r"\bPIL\b"),
        "PIL ocean carrier acronym",
    ),
    # OOCL
    (
        "CARRIER_OOCL",
        "ocean_carrier",
        re.compile(
            r"(?:\boocl\b|\borient\s+overseas\s+container\s+line\b|\b(?:[a-z0-9-]+\.)*oocl\.com\b)",
            re.IGNORECASE,
        ),
        "OOCL ocean carrier reference",
    ),
    # SITC
    (
        "CARRIER_SITC",
        "ocean_carrier",
        re.compile(
            r"(?:\bsitc\b|\b(?:[a-z0-9-]+\.)*sitcline\.com\b|\b(?:[a-z0-9-]+\.)*sitc\.com\b)",
            re.IGNORECASE,
        ),
        "SITC ocean carrier reference",
    ),
    # KMTC
    (
        "CARRIER_KMTC",
        "ocean_carrier",
        re.compile(
            r"(?:\bkmtc\b|\bkorea\s+marine\s+transport\b|"
            r"\b(?:[a-z0-9-]+\.)*ekmtc\.com\b|\b(?:[a-z0-9-]+\.)*kmtc\.co\.kr\b)",
            re.IGNORECASE,
        ),
        "KMTC ocean carrier reference",
    ),
    # TS Lines
    (
        "CARRIER_TS_LINES",
        "ocean_carrier",
        re.compile(
            r"(?:\bt\.?s\.?\s*lines?\b|\btslines\b|\b(?:[a-z0-9-]+\.)*tslines\.com\b)",
            re.IGNORECASE,
        ),
        "TS Lines ocean carrier reference",
    ),
    # SeaLead
    (
        "CARRIER_SEALEAD",
        "ocean_carrier",
        re.compile(
            r"(?:\bsealead\b|\bsea\s+lead\s+shipping\b|\b(?:[a-z0-9-]+\.)*sea-?lead\.com\b)",
            re.IGNORECASE,
        ),
        "SeaLead ocean carrier reference",
    ),
    # Matson
    (
        "CARRIER_MATSON",
        "ocean_carrier",
        re.compile(
            r"(?:\bmatson\b|\b(?:[a-z0-9-]+\.)*matson\.com\b)",
            re.IGNORECASE,
        ),
        "Matson ocean carrier reference",
    ),
    # Regional / additional container shipping lines
    (
        "CARRIER_REGIONAL",
        "ocean_carrier",
        re.compile(
            r"(?:\bsinokor\b|\b(?:[a-z0-9-]+\.)*sinokor\.co\.kr\b|"
            r"\bheung[\s\-]+a\b|\b(?:[a-z0-9-]+\.)*heung-?a\.com\b|"
            r"\bnamsung\s+shipping\b|\b(?:[a-z0-9-]+\.)*namsung\.co\.kr\b|"
            r"\bsm\s+line\b|\b(?:[a-z0-9-]+\.)*smline\.com\b|"
            r"\binterasia\s+lines?\b|\b(?:[a-z0-9-]+\.)*interasia\.cc\b|"
            r"\bsamudera\s+shipping\b|\b(?:[a-z0-9-]+\.)*samudera\.id\b|"
            r"\bregional\s+container\s+lines\b|\b(?:[a-z0-9-]+\.)*rclgroup\.com\b|"
            r"\bgold\s+star\s+line\b|\b(?:[a-z0-9-]+\.)*gslcorp\.com\b|"
            r"\bcu\s+lines\b|\b(?:[a-z0-9-]+\.)*culines\.com\b|"
            r"\bswire\s+shipping\b|\b(?:[a-z0-9-]+\.)*swireshipping\.com\b|"
            r"\bx[\s\-]*press\s+feeders\b|\b(?:[a-z0-9-]+\.)*x-pressfeeders\.com\b|"
            r"\bunifeeder\b|\b(?:[a-z0-9-]+\.)*unifeeder\.com\b|"
            r"\bnyk\s+line\b|\b(?:[a-z0-9-]+\.)*nykline\.com\b|"
            r"\b(?:[a-z0-9-]+\.)*k-?line\.com\b|\b(?:[a-z0-9-]+\.)*molpower\.com\b)",
            re.IGNORECASE,
        ),
        "Regional ocean carrier / shipping line reference",
    ),
]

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
            rf"\b(?:tên\s+)?tàu\s*:\s*(?!{_TAU_COLON_GENERIC}\b)[^\s,;|]{{2,}}",
            re.IGNORECASE,
        ),
        "Labeled Vietnamese vessel name (Tàu: <proper name>)",
    ),
    (
        "VESSEL_TAU_ALLCAPS",
        "vessel_name",
        re.compile(rf"\b[Tt]àu\s+(?!{_TAU_SAFE_ACRONYMS}\b)[A-Z]{{2,}}\b"),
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

ALL_RULES: list[tuple[str, str, re.Pattern[str], str]] = (
    OCEAN_CARRIER_RULES + VESSEL_NAME_RULES + VESSEL_ID_RULES
)

_DATA_URI_RE = re.compile(r"data:[a-zA-Z0-9/+.-]+;base64,[A-Za-z0-9+/=\s]+")
_RICH_SPEC_RE = re.compile(r"window\.__RICH_SPEC\s*=\s*(\{.*?\});\s*</script>", re.S)


def audit_text(
    text: str,
    field_path: str = "",
    *,
    include_vessel_rules: bool = True,
    skip_rule_ids: set[str] | frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Inspect a single text string against OPSEC rules. Returns structured findings."""
    if not text:
        return []
    cleaned = _DATA_URI_RE.sub("", text)
    rules = ALL_RULES if include_vessel_rules else OCEAN_CARRIER_RULES
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    loc_prefix = f"{field_path}: " if field_path else ""

    for rule_id, category, pat, desc in rules:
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
            # Skip Python `PIL` acronym rule in YAML/shell/code; keep all carrier names/domains + vessel rules
            skip_ids = frozenset({"CARRIER_PIL_CODE"}) if suf in {".yml", ".yaml", ".py", ".sh"} else frozenset()
            findings.extend(audit_text(content, field_path=rel, include_vessel_rules=True, skip_rule_ids=skip_ids))
        else:
            # Docs prose, scripts, bridge, README: enforce 0 real ocean carrier names/URLs
            skip_ids = frozenset({"CARRIER_PIL_CODE"}) if suf in {".py", ".sh", ".gs"} else frozenset()
            findings.extend(audit_text(content, field_path=rel, include_vessel_rules=False, skip_rule_ids=skip_ids))

    return {
        "pass": len(findings) == 0,
        "files_scanned": files_scanned,
        "error_count": len(findings),
        "errors": [f["message"] for f in findings],
        "findings": findings,
    }


def _run_self_tests() -> int:
    # 1. Neutral VI & EN references and generic logistics terms MUST PASS
    ok_spec = {
        "title": "Hướng dẫn Container Lạnh ISO 1496-2",
        "source_note": NEUTRAL_SOURCE_NOTE_VI,
        "footer": NEUTRAL_SOURCE_NOTE_EN,
        "credits": NEUTRAL_SOURCE_NOTE_CTU_VI,
        "slides": [
            {
                "type": "container_2d_spec",
                "headline": "Tàu container lạnh và một trong các chuẩn ISO 668",
                "subtitle": "One of the most reliable standards for reefer cargo (CTU Code / IMO/ILO/UNECE)",
                "text": "Vận hành tàu container, tàu biển, chuyến tàu và tàu container lạnh đạt chuẩn.",
                "parts": [{"display": "One stop logistics solution for tàu container lạnh.", "tts": "Giải pháp tàu biển."}],
            }
        ],
    }
    res_ok = audit_spec(ok_spec)
    assert res_ok["pass"], res_ok

    # 2. Negative checks MUST FAIL CLOSED
    bad_cases = [
        {"footer": "Source: Maersk Reefer Guide"},
        {"source_note": "https://www.msc.com/en/solutions/reefer"},
        {"slides": [{"text": "CMA CGM & Hapag-Lloyd 40ft specs"}]},
        {"slide": {"caption": "Ocean Network Express / one-line.com"}},
        {"slides": [{"headline": "Vessel MV Star arriving at port"}]},
        {"slides": [{"text": "Lô hàng trên M/V Pacific Glory"}]},
        {"slides": [{"text": "Tàu: Hải Đăng 09 cập cảng"}]},
        {"slides": [{"text": "IMO 9876543"}]},
        {"source_note": "MMSI 123456789"},
    ]
    for case in bad_cases:
        res_bad = audit_spec(case)
        assert not res_bad["pass"], f"Expected OPSEC rejection for {case!r}"

    print("OPSEC_GUARD_SELF_TEST: ALL PASS")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="Fail-closed OPSEC Lint Guard (carriers, vessels, IMO/MMSI)")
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
