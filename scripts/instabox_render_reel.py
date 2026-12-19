#!/usr/bin/env python3
"""Unified InstaBox Free Broadcast v3.1 + VieNeu-TTS v3 Turbo Entrypoint.

Reuses the repository's existing Broadcast v3.1 & Pure VM modules cleanly with
zero duplicated helpers:
- Preflight: `reel_spec.py` + `vn_tts_guard.py` + fail-closed `broll_registry.py` (`MAX_USES=1`)
- `--renderer hyperframes`: per-part `vieneu_tts_worker.py` (24kHz PCM16) ->
  `reel_v2.py` (`assemble` + `build`) -> local Chromium/HyperFrames 1080x1920 @ 30fps ->
  `mix_broadcast_audio.py` (-14.0 LUFS EBU R128) -> H.264/AAC MP4
- `--renderer pillow`: `vieneu_tts_worker.py` -> `vm_render_reel.py` (all 8 pillars `TPL_01..TPL_08`)
- Post-render: `qa.py`, 4-panel `__qa_grid.png`, `__thumb.jpg`, atomic registry commit
  (ONLY on `qa_pass=True` when `--skip-registry-commit` is unset), `__qa.json`, `__report.md`,
  `NW_GHA_Bridge_DTH` `handleVmRenderDone_` `<task_id>.json`, and guaranteed `--tmp-dir` cleanup.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from typing import Any, Callable

import numpy as np

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import broll_registry  # noqa: E402
import mix_broadcast_audio  # noqa: E402
import opsec_guard  # noqa: E402
import reel_spec  # noqa: E402
import reel_v2  # noqa: E402
import vieneu_tts_worker  # noqa: E402
import vm_render_reel  # noqa: E402
import vn_tts_guard  # noqa: E402

PIPELINE_ID = "PIPE_NEWWAY_01_CONTENT_MEDIA"
EXEC_MODE = "ENGINE"
RENDER_BACKEND = "INSTABOX"
TTS_ENGINE_LABEL = "VieNeu-TTS v3 Turbo"
DEFAULT_TMP_DIR = "/data/tmp"
DEFAULT_CACHE_DIR = "/data/cache"
TARGET_LUFS = -14.0
TARGET_TP = -1.5

BLUEPRINT_ONLY_TYPES = set(vm_render_reel.SLIDE_TYPES) - set(reel_spec.SLIDE_TYPES)

BRIDGE_V3_MANIFEST_KEYS = (
    "task_id",
    "source_task_id",
    "pipeline_id",
    "exec_mode",
    "render_backend",
    "managed_by_core",
    "time_gmt7",
    "status",
    "qa_pass",
    "qa_verdict",
    "template_id",
    "duration_s",
    "audio_lufs",
    "peak_rss_mib",
    "tts_engine",
    "renderer",
    "media_used",
    "product_mp4_id",
    "product_mp4_url",
    "files",
    "summary",
)


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for InstaBox Free rendering."""
    default_tmp = os.environ.get("TMPDIR", "").strip() or DEFAULT_TMP_DIR
    ap = argparse.ArgumentParser(
        description="Unified InstaBox Broadcast v3.1 + VieNeu-TTS v3 Turbo Render Entrypoint"
    )
    ap.add_argument("--spec", required=True, help="Path to input reel JSON spec")
    ap.add_argument("--task-id", required=True, help="InstaBox render task ID (e.g. INSTABOX_RENDER_...)")
    ap.add_argument("--source-task-id", default="", help="Optional source REELSCRIPT_* task ID")
    ap.add_argument("--outdir", required=True, help="Output directory for final artifacts")
    ap.add_argument("--registry", required=True, help="Path to MEDIA_USAGE_REGISTRY.json")
    ap.add_argument(
        "--renderer",
        default="hyperframes",
        choices=["hyperframes", "pillow"],
        help="Render engine: hyperframes (Broadcast v3.1 Chromium) or pillow (0%%-browser VM)",
    )
    ap.add_argument(
        "--precision",
        default="int8",
        choices=["int8", "fp32"],
        help="VieNeu-TTS ONNX precision (default int8)",
    )
    ap.add_argument(
        "--voice",
        default="vi_male_nhat_phong",
        help="Built-in voice key or path to reference WAV",
    )
    ap.add_argument(
        "--tmp-dir",
        default=default_tmp,
        help="Working temp root (defaults to $TMPDIR or /data/tmp)",
    )
    ap.add_argument(
        "--cache-dir",
        default=DEFAULT_CACHE_DIR,
        help="VieNeu/HF model cache dir (default /data/cache)",
    )
    ap.add_argument(
        "--skip-registry-commit",
        action="store_true",
        help="Run fail-closed uniqueness check without committing to --registry",
    )
    return ap


def get_peak_rss_mib() -> float:
    """Return peak RSS in MiB across self and child processes (Chromium/FFmpeg)."""
    self_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    child_rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    peak = max(self_rss, child_rss)
    if sys.platform == "darwin":
        return round(peak / (1024.0 * 1024.0), 2)
    return round(peak / 1024.0, 2)


def derive_source_task_id(
    task_id: str,
    spec: dict[str, Any] | None = None,
    wrapper_meta: dict[str, Any] | None = None,
    explicit: str = "",
) -> str:
    """Resolve source REELSCRIPT_* task ID from CLI override, metadata, or INSTABOX_RENDER_* ID."""
    if str(explicit or "").strip():
        return str(explicit).strip()
    for meta in (wrapper_meta, spec):
        if isinstance(meta, dict):
            src = str(meta.get("source_task_id") or "").strip()
            if src:
                return src

    tid = str(task_id or "").strip()
    if tid.startswith("INSTABOX_RENDER_"):
        suffix = re.sub(r"^INSTABOX_RENDER_", "", tid)
        if suffix:
            return suffix if suffix.startswith("REELSCRIPT_") else f"REELSCRIPT_{suffix}"
    if tid.startswith("REELSCRIPT_"):
        return tid

    for meta in (wrapper_meta, spec):
        if isinstance(meta, dict):
            for key in ("task_id", "reel_id"):
                val = str(meta.get(key) or "").strip()
                if val and val != tid:
                    return val
    return tid


def load_and_unwrap_spec(spec_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load raw JSON spec (supporting envelope wrappers and `_tpl_gz_b64` payloads)."""
    raw = json.loads(Path(spec_path).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("Spec root must be a JSON object")

    wrapper_meta: dict[str, Any] = {}
    for key in ("source_task_id", "task_id", "reel_id", "template_id", "_template_id"):
        if raw.get(key) not in (None, ""):
            wrapper_meta[key] = raw[key]

    inner = raw
    if "slides" not in raw and "schema" not in raw:
        found: dict[str, Any] | None = None
        for key in ("reel", "spec", "reel_spec", "data", "payload"):
            cand = raw.get(key)
            if isinstance(cand, dict) and ("slides" in cand or "schema" in cand):
                found = dict(cand)
                break
        if found is None and isinstance(raw.get("task_spec"), dict):
            ts = raw["task_spec"]
            for key in ("reel", "spec", "reel_spec"):
                cand = ts.get(key)
                if isinstance(cand, dict) and ("slides" in cand or "schema" in cand):
                    found = dict(cand)
                    break
        if found is not None:
            for key in ("source_task_id", "template_id", "_template_id", "reel_id"):
                if not found.get(key) and wrapper_meta.get(key):
                    found[key] = wrapper_meta[key]
            inner = found

    unwrapped = vm_render_reel.unwrap_rich_spec(inner)
    return unwrapped, wrapper_meta


def _validate_with_blueprint_proxy(spec: dict[str, Any], rid_arg: str | None) -> tuple[dict[str, Any], list[str]]:
    """Validate specs containing `TPL_04..08` 2D blueprint slide types via `reel_spec.sanitize`."""
    orig_slides = list(spec.get("slides") or [])
    proxy = dict(spec)
    proxy_slides: list[dict[str, Any]] = []
    blueprint_indices: set[int] = set()

    for idx, sl in enumerate(orig_slides):
        if isinstance(sl, dict) and sl.get("type") in BLUEPRINT_ONLY_TYPES:
            blueprint_indices.add(idx)
            p_sl = dict(sl)
            p_sl["type"] = "bullets"
            p_sl["bullets"] = [{"icon": "▸", "text": str(sl.get("headline") or sl.get("kicker") or "Blueprint")}]
            proxy_slides.append(p_sl)
        else:
            proxy_slides.append(sl)

    proxy["slides"] = proxy_slides
    sanitized_proxy, warnings = reel_spec.sanitize(proxy, reel_id=rid_arg)

    merged = dict(sanitized_proxy)
    merged_slides: list[dict[str, Any]] = []
    for idx, (orig_sl, san_sl) in enumerate(zip(orig_slides, sanitized_proxy["slides"])):
        if idx in blueprint_indices and isinstance(orig_sl, dict):
            restored = dict(orig_sl)
            for k in ("bg", "bg_video", "bg_url", "bg_mode", "bg_caption", "bg_darken", "theme", "align",
                      "kicker", "headline", "highlight", "parts"):
                if k in san_sl:
                    restored[k] = san_sl[k]
            merged_slides.append(restored)
        else:
            merged_slides.append(san_sl)
    merged["slides"] = merged_slides
    return merged, warnings


def validate_preflight_spec(
    spec: dict[str, Any],
    task_id: str,
    renderer: str,
) -> tuple[dict[str, Any], list[str]]:
    """Enforce fail-closed `opsec_guard.py` + `reel_spec.py` + `vn_tts_guard.py`."""
    opsec_guard.enforce_spec_opsec(spec)
    rid_arg = None if spec.get("reel_id") else task_id
    slides = spec.get("slides")
    has_blueprint_types = isinstance(slides, list) and any(
        isinstance(sl, dict) and sl.get("type") in BLUEPRINT_ONLY_TYPES for sl in slides
    )

    if renderer == "pillow" and has_blueprint_types:
        sanitized, warnings = _validate_with_blueprint_proxy(spec, rid_arg)
    else:
        sanitized, warnings = reel_spec.sanitize(spec, reel_id=rid_arg)

    guard = vn_tts_guard.audit_spec(sanitized, require_geo=False)
    for w in guard.get("warnings") or []:
        if f"TTS_GEO: {w}" not in warnings:
            warnings.append(f"TTS_GEO: {w}")
    if not guard.get("pass"):
        raise ValueError("VN_TTS_GUARD_FAILED: " + " | ".join(guard["errors"]))

    return sanitized, warnings


def resolve_voice_arg(voice: str, repo_root: Path = REPO_ROOT) -> tuple[str, Path]:
    """Resolve `--voice` as either a built-in voice key or a custom reference WAV path."""
    raw = str(voice or "vi_male_nhat_phong").strip()
    if raw in vieneu_tts_worker.VOICE_FILES:
        return raw, vieneu_tts_worker.resolve_voice_ref(voice=raw, repo_root=repo_root)
    wav_path = vieneu_tts_worker.resolve_voice_ref(ref_audio=raw, repo_root=repo_root)
    return wav_path.stem, wav_path


def detect_chrome_path() -> str | None:
    """Locate local Chromium / Google Chrome binary for HyperFrames."""
    candidates: list[str] = []
    for env_key in ("CHROME_PATH", "PUPPETEER_EXECUTABLE_PATH", "CHROMIUM_PATH", "GOOGLE_CHROME_BIN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            candidates.append(val)
    candidates.extend(
        [
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
        ]
    )
    for exe in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(exe)
        if found:
            candidates.append(found)

    for cand in candidates:
        p = Path(cand).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def _detect_hyperframes_bin() -> str:
    override = os.environ.get("HYPERFRAMES_BIN", "").strip()
    if override and Path(override).is_file():
        return override
    found = shutil.which("hyperframes")
    if found:
        return found
    raise FileNotFoundError(
        "hyperframes CLI not found on PATH (install with `npm install -g hyperframes@0.9.37`)"
    )


def _write_pcm16_mono_wav(path: Path, samples: np.ndarray, sample_rate: int = reel_v2.SR) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
    if peak > 0.99:
        samples = samples / peak * 0.99
    pcm = np.clip(np.round(samples * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def synthesize_parts_to_24k_chunks(
    spec: dict[str, Any],
    chunks_dir: Path,
    *,
    voice_ref: Path,
    precision: str,
    cache_dir: Path,
    vieneu_cls: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Synthesize every `reel_v2.flat_parts(spec)` item into 24kHz mono PCM16 `chunk_XX.wav` files."""
    parts = reel_v2.flat_parts(spec)
    if not parts:
        raise ValueError("Spec has no narration parts")

    chunks_dir.mkdir(parents=True, exist_ok=True)
    engine, prec_used, load_sec = vieneu_tts_worker.load_vieneu_engine(
        precision=precision,
        vieneu_cls=vieneu_cls,
        cache_dir=cache_dir,
    )

    infer_t0 = time.perf_counter()
    part_durs: list[float] = []
    sub_chunk_total = 0
    for part in parts:
        sub_texts = vieneu_tts_worker.split_vi_chunks(
            part["tts"], max_chars=vieneu_tts_worker.MAX_CHUNK_CHARS
        )
        if not sub_texts:
            raise ValueError(f"Empty TTS text at part index {part['index']}")
        pieces: list[np.ndarray] = []
        for sub_txt in sub_texts:
            wav, sr, engine, prec_used = vieneu_tts_worker._synthesize_with_fallback(
                engine,
                prec_used,
                vieneu_tts_worker.DEFAULT_MODEL_REPO,
                vieneu_cls,
                cache_dir,
                sub_txt,
                voice_ref,
                True,
                None,
            )
            sub_chunk_total += 1
            if sr != reel_v2.SR:
                wav = vieneu_tts_worker._resample_linear(wav, sr, reel_v2.SR)
            if pieces:
                pieces.append(
                    np.zeros(int(round(vieneu_tts_worker.SUBCHUNK_PAUSE * reel_v2.SR)), dtype=np.float32)
                )
            pieces.append(wav)

        combined = np.concatenate(pieces) if len(pieces) > 1 else pieces[0]
        chunk_path = chunks_dir / f"chunk_{part['index']:02d}.wav"
        _write_pcm16_mono_wav(chunk_path, combined, sample_rate=reel_v2.SR)
        part_durs.append(round(len(combined) / reel_v2.SR, 3))

    return {
        "precision_requested": precision,
        "precision_used": prec_used,
        "parts": len(parts),
        "chunks": sub_chunk_total,
        "load_sec": load_sec,
        "infer_sec": round(time.perf_counter() - infer_t0, 4),
        "part_durations_s": part_durs,
    }


def _mux_broadcast_mp4(silent_mp4: Path, audio_master: Path, out_mp4: Path, duration_s: float) -> None:
    """Mux silent 1080x1920 video + mastered -14 LUFS audio into Broadcast v3.1 H.264/AAC MP4."""
    base_cmd = [
        "ffmpeg",
        "-hide_banner",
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
        "-r",
        str(reel_v2.FPS),
        "-t",
        f"{duration_s:.4f}",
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
        str(out_mp4),
    ]
    vm_render_reel._run_cmd(base_cmd, timeout=300)

    if out_mp4.stat().st_size > 34_000_000:
        v_kbps = max(900, int((31 * 8 * 1024) / max(1.0, duration_s) - 196))
        cap_cmd = [
            "ffmpeg",
            "-hide_banner",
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
            "-r",
            str(reel_v2.FPS),
            "-t",
            f"{duration_s:.4f}",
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
            str(out_mp4),
        ]
        vm_render_reel._run_cmd(cap_cmd, timeout=300)


def _render_hyperframes_path(
    spec: dict[str, Any],
    *,
    task_id: str,
    outdir: Path,
    run_work_dir: Path,
    voice_ref: Path,
    precision: str,
    cache_dir: Path,
    repo_root: Path,
    vieneu_cls: Callable[..., Any] | None,
    hyperframes_runner: Callable[[list[str], dict[str, str]], None] | None,
) -> dict[str, Any]:
    chunks_dir = run_work_dir / "chunks"
    tts_meta = synthesize_parts_to_24k_chunks(
        spec,
        chunks_dir,
        voice_ref=voice_ref,
        precision=precision,
        cache_dir=cache_dir,
        vieneu_cls=vieneu_cls,
    )

    spec_work = run_work_dir / "reel.json"
    spec_work.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    voice_raw_wav = run_work_dir / "voice_raw.wav"
    timings_json = run_work_dir / "timings.json"
    with contextlib.redirect_stdout(io.StringIO()):
        reel_v2.cmd_assemble(
            argparse.Namespace(
                spec=str(spec_work),
                chunks_dir=str(chunks_dir),
                out_wav=str(voice_raw_wav),
                out_timings=str(timings_json),
            )
        )

    timings = json.loads(timings_json.read_text(encoding="utf-8"))
    total_s = float(timings["total_s"])

    voice_norm_wav = run_work_dir / "voice_48k.wav"
    vieneu_tts_worker.normalize_lufs_48k_mono(
        voice_raw_wav,
        voice_norm_wav,
        target_lufs=TARGET_LUFS,
        target_tp=TARGET_TP,
        target_duration_s=total_s,
    )

    proj_dir = run_work_dir / "proj"
    build_buf = io.StringIO()
    with contextlib.redirect_stdout(build_buf):
        reel_v2.cmd_build(
            argparse.Namespace(
                spec=str(spec_work),
                timings=str(timings_json),
                template=str(repo_root / "templates" / "nw_reel_v2"),
                out_dir=str(proj_dir),
                skip_media_dl=False,
            )
        )
    build_lines = [ln.strip() for ln in build_buf.getvalue().splitlines() if ln.strip().startswith("{")]
    build_meta = json.loads(build_lines[-1]) if build_lines else {}

    silent_mp4 = run_work_dir / "silent.mp4"
    hf_env = dict(os.environ)
    hf_env["TMPDIR"] = str(run_work_dir)
    hf_env["TEMP"] = str(run_work_dir)
    hf_env["TMP"] = str(run_work_dir)
    hf_env["DO_NOT_TRACK"] = "1"
    hf_env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    chrome_path = detect_chrome_path()
    if chrome_path:
        hf_env["CHROME_PATH"] = chrome_path
        hf_env["PUPPETEER_EXECUTABLE_PATH"] = chrome_path
        hf_env["CHROMIUM_PATH"] = chrome_path
        hf_env["PUPPETEER_SKIP_DOWNLOAD"] = "true"

    hf_bin = "hyperframes" if hyperframes_runner is not None else _detect_hyperframes_bin()
    hf_cmd = [
        hf_bin,
        "render",
        str(proj_dir),
        "-o",
        str(silent_mp4),
        "--fps",
        str(reel_v2.FPS),
        "--start",
        "0",
        "--end",
        f"{total_s:.3f}",
        "--quality",
        "looks",
        "--resolution",
        "portrait",
        "--workers",
        "auto",
    ]
    if hyperframes_runner is not None:
        hyperframes_runner(hf_cmd, hf_env)
    else:
        proc = subprocess.run(hf_cmd, env=hf_env, capture_output=True, text=True, timeout=1800)
        if proc.returncode != 0:
            raise RuntimeError(f"HyperFrames render failed ({proc.returncode}): {proc.stderr[-800:]}")
    if not silent_mp4.is_file() or silent_mp4.stat().st_size == 0:
        raise FileNotFoundError(f"HyperFrames did not produce silent video at {silent_mp4}")

    bgm_cfg_path = proj_dir / "bgm_config.json"
    bgm_mood = "none"
    bgm_path: Path | None = None
    if bgm_cfg_path.is_file():
        bgm_cfg = json.loads(bgm_cfg_path.read_text(encoding="utf-8"))
        bgm_mood = str(bgm_cfg.get("bgm_mood") or "none")
        rel_bgm = str(bgm_cfg.get("bgm_path") or "").strip()
        if bgm_cfg.get("bgm_enabled") and rel_bgm:
            cand = Path(rel_bgm)
            if not cand.is_absolute():
                cand = (repo_root / rel_bgm).resolve()
            if cand.is_file():
                bgm_path = cand

    audio_master = run_work_dir / "audio_master.wav"
    mix_broadcast_audio.mix_broadcast(
        voice_norm_wav,
        bgm_path,
        total_s,
        audio_master,
        target_lufs=TARGET_LUFS,
        bgm_rel_db=-10.5,
    )

    video_mp4 = outdir / f"{task_id}__video.mp4"
    _mux_broadcast_mp4(silent_mp4, audio_master, video_mp4, total_s)

    qa_grid_path = outdir / f"{task_id}__qa_grid.png"
    thumb_path = outdir / f"{task_id}__thumb.jpg"
    assets = vm_render_reel.AssetPack(template_dir=repo_root / "templates" / "nw_reel_v2", work_dir=run_work_dir)
    vm_render_reel.generate_qa_grid_and_thumb(video_mp4, total_s, qa_grid_path, thumb_path, assets, run_work_dir)

    return {
        "duration_s": round(total_s, 3),
        "video_mp4": video_mp4,
        "qa_grid": qa_grid_path,
        "thumb": thumb_path,
        "sha256_by_slide": {},
        "bgm_mood": bgm_mood,
        "tts_meta": tts_meta,
        "build_meta": build_meta,
    }


def _render_pillow_path(
    spec: dict[str, Any],
    *,
    task_id: str,
    outdir: Path,
    run_work_dir: Path,
    voice_key: str,
    voice_ref: Path,
    precision: str,
    cache_dir: Path,
    repo_root: Path,
    reg_obj: dict[str, Any],
    vieneu_cls: Callable[..., Any] | None,
) -> dict[str, Any]:
    voice_48k = run_work_dir / "voice_48k.wav"
    timings_json = run_work_dir / "timings.json"
    eff_voice = voice_key if voice_key in vieneu_tts_worker.VOICE_FILES else "vi_male_nhat_phong"
    tts_meta = vieneu_tts_worker.synthesize_spec_to_master(
        spec,
        out_wav=voice_48k,
        out_timings=timings_json,
        voice=eff_voice,
        ref_audio=voice_ref,
        denoise=True,
        precision=precision,
        tmp_dir=run_work_dir,
        cache_dir=cache_dir,
        vieneu_cls=vieneu_cls,
        repo_root=repo_root,
    )
    timings = json.loads(timings_json.read_text(encoding="utf-8"))
    total_s = float(timings["total_s"])

    stage_dir = run_work_dir / "pillow_stage"
    vm_manifest = vm_render_reel.render_reel_vm(
        spec,
        timings,
        voice_48k,
        stage_dir,
        registry_path=None,
        tmp_dir=run_work_dir,
        skip_tts_guard=True,
        repo_root=repo_root,
    )

    sha256_by_slide: dict[int, str] = {}
    for row in vm_manifest.get("media_lifecycle_rows") or []:
        if isinstance(row, list) and len(row) >= 9 and row[8]:
            sha256_by_slide[int(row[4])] = str(row[8])

    if sha256_by_slide:
        post_chk = broll_registry.check_spec_unique(spec, reg_obj, sha256_by_slide=sha256_by_slide)
        if not post_chk["pass"]:
            raise broll_registry.RegistryConflictError("; ".join(post_chk["errors"]))

    video_mp4 = outdir / f"{task_id}__video.mp4"
    qa_grid_path = outdir / f"{task_id}__qa_grid.png"
    thumb_path = outdir / f"{task_id}__thumb.jpg"

    shutil.move(str(vm_manifest["artifacts"]["mp4"]["path"]), str(video_mp4))
    shutil.move(str(vm_manifest["artifacts"]["qa_grid"]["path"]), str(qa_grid_path))
    shutil.move(str(vm_manifest["artifacts"]["thumb"]["path"]), str(thumb_path))

    return {
        "duration_s": round(total_s, 3),
        "video_mp4": video_mp4,
        "qa_grid": qa_grid_path,
        "thumb": thumb_path,
        "sha256_by_slide": sha256_by_slide,
        "bgm_mood": vm_manifest.get("bgm_mood", "none"),
        "tts_meta": tts_meta,
        "build_meta": {},
    }


def _build_bridge_manifest(
    *,
    task_id: str,
    source_task_id: str,
    status: str,
    qa_pass: bool,
    qa_verdict: str,
    template_id: str,
    duration_s: float,
    audio_lufs: float | None,
    peak_rss_mib: float,
    renderer: str,
    media_used: list[dict[str, Any]],
    files: list[str],
    summary: str,
) -> dict[str, Any]:
    """Build exact `NW_GHA_Bridge_DTH` `handleVmRenderDone_` manifest dictionary."""
    return {
        "task_id": task_id,
        "source_task_id": source_task_id,
        "pipeline_id": PIPELINE_ID,
        "exec_mode": EXEC_MODE,
        "render_backend": RENDER_BACKEND,
        "managed_by_core": False,
        "time_gmt7": broll_registry.now_gmt7_iso(),
        "status": status,
        "qa_pass": bool(qa_pass),
        "qa_verdict": qa_verdict,
        "template_id": template_id,
        "duration_s": round(float(duration_s), 3),
        "audio_lufs": round(float(audio_lufs), 2) if audio_lufs is not None else None,
        "peak_rss_mib": round(float(peak_rss_mib), 2),
        "tts_engine": TTS_ENGINE_LABEL,
        "renderer": renderer,
        "media_used": media_used,
        "product_mp4_id": "",
        "product_mp4_url": "",
        "files": files,
        "summary": summary,
    }


def _write_report_md(
    report_path: Path,
    manifest: dict[str, Any],
    qa_result: dict[str, Any],
    warnings: list[str],
    render_sec: float,
    registry_committed: bool,
) -> None:
    lines = [
        f"# {manifest['task_id']} — InstaBox Broadcast v3.1 Render Report",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Task ID | `{manifest['task_id']}` |",
        f"| Source Task ID | `{manifest['source_task_id']}` |",
        f"| Status / QA | `{manifest['status']}` / `{manifest['qa_verdict']}` |",
        f"| Template Pillar | `{manifest['template_id']}` |",
        f"| Renderer / TTS | `{manifest['renderer']}` / `{manifest['tts_engine']}` |",
        f"| Duration | `{manifest['duration_s']} s` |",
        f"| Audio LUFS | `{manifest['audio_lufs']}` |",
        f"| Peak RSS | `{manifest['peak_rss_mib']} MiB` |",
        f"| Render Wall Time | `{render_sec:.3f} s` |",
        f"| Registry Committed | `{registry_committed}` |",
        f"| Media Used | `{len(manifest['media_used'])}` |",
        "",
        f"Summary: {manifest['summary']}",
        "",
    ]
    if warnings:
        lines.append("## Preflight Warnings")
        lines.extend(f"- {w}" for w in warnings)
        lines.append("")
    lines.extend(
        [
            "## QA Details",
            "```json",
            json.dumps(qa_result, ensure_ascii=False, indent=2),
            "```",
            "",
        ]
    )
    report_path.write_text("\n".join(lines), encoding="utf-8")


def run_instabox_render(
    spec_path: Path,
    task_id: str,
    outdir: Path,
    registry_path: Path,
    *,
    source_task_id: str = "",
    renderer: str = "hyperframes",
    precision: str = "int8",
    voice: str = "vi_male_nhat_phong",
    tmp_dir: str | Path | None = None,
    cache_dir: str | Path | None = None,
    skip_registry_commit: bool = False,
    repo_root: Path = REPO_ROOT,
    vieneu_cls: Callable[..., Any] | None = None,
    hyperframes_runner: Callable[[list[str], dict[str, str]], None] | None = None,
) -> dict[str, Any]:
    """Execute full InstaBox Free render flow with fail-closed preflight and guaranteed cleanup."""
    if not task_id or "/" in task_id or "\\" in task_id or ".." in task_id:
        raise ValueError(f"Invalid task_id: {task_id!r}")

    t_wall0 = time.perf_counter()
    resolved_tmp, resolved_cache = vieneu_tts_worker.configure_runtime_dirs(
        tmp_dir=tmp_dir, cache_dir=cache_dir
    )
    prev_env = {k: os.environ.get(k) for k in ("TMPDIR", "TEMP", "TMP")}
    prev_tempdir = tempfile.tempdir

    safe_tid = re.sub(r"[^A-Za-z0-9_-]", "_", task_id)[:40]
    run_work_dir = Path(tempfile.mkdtemp(prefix=f"nw_instabox_{safe_tid}_", dir=str(resolved_tmp)))
    os.environ["TMPDIR"] = str(run_work_dir)
    os.environ["TEMP"] = str(run_work_dir)
    os.environ["TMP"] = str(run_work_dir)
    tempfile.tempdir = str(run_work_dir)

    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    qa_json_path = outdir / f"{task_id}__qa.json"
    report_path = outdir / f"{task_id}__report.md"
    manifest_path = outdir / f"{task_id}.json"

    eff_source_task_id = derive_source_task_id(task_id, explicit=source_task_id)
    template_id = ""
    duration_s = 0.0
    audio_lufs: float | None = None
    media_used: list[dict[str, Any]] = []
    warnings: list[str] = []
    qa_result: dict[str, Any] = {}
    registry_committed = False

    try:
        unwrapped_spec, wrapper_meta = load_and_unwrap_spec(Path(spec_path))
        eff_source_task_id = derive_source_task_id(
            task_id, spec=unwrapped_spec, wrapper_meta=wrapper_meta, explicit=source_task_id
        )
        template_id = vm_render_reel.resolve_template_pillar(unwrapped_spec)[0]

        sanitized_spec, warnings = validate_preflight_spec(unwrapped_spec, task_id, renderer)
        template_id = vm_render_reel.resolve_template_pillar(sanitized_spec)[0]

        reg_obj = broll_registry.load_registry(registry_path, allow_missing=False)
        pre_chk = broll_registry.check_spec_unique(sanitized_spec, reg_obj)
        if not pre_chk["pass"]:
            raise broll_registry.RegistryConflictError("; ".join(pre_chk["errors"]))

        voice_key, voice_ref = resolve_voice_arg(voice, repo_root=repo_root)

        if renderer == "hyperframes":
            render_info = _render_hyperframes_path(
                sanitized_spec,
                task_id=task_id,
                outdir=outdir,
                run_work_dir=run_work_dir,
                voice_ref=voice_ref,
                precision=precision,
                cache_dir=resolved_cache,
                repo_root=repo_root,
                vieneu_cls=vieneu_cls,
                hyperframes_runner=hyperframes_runner,
            )
        elif renderer == "pillow":
            render_info = _render_pillow_path(
                sanitized_spec,
                task_id=task_id,
                outdir=outdir,
                run_work_dir=run_work_dir,
                voice_key=voice_key,
                voice_ref=voice_ref,
                precision=precision,
                cache_dir=resolved_cache,
                repo_root=repo_root,
                reg_obj=reg_obj,
                vieneu_cls=vieneu_cls,
            )
        else:
            raise ValueError(f"Unsupported renderer: {renderer!r}")

        duration_s = float(render_info["duration_s"])
        video_mp4 = Path(render_info["video_mp4"])
        sha_map = render_info.get("sha256_by_slide") or None
        media_used = broll_registry.extract_spec_media(sanitized_spec, sha256_by_slide=sha_map)

        qa_spec_path = run_work_dir / "qa_sanitized_spec.json"
        qa_spec_path.write_text(json.dumps(sanitized_spec, ensure_ascii=False), encoding="utf-8")
        qa_result = vm_render_reel.run_qa_gate(video_mp4, duration_s, qa_json_path, spec_path=qa_spec_path)
        qa_pass = bool(qa_result.get("pass"))
        audio_lufs = qa_result.get("audio_lufs")

        if qa_pass and not skip_registry_commit:
            broll_registry.record_spec_usage(
                sanitized_spec,
                registry_path,
                qa_passed=True,
                sha256_by_slide=sha_map,
                task_id=task_id,
                ephemeral_purged=True,
            )
            registry_committed = True

        status = "DONE" if qa_pass else "FAIL"
        qa_verdict = "PASS" if qa_pass else "REWORK"
        peak_rss_mib = get_peak_rss_mib()
        render_sec = round(time.perf_counter() - t_wall0, 3)

        candidate_files = [
            f"{task_id}__video.mp4",
            f"{task_id}__qa_grid.png",
            f"{task_id}__thumb.jpg",
            f"{task_id}__qa.json",
            f"{task_id}__report.md",
            f"{task_id}.json",
        ]
        files_present = [
            fn for fn in candidate_files if fn == f"{task_id}.json" or (outdir / fn).is_file()
        ]
        summary = (
            f"{qa_verdict} ({renderer}, {duration_s:.1f}s, {audio_lufs} LUFS, "
            f"RSS {peak_rss_mib} MiB, {len(media_used)} media)"
        )
        manifest = _build_bridge_manifest(
            task_id=task_id,
            source_task_id=eff_source_task_id,
            status=status,
            qa_pass=qa_pass,
            qa_verdict=qa_verdict,
            template_id=template_id,
            duration_s=duration_s,
            audio_lufs=audio_lufs,
            peak_rss_mib=peak_rss_mib,
            renderer=renderer,
            media_used=media_used,
            files=files_present,
            summary=summary,
        )
        _write_report_md(report_path, manifest, qa_result, warnings, render_sec, registry_committed)
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return manifest

    except Exception as exc:
        err_msg = str(exc).strip() or type(exc).__name__
        peak_rss_mib = get_peak_rss_mib()
        render_sec = round(time.perf_counter() - t_wall0, 3)
        if not qa_result:
            qa_result = {
                "pass": False,
                "error": err_msg,
                "checks": [
                    {
                        "check": "preflight_or_render",
                        "ok": False,
                        "actual": err_msg,
                        "expected": "pass",
                    }
                ],
            }
            qa_json_path.write_text(json.dumps(qa_result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        candidate_files = [
            f"{task_id}__video.mp4",
            f"{task_id}__qa_grid.png",
            f"{task_id}__thumb.jpg",
            f"{task_id}__qa.json",
            f"{task_id}__report.md",
            f"{task_id}.json",
        ]
        files_present = [
            fn for fn in candidate_files if fn in (f"{task_id}.json", f"{task_id}__report.md") or (outdir / fn).is_file()
        ]
        manifest = _build_bridge_manifest(
            task_id=task_id,
            source_task_id=eff_source_task_id,
            status="FAIL",
            qa_pass=False,
            qa_verdict="REWORK",
            template_id=template_id,
            duration_s=duration_s,
            audio_lufs=audio_lufs,
            peak_rss_mib=peak_rss_mib,
            renderer=renderer,
            media_used=media_used,
            files=files_present,
            summary=f"REWORK: {err_msg}"[:300],
        )
        _write_report_md(report_path, manifest, qa_result, warnings, render_sec, False)
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return manifest

    finally:
        for k, v in prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        tempfile.tempdir = prev_tempdir
        shutil.rmtree(run_work_dir, ignore_errors=True)


def main() -> None:
    a = build_arg_parser().parse_args()
    manifest = run_instabox_render(
        Path(a.spec),
        a.task_id,
        Path(a.outdir),
        Path(a.registry),
        source_task_id=a.source_task_id,
        renderer=a.renderer,
        precision=a.precision,
        voice=a.voice,
        tmp_dir=a.tmp_dir,
        cache_dir=a.cache_dir,
        skip_registry_commit=a.skip_registry_commit,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    if manifest["status"] != "DONE" or not manifest["qa_pass"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
