#!/usr/bin/env python3
"""Fail-closed B-Roll Usage Registry for NEWWAY Media Engine (Broadcast v3.1 / VM Muse).

Compatible with `nw-media-usage-registry-v2` (`MEDIA_USAGE_REGISTRY.json`) and legacy v1
entries (`nw-media-usage-registry-v1`). Enforces fail-closed `MAX_USES = 1`:
  - 0% reuse within a single video (intra-video uniqueness across slides)
  - 0% reuse across videos forever (cross-video uniqueness via canonical URL,
    canonical media_id (`pexels:<id>`, `mixkit:<id>`, `unsplash:<id>`), and `sha256`)
  - Atomic persistence (`tmp + fsync + os.replace`) ONLY after QA PASS
  - Helper to format `06_MEDIA_LIFECYCLE` tracking sheet rows
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import gzip
import hashlib
import json
import os
import posixpath
import re
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

SCHEMA_VERSION = "nw-media-usage-registry-v2"
COMPATIBLE_SCHEMAS = {"nw-media-usage-registry-v1", "nw-media-usage-registry-v2"}
MAX_USES = 1

VIDEO_ONLY_TEMPLATES = {
    "TPL_01_NEWS_INSIGHT",
    "TPL_02_FERTILISER_NEWS",
    "TPL_03_LOGISTICS_INSIGHT",
}

LEGACY_RETIRED_MEDIA_IDS = {
    "pexels:7519262",
    "pexels:31673795",
    "pexels:32932496",
    "pexels:38414152",
    "pexels:36652842",
    "pexels:14782814",
    "pexels:2199293",
    "pexels:33520381",
    "pexels:40034390",
    "pexels:31727389",
}

MEDIA_LIFECYCLE_HEADERS = [
    "RECORDED_AT",
    "TASK_ID",
    "REEL_ID",
    "TEMPLATE_ID",
    "SLIDE_INDEX",
    "MEDIA_ID",
    "SOURCE_PLATFORM",
    "CANONICAL_URL",
    "SHA256",
    "USE_COUNT",
    "MAX_USES",
    "QA_VERDICT",
    "EPHEMERAL_STATUS",
    "PRODUCT_LINK",
]

_GMT7 = dt.timezone(dt.timedelta(hours=7))


class RegistryError(RuntimeError):
    """Raised on missing, corrupted, or incompatible registry state (fail-closed)."""


class RegistryConflictError(RegistryError):
    """Raised when B-roll uniqueness or video-only policy checks fail."""


def now_gmt7_iso() -> str:
    """Return current GMT+7 ISO-8601 timestamp with second precision."""
    return dt.datetime.now(_GMT7).isoformat(timespec="seconds")


def normalize_url(raw_url: str) -> str:
    """Normalize HTTP(S), file://, or local media paths to a canonical URL string."""
    raw = str(raw_url or "").strip()
    if not raw:
        return ""
    if re.match(r"^https?://", raw, re.I):
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        port = parts.port
        if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
            port = None
        netloc = f"{host}:{port}" if port else host
        path = re.sub(r"/{2,}", "/", parts.path or "")
        if path != "/":
            path = path.rstrip("/")
        return f"{scheme}://{netloc}{path}"
    if raw.lower().startswith("file://"):
        parts = urlsplit(raw)
        local_p = unquote(parts.path or "")
        p_obj = Path(local_p)
        norm_p = p_obj.resolve().as_posix() if p_obj.exists() else posixpath.normpath(local_p)
        return f"file://{norm_p}"
    p_obj = Path(raw)
    if p_obj.exists():
        return p_obj.resolve().as_posix()
    return posixpath.normpath(raw.replace("\\", "/"))


def canonicalize_media_id(raw_id: str) -> str:
    """Normalize v1/v2 media ID aliases (`mixkit_video:<id>` -> `mixkit:<id>`, etc.)."""
    mid = str(raw_id or "").strip().lower()
    if not mid:
        return ""
    if mid.startswith("mixkit_video:"):
        return "mixkit:" + mid.split(":", 1)[1]
    if mid.startswith("pexels_video:"):
        return "pexels:" + mid.split(":", 1)[1]
    return mid


def detect_source_platform(raw_url: str, canonical_id: str) -> str:
    """Infer platform identifier for lifecycle reporting."""
    if canonical_id.startswith("mixkit:"):
        return "mixkit"
    if canonical_id.startswith("pexels:"):
        return "pexels"
    if canonical_id.startswith("unsplash:"):
        return "unsplash"
    if re.match(r"^https?://", str(raw_url or "").strip(), re.I):
        return "web"
    return "local"


def extract_media_id(raw_url: str) -> str:
    """Extract canonical media_id (`mixkit:<id>`, `pexels:<id>`, `unsplash:<id>`, or `url:<norm>`)."""
    raw = str(raw_url or "").strip()
    if not raw:
        return ""

    patterns = (
        (r"assets\.mixkit\.co/videos/(\d+)/", "mixkit"),
        (r"mixkit\.co/free-stock-video/[^/?#]*-(\d+)", "mixkit"),
        (r"videos\.pexels\.com/video-files/(\d+)/", "pexels"),
        (r"pexels\.com/(?:video-files|video)/[^/?#]*?(\d+)/?(?:[?#].*)?$", "pexels"),
        (r"pexels\.com/download/video/(\d+)", "pexels"),
        (r"images\.pexels\.com/(?:photos|videos)/(\d+)/", "pexels"),
        (r"pexels\.com/(?:photos/|photo/[^/?#]*-)(\d+)", "pexels"),
        (r"(?:images\.)?unsplash\.com/photo-([A-Za-z0-9_-]+)", "unsplash"),
    )
    for pat, prefix in patterns:
        m = re.search(pat, raw, re.I)
        if m:
            return canonicalize_media_id(f"{prefix}:{m.group(1)}")

    norm = normalize_url(raw)
    return f"url:{norm}" if norm else ""


def compute_file_sha256(path: str | Path) -> str:
    """Stream-compute lowercase SHA-256 hex digest of a local file."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def create_empty_registry() -> dict[str, Any]:
    """Create a fresh `nw-media-usage-registry-v2` dictionary."""
    return {
        "schema": SCHEMA_VERSION,
        "max_uses": MAX_USES,
        "updated_at": now_gmt7_iso(),
        "legacy_fallback_retired": [
            {"media_id": canonicalize_media_id(mid)} for mid in sorted(LEGACY_RETIRED_MEDIA_IDS)
        ],
        "used_media": [],
        "used_solution_angles": [],
    }


def load_registry(path: str | Path, allow_missing: bool = False) -> dict[str, Any]:
    """Fail-closed registry loader. Rejects missing/corrupt/unknown-schema files."""
    p = Path(path)
    if not p.exists():
        if allow_missing:
            return create_empty_registry()
        raise RegistryError(f"Registry file missing (fail-closed): {p}")
    try:
        raw_text = p.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except Exception as exc:
        raise RegistryError(f"Registry unreadable or invalid JSON ({p}): {exc}") from exc

    if not isinstance(data, dict):
        raise RegistryError(f"Registry root must be a JSON object ({p})")
    schema = data.get("schema")
    if schema not in COMPATIBLE_SCHEMAS:
        raise RegistryError(f"Unsupported registry schema {schema!r}; expected one of {sorted(COMPATIBLE_SCHEMAS)}")
    used_media = data.get("used_media", [])
    if not isinstance(used_media, list):
        raise RegistryError("Registry field 'used_media' must be a list")
    retired = data.get("legacy_fallback_retired", [])
    if not isinstance(retired, list):
        raise RegistryError("Registry field 'legacy_fallback_retired' must be a list")
    return data


def _unwrap_slides(spec: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Resolve effective template_id and slide list (including embedded `_tpl_gz_b64` if needed)."""
    tpl_id = str(spec.get("template_id") or spec.get("_template_id") or "").strip()
    slides = spec.get("slides")
    tpl_gz = spec.get("_tpl_gz_b64")
    if isinstance(tpl_gz, str) and len(tpl_gz) >= 20:
        try:
            html = gzip.decompress(base64.b64decode(tpl_gz)).decode("utf-8", errors="ignore")
            m = re.search(r"window\.__RICH_SPEC\s*=\s*(\{.*?\});\s*</script>", html, re.S)
            if m:
                rich = json.loads(m.group(1).replace("<\\/", "</"))
                if isinstance(rich, dict):
                    tpl_id = str(rich.get("template_id") or tpl_id).strip()
                    if isinstance(rich.get("slides"), list) and rich["slides"]:
                        slides = rich["slides"]
        except Exception:
            pass
    if not isinstance(slides, list):
        return tpl_id, []
    return tpl_id, [s for s in slides if isinstance(s, dict)]


def extract_spec_media(
    spec: dict[str, Any],
    sha256_by_slide: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """Extract normalized slide media descriptors (`bg_video` primary, else `bg_url`)."""
    _, slides = _unwrap_slides(spec)
    sha_map = {int(k): str(v).strip().lower() for k, v in (sha256_by_slide or {}).items() if v}
    entries: list[dict[str, Any]] = []
    for idx, sl in enumerate(slides, 1):
        bg_video = str(sl.get("bg_video") or "").strip()
        bg_url = str(sl.get("bg_url") or "").strip()
        field = "bg_video" if bg_video else ("bg_url" if bg_url else "")
        raw_url = bg_video or bg_url
        if not raw_url:
            continue
        canonical_url = normalize_url(raw_url)
        media_id = extract_media_id(raw_url)
        sha = str(sha_map.get(idx) or sl.get("bg_sha256") or sl.get("sha256") or "").strip().lower()
        if not sha and not re.match(r"^https?://", raw_url, re.I):
            local_candidate = Path(raw_url[7:] if raw_url.lower().startswith("file://") else raw_url)
            if local_candidate.is_file():
                sha = compute_file_sha256(local_candidate)
        entries.append(
            {
                "slide_index": idx,
                "field": field,
                "raw_url": raw_url,
                "canonical_url": canonical_url,
                "media_id": media_id,
                "source_platform": detect_source_platform(raw_url, media_id),
                "sha256": sha,
            }
        )
    return entries


def _collect_registry_indexes(
    registry: dict[str, Any],
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Build used/retired lookup maps for media_id, canonical_url, and sha256."""
    used_ids: dict[str, str] = {}
    used_urls: dict[str, str] = {}
    used_hashes: dict[str, str] = {}

    for mid in LEGACY_RETIRED_MEDIA_IDS:
        cm = canonicalize_media_id(mid)
        if cm:
            used_ids[cm] = "LEGACY_RETIRED"

    for item in registry.get("legacy_fallback_retired") or []:
        if isinstance(item, dict):
            cm = canonicalize_media_id(str(item.get("media_id") or ""))
            cu = normalize_url(str(item.get("canonical_url") or item.get("url") or ""))
            ch = str(item.get("sha256") or "").strip().lower()
            if cm:
                used_ids[cm] = "LEGACY_RETIRED"
            if cu:
                used_urls[cu] = "LEGACY_RETIRED"
            if ch:
                used_hashes[ch] = "LEGACY_RETIRED"
        elif isinstance(item, str):
            cm = canonicalize_media_id(item)
            if cm:
                used_ids[cm] = "LEGACY_RETIRED"

    for item in registry.get("used_media") or []:
        if not isinstance(item, dict):
            continue
        owner = str(item.get("task_id") or item.get("reel_id") or "PREVIOUS_TASK")
        cm = canonicalize_media_id(str(item.get("media_id") or ""))
        cu = normalize_url(str(item.get("canonical_url") or item.get("url") or item.get("raw_url") or ""))
        if not cm and cu:
            cm = extract_media_id(cu)
        ch = str(item.get("sha256") or "").strip().lower()
        if cm:
            used_ids.setdefault(cm, owner)
        if cu:
            used_urls.setdefault(cu, owner)
        if ch:
            used_hashes.setdefault(ch, owner)

    return used_ids, used_urls, used_hashes


def check_spec_unique(
    spec: dict[str, Any],
    registry: dict[str, Any] | None,
    sha256_by_slide: dict[int, str] | None = None,
) -> dict[str, Any]:
    """Fail-closed uniqueness audit (`MAX_USES=1`) across intra-video and historical usage."""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(spec, dict):
        return {
            "pass": False,
            "max_uses": MAX_USES,
            "checked_slides": 0,
            "unique_media_count": 0,
            "entries": [],
            "errors": ["FAIL_CLOSED: spec must be a JSON object"],
            "warnings": warnings,
        }

    if not isinstance(registry, dict) or registry.get("schema") not in COMPATIBLE_SCHEMAS:
        return {
            "pass": False,
            "max_uses": MAX_USES,
            "checked_slides": 0,
            "unique_media_count": 0,
            "entries": [],
            "errors": ["FAIL_CLOSED: registry missing or invalid schema"],
            "warnings": warnings,
        }

    if registry.get("max_uses", MAX_USES) != MAX_USES:
        warnings.append(f"Registry declared max_uses={registry.get('max_uses')}; enforcing hard MAX_USES={MAX_USES}")

    tpl_id, slides = _unwrap_slides(spec)
    if not slides:
        errors.append("SPEC_EMPTY: spec contains no slides")

    if tpl_id in VIDEO_ONLY_TEMPLATES:
        missing = [i for i, sl in enumerate(slides, 1) if not str(sl.get("bg_video") or "").strip()]
        if missing:
            errors.append(f"VIDEO_ONLY_POLICY: {tpl_id} requires bg_video on every slide (missing: {missing})")

    entries = extract_spec_media(spec, sha256_by_slide=sha256_by_slide)
    hist_ids, hist_urls, hist_hashes = _collect_registry_indexes(registry)

    seen_ids: dict[str, int] = {}
    seen_urls: dict[str, int] = {}
    seen_hashes: dict[str, int] = {}

    for ent in entries:
        si = ent["slide_index"]
        mid = ent["media_id"]
        curl = ent["canonical_url"]
        sha = ent["sha256"]

        # Cross-video / retired checks
        if mid and mid in hist_ids:
            errors.append(f"MAX_USES_VIOLATION: slide {si} media_id {mid!r} already used/retired ({hist_ids[mid]})")
        if curl and curl in hist_urls:
            errors.append(f"MAX_USES_VIOLATION: slide {si} canonical URL {curl!r} already used ({hist_urls[curl]})")
        if sha and sha in hist_hashes:
            errors.append(f"MAX_USES_VIOLATION: slide {si} sha256 {sha[:12]}... already used ({hist_hashes[sha]})")

        # Intra-video checks
        if mid and mid in seen_ids:
            errors.append(f"INTRA_VIDEO_DUPLICATE: slide {si} duplicates media_id {mid!r} from slide {seen_ids[mid]}")
        elif mid:
            seen_ids[mid] = si

        if curl and curl in seen_urls:
            errors.append(f"INTRA_VIDEO_DUPLICATE: slide {si} duplicates canonical URL {curl!r} from slide {seen_urls[curl]}")
        elif curl:
            seen_urls[curl] = si

        if sha and sha in seen_hashes:
            errors.append(f"INTRA_VIDEO_DUPLICATE: slide {si} duplicates sha256 {sha[:12]}... from slide {seen_hashes[sha]}")
        elif sha:
            seen_hashes[sha] = si

    unique_keys = {e["media_id"] or e["canonical_url"] for e in entries if e["media_id"] or e["canonical_url"]}
    return {
        "pass": len(errors) == 0,
        "max_uses": MAX_USES,
        "template_id": tpl_id,
        "checked_slides": len(slides),
        "unique_media_count": len(unique_keys),
        "entries": entries,
        "errors": errors,
        "warnings": warnings,
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write JSON atomically via same-directory temp file + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
            json.dump(payload, tf, ensure_ascii=False, indent=2)
            tf.write("\n")
            tf.flush()
            os.fsync(tf.fileno())
        os.replace(str(tmp_path), str(path))
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def record_spec_usage(
    spec: dict[str, Any],
    registry_path: str | Path,
    qa_passed: bool = True,
    sha256_by_slide: dict[int, str] | None = None,
    task_id: str | None = None,
    ephemeral_purged: bool = True,
) -> dict[str, Any]:
    """Atomically record spec B-roll usage ONLY when `qa_passed=True` and uniqueness passes."""
    if not qa_passed:
        return {
            "recorded": False,
            "reason": "QA_NOT_PASSED",
            "added_count": 0,
            "registry_path": str(registry_path),
        }

    reg_p = Path(registry_path)
    registry = load_registry(reg_p, allow_missing=True)
    check = check_spec_unique(spec, registry, sha256_by_slide=sha256_by_slide)
    if not check["pass"]:
        raise RegistryConflictError("; ".join(check["errors"]))

    now_iso = now_gmt7_iso()
    eff_reel_id = str(spec.get("reel_id") or task_id or "").strip()
    eff_task_id = str(task_id or eff_reel_id or "UNKNOWN_TASK").strip()
    tpl_id = check["template_id"]

    used_media = list(registry.get("used_media") or [])
    added_records: list[dict[str, Any]] = []
    for ent in check["entries"]:
        rec = {
            "media_id": ent["media_id"],
            "canonical_url": ent["canonical_url"],
            "raw_url": ent["raw_url"],
            "sha256": ent["sha256"],
            "source_platform": ent["source_platform"],
            "field": ent["field"],
            "slide_index": ent["slide_index"],
            "task_id": eff_task_id,
            "reel_id": eff_reel_id,
            "template_id": tpl_id,
            "use_count": 1,
            "max_uses": MAX_USES,
            "qa_passed": True,
            "ephemeral_purged": bool(ephemeral_purged),
            "recorded_at": now_iso,
        }
        used_media.append(rec)
        added_records.append(rec)

    angles = list(registry.get("used_solution_angles") or [])
    angle = str(spec.get("solution_angle") or "").strip()
    if angle:
        angles.append({"task_id": eff_task_id, "solution_angle": angle, "recorded_at": now_iso})

    updated = {
        "schema": SCHEMA_VERSION,
        "max_uses": MAX_USES,
        "updated_at": now_iso,
        "legacy_fallback_retired": registry.get("legacy_fallback_retired")
        or [{"media_id": canonicalize_media_id(mid)} for mid in sorted(LEGACY_RETIRED_MEDIA_IDS)],
        "used_media": used_media,
        "used_solution_angles": angles,
    }
    _atomic_write_json(reg_p, updated)
    return {
        "recorded": True,
        "schema": SCHEMA_VERSION,
        "added_count": len(added_records),
        "total_used": len(used_media),
        "registry_path": str(reg_p),
        "records": added_records,
    }


def format_media_lifecycle_rows(
    spec: dict[str, Any],
    entries: list[dict[str, Any]] | None = None,
    task_id: str | None = None,
    qa_verdict: str = "PASS",
    ephemeral_status: str = "PURGED_0MB_VPS",
    product_link: str = "",
    recorded_at: str | None = None,
) -> list[list[Any]]:
    """Format rows aligned with `06_MEDIA_LIFECYCLE` spreadsheet columns."""
    tpl_id, _ = _unwrap_slides(spec)
    eff_reel_id = str(spec.get("reel_id") or task_id or "").strip()
    eff_task_id = str(task_id or eff_reel_id or "UNKNOWN_TASK").strip()
    ts = recorded_at or now_gmt7_iso()
    rows_src = entries if entries is not None else extract_spec_media(spec)
    rows: list[list[Any]] = []
    for ent in rows_src:
        rows.append(
            [
                ts,
                eff_task_id,
                eff_reel_id,
                tpl_id,
                int(ent["slide_index"]),
                ent["media_id"],
                ent["source_platform"],
                ent["canonical_url"],
                ent.get("sha256", ""),
                1,
                MAX_USES,
                qa_verdict,
                ephemeral_status,
                product_link,
            ]
        )
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description="NEWWAY Broadcast v3.1 B-roll uniqueness registry (MAX_USES=1)")
    sp = ap.add_subparsers(dest="cmd", required=True)

    p_init = sp.add_parser("init", help="Create an empty nw-media-usage-registry-v2 file")
    p_init.add_argument("--registry", required=True)

    p_check = sp.add_parser("check", help="Check spec uniqueness against registry (fail-closed)")
    p_check.add_argument("--spec", required=True)
    p_check.add_argument("--registry", required=True)

    p_rec = sp.add_parser("record", help="Atomically record spec media usage after QA PASS")
    p_rec.add_argument("--spec", required=True)
    p_rec.add_argument("--registry", required=True)
    p_rec.add_argument("--qa-passed", action="store_true", help="Must be set explicitly after QA PASS")
    p_rec.add_argument("--task-id", default="")

    p_rows = sp.add_parser("lifecycle-rows", help="Output 06_MEDIA_LIFECYCLE JSON rows")
    p_rows.add_argument("--spec", required=True)
    p_rows.add_argument("--task-id", default="")
    p_rows.add_argument("--qa-verdict", default="PASS")
    p_rows.add_argument("--product-link", default="")

    a = ap.parse_args()
    if a.cmd == "init":
        p = Path(a.registry)
        _atomic_write_json(p, create_empty_registry())
        print(json.dumps({"initialized": str(p), "schema": SCHEMA_VERSION, "max_uses": MAX_USES}))
        return

    spec = json.loads(Path(a.spec).read_text(encoding="utf-8-sig"))
    if a.cmd == "check":
        try:
            reg = load_registry(a.registry, allow_missing=False)
        except RegistryError as exc:
            print(json.dumps({"pass": False, "errors": [str(exc)]}, ensure_ascii=False, indent=2))
            sys.exit(1)
        res = check_spec_unique(spec, reg)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res["pass"] else 1)

    if a.cmd == "record":
        if not a.qa_passed:
            res = record_spec_usage(spec, a.registry, qa_passed=False, task_id=a.task_id or None)
            print(json.dumps(res, ensure_ascii=False, indent=2), file=sys.stderr)
            sys.exit(1)
        try:
            res = record_spec_usage(spec, a.registry, qa_passed=True, task_id=a.task_id or None)
        except RegistryError as exc:
            print(json.dumps({"recorded": False, "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
            sys.exit(1)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    if a.cmd == "lifecycle-rows":
        rows = format_media_lifecycle_rows(
            spec,
            task_id=a.task_id or None,
            qa_verdict=a.qa_verdict,
            product_link=a.product_link,
        )
        print(json.dumps({"headers": MEDIA_LIFECYCLE_HEADERS, "rows": rows}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
