#!/usr/bin/env python3
"""VieNeu-TTS v3 Turbo Worker for NEWWAY VM Muse (ONNX Runtime, torch-free).

Synthesizes Vietnamese broadcast voiceover via `pnnbao-ump/VieNeu-TTS-v3-Turbo`
(`vieneu.Vieneu`), enforcing strict `vn_tts_guard.py` pre-flight validation,
`int8` CPU default with automatic `fp32` fallback, sentence/clause/word chunking
(<= 250 chars), Broadcast v3.1 pauses (LEAD_IN=0.20, INTRA=0.28, INTER=0.50,
TAIL=1.40), FFmpeg EBU R128 normalization (-14.0 LUFS, TP <= -1.5 dBTP,
48000 Hz Mono pcm_s16le), and configurable TMPDIR / VIENEU_CACHE_DIR.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import inspect
import json
import math
import os
import re
import resource
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from typing import Any, Callable

import numpy as np
import soundfile as sf

try:
    import vn_tts_guard
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import vn_tts_guard

DEFAULT_MODEL_REPO = "pnnbao-ump/VieNeu-TTS-v3-Turbo"
OUTPUT_SR = 48000
FPS = 30
LEAD_IN = 0.20
INTRA = 0.28
INTER = 0.50
TAIL = 1.40
SUBCHUNK_PAUSE = 0.08
MAX_CHUNK_CHARS = 250
TARGET_LUFS = -14.0
TARGET_TP = -1.5

REPO_ROOT = Path(__file__).resolve().parent.parent

VOICE_FILES = {
    "vi_male_nhat_phong": "nwl_voices/vi_male_nhat_phong_24kHz.wav",
    "vi_female_mai": "nwl_voices/vi_female_mai_24kHz.wav",
    "en_male_adam": "nwl_voices/en_male_adam_24kHz.wav",
    "en_female_claire": "nwl_voices/en_female_claire_24kHz.wav",
}

DEFAULT_BENCHMARK_TEXT = (
    "New Way Logistics điểm nhanh thị trường tuần mới: "
    "giá U rê tăng hai phảy bảy phần trăm, đạt sản lượng ba phần tư kế hoạch, "
    "vận tải công ten nơ đạt mười hai ngàn tiu qua cảng Hải Phòng."
)


def configure_runtime_dirs(
    tmp_dir: str | Path | None = None,
    cache_dir: str | Path | None = None,
) -> tuple[Path, Path]:
    """Configure TMPDIR and VIENEU_CACHE_DIR outside system tmpfs."""
    default_base = Path.home() / ".cache" / "nw_media"
    raw_tmp = str(tmp_dir) if tmp_dir else os.environ.get("TMPDIR", "").strip()
    raw_cache = str(cache_dir) if cache_dir else os.environ.get("VIENEU_CACHE_DIR", "").strip()

    tmp_path = (Path(raw_tmp) if raw_tmp else default_base / "tmp").expanduser().resolve()
    cache_path = (Path(raw_cache) if raw_cache else default_base / "vieneu").expanduser().resolve()

    tmp_path.mkdir(parents=True, exist_ok=True)
    cache_path.mkdir(parents=True, exist_ok=True)
    hf_path = cache_path / "hf"
    hf_hub_path = hf_path / "hub"
    xdg_path = cache_path / "xdg"
    for p in (hf_path, hf_hub_path, xdg_path):
        p.mkdir(parents=True, exist_ok=True)

    os.environ["TMPDIR"] = str(tmp_path)
    os.environ["TEMP"] = str(tmp_path)
    os.environ["TMP"] = str(tmp_path)
    tempfile.tempdir = str(tmp_path)

    os.environ["VIENEU_CACHE_DIR"] = str(cache_path)
    if cache_dir or not os.environ.get("HF_HOME"):
        os.environ["HF_HOME"] = str(hf_path)
    if cache_dir or not os.environ.get("HF_HUB_CACHE"):
        os.environ["HF_HUB_CACHE"] = str(hf_hub_path)
    if cache_dir or not os.environ.get("XDG_CACHE_HOME"):
        os.environ["XDG_CACHE_HOME"] = str(xdg_path)
    os.environ.setdefault("DO_NOT_TRACK", "1")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    return tmp_path, cache_path


def get_peak_rss_mib() -> float:
    """Return process peak RSS in MiB."""
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return round(rss / (1024.0 * 1024.0), 2)
    return round(rss / 1024.0, 2)


def resolve_voice_ref(
    voice: str = "vi_male_nhat_phong",
    ref_audio: str | Path | None = None,
    repo_root: Path | None = None,
) -> Path:
    """Resolve voice reference WAV path cleanly."""
    root = repo_root or REPO_ROOT
    if ref_audio:
        p = Path(ref_audio).expanduser()
        if not p.is_absolute():
            p = (Path.cwd() / p) if p.exists() else (root / p)
        p = p.resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Reference voice WAV not found: {p}")
        return p

    rel = VOICE_FILES.get(voice)
    if not rel:
        raise ValueError(f"Unknown voice key {voice!r}; expected one of {sorted(VOICE_FILES)}")
    p = (root / rel).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Built-in voice reference WAV missing: {p}")
    return p


def _split_long_piece(piece: str, max_chars: int) -> list[str]:
    """Split a piece exceeding max_chars by clauses, then words, then hard slice."""
    if len(piece) <= max_chars:
        return [piece]
    clauses = [c.strip() for c in re.split(r"(?<=[,;:])\s+", piece) if c.strip()]
    if len(clauses) > 1:
        out: list[str] = []
        buf = ""
        for cl in clauses:
            if len(cl) > max_chars:
                if buf:
                    out.append(buf)
                    buf = ""
                out.extend(_split_long_piece(cl, max_chars))
            elif buf and len(buf) + 1 + len(cl) > max_chars:
                out.append(buf)
                buf = cl
            else:
                buf = f"{buf} {cl}".strip()
        if buf:
            out.append(buf)
        return out

    words = piece.split()
    out = []
    buf = ""
    for w in words:
        if len(w) > max_chars:
            if buf:
                out.append(buf)
                buf = ""
            for i in range(0, len(w), max_chars):
                out.append(w[i : i + max_chars])
        elif buf and len(buf) + 1 + len(w) > max_chars:
            out.append(buf)
            buf = w
        else:
            buf = f"{buf} {w}".strip()
    if buf:
        out.append(buf)
    return out


def split_vi_chunks(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """Split Vietnamese narration into sentence/clause/word chunks <= max_chars."""
    if max_chars < 16:
        raise ValueError("max_chars must be >= 16")
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    sentences = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", cleaned) if s.strip()]
    chunks: list[str] = []
    buf = ""
    for sent in sentences:
        if len(sent) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            for sub in _split_long_piece(sent, max_chars):
                if buf and len(buf) + 1 + len(sub) <= max_chars:
                    buf = f"{buf} {sub}".strip()
                else:
                    if buf:
                        chunks.append(buf)
                    buf = sub
        elif buf and len(buf) + 1 + len(sent) > max_chars:
            chunks.append(buf)
            buf = sent
        else:
            buf = f"{buf} {sent}".strip()
    if buf:
        chunks.append(buf)
    return chunks


def _unwrap_spec(raw: dict[str, Any]) -> dict[str, Any]:
    """Extract rich spec slides if `_tpl_gz_b64` wraps slides cleanly."""
    spec = dict(raw)
    tpl_gz = spec.get("_tpl_gz_b64")
    if isinstance(tpl_gz, str) and len(tpl_gz) >= 20:
        try:
            html = gzip.decompress(base64.b64decode(tpl_gz)).decode("utf-8", errors="ignore")
            m = re.search(r"window\.__RICH_SPEC\s*=\s*(\{.*?\});\s*</script>", html, re.S)
            if m:
                rich = json.loads(m.group(1).replace("<\\/", "</"))
                if isinstance(rich, dict) and isinstance(rich.get("slides"), list) and rich["slides"]:
                    spec["slides"] = rich["slides"]
        except Exception:
            pass
    return spec


def validate_narration_spec(spec: dict[str, Any], require_geo: bool = False) -> dict[str, Any]:
    """Enforce `vn_tts_guard.py` before synthesis. Raises ValueError on failure."""
    res = vn_tts_guard.audit_spec(spec, require_geo=require_geo)
    if not res["pass"]:
        raise ValueError("VN_TTS_GUARD_FAILED: " + " | ".join(res["errors"]))
    return res


def validate_narration_lines(lines: list[str]) -> None:
    """Enforce `vn_tts_guard.py` on raw text lines before synthesis."""
    errors: list[str] = []
    for idx, line in enumerate(lines, 1):
        errs, _ = vn_tts_guard.audit_tts_line(line, 1, idx)
        errors.extend(errs)
    if errors:
        raise ValueError("VN_TTS_GUARD_FAILED: " + " | ".join(errors))


def _build_init_kwargs(
    cls: Any,
    precision: str,
    model_repo: str,
    cache_dir: Path | None,
) -> dict[str, Any]:
    sig = inspect.signature(cls)
    params = sig.parameters
    has_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kw: dict[str, Any] = {}
    if "precision" in params or has_kw:
        kw["precision"] = precision
    if "backbone_repo" in params:
        kw["backbone_repo"] = model_repo
    if "backbone_device" in params:
        kw["backbone_device"] = "cpu"
    if "codec_device" in params:
        kw["codec_device"] = "cpu"
    if cache_dir is not None and "cache_dir" in params:
        kw["cache_dir"] = str(cache_dir)
    return kw


def load_vieneu_engine(
    precision: str = "int8",
    model_repo: str = DEFAULT_MODEL_REPO,
    vieneu_cls: Callable[..., Any] | None = None,
    cache_dir: Path | None = None,
) -> tuple[Any, str, float]:
    """Instantiate VieNeu ONNX engine defaulting to `int8` with clean `fp32` fallback."""
    if vieneu_cls is None:
        from vieneu import Vieneu  # type: ignore
        vieneu_cls = Vieneu

    req_prec = str(precision or "int8").strip().lower()
    t0 = time.perf_counter()
    try:
        kw = _build_init_kwargs(vieneu_cls, req_prec, model_repo, cache_dir)
        engine = vieneu_cls(**kw)
        return engine, req_prec, round(time.perf_counter() - t0, 4)
    except Exception as exc:
        if req_prec != "int8":
            raise
        print(f"WARN: VieNeu precision='int8' failed on CPU ({exc}); falling back to precision='fp32'", file=sys.stderr)
        kw_fb = _build_init_kwargs(vieneu_cls, "fp32", model_repo, cache_dir)
        engine = vieneu_cls(**kw_fb)
        return engine, "fp32", round(time.perf_counter() - t0, 4)


def _to_mono_float32(wav_data: Any) -> np.ndarray:
    arr = np.asarray(wav_data, dtype=np.float32)
    if arr.ndim == 0:
        raise ValueError("VieNeu returned scalar instead of audio waveform")
    if arr.ndim > 1:
        axis = -1 if arr.shape[-1] <= 8 else 0
        arr = arr.mean(axis=axis)
    return np.ascontiguousarray(arr.reshape(-1), dtype=np.float32)


def synthesize_chunk(
    engine: Any,
    text: str,
    ref_audio: str | Path | None = None,
    denoise: bool = True,
    preset_voice: str | None = None,
) -> tuple[np.ndarray, int]:
    """Synthesize a single chunk using zero-shot `ref_audio` (with `denoise=True`) or preset voice."""
    fn = getattr(engine, "infer", None) or getattr(engine, "synthesize", None)
    if not callable(fn):
        raise AttributeError("VieNeu engine must expose callable `infer` or `synthesize`")

    sig = inspect.signature(fn)
    params = sig.parameters
    has_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

    kw: dict[str, Any] = {}
    if ref_audio is not None and not preset_voice:
        if "ref_audio" in params or has_kw:
            kw["ref_audio"] = str(ref_audio)
        if "denoise" in params or has_kw:
            kw["denoise"] = bool(denoise)
    elif preset_voice and ("voice" in params or has_kw):
        kw["voice"] = preset_voice

    if "text" in params:
        res = fn(text=text, **kw)
    else:
        res = fn(text, **kw)

    default_sr = int(getattr(engine, "sample_rate", OUTPUT_SR) or OUTPUT_SR)
    if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], (int, float)):
        return _to_mono_float32(res[0]), int(res[1])
    return _to_mono_float32(res), default_sr


def _resample_linear(wav: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or len(wav) == 0:
        return wav
    new_len = max(1, int(round(len(wav) * dst_sr / src_sr)))
    x_old = np.linspace(0.0, 1.0, len(wav), endpoint=False)
    x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
    return np.interp(x_new, x_old, wav).astype(np.float32)


def _run_ffmpeg(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-800:]}")
    return proc


def normalize_lufs_48k_mono(
    raw_wav: Path,
    out_wav: Path,
    target_lufs: float = TARGET_LUFS,
    target_tp: float = TARGET_TP,
    target_duration_s: float | None = None,
) -> dict[str, Any]:
    """Two-pass FFmpeg EBU R128 loudnorm to 48000 Hz Mono `pcm_s16le`."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    p1 = _run_ffmpeg(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(raw_wav),
            "-af",
            f"loudnorm=I={target_lufs}:TP={target_tp}:LRA=11:print_format=json",
            "-f",
            "null",
            "-",
        ]
    )
    s_idx = p1.stderr.rfind("{")
    e_idx = p1.stderr.rfind("}")
    stats: dict[str, Any] = {}
    if s_idx >= 0 and e_idx > s_idx:
        try:
            stats = json.loads(p1.stderr[s_idx : e_idx + 1])
        except Exception:
            stats = {}

    def _valid_num(val: Any) -> bool:
        try:
            return math.isfinite(float(val))
        except Exception:
            return False

    if all(_valid_num(stats.get(k)) for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")):
        af = (
            f"loudnorm=I={target_lufs}:TP={target_tp}:LRA=11:"
            f"measured_I={stats['input_i']}:measured_TP={stats['input_tp']}:"
            f"measured_LRA={stats['input_lra']}:measured_thresh={stats['input_thresh']}:"
            f"offset={stats['target_offset']}:linear=true"
        )
    else:
        af = f"loudnorm=I={target_lufs}:TP={target_tp}:LRA=11"

    if target_duration_s and target_duration_s > 0:
        af = f"{af},aresample={OUTPUT_SR},asetpts=N/SR/TB,apad,atrim=0:{target_duration_s:.6f}"

    _run_ffmpeg(
        [
            "ffmpeg",
            "-hide_banner",
            "-y",
            "-i",
            str(raw_wav),
            "-af",
            af,
            "-ar",
            str(OUTPUT_SR),
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ]
    )
    return {
        "out_wav": str(out_wav),
        "sample_rate": OUTPUT_SR,
        "channels": 1,
        "codec": "pcm_s16le",
        "target_lufs": target_lufs,
        "target_tp": target_tp,
        "pass1_input_i": stats.get("input_i"),
        "pass1_input_tp": stats.get("input_tp"),
    }


def _synthesize_with_fallback(
    engine: Any,
    precision_used: str,
    model_repo: str,
    vieneu_cls: Callable[..., Any] | None,
    cache_dir: Path | None,
    text: str,
    ref_audio: Path | None,
    denoise: bool,
    preset_voice: str | None,
) -> tuple[np.ndarray, int, Any, str]:
    try:
        wav, sr = synthesize_chunk(engine, text, ref_audio=ref_audio, denoise=denoise, preset_voice=preset_voice)
        return wav, sr, engine, precision_used
    except Exception as exc:
        if precision_used != "int8":
            raise
        print(f"WARN: VieNeu int8 synthesis failed on CPU ({exc}); retrying with fp32", file=sys.stderr)
        engine_fb, prec_fb, _ = load_vieneu_engine(
            precision="fp32",
            model_repo=model_repo,
            vieneu_cls=vieneu_cls,
            cache_dir=cache_dir,
        )
        wav, sr = synthesize_chunk(engine_fb, text, ref_audio=ref_audio, denoise=denoise, preset_voice=preset_voice)
        return wav, sr, engine_fb, prec_fb


def synthesize_spec_to_master(
    spec_raw: dict[str, Any],
    out_wav: Path,
    out_timings: Path,
    *,
    voice: str = "vi_male_nhat_phong",
    ref_audio: str | Path | None = None,
    preset_voice: str | None = None,
    denoise: bool = True,
    precision: str = "int8",
    model_repo: str = DEFAULT_MODEL_REPO,
    max_chars: int = MAX_CHUNK_CHARS,
    require_geo: bool = False,
    tmp_dir: str | Path | None = None,
    cache_dir: str | Path | None = None,
    vieneu_cls: Callable[..., Any] | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Run full guard -> VieNeu synthesis -> Broadcast v3.1 pauses -> EBU R128 master."""
    wall_t0 = time.perf_counter()
    resolved_tmp, resolved_cache = configure_runtime_dirs(tmp_dir=tmp_dir, cache_dir=cache_dir)

    spec = _unwrap_spec(spec_raw)
    if not spec.get("slides"):
        raise ValueError("Spec contains no slides")

    # Guard BEFORE loading weights or running inference
    validate_narration_spec(spec, require_geo=require_geo)

    eff_voice = str(voice or spec.get("voice") or "vi_male_nhat_phong")
    ref_path: Path | None = None
    if not preset_voice:
        ref_path = resolve_voice_ref(voice=eff_voice, ref_audio=ref_audio, repo_root=repo_root)

    engine, prec_used, load_sec = load_vieneu_engine(
        precision=precision,
        model_repo=model_repo,
        vieneu_cls=vieneu_cls,
        cache_dir=resolved_cache,
    )

    n_slides = len(spec["slides"])
    part_wavs: list[np.ndarray] = []
    part_durs: list[float] = []
    native_sr = OUTPUT_SR
    chunk_count = 0

    infer_t0 = time.perf_counter()
    for si, sl in enumerate(spec["slides"]):
        parts = sl.get("parts") or []
        is_silent_cta = sl.get("type") == "cta" and bool(sl.get("silent"))
        if is_silent_cta:
            if parts:
                raise ValueError(f"Slide {si + 1}: silent cta must have empty parts")
            continue
        if not parts:
            raise ValueError(f"Slide {si + 1} has no parts")
        for p in parts:
            tts_text = str(p.get("tts") or "").strip()
            sub_chunks = split_vi_chunks(tts_text, max_chars=max_chars)
            if not sub_chunks:
                raise ValueError(f"Slide {si + 1} has empty TTS part")
            sub_pieces: list[np.ndarray] = []
            for ch in sub_chunks:
                wav, sr, engine, prec_used = _synthesize_with_fallback(
                    engine,
                    prec_used,
                    model_repo,
                    vieneu_cls,
                    resolved_cache,
                    ch,
                    ref_path,
                    denoise,
                    preset_voice,
                )
                native_sr = sr
                chunk_count += 1
                if sr != OUTPUT_SR:
                    wav = _resample_linear(wav, sr, OUTPUT_SR)
                if sub_pieces:
                    sub_pieces.append(np.zeros(int(round(SUBCHUNK_PAUSE * OUTPUT_SR)), dtype=np.float32))
                sub_pieces.append(wav)
            combined_part = np.concatenate(sub_pieces) if len(sub_pieces) > 1 else sub_pieces[0]
            part_wavs.append(combined_part)
            part_durs.append(len(combined_part) / OUTPUT_SR)
    infer_sec = round(time.perf_counter() - infer_t0, 4)

    # Build Broadcast v3.1 timings
    t = LEAD_IN
    slides_timing: list[dict[str, Any]] = []
    k = 0
    for si, sl in enumerate(spec["slides"]):
        st = 0.0 if si == 0 else t
        parts = sl.get("parts") or []
        if sl.get("type") == "cta" and not parts:
            raw_h = sl.get("hold_s")
            hold = max(1.5, min(5.0, float(2.8 if (raw_h is None or raw_h == "") else raw_h)))
            t = st + hold
            slides_timing.append({"start_s": round(st, 3), "end_s": round(t, 3), "parts": [], "silent": True})
            continue
        plist: list[dict[str, Any]] = []
        for pi, p in enumerate(parts):
            d = part_durs[k]
            p_start = t
            speech_end = t + d
            last_in_slide = pi == len(parts) - 1
            pause = (TAIL if si == n_slides - 1 else INTER) if last_in_slide else INTRA
            t = speech_end + pause
            plist.append(
                {
                    "start_s": round(p_start, 3),
                    "speech_end_s": round(speech_end, 3),
                    "end_s": round(t, 3),
                    "display": str(p.get("display") or p.get("tts") or "").strip(),
                }
            )
            k += 1
        slides_timing.append({"start_s": round(st, 3), "end_s": round(t, 3), "parts": plist})

    total_s = round(math.ceil(t * FPS) / FPS, 3)
    slides_timing[-1]["end_s"] = total_s
    if slides_timing[-1]["parts"]:
        slides_timing[-1]["parts"][-1]["end_s"] = total_s

    total_samples = int(round(total_s * OUTPUT_SR))
    master_buf = np.zeros(total_samples, dtype=np.float32)
    k = 0
    for sl_t in slides_timing:
        for p_t in sl_t["parts"]:
            pos = int(round(p_t["start_s"] * OUTPUT_SR))
            pw = part_wavs[k]
            end_pos = min(total_samples, pos + len(pw))
            if end_pos > pos:
                master_buf[pos:end_pos] = pw[: end_pos - pos]
            k += 1

    peak = float(np.max(np.abs(master_buf))) if len(master_buf) else 0.0
    if peak > 0.99:
        master_buf = master_buf / peak * 0.99

    with tempfile.TemporaryDirectory(prefix="nw_vieneu_", dir=str(resolved_tmp)) as td:
        raw_wav = Path(td) / "raw_voice_48k.wav"
        sf.write(str(raw_wav), master_buf, OUTPUT_SR, subtype="FLOAT")
        norm_meta = normalize_lufs_48k_mono(
            raw_wav,
            out_wav,
            target_lufs=TARGET_LUFS,
            target_tp=TARGET_TP,
            target_duration_s=total_s,
        )

    timings = {
        "fps": FPS,
        "total_s": total_s,
        "speech_s": round(sum(part_durs), 3),
        "lead_in": LEAD_IN,
        "intra": INTRA,
        "inter": INTER,
        "tail": TAIL,
        "part_durations_s": [round(d, 3) for d in part_durs],
        "slides": slides_timing,
    }
    out_timings.parent.mkdir(parents=True, exist_ok=True)
    out_timings.write_text(json.dumps(timings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    with wave.open(str(out_wav), "rb") as w:
        audio_sec = round(w.getnframes() / w.getframerate(), 3)
        final_sr = w.getframerate()

    wall_sec = round(time.perf_counter() - wall_t0, 4)
    rtf = round(infer_sec / audio_sec, 4) if audio_sec > 0 else None
    return {
        "model": model_repo,
        "precision_requested": precision,
        "precision_used": prec_used,
        "denoise": bool(denoise),
        "ref_audio": str(ref_path) if ref_path else None,
        "preset_voice": preset_voice,
        "chunks": chunk_count,
        "parts": len(part_durs),
        "load_sec": load_sec,
        "infer_sec": infer_sec,
        "wall_sec": wall_sec,
        "audio_sec": audio_sec,
        "rtf": rtf,
        "peak_rss_mib": get_peak_rss_mib(),
        "native_sample_rate": native_sr,
        "sample_rate": final_sr,
        "tmp_dir": str(resolved_tmp),
        "cache_dir": str(resolved_cache),
        "out_wav": str(out_wav),
        "out_timings": str(out_timings),
        "loudnorm": norm_meta,
    }


def _spec_from_text(text: str, voice: str) -> dict[str, Any]:
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    if not lines:
        lines = [DEFAULT_BENCHMARK_TEXT]
    validate_narration_lines(lines)
    return {
        "schema": "nw-reel-v2",
        "reel_id": "BENCHMARK_TTS",
        "voice": voice,
        "slides": [
            {
                "type": "bullets",
                "kicker": "TTS",
                "headline": "Benchmark",
                "parts": [{"display": ln, "tts": ln} for ln in lines],
            }
        ],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="VieNeu-TTS v3 Turbo Worker for NEWWAY VM Muse")
    ap.add_argument("--spec", default="", help="Path to reel.json spec")
    ap.add_argument("--text-file", default="", help="Optional plain text file (when not using --spec)")
    ap.add_argument("--text", default="", help="Optional direct text string")
    ap.add_argument("--voice", default="vi_male_nhat_phong", help="Built-in voice key")
    ap.add_argument("--ref-audio", default="", help="Custom reference WAV path for zero-shot cloning")
    ap.add_argument("--preset-voice", default="", help="Optional VieNeu preset voice name instead of ref_audio")
    ap.add_argument("--no-denoise", action="store_true", help="Disable reference denoiser (enabled by default)")
    ap.add_argument("--precision", default="int8", choices=["int8", "fp32"], help="CPU ONNX precision (default int8)")
    ap.add_argument("--model", default=DEFAULT_MODEL_REPO, help="VieNeu HuggingFace repo")
    ap.add_argument("--max-chars", type=int, default=MAX_CHUNK_CHARS, help="Max chunk chars (<= 250)")
    ap.add_argument("--out-wav", default="voice_master.wav", help="Output 48kHz mono PCM16 WAV")
    ap.add_argument("--out-timings", default="timings.json", help="Output Broadcast v3.1 timings.json")
    ap.add_argument("--out-meta", default="", help="Optional JSON metrics output file")
    ap.add_argument("--tmp-dir", default="", help="Custom TMPDIR (never defaults to system tmpfs)")
    ap.add_argument("--cache-dir", default="", help="Custom VIENEU_CACHE_DIR")
    ap.add_argument("--no-require-geo", action="store_true", help="Downgrade missing geo anchors to warning")
    ap.add_argument("--benchmark", action="store_true", help="Run synthesis & print full benchmark metrics")
    a = ap.parse_args()

    if a.spec:
        spec_raw = json.loads(Path(a.spec).read_text(encoding="utf-8-sig"))
    elif a.text_file:
        spec_raw = _spec_from_text(Path(a.text_file).read_text(encoding="utf-8-sig"), a.voice)
    elif a.text:
        spec_raw = _spec_from_text(a.text, a.voice)
    elif a.benchmark:
        spec_raw = _spec_from_text(DEFAULT_BENCHMARK_TEXT, a.voice)
    else:
        ap.error("Provide --spec, --text-file, --text, or --benchmark")

    res = synthesize_spec_to_master(
        spec_raw,
        out_wav=Path(a.out_wav),
        out_timings=Path(a.out_timings),
        voice=a.voice,
        ref_audio=a.ref_audio or None,
        preset_voice=a.preset_voice or None,
        denoise=not a.no_denoise,
        precision=a.precision,
        model_repo=a.model,
        max_chars=min(MAX_CHUNK_CHARS, max(16, int(a.max_chars))),
        require_geo=not a.no_require_geo,
        tmp_dir=a.tmp_dir or None,
        cache_dir=a.cache_dir or None,
    )
    if a.out_meta:
        Path(a.out_meta).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out_meta).write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
