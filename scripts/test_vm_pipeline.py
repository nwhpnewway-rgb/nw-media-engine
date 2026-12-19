#!/usr/bin/env python3
"""Comprehensive verification suite for Broadcast v3.1 + Pure VM Muse engine.

Tests:
1. `py_compile` across all Python files under `scripts/`
2. Broadcast v3.1 baseline restoration (`reel_v2.py`, `reel_spec.py`, `index.html`)
3. `vn_tts_guard.py` self-test + synthetic OPSEC check
4. `broll_registry.py` fail-closed `MAX_USES=1` + atomic post-QA persistence + lifecycle rows
5. `vieneu_tts_worker.py` chunking, guard pre-flight, `int8 -> fp32` fallback, ref cloning,
   Broadcast v3.1 pauses, FFmpeg EBU R128 (`-14.0 LUFS`, `48000 Hz`, mono), `--benchmark`
6. `vm_render_reel.py` 0%-browser rendering across all 8 template pillars, 17 slide types,
   4 sub-themes, monotonic highlight, and real 2-slide 1080x1920 @ 30fps MP4 + `_qa_grid.png`
   + `_thumb.jpg` passing `scripts/qa.py` & blocking second-use B-roll via `MAX_USES=1`
7. GitHub workflows SSOT verification (zero auto `repository_dispatch` in `nw-reel-v2.yml`)
"""
from __future__ import annotations

import base64
import gzip
import json
import math
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import threading
import wave
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import argparse
import broll_registry  # noqa: E402
import instabox_render_reel  # noqa: E402
import mix_broadcast_audio  # noqa: E402
import qa  # noqa: E402
import reel_spec  # noqa: E402
import reel_v2  # noqa: E402
import vieneu_tts_worker  # noqa: E402
import vm_render_reel  # noqa: E402
import vn_tts_guard  # noqa: E402


def _make_speech_like_wave(seed: int, duration_s: float = 2.4, sr: int = 24000) -> np.ndarray:
    """Create a synthetic voice-like harmonic waveform for EBU R128 + audio QA tests."""
    t = np.linspace(0.0, duration_s, int(round(duration_s * sr)), endpoint=False)
    rng = np.random.default_rng(seed)
    f0 = 125.0 + (seed % 7) * 9.0
    env = 0.55 + 0.40 * np.sin(2.0 * np.pi * 2.2 * t + seed)
    sig = (
        0.55 * np.sin(2.0 * np.pi * f0 * t)
        + 0.25 * np.sin(2.0 * np.pi * (2.0 * f0) * t)
        + 0.12 * np.sin(2.0 * np.pi * (3.0 * f0) * t)
        + 0.04 * rng.normal(0.0, 1.0, len(t))
    )
    wav = (0.18 * env * sig).astype(np.float32)
    return wav


def _make_synthetic_broll(out_mp4: Path, color: str, duration_s: float = 3.5) -> None:
    """Create a tiny 30fps synthetic motion B-roll video via FFmpeg."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=s=720x1280:r=30:d={duration_s}",
        "-vf",
        f"drawbox=x=0:y=0:w=720:h=1280:color={color}@0.65:t=fill",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)


def _make_test_base_dir() -> Path:
    raw = os.environ.get("TMPDIR", "").strip()
    base = (Path(raw) if raw else Path.home() / ".cache" / "nw_media" / "test_runs").expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)
    return base


def test_py_compile() -> None:
    py_files = sorted(SCRIPTS_DIR.glob("*.py"))
    assert len(py_files) >= 10
    for p in py_files:
        py_compile.compile(str(p), doraise=True)
    print("PASS test_py_compile:", len(py_files), "files")


def test_broadcast_v31_restored() -> None:
    rv2 = (SCRIPTS_DIR / "reel_v2.py").read_text(encoding="utf-8")
    rsp = (SCRIPTS_DIR / "reel_spec.py").read_text(encoding="utf-8")
    idx = (REPO_ROOT / "templates" / "nw_reel_v2" / "index.html").read_text(encoding="utf-8")

    assert "_prep_video_broll" in rv2
    assert "bgm_config.json" in rv2
    assert "LEAD_IN = 0.20" in rv2 and "INTRA = 0.28" in rv2 and "INTER = 0.50" in rv2 and "TAIL = 1.40" in rv2
    assert "VIDEO_ONLY_POLICY" in rsp
    assert "vn_tts_guard.audit_spec" in rsp
    for token in ("slideSchedules", "focus-active", "bag-spotlight", "market_orange", "breaking_red", "macro_gold", "emerald_growth"):
        assert token in idx, f"Missing {token} in restored index.html"

    # Verify reel_spec.sanitize accepts compliant Broadcast v3.1 spec & rejects missing bg_video
    good_tts = (
        "Tại Hải Phòng, giá U rê tăng hai phảy bảy phần trăm, đạt sản lượng ba phần tư kế hoạch, "
        "vận chuyển mười hai ngàn tiu theo tuyến đường biển mới giúp doanh nghiệp tiết kiệm chi phí lưu kho."
    )
    sample = {
        "schema": "nw-reel-v2",
        "reel_id": "TEST_SPEC_V31",
        "template_id": "TPL_02_FERTILISER_NEWS",
        "title": "Bản tin giá phân bón",
        "bgm_mood": "market_pulse",
        "source_note": "Giá tham khảo ngày mười hai",
        "sources": [
            {"name": "N1", "url": "https://example.com/1"},
            {"name": "N2", "url": "https://example.com/2"},
            {"name": "N3", "url": "https://example.com/3"},
        ],
        "slides": [
            {
                "type": "hero",
                "bg": "port_aerial",
                "bg_video": "https://assets.mixkit.co/videos/41001/41001-720.mp4",
                "kicker": "Bản tin",
                "headline": "Thị trường",
                "highlight": "ổn định",
                "chips": [{"name": "U rê", "trend": "flat"}],
                "parts": [{"display": "Thị trường Hải Phòng tuần này ổn định.", "tts": good_tts}],
            },
            {
                "type": "bullets",
                "bg": "fertilizer_granules",
                "bg_video": "https://assets.mixkit.co/videos/41002/41002-720.mp4",
                "kicker": "Diễn biến",
                "headline": "Nguồn cung",
                "highlight": "dồi dào",
                "bullets": [{"icon": "▸", "text": "Giao dịch ổn định", "note": "Hải Phòng"}],
                "parts": [{"display": "Nguồn cung tại Hải Phòng duy trì ổn định.", "tts": good_tts}],
            },
            {
                "type": "stats",
                "bg": "ship_unloading_crane",
                "bg_video": "https://assets.mixkit.co/videos/41003/41003-720.mp4",
                "kicker": "Sản lượng",
                "headline": "Tăng trưởng",
                "highlight": "hai phảy bảy phần trăm",
                "stats": [{"label": "Sản lượng", "value": "12K", "unit": "TEU", "delta": "+2,7%", "dir": "up"}],
                "parts": [{"display": "Sản lượng Hải Phòng tăng hai phảy bảy phần trăm.", "tts": good_tts}],
            },
            {
                "type": "cta",
                "bg": "port_cranes_sunset",
                "bg_video": "https://assets.mixkit.co/videos/41004/41004-720.mp4",
                "tagline": "New Way Logistics đồng hành cùng doanh nghiệp",
                "parts": [{"display": "Theo dõi kênh để nhận bản tin mới nhất.", "tts": good_tts}],
            },
        ],
    }
    sanitized, _ = reel_spec.sanitize(sample)
    assert sanitized["bgm_mood"] == "market_pulse"

    bad_no_vid = json.loads(json.dumps(sample))
    del bad_no_vid["slides"][1]["bg_video"]
    try:
        reel_spec.sanitize(bad_no_vid)
        raise AssertionError("Expected VIDEO_ONLY_POLICY rejection")
    except reel_spec.Reject as exc:
        assert "VIDEO_ONLY_POLICY" in str(exc)

    print("PASS test_broadcast_v31_restored")


def test_vn_tts_guard() -> None:
    assert vn_tts_guard._run_self_tests() == 0
    bad_opsec = {
        "slides": [
            {
                "type": "bullets",
                "kicker": "Test",
                "headline": "Test",
                "parts": [{"display": "Thông báo", "tts": "Chuyến hàng trên " + "t\u00e0u ALPHA" + " cập cảng."}],
            }
        ]
    }
    res = vn_tts_guard.audit_spec(bad_opsec, require_geo=False)
    assert not res["pass"] and any("OPSEC" in e for e in res["errors"])
    print("PASS test_vn_tts_guard")


def test_broll_registry_fail_closed(work_dir: Path) -> None:
    missing_path = work_dir / "missing_registry.json"
    try:
        broll_registry.load_registry(missing_path, allow_missing=False)
        raise AssertionError("Expected RegistryError on missing file")
    except broll_registry.RegistryError:
        pass

    corrupt_path = work_dir / "corrupt.json"
    corrupt_path.write_text("{not-json", encoding="utf-8")
    try:
        broll_registry.load_registry(corrupt_path, allow_missing=False)
        raise AssertionError("Expected RegistryError on corrupt JSON")
    except broll_registry.RegistryError:
        pass

    assert not broll_registry.check_spec_unique({"slides": []}, None)["pass"]

    reg_path = work_dir / "MEDIA_USAGE_REGISTRY.json"
    v1_reg = {
        "schema": "nw-media-usage-registry-v1",
        "legacy_fallback_retired": [{"media_id": "pexels:7519262"}],
        "used_media": [
            {
                "media_id": "mixkit_video:88001",
                "canonical_url": "https://assets.mixkit.co/videos/88001/88001-720.mp4",
                "task_id": "PREV_TASK_01",
            }
        ],
    }
    reg_path.write_text(json.dumps(v1_reg), encoding="utf-8")
    loaded = broll_registry.load_registry(reg_path)

    # Check v1/v2 alias equivalence (`mixkit_video:88001` blocks `mixkit:88001` with query params)
    spec_reused = {
        "reel_id": "REUSE_ID_TEST",
        "template_id": "TPL_01_NEWS_INSIGHT",
        "slides": [{"bg_video": "https://assets.mixkit.co/videos/88001/88001-720.mp4?download=1"}],
    }
    chk_reuse = broll_registry.check_spec_unique(spec_reused, loaded)
    assert not chk_reuse["pass"] and any("MAX_USES_VIOLATION" in e for e in chk_reuse["errors"])

    # Check retired legacy ID rejection
    spec_retired = {
        "reel_id": "RETIRED_TEST",
        "template_id": "TPL_01_NEWS_INSIGHT",
        "slides": [{"bg_video": "https://www.pexels.com/video/cargo-7519262/"}],
    }
    assert not broll_registry.check_spec_unique(spec_retired, loaded)["pass"]

    # Check intra-video duplicate by canonical ID & identical local SHA-256
    clip_a = work_dir / "clip_a.mp4"
    clip_b_copy = work_dir / "clip_b_copy.mp4"
    _make_synthetic_broll(clip_a, "navy", duration_s=1.5)
    shutil.copy2(clip_a, clip_b_copy)

    spec_sha_dup = {
        "reel_id": "SHA_DUP_TEST",
        "template_id": "TPL_01_NEWS_INSIGHT",
        "slides": [{"bg_video": str(clip_a)}, {"bg_video": str(clip_b_copy)}],
    }
    chk_sha = broll_registry.check_spec_unique(spec_sha_dup, loaded)
    assert not chk_sha["pass"] and any("INTRA_VIDEO_DUPLICATE" in e for e in chk_sha["errors"])

    # Fresh unique spec: qa_passed=False MUST NOT mutate registry
    clip_c = work_dir / "clip_c.mp4"
    _make_synthetic_broll(clip_c, "darkgreen", duration_s=1.5)
    spec_ok = {
        "reel_id": "FRESH_VIDEO_01",
        "template_id": "TPL_02_FERTILISER_NEWS",
        "solution_angle": "COST_ROI_BREAKDOWN",
        "slides": [{"bg_video": str(clip_a)}, {"bg_video": str(clip_c)}],
    }
    no_write = broll_registry.record_spec_usage(spec_ok, reg_path, qa_passed=False)
    assert no_write["recorded"] is False
    assert len(broll_registry.load_registry(reg_path)["used_media"]) == 1

    # qa_passed=True atomically upgrades to v2 & locks MAX_USES=1 forever
    wrote = broll_registry.record_spec_usage(spec_ok, reg_path, qa_passed=True, task_id="FRESH_VIDEO_01")
    assert wrote["recorded"] is True and wrote["schema"] == "nw-media-usage-registry-v2"
    reg_after = broll_registry.load_registry(reg_path)
    assert reg_after["max_uses"] == 1 and len(reg_after["used_media"]) == 3

    # Re-checking same clips MUST fail closed now
    assert not broll_registry.check_spec_unique(spec_ok, reg_after)["pass"]

    rows = broll_registry.format_media_lifecycle_rows(spec_ok, task_id="FRESH_VIDEO_01", qa_verdict="PASS")
    assert len(rows) == 2 and all(len(r) == len(broll_registry.MEDIA_LIFECYCLE_HEADERS) for r in rows)
    print("PASS test_broll_registry_fail_closed")


def test_vieneu_tts_worker(work_dir: Path) -> None:
    custom_tmp = work_dir / "custom_tmp"
    custom_cache = work_dir / "custom_vieneu_cache"
    tmp_p, cache_p = vieneu_tts_worker.configure_runtime_dirs(tmp_dir=custom_tmp, cache_dir=custom_cache)
    assert tmp_p == custom_tmp.resolve() and cache_p == custom_cache.resolve()
    assert os.environ["TMPDIR"] == str(tmp_p)
    assert os.environ["VIENEU_CACHE_DIR"] == str(cache_p)

    # Chunking <= 250 chars
    long_text = (
        "Tại cảng Hải Phòng, sản lượng thông qua tăng mạnh trong quý bốn, "
        "giá cước vận tải biển biến động nhẹ hai phảy bảy phần trăm; "
        "các doanh nghiệp xuất nhập khẩu chủ động tập kết hàng sớm ba đến bốn tuần "
        "nhằm tối ưu chi phí lưu bãi và hạn chế ùn ứ tại khu vực cầu bến chính."
    )
    chunks = vieneu_tts_worker.split_vi_chunks(long_text, max_chars=90)
    assert len(chunks) >= 3 and all(1 <= len(c) <= 90 for c in chunks)

    # Voice ref check
    ref = vieneu_tts_worker.resolve_voice_ref("vi_male_nhat_phong", repo_root=REPO_ROOT)
    assert ref.name == "vi_male_nhat_phong_24kHz.wav" and ref.is_file()

    # Guard rejects bare digits / 'phẩy' BEFORE model load
    bad_spec = {
        "schema": "nw-reel-v2",
        "reel_id": "BAD_TTS",
        "slides": [{"type": "hero", "parts": [{"display": "2,7%", "tts": "Tăng 2,7% hôm nay."}]}],
    }
    try:
        vieneu_tts_worker.synthesize_spec_to_master(
            bad_spec,
            work_dir / "bad.wav",
            work_dir / "bad_timings.json",
            tmp_dir=custom_tmp,
            cache_dir=custom_cache,
            vieneu_cls=lambda **kw: (_ for _ in ()).throw(AssertionError("Model must not load when guard fails")),
        )
        raise AssertionError("Expected VN_TTS_GUARD_FAILED")
    except ValueError as exc:
        assert "VN_TTS_GUARD_FAILED" in str(exc)

    # Fake Vieneu with int8 failure -> clean fp32 fallback + denoise=True verification
    calls: list[dict[str, Any]] = []

    class FakeVieneu:
        sample_rate = 24000

        def __init__(self, precision: str = "int8", **kwargs: Any) -> None:
            if precision == "int8":
                raise RuntimeError("Simulated CPU without VNNI for int8")
            self.precision = precision

        def infer(self, text: str, ref_audio: str = "", denoise: bool = False) -> np.ndarray:
            calls.append({"text": text, "ref_audio": ref_audio, "denoise": denoise, "precision": self.precision})
            return _make_speech_like_wave(len(calls), duration_s=1.8, sr=24000)

    good_spec = {
        "schema": "nw-reel-v2",
        "reel_id": "TEST_VIENEU_OK",
        "slides": [
            {
                "type": "hero",
                "kicker": "Hải Phòng",
                "headline": "Vận tải",
                "parts": [
                    {"display": "Tại Hải Phòng, sản lượng tăng 2,7%.", "tts": "Tại Hải Phòng, sản lượng tăng hai phảy bảy phần trăm."},
                    {"display": "Đạt 12.000 TEU trong tuần.", "tts": "Đạt mười hai ngàn tiu trong tuần."},
                ],
            },
            {
                "type": "cta",
                "tagline": "New Way Logistics",
                "parts": [
                    {"display": "Theo dõi NEWWAY Logistics.", "tts": "Theo dõi New Way Logistics ngay hôm nay."},
                ],
            },
        ],
    }
    out_wav = work_dir / "voice_master.wav"
    out_timings = work_dir / "timings.json"
    meta = vieneu_tts_worker.synthesize_spec_to_master(
        good_spec,
        out_wav=out_wav,
        out_timings=out_timings,
        precision="int8",
        tmp_dir=custom_tmp,
        cache_dir=custom_cache,
        vieneu_cls=FakeVieneu,
        repo_root=REPO_ROOT,
    )
    assert meta["precision_used"] == "fp32"
    assert meta["sample_rate"] == 48000
    assert len(calls) == 3
    assert all(c["denoise"] is True and c["ref_audio"].endswith("vi_male_nhat_phong_24kHz.wav") for c in calls)

    tm = json.loads(out_timings.read_text(encoding="utf-8"))
    assert tm["lead_in"] == 0.20 and tm["intra"] == 0.28 and tm["inter"] == 0.50 and tm["tail"] == 1.40

    qa_audio_json = work_dir / "qa_audio.json"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "qa.py"),
            "audio",
            str(out_wav),
            "--sr",
            "48000",
            "--channels",
            "1",
            "--lufs",
            "-14",
            "--lufs-tol",
            "1.0",
            "--out",
            str(qa_audio_json),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert json.loads(qa_audio_json.read_text(encoding="utf-8"))["pass"] is True

    # Test --benchmark CLI entrypoint using an isolated fake `vieneu` package
    fake_pkg_dir = work_dir / "fake_vieneu_pkg"
    fake_pkg_dir.mkdir(parents=True, exist_ok=True)
    (fake_pkg_dir / "vieneu.py").write_text(
        "import numpy as np\n"
        "class Vieneu:\n"
        "    sample_rate = 48000\n"
        "    def __init__(self, precision='int8', **kw):\n"
        "        self.precision = precision\n"
        "    def infer(self, text, ref_audio='', denoise=True):\n"
        "        t = np.linspace(0.0, 1.5, int(1.5 * 48000), endpoint=False)\n"
        "        return (0.18 * np.sin(2.0 * np.pi * 160.0 * t)).astype(np.float32)\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{fake_pkg_dir}{os.pathsep}{SCRIPTS_DIR}"
    env["TMPDIR"] = str(custom_tmp)
    env["VIENEU_CACHE_DIR"] = str(custom_cache)
    bench_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "vieneu_tts_worker.py"),
            "--benchmark",
            "--out-wav",
            str(work_dir / "bench.wav"),
            "--out-timings",
            str(work_dir / "bench_timings.json"),
            "--tmp-dir",
            str(custom_tmp),
            "--cache-dir",
            str(custom_cache),
        ],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    bench_res = json.loads(bench_proc.stdout)
    for k in ("load_sec", "infer_sec", "wall_sec", "audio_sec", "rtf", "peak_rss_mib", "sample_rate"):
        assert k in bench_res, f"Missing benchmark metric {k}"
    assert bench_res["sample_rate"] == 48000 and bench_res["precision_used"] == "int8"
    print("PASS test_vieneu_tts_worker")


def _rms_windows_dbfs(wav_path: Path, win_s: float = 0.2) -> tuple[float, list[tuple[float, float, float]]]:
    """Measure per-window RMS dBFS across a PCM16 WAV file."""
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        n = wf.getnframes()
        raw = wf.readframes(n)
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
    if ch > 1:
        arr = arr.reshape(-1, ch)
    dur = n / sr
    step = int(round(win_s * sr))
    windows: list[tuple[float, float, float]] = []
    for i in range(0, len(arr), step):
        seg = arr[i : i + step]
        if len(seg) == 0:
            break
        rms = math.sqrt(float(np.mean(seg ** 2)))
        db = 20.0 * math.log10(rms) if rms > 1e-6 else -120.0
        windows.append((i / sr, min(dur, (i + len(seg)) / sr), db))
    return dur, windows


def _write_mono_48k_wav(path: Path, samples: np.ndarray, sr: int = 48000) -> None:
    """Write float32 samples in [-1, 1] to 48kHz mono PCM16 WAV."""
    pcm = np.clip(np.round(samples * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def test_broadcast_bgm_fades_and_eof(work_dir: Path) -> None:
    """Verify smooth Broadcast v3.1 BGM fade-in, fade-out to exact EOF, and LUFS/TP QA."""
    bgm_path = REPO_ROOT / "assets" / "bgm" / "market_pulse.mp3"
    assert bgm_path.is_file()
    sr = 48000

    # 1. 20.0s synthetic speech+tail WAV (0.2s lead-in, 1.4s tail) + real market_pulse.mp3
    dur_20 = 20.0
    n_20 = int(round(dur_20 * sr))
    t_20 = np.arange(n_20) / sr
    speech_20 = np.zeros(n_20, dtype=np.float32)
    mask_20 = (t_20 >= 0.20) & (t_20 < dur_20 - 1.40)
    tt_20 = t_20[mask_20]
    speech_20[mask_20] = (
        0.20
        * (0.65 + 0.30 * np.sin(2.0 * np.pi * 2.3 * tt_20))
        * (0.6 * np.sin(2.0 * np.pi * 145.0 * tt_20) + 0.3 * np.sin(2.0 * np.pi * 290.0 * tt_20))
    ).astype(np.float32)
    voice_20_wav = work_dir / "voice_20s.wav"
    _write_mono_48k_wav(voice_20_wav, speech_20, sr=sr)

    out_20_wav = work_dir / "master_20s.wav"
    res_20 = mix_broadcast_audio.mix_broadcast(voice_20_wav, bgm_path, dur_20, out_20_wav)
    assert res_20["fade_in_s"] == 1.8 and res_20["fade_out_s"] == 2.8
    assert res_20["fade_in_curve"] == "qua" and res_20["fade_out_curve"] == "hsin"

    out_dur_20, w_20 = _rms_windows_dbfs(out_20_wav, 0.2)
    assert abs(out_dur_20 - dur_20) <= 0.05, f"Duration mismatch: {out_dur_20} vs {dur_20}"
    lufs_20, tp_20, _ = qa.measure_lufs(str(out_20_wav))
    assert lufs_20 is not None and -14.8 <= lufs_20 <= -13.2, f"LUFS out of range: {lufs_20}"
    assert tp_20 is not None and tp_20 <= -1.5, f"True Peak too high: {tp_20}"

    # Opening speech syllable (0.2-0.6s) must not be clipped or faded out
    assert min(w_20[1][2], w_20[2][2]) >= -24.0, (w_20[1], w_20[2])

    # Post-speech tail (18.6-20.0s): monotonic decay, no sidechain swell, no premature -120 dBFS cutoff
    tail_20 = [db for _, _, db in w_20[-7:]]
    assert len(tail_20) == 7
    for idx in range(len(tail_20) - 1):
        assert tail_20[idx + 1] <= tail_20[idx] + 0.5, f"Tail spike in 20s mix: {tail_20}"
    assert all(db > -85.0 for db in tail_20[:5]), f"Premature cutoff in 18.6-19.6s: {tail_20}"
    assert tail_20[5] > -90.0, f"Premature cutoff at 19.6-19.8s: {tail_20}"
    assert tail_20[0] - tail_20[-1] >= 25.0 and tail_20[-1] <= -55.0, tail_20

    # 2. 20.0s BGM-only WAV (silent voice) verifies smooth fade-in & fade-out curves directly
    sil_20_wav = work_dir / "voice_silent_20s.wav"
    _write_mono_48k_wav(sil_20_wav, np.zeros(n_20, dtype=np.float32), sr=sr)
    out_bgm_only = work_dir / "master_bgm_only_20s.wav"
    mix_broadcast_audio.mix_broadcast(sil_20_wav, bgm_path, dur_20, out_bgm_only)

    out_dur_sil, w_sil = _rms_windows_dbfs(out_bgm_only, 0.2)
    assert abs(out_dur_sil - dur_20) <= 0.05
    body_vals = [db for a, _, db in w_sil if 2.0 <= a < 4.0]
    body_mean = sum(body_vals) / len(body_vals)
    in_dbs = [db for _, _, db in w_sil[:9]]  # 0.0-1.8s
    assert in_dbs[1] <= body_mean - 15.0, f"BGM too loud at 0.2-0.4s: {in_dbs[1]} vs body {body_mean:.1f}"
    assert in_dbs[4] <= body_mean - 5.0, f"BGM too loud at 0.8-1.0s: {in_dbs[4]} vs body {body_mean:.1f}"
    for idx in range(len(in_dbs) - 1):
        assert in_dbs[idx + 1] >= in_dbs[idx] - 0.5, f"Non-monotonic BGM fade-in: {in_dbs}"
    assert in_dbs[-1] - in_dbs[0] >= 35.0, in_dbs

    out_dbs = [db for a, _, db in w_sil if a >= 17.2 - 1e-6]
    assert out_dbs[0] - out_dbs[-1] >= 35.0, out_dbs
    assert all(db > -75.0 for a, _, db in w_sil if 19.2 - 1e-6 <= a < 19.6 - 1e-6), w_sil[-6:]

    # 3. 70.5s looped clip crossing market_pulse.mp3 68.0s loop boundary
    dur_70 = 70.5
    n_70 = int(round(dur_70 * sr))
    t_70 = np.arange(n_70) / sr
    speech_70 = np.zeros(n_70, dtype=np.float32)
    mask_70 = (t_70 >= 0.20) & (t_70 < dur_70 - 1.40)
    tt_70 = t_70[mask_70]
    speech_70[mask_70] = (0.20 * np.sin(2.0 * np.pi * 150.0 * tt_70)).astype(np.float32)
    voice_70_wav = work_dir / "voice_70s.wav"
    _write_mono_48k_wav(voice_70_wav, speech_70, sr=sr)

    out_70_wav = work_dir / "master_70s.wav"
    res_70 = mix_broadcast_audio.mix_broadcast(voice_70_wav, bgm_path, dur_70, out_70_wav)
    out_dur_70, w_70 = _rms_windows_dbfs(out_70_wav, 0.2)
    assert abs(out_dur_70 - dur_70) <= 0.05, f"Looped duration mismatch: {out_dur_70} vs {dur_70}"
    lufs_70, tp_70, _ = qa.measure_lufs(str(out_70_wav))
    assert lufs_70 is not None and -14.8 <= lufs_70 <= -13.2, lufs_70
    assert tp_70 is not None and tp_70 <= -1.5, tp_70

    tail_70 = [db for a, _, db in w_70 if a >= 69.1 - 1e-6]
    for idx in range(len(tail_70) - 1):
        assert tail_70[idx + 1] <= tail_70[idx] + 0.5, f"Looped tail spike: {tail_70}"
    win_70_0 = [db for a, _, db in w_70 if abs(a - 70.0) < 0.05]
    assert win_70_0 and win_70_0[0] > -90.0, f"Premature cutoff at 70.0-70.2s: {w_70[-6:]}"

    # 4. Short clip fade clamping (6.0s) & voice-only mode (bgm_path=None, 12.0s)
    out_6_wav = work_dir / "master_6s.wav"
    res_6 = mix_broadcast_audio.mix_broadcast(voice_20_wav, bgm_path, 6.0, out_6_wav)
    assert res_6["fade_in_s"] == 0.6 and res_6["fade_out_s"] == 1.2
    out_dur_6, _ = _rms_windows_dbfs(out_6_wav, 0.2)
    assert abs(out_dur_6 - 6.0) <= 0.05

    out_none_wav = work_dir / "master_voice_only_12s.wav"
    res_none = mix_broadcast_audio.mix_broadcast(voice_20_wav, None, 12.0, out_none_wav)
    out_dur_none, _ = _rms_windows_dbfs(out_none_wav, 0.2)
    assert abs(out_dur_none - 12.0) <= 0.05
    lufs_none, tp_none, _ = qa.measure_lufs(str(out_none_wav))
    assert lufs_none is not None and -14.8 <= lufs_none <= -13.2, lufs_none
    assert tp_none is not None and tp_none <= -1.0, tp_none

    for label, res_obj in (("20s", res_20), ("70.5s", res_70), ("6s", res_6), ("none", res_none)):
        assert "tail_last_nonzero_s" in res_obj and "tail_gap_to_eof_s" in res_obj, f"Missing telemetry in {label}"
    assert res_20["tail_gap_to_eof_s"] <= 0.15, res_20
    assert res_70["tail_gap_to_eof_s"] <= 0.15, res_70
    assert res_6["tail_gap_to_eof_s"] <= 0.15, res_6

    print(
        f"PASS test_broadcast_bgm_fades_and_eof: 20s_lufs={lufs_20} tp={tp_20} "
        f"70.5s_lufs={lufs_70} tp={tp_70}"
    )


def test_broadcast_bgm_tail_regression_r1_r2(work_dir: Path) -> None:
    """Regression test for TPL_06 R1 (82.233s) and R2 (70.633s) BGM tail decay to exact EOF."""
    sr_24k = 24000

    # Unit-test tail telemetry detector on synthetic 0.8s prematurely zeroed PCM buffer.
    syn_pcm = np.ones((48000 * 2, 2), dtype="<i2") * 500
    syn_pcm[int(round(1.2 * 48000)) :] = 0
    last_nz, gap = mix_broadcast_audio.measure_tail_telemetry(syn_pcm, sr=48000)
    assert abs(last_nz - 1.2) <= 1e-6 and abs(gap - 0.8) <= 1e-6, (last_nz, gap)

    def _build_normalized_11_part_voice(tag: str, dur_s: float, speech_end_s: float) -> Path:
        n_24 = int(round(dur_s * sr_24k))
        buf = np.zeros(n_24, dtype=np.float32)
        part_span = (speech_end_s - 0.20) / 11.0
        for idx in range(11):
            p0 = 0.20 + idx * part_span
            p1 = min(speech_end_s, p0 + max(0.5, part_span - 0.28))
            if idx == 10:
                p1 = speech_end_s
            s0 = int(round(p0 * sr_24k))
            s1 = min(n_24, int(round(p1 * sr_24k)))
            seg_len = max(0, s1 - s0)
            if seg_len > 0:
                seg = _make_speech_like_wave(seed=100 + idx, duration_s=seg_len / sr_24k, sr=sr_24k)
                fade_n = min(seg_len // 4, int(round(0.03 * sr_24k)))
                if fade_n > 0:
                    ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
                    seg[:fade_n] *= ramp
                    seg[-fade_n:] *= ramp[::-1]
                buf[s0:s1] = seg[:seg_len]
        raw_wav = work_dir / f"voice_raw_{tag}.wav"
        _write_mono_48k_wav(raw_wav, buf, sr=sr_24k)
        norm_wav = work_dir / f"voice_norm_{tag}.wav"
        vieneu_tts_worker.normalize_lufs_48k_mono(
            raw_wav,
            norm_wav,
            target_lufs=-14.0,
            target_tp=-1.5,
            target_duration_s=dur_s,
        )
        with wave.open(str(norm_wav), "rb") as wf:
            v_dur = wf.getnframes() / wf.getframerate()
        assert abs(v_dur - dur_s) <= 0.01, f"{tag} normalized voice duration mismatch: {v_dur} vs {dur_s}"
        return norm_wav

    cases = [
        ("r2_news_cnn", 70.633, 68.93, REPO_ROOT / "assets" / "bgm" / "news_cnn.mp3"),
        ("r1_market_pulse", 82.233, 80.44, REPO_ROOT / "assets" / "bgm" / "market_pulse.mp3"),
    ]
    results = {}
    for tag, dur_s, speech_end_s, bgm_path in cases:
        assert bgm_path.is_file(), f"Missing BGM asset: {bgm_path}"
        voice_norm = _build_normalized_11_part_voice(tag, dur_s, speech_end_s)
        out_wav = work_dir / f"master_{tag}.wav"
        res = mix_broadcast_audio.mix_broadcast(voice_norm, bgm_path, dur_s, out_wav)
        out_dur, windows = _rms_windows_dbfs(out_wav, 0.2)
        assert abs(out_dur - dur_s) <= 0.05, f"{tag} duration mismatch: {out_dur} vs {dur_s}"
        assert res["tail_gap_to_eof_s"] <= 0.15, f"{tag} tail gap too big: {res}"
        assert res["tail_last_nonzero_s"] >= dur_s - 0.15, f"{tag} tail cut early: {res}"
        lufs, tp, _ = qa.measure_lufs(str(out_wav))
        assert res["output_lufs"] is not None and -14.5 <= res["output_lufs"] <= -13.5, res
        assert res["output_tp_dbtp"] is not None and res["output_tp_dbtp"] <= -1.5, res
        assert lufs is not None and -14.5 <= lufs <= -13.5, f"{tag} LUFS out of range: {lufs}"
        assert tp is not None and tp <= -1.5, f"{tag} TP too high: {tp}"

        post_speech = [db for a, _, db in windows if a >= speech_end_s - 1e-6]
        assert len(post_speech) >= 7, f"{tag} too few post-speech windows: {post_speech}"
        for idx in range(len(post_speech) - 1):
            assert post_speech[idx + 1] <= post_speech[idx] + 0.5, f"{tag} post-speech swell: {post_speech}"

        tail_15 = [db for a, _, db in windows if a >= (dur_s - 1.5) - 1e-6]
        assert len(tail_15) >= 6, f"{tag} too few final 1.5s windows: {tail_15}"
        for idx in range(len(tail_15) - 1):
            assert tail_15[idx + 1] <= tail_15[idx] + 0.5, f"{tag} tail spike: {tail_15}"
        assert all(db > -85.0 for db in tail_15[:-1]), f"{tag} premature cutoff in final 1.5s: {tail_15}"
        assert tail_15[0] - tail_15[-1] >= 25.0 and tail_15[-1] <= -50.0, f"{tag} tail range: {tail_15}"
        results[tag] = (lufs, tp, res["tail_gap_to_eof_s"])

    print(f"PASS test_broadcast_bgm_tail_regression_r1_r2: {results}")


def test_vm_render_reel_all_pillars_and_e2e(work_dir: Path) -> None:
    # Synthetic product bag thumbnail for price_table test
    thumb_png = work_dir / "bag_thumb.png"
    im_th = Image.new("RGBA", (120, 140), (255, 255, 255, 255))
    im_th.save(thumb_png)

    assets = vm_render_reel.AssetPack(template_dir=REPO_ROOT / "templates" / "nw_reel_v2", work_dir=work_dir)

    # 1. Verify ALL 8 template pillars resolve cleanly & render all 17 slide types across 4 themes
    all_slides_sample = [
        {"type": "hero", "kicker": "Hero", "headline": "Bản tin", "highlight": "Thị trường", "sub": "Tóm tắt", "chips": [{"name": "Urê", "trend": "up"}, {"name": "DAP", "trend": "down"}], "parts": [{"display": "Urê tăng và DAP giảm.", "tts": "U rê tăng và đê a pê giảm."}]},
        {"type": "press_cutout", "kicker": "Điểm báo", "headline": "Tin mới", "publisher": "Báo Đầu Tư", "pub_date": "12/11", "article_title": "Giá cước biến động", "quote": "Thị trường giữ nhịp ổn định", "bullets": [{"icon": "▸", "text": "Tuyến Á Âu ổn định"}], "parts": [{"display": "Tin mới.", "tts": "Tin mới."}]},
        {"type": "price_table", "kicker": "Bảng giá", "headline": "Urê", "highlight": "đi ngang", "table_title": "Tây Nam Bộ", "unit": "đồng / bao", "rows": [{"name": "Urê Cà Mau", "brand": "Cà Mau", "price": "620K", "trend": "flat", "thumb_url": str(thumb_png)}], "parts": [{"display": "Urê Cà Mau.", "tts": "U rê Cà Mau."}]},
        {"type": "freight_chart", "kicker": "Cước biển", "headline": "Chỉ số", "chart_title": "Tuyến chính", "unit": "USD/FEU", "bars": [{"route": "HCM - EU", "rate": "2400", "pct": 80, "trend": "up"}], "parts": [{"display": "Tuyến chính.", "tts": "Tuyến chính."}]},
        {"type": "bar_ranking", "kicker": "Xếp hạng", "headline": "Top cảng", "chart_title": "Sản lượng", "unit": "TEU", "bars": [{"route": "Cái Mép", "rate": "8.4M", "pct": 90, "trend": "up"}], "parts": [{"display": "Cái Mép dẫn đầu.", "tts": "Cái Mép dẫn đầu."}]},
        {"type": "versus", "kicker": "So sánh", "headline": "Hai kịch bản", "left_tag": "A", "left_title": "FOB", "left_items": [{"text": "Chủ động tàu"}], "right_tag": "B", "right_title": "CIF", "right_items": [{"text": "Gọn thủ tục"}], "verdict": "Chọn linh hoạt theo lô hàng", "parts": [{"display": "So sánh hai kịch bản.", "tts": "So sánh hai kịch bản."}]},
        {"type": "timeline", "kicker": "Lộ trình", "headline": "Các mốc", "events": [{"time": "Tuần 1", "title": "Chốt tàu"}, {"time": "Tuần 2", "title": "Thông quan"}], "parts": [{"display": "Lộ trình tuần một tuần hai.", "tts": "Lộ trình tuần một tuần hai."}]},
        {"type": "quote_alert", "kicker": "Cảnh báo", "headline": "Lưu ý", "org": "Hải quan", "alert_level": "KHẨN", "quote": "Kiểm tra kỹ chứng từ xuất xứ.", "speaker": "Chuyên gia", "impact": "Giảm rủi ro chậm thông quan", "parts": [{"display": "Kiểm tra kỹ chứng từ.", "tts": "Kiểm tra kỹ chứng từ."}]},
        {"type": "container_2d_spec", "kicker": "Thông số 2D", "headline": "Container", "highlight": "40'HC", "container_type": "40' HIGH CUBE", "dims": {"length": "12.03m", "height": "2.69m"}, "specs": [{"label": "Thể tích", "value": "76.4 m3", "note": "Tối ưu hàng nhẹ"}], "parts": [{"display": "Thể tích bảy mươi sáu mét khối.", "tts": "Thể tích bảy mươi sáu mét khối."}]},
        {"type": "incoterm_flow_2d", "kicker": "Incoterms 2D", "headline": "Chuyển giao", "highlight": "rủi ro", "incoterm": "CIF 2020", "stages": [{"code": "EXW", "title": "Kho xuất", "owner": "BÁN"}, {"code": "FOB", "title": "Qua lan can", "owner": "MUA"}], "parts": [{"display": "Chuyển giao rủi ro tại cảng xếp.", "tts": "Chuyển giao rủi ro tại cảng xếp."}]},
        {"type": "customs_flow_schema", "kicker": "Phân luồng", "headline": "Quy trình", "highlight": "thông quan", "nodes": [{"code": "LUỒNG XANH", "title": "Miễn kiểm tra", "note": "Thông quan nhanh"}, {"code": "LUỒNG VÀNG", "title": "Kiểm hồ sơ", "note": "Đối chiếu chứng từ"}], "parts": [{"display": "Luồng xanh thông quan nhanh.", "tts": "Luồng xanh thông quan nhanh."}]},
        {"type": "roi_comparison_2d", "kicker": "Hiệu quả ROI", "headline": "Tiết kiệm", "highlight": "22% chi phí", "roi_pct": "-22% CHI PHÍ LOGISTICS", "metrics": [{"label": "Thời gian quay vòng", "before": "7 ngày", "after": "4 ngày", "delta": "-43%"}], "parts": [{"display": "Giảm thời gian quay vòng.", "tts": "Giảm thời gian quay vòng."}]},
        {"type": "hud_field_checklist", "kicker": "Hiện trường", "headline": "Kiểm tra", "highlight": "an toàn", "hud_code": "HUD OPS v3.1", "checks": [{"text": "Kiểm tra kẹp chì niêm phong", "status": "VERIFIED", "note": "Đủ biên bản"}], "parts": [{"display": "Kiểm tra kẹp chì niêm phong.", "tts": "Kiểm tra kẹp chì niêm phong."}]},
        {"type": "stats", "kicker": "Số liệu", "headline": "Chỉ số", "stats": [{"label": "Sản lượng", "value": "803", "unit": "USD/tấn", "delta": "▲ 0,3%", "dir": "up"}], "parts": [{"display": "Tám trăm lẻ ba đô la.", "tts": "Tám trăm lẻ ba đô la."}]},
        {"type": "bullets", "kicker": "Điểm chính", "headline": "Tóm tắt", "bullets": [{"icon": "▸", "text": "Kịp tiến độ xuất hàng"}], "parts": [{"display": "Kịp tiến độ xuất hàng.", "tts": "Kịp tiến độ xuất hàng."}]},
        {"type": "steps", "kicker": "Giải pháp", "headline": "Ba bước", "steps": [{"title": "Đặt chỗ sớm", "note": "Trước hai tuần"}], "parts": [{"display": "Đặt chỗ sớm trước hai tuần.", "tts": "Đặt chỗ sớm trước hai tuần."}]},
        {"type": "cta", "tagline": "Theo dõi NEWWAY Logistics", "note": "Thông tin tham khảo", "parts": [{"display": "Theo dõi ngay.", "tts": "Theo dõi ngay."}]},
    ]
    assert [s["type"] for s in all_slides_sample] == list(vm_render_reel.SLIDE_TYPES)

    themes_list = list(vm_render_reel.THEMES.keys())
    pillars_list = list(vm_render_reel.TEMPLATE_PILLARS.keys())

    # Canonical 1:1 05_TEMPLATES pillar assertions + prefix alias fallbacks + BGM resolution
    expected_pillars = {
        "TPL_01_NEWS_INSIGHT": {"mode": "video_broll", "theme": "market_orange", "bgm": "news_cnn"},
        "TPL_02_FERTILISER_NEWS": {"mode": "video_broll", "theme": "emerald_growth", "bgm": "market_pulse"},
        "TPL_03_LOGISTICS_INSIGHT": {"mode": "video_broll", "theme": "market_orange", "bgm": "news_cnn"},
        "TPL_04_LOGISTICS_KNOWLEDGE_2D": {"mode": "blueprint_2d", "theme": "market_orange", "bgm": "news_cnn"},
        "TPL_05_TRADE_KNOWLEDGE_2D": {"mode": "blueprint_2d", "theme": "macro_gold", "bgm": "news_cnn"},
        "TPL_06_CUSTOMS_LEGAL_2D": {"mode": "blueprint_2d", "theme": "breaking_red", "bgm": "breaking_news"},
        "TPL_07_CASE_STUDY_ROI_2D": {"mode": "blueprint_2d", "theme": "emerald_growth", "bgm": "market_pulse"},
        "TPL_08_FIELD_OPS_CAPABILITY": {"mode": "blueprint_2d", "theme": "market_orange", "bgm": "news_cnn"},
    }
    assert vm_render_reel.TEMPLATE_PILLARS == expected_pillars, vm_render_reel.TEMPLATE_PILLARS

    legacy_aliases = {
        "TPL_04_LEGACY_ALIAS": "TPL_04_LOGISTICS_KNOWLEDGE_2D",
        "TPL_05_INCOTERMS_GUIDE_2D": "TPL_05_TRADE_KNOWLEDGE_2D",
        "TPL_06_LEGACY_ALIAS": "TPL_06_CUSTOMS_LEGAL_2D",
        "TPL_07_ROI_CASE_STUDY_2D": "TPL_07_CASE_STUDY_ROI_2D",
        "TPL_08_FIELD_CUSTOM": "TPL_08_FIELD_OPS_CAPABILITY",
    }
    for alias_id, canonical_id in legacy_aliases.items():
        resolved_id, resolved_meta = vm_render_reel.resolve_template_pillar({"template_id": alias_id})
        assert resolved_id == canonical_id, (alias_id, resolved_id, canonical_id)
        assert resolved_meta == expected_pillars[canonical_id]

    assert vm_render_reel.resolve_bgm_path({"template_id": "TPL_06_CUSTOMS_LEGAL_2D", "title": "Quy định"}, repo_root=REPO_ROOT)[0] == "breaking_news"
    assert vm_render_reel.resolve_bgm_path({"template_id": "TPL_07_CASE_STUDY_ROI_2D", "title": "Hiệu quả"}, repo_root=REPO_ROOT)[0] == "market_pulse"
    for tpl_cnn in ("TPL_04_LOGISTICS_KNOWLEDGE_2D", "TPL_05_TRADE_KNOWLEDGE_2D", "TPL_08_FIELD_OPS_CAPABILITY"):
        assert vm_render_reel.resolve_bgm_path({"template_id": tpl_cnn, "title": "Hướng dẫn"}, repo_root=REPO_ROOT)[0] == "news_cnn"

    for idx, slide in enumerate(all_slides_sample):
        th = themes_list[idx % len(themes_list)]
        tpl = pillars_list[idx % len(pillars_list)]
        spec_one = {
            "schema": "nw-reel-v2",
            "reel_id": f"SYN_{idx}",
            "template_id": tpl,
            "theme": th,
            "source_note": "Nguồn tham khảo NEWWAY",
            "slides": [slide],
        }
        img = vm_render_reel.render_slide_frame(
            spec_one,
            0,
            active_focus_idx=0,
            progress01=(idx + 1) / len(all_slides_sample),
            assets=assets,
            follow_on=(slide["type"] == "cta"),
        )
        assert img.size == (1080, 1920) and img.mode == "RGB"
        assert img.getextrema() != ((0, 0), (0, 0), (0, 0))

    # 2. Monotonic highlight schedule test
    mono_sched = vm_render_reel.compute_slide_schedule(
        all_slides_sample[0],
        {
            "start_s": 0.2,
            "end_s": 4.2,
            "parts": [
                {"start_s": 0.2, "speech_end_s": 1.8, "end_s": 2.1, "display": "Urê tăng và DAP giảm."},
                {"start_s": 2.1, "speech_end_s": 3.7, "end_s": 4.2, "display": "Thị trường giữ nhịp."},
            ],
        },
    )
    assert len(mono_sched) == 2 and mono_sched[1] >= mono_sched[0] + 0.35

    # 3. End-to-End 2-slide 1080x1920 @ 30fps MP4 render + QA Grid + Thumb + qa.py + MAX_USES=1
    broll_1 = work_dir / "e2e_broll_1.mp4"
    broll_2 = work_dir / "e2e_broll_2.mp4"
    _make_synthetic_broll(broll_1, "0x0a2e4a", duration_s=3.2)
    _make_synthetic_broll(broll_2, "0x0c3b2e", duration_s=3.2)

    reg_path = work_dir / "E2E_MEDIA_REGISTRY.json"
    reg_path.write_text(json.dumps(broll_registry.create_empty_registry()), encoding="utf-8")

    e2e_spec = {
        "schema": "nw-reel-v2",
        "reel_id": "VM_E2E_01",
        "template_id": "TPL_02_FERTILISER_NEWS",
        "bgm_mood": "market_pulse",
        "source_note": "Nguồn kiểm thử nội bộ NEWWAY · Giá tham khảo",
        "slides": [
            {
                "type": "price_table",
                "bg": "bulk_deck_bags",
                "bg_video": str(broll_1),
                "kicker": "Hải Phòng",
                "headline": "Urê",
                "highlight": "ổn định",
                "table_title": "Kho trung chuyển",
                "unit": "đồng / bao",
                "rows": [
                    {"name": "Urê Cà Mau", "brand": "Cà Mau", "price": "620K", "trend": "flat", "thumb_url": str(thumb_png)},
                    {"name": "Urê Phú Mỹ", "brand": "Phú Mỹ", "price": "610K", "trend": "flat", "thumb_url": str(thumb_png)},
                ],
                "parts": [
                    {"display": "Tại Hải Phòng, Urê Cà Mau sáu trăm hai mươi ngàn.", "tts": "Tại Hải Phòng, U rê Cà Mau sáu trăm hai mươi ngàn."},
                    {"display": "Urê Phú Mỹ đi ngang tuần này.", "tts": "U rê Phú Mỹ đi ngang tuần này."},
                ],
            },
            {
                "type": "cta",
                "bg": "port_cranes_sunset",
                "bg_video": str(broll_2),
                "tagline": "Vận tải đa phương thức NEWWAY Logistics",
                "note": "Giá mang tính tham khảo",
                "parts": [
                    {"display": "Theo dõi New Way Logistics!", "tts": "Theo dõi New Way Logistics ngay hôm nay!"},
                ],
            },
        ],
    }

    class E2EFakeVieneu:
        sample_rate = 48000

        def __init__(self, precision: str = "int8", **kw: Any) -> None:
            self.precision = precision

        def infer(self, text: str, ref_audio: str = "", denoise: bool = True) -> np.ndarray:
            return _make_speech_like_wave(len(text), duration_s=1.4, sr=48000)

    voice_wav = work_dir / "e2e_voice.wav"
    timings_json = work_dir / "e2e_timings.json"
    vieneu_tts_worker.synthesize_spec_to_master(
        e2e_spec,
        out_wav=voice_wav,
        out_timings=timings_json,
        tmp_dir=work_dir / "tts_tmp",
        cache_dir=work_dir / "tts_cache",
        vieneu_cls=E2EFakeVieneu,
        repo_root=REPO_ROOT,
    )
    timings = json.loads(timings_json.read_text(encoding="utf-8"))

    out_dir = work_dir / "e2e_out"
    manifest = vm_render_reel.render_reel_vm(
        e2e_spec,
        timings,
        voice_wav,
        out_dir,
        registry_path=reg_path,
        tmp_dir=work_dir / "render_tmp",
        repo_root=REPO_ROOT,
    )
    assert manifest["browser_engine"] == "none"
    assert manifest["qa"]["pass"] is True, manifest["qa"]
    assert manifest["peak_rss_mib"] < 400.0, f"Peak RSS too high: {manifest['peak_rss_mib']}"

    mp4_p = Path(manifest["artifacts"]["mp4"]["path"])
    grid_p = Path(manifest["artifacts"]["qa_grid"]["path"])
    thumb_p = Path(manifest["artifacts"]["thumb"]["path"])
    assert mp4_p.is_file() and mp4_p.stat().st_size > 10000
    assert Image.open(grid_p).size == (1080, 1920)
    assert Image.open(thumb_p).size == (1080, 1920)
    assert len(manifest["media_lifecycle_rows"]) == 2

    # Second render reusing exact same B-roll MUST fail closed!
    try:
        vm_render_reel.render_reel_vm(
            e2e_spec,
            timings,
            voice_wav,
            work_dir / "e2e_out_2",
            registry_path=reg_path,
            tmp_dir=work_dir / "render_tmp",
            repo_root=REPO_ROOT,
        )
        raise AssertionError("Expected MAX_USES=1 RegistryConflictError on B-roll reuse")
    except broll_registry.RegistryConflictError:
        pass

    print(
        f"PASS test_vm_render_reel_all_pillars_and_e2e: dur={manifest['duration_s']}s "
        f"rss={manifest['peak_rss_mib']}MiB render={manifest['render_sec']}s"
    )


def _assert_bridge_v3_manifest_schema(manifest: dict[str, Any]) -> None:
    expected_keys = set(instabox_render_reel.BRIDGE_V3_MANIFEST_KEYS)
    assert set(manifest.keys()) == expected_keys, (
        f"Manifest keys mismatch: missing={expected_keys - set(manifest.keys())} "
        f"extra={set(manifest.keys()) - expected_keys}"
    )
    assert manifest["pipeline_id"] == "PIPE_NEWWAY_01_CONTENT_MEDIA"
    assert manifest["exec_mode"] == "ENGINE"
    assert manifest["render_backend"] == "INSTABOX"
    assert manifest["managed_by_core"] is False
    assert manifest["tts_engine"] == "VieNeu-TTS v3 Turbo"
    assert manifest["status"] in {"DONE", "FAIL"}
    assert isinstance(manifest["qa_pass"], bool)
    assert manifest["qa_verdict"] in {"PASS", "REWORK"}
    assert isinstance(manifest["duration_s"], (int, float))
    assert manifest["audio_lufs"] is None or isinstance(manifest["audio_lufs"], (int, float))
    assert isinstance(manifest["peak_rss_mib"], (int, float))
    assert isinstance(manifest["media_used"], list)
    assert manifest["product_mp4_id"] == ""
    assert manifest["product_mp4_url"] == ""
    assert isinstance(manifest["files"], list)
    assert isinstance(manifest["summary"], str) and len(manifest["summary"]) > 0
    assert str(manifest["time_gmt7"]).endswith("+07:00")


def test_instabox_cli_and_helpers(work_dir: Path) -> None:
    prev_tmp = os.environ.pop("TMPDIR", None)
    try:
        parser_default = instabox_render_reel.build_arg_parser()
        args_def = parser_default.parse_args(
            [
                "--spec",
                "in.json",
                "--task-id",
                "INSTABOX_RENDER_20261205_01",
                "--outdir",
                "out",
                "--registry",
                "reg.json",
            ]
        )
        assert args_def.renderer == "hyperframes"
        assert args_def.precision == "int8"
        assert args_def.voice == "vi_male_nhat_phong"
        assert args_def.tmp_dir == "/data/tmp"
        assert args_def.cache_dir == "/data/cache"
        assert args_def.skip_registry_commit is False

        os.environ["TMPDIR"] = str(work_dir / "env_tmp")
        args_env = instabox_render_reel.build_arg_parser().parse_args(
            [
                "--spec",
                "in.json",
                "--task-id",
                "INSTABOX_RENDER_20261205_01",
                "--outdir",
                "out",
                "--registry",
                "reg.json",
                "--skip-registry-commit",
            ]
        )
        assert args_env.tmp_dir == str(work_dir / "env_tmp")
        assert args_env.skip_registry_commit is True
    finally:
        if prev_tmp is not None:
            os.environ["TMPDIR"] = prev_tmp
        else:
            os.environ.pop("TMPDIR", None)

    assert instabox_render_reel.derive_source_task_id("INSTABOX_RENDER_20261205_01", explicit="CUSTOM_SRC") == "CUSTOM_SRC"
    assert (
        instabox_render_reel.derive_source_task_id(
            "INSTABOX_RENDER_20261205_01", spec={"source_task_id": "REELSCRIPT_META_01"}
        )
        == "REELSCRIPT_META_01"
    )
    assert instabox_render_reel.derive_source_task_id("INSTABOX_RENDER_20261205_01") == "REELSCRIPT_20261205_01"
    assert (
        instabox_render_reel.derive_source_task_id("INSTABOX_RENDER_REELSCRIPT_20261205_01")
        == "REELSCRIPT_20261205_01"
    )
    assert instabox_render_reel.derive_source_task_id("OTHER_TASK", spec={"reel_id": "REELSCRIPT_FALLBACK"}) == "REELSCRIPT_FALLBACK"

    # Verify wrapped JSON envelope + _tpl_gz_b64 unwrapping
    rich_slides = [{"type": "hero", "kicker": "Tin", "headline": "Thị trường", "parts": [{"display": "A", "tts": "A"}]}]
    fake_html = "<script>window.__RICH_SPEC = " + json.dumps({"slides": rich_slides}) + ";</script>"
    tpl_gz_b64 = base64.b64encode(gzip.compress(fake_html.encode("utf-8"))).decode("ascii")
    wrapped_path = work_dir / "wrapped_spec.json"
    wrapped_path.write_text(
        json.dumps(
            {
                "source_task_id": "REELSCRIPT_WRAPPED_01",
                "spec": {
                    "schema": "nw-reel-v2",
                    "reel_id": "REELSCRIPT_WRAPPED_01",
                    "title": "Test",
                    "slides": [{"type": "hero", "parts": [{"display": "Old", "tts": "Old"}]}],
                    "_tpl_gz_b64": tpl_gz_b64,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    unwrapped, wmeta = instabox_render_reel.load_and_unwrap_spec(wrapped_path)
    assert wmeta["source_task_id"] == "REELSCRIPT_WRAPPED_01"
    assert unwrapped["slides"][0]["headline"] == "Thị trường"

    # Verify detect_chrome_path honors CHROME_PATH
    fake_chrome = work_dir / "fake_chromium"
    fake_chrome.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_chrome.chmod(0o755)
    prev_chrome = os.environ.get("CHROME_PATH")
    os.environ["CHROME_PATH"] = str(fake_chrome)
    try:
        assert instabox_render_reel.detect_chrome_path() == str(fake_chrome)
    finally:
        if prev_chrome is None:
            os.environ.pop("CHROME_PATH", None)
        else:
            os.environ["CHROME_PATH"] = prev_chrome

    print("PASS test_instabox_cli_and_helpers")


def test_instabox_hyperframes_and_fail_closed(work_dir: Path) -> None:
    srv_dir = work_dir / "http_broll"
    srv_dir.mkdir(parents=True, exist_ok=True)
    for idx, col in enumerate(("0x0a2e4a", "0x0c3b2e", "0x3b1d0a", "0x241744"), 1):
        _make_synthetic_broll(srv_dir / f"clip_{idx}.mp4", col, duration_s=3.5)

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(srv_dir)))
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    port = server.server_address[1]

    try:
        p1 = (
            "Tại Hải Phòng, giá U rê tại kho trung chuyển tăng hai phảy bảy phần trăm trong tuần mới "
            "nhờ nhu cầu chuẩn bị vụ Đông Xuân ở nhiều tỉnh thành tăng sớm hơn dự kiến."
        )
        p2 = (
            "Sản lượng vận chuyển công ten nơ qua cụm cảng Lạch Huyện đạt mười hai ngàn tiu, "
            "tăng trưởng ổn định và giữ nhịp giao nhận thông suốt so với tuần trước."
        )
        p3 = (
            "Tại khu vực Đồng bằng sông Cửu Long, nguồn cung Đê A Pê nhập khẩu giữ nhịp ổn định "
            "với nhiều lô hàng cập bến an toàn và phân bổ đều về các tổng kho lớn."
        )
        p4 = (
            "Doanh nghiệp phân phối chủ động điều phối sà lan kết hợp đầu kéo phủ bạt nhằm tiết kiệm "
            "từ hai mươi đến ba mươi phần trăm chi phí lưu kho và giảm rủi ro ẩm mốc."
        )
        p5 = (
            "Theo dõi kênh New Way Logistics ngay hôm nay để cập nhật bản tin giá phân bón, "
            "cước vận tải biển và diễn biến thị trường hàng hải mới nhất vào mỗi tuần."
        )

        spec_hf = {
            "schema": "nw-reel-v2",
            "reel_id": "REELSCRIPT_HF_01",
            "template_id": "TPL_02_FERTILISER_NEWS",
            "title": "Bản tin giá phân bón Hải Phòng tuần mới",
            "bgm_mood": "market_pulse",
            "source_note": "Nguồn kiểm thử nội bộ NEWWAY",
            "sources": [
                {"name": "N1", "url": "https://example.com/1"},
                {"name": "N2", "url": "https://example.com/2"},
                {"name": "N3", "url": "https://example.com/3"},
            ],
            "slides": [
                {
                    "type": "hero",
                    "bg": "port_aerial",
                    "bg_video": f"http://127.0.0.1:{port}/clip_1.mp4",
                    "kicker": "Hải Phòng · Lạch Huyện",
                    "headline": "Giá Urê tuần mới",
                    "highlight": "tăng nhẹ hai phảy bảy phần trăm",
                    "chips": [{"name": "Urê", "trend": "up"}],
                    "parts": [
                        {"display": "Tại Hải Phòng, giá Urê tăng 2,7% trong tuần mới.", "tts": p1},
                        {"display": "Sản lượng Lạch Huyện đạt 12.000 TEU.", "tts": p2},
                    ],
                },
                {
                    "type": "bullets",
                    "bg": "fertilizer_granules",
                    "bg_video": f"http://127.0.0.1:{port}/clip_2.mp4",
                    "kicker": "Thị trường ĐBSCL",
                    "headline": "Nguồn cung DAP",
                    "highlight": "ổn định",
                    "bullets": [{"icon": "▸", "text": "Hàng về kho kịp tiến độ vụ Đông Xuân"}],
                    "parts": [
                        {"display": "Tại ĐBSCL, nguồn cung DAP nhập khẩu ổn định.", "tts": p3},
                    ],
                },
                {
                    "type": "steps",
                    "bg": "barge_tug",
                    "bg_video": f"http://127.0.0.1:{port}/clip_3.mp4",
                    "kicker": "Giải pháp",
                    "headline": "Tối ưu chuỗi cung ứng",
                    "highlight": "NEWWAY",
                    "steps": [{"title": "Sà lan + đầu kéo phủ bạt", "note": "Chống ẩm"}],
                    "parts": [
                        {"display": "Điều phối sà lan kết hợp đầu kéo tiết kiệm chi phí.", "tts": p4},
                    ],
                },
                {
                    "type": "cta",
                    "bg": "port_cranes_sunset",
                    "bg_video": f"http://127.0.0.1:{port}/clip_4.mp4",
                    "tagline": "Theo dõi NEWWAY Logistics",
                    "parts": [
                        {"display": "Theo dõi New Way Logistics mỗi tuần.", "tts": p5},
                    ],
                },
            ],
        }
        spec_path = work_dir / "REELSCRIPT_HF_01__reel.json"
        spec_path.write_text(json.dumps(spec_hf, ensure_ascii=False), encoding="utf-8")

        reg_path = work_dir / "HF_MEDIA_REGISTRY.json"
        reg_path.write_text(json.dumps(broll_registry.create_empty_registry()), encoding="utf-8")

        tts_calls: list[dict[str, Any]] = []

        class MockVieneu:
            sample_rate = 24000

            def __init__(self, precision: str = "int8", **kw: Any) -> None:
                self.precision = precision

            def infer(self, text: str, ref_audio: str = "", denoise: bool = True) -> np.ndarray:
                tts_calls.append({"text": text, "ref_audio": ref_audio, "denoise": denoise, "precision": self.precision})
                return _make_speech_like_wave(len(tts_calls), duration_s=1.35, sr=24000)

        hf_tmp = work_dir / "hf_tmp"
        hf_cache = work_dir / "hf_cache"
        hf_out = work_dir / "hf_out"
        hf_invocations: list[dict[str, Any]] = []

        def make_mock_hf_runner(expected_tmp: Path):
            def mock_hf_runner(cmd: list[str], env: dict[str, str]) -> None:
                proj_dir = Path(cmd[2])
                out_idx = cmd.index("-o") + 1
                out_silent = Path(cmd[out_idx])
                end_idx = cmd.index("--end") + 1
                end_dur = float(cmd[end_idx])
                assert cmd[1] == "render"
                assert "--fps" in cmd and cmd[cmd.index("--fps") + 1] == "30"
                assert "--quality" in cmd and cmd[cmd.index("--quality") + 1] == "looks"
                assert "--resolution" in cmd and cmd[cmd.index("--resolution") + 1] == "portrait"
                assert "--workers" in cmd and cmd[cmd.index("--workers") + 1] == "auto"
                assert env.get("DO_NOT_TRACK") == "1"
                assert Path(env["TMPDIR"]).resolve().is_relative_to(expected_tmp.resolve())
                assert (proj_dir / "reel-data.js").is_file()
                assert (proj_dir / "bgm_config.json").is_file()
                html_txt = (proj_dir / "index.html").read_text(encoding="utf-8")
                assert 'data-prebaked="1"' in html_txt
                assert "assets/bg/vid_00.mp4" in html_txt
                hf_invocations.append({"cmd": cmd, "end_dur": end_dur})
                subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        f"testsrc2=s=1080x1920:r=30:d={end_dur:.3f}",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "ultrafast",
                        "-pix_fmt",
                        "yuv420p",
                        str(out_silent),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )

            return mock_hf_runner

        m_ok = instabox_render_reel.run_instabox_render(
            spec_path,
            "INSTABOX_RENDER_HF_01",
            hf_out,
            reg_path,
            renderer="hyperframes",
            tmp_dir=hf_tmp,
            cache_dir=hf_cache,
            vieneu_cls=MockVieneu,
            hyperframes_runner=make_mock_hf_runner(hf_tmp),
            repo_root=REPO_ROOT,
        )
        _assert_bridge_v3_manifest_schema(m_ok)
        assert m_ok["status"] == "DONE" and m_ok["qa_pass"] is True and m_ok["qa_verdict"] == "PASS"
        assert m_ok["source_task_id"] == "REELSCRIPT_HF_01"
        assert m_ok["renderer"] == "hyperframes"
        assert m_ok["template_id"] == "TPL_02_FERTILISER_NEWS"
        assert len(m_ok["media_used"]) == 4
        assert len(tts_calls) == 5
        assert all(c["denoise"] is True and c["ref_audio"].endswith("vi_male_nhat_phong_24kHz.wav") for c in tts_calls)
        assert len(hf_invocations) == 1
        assert (hf_out / "INSTABOX_RENDER_HF_01__video.mp4").is_file()
        assert Image.open(hf_out / "INSTABOX_RENDER_HF_01__qa_grid.png").size == (1080, 1920)
        assert Image.open(hf_out / "INSTABOX_RENDER_HF_01__thumb.jpg").size == (1080, 1920)
        assert json.loads((hf_out / "INSTABOX_RENDER_HF_01__qa.json").read_text(encoding="utf-8"))["pass"] is True
        assert (hf_out / "INSTABOX_RENDER_HF_01__report.md").is_file()
        assert json.loads((hf_out / "INSTABOX_RENDER_HF_01.json").read_text(encoding="utf-8"))["status"] == "DONE"
        assert len(broll_registry.load_registry(reg_path)["used_media"]) == 4
        assert list(hf_tmp.iterdir()) == [], f"Leftover temp files in {hf_tmp}: {list(hf_tmp.iterdir())}"

        # 2. Fail-closed MAX_USES=1 check on second render with identical B-roll
        fail_tmp = work_dir / "fail_tmp"
        fail_out = work_dir / "fail_out"
        m_fail = instabox_render_reel.run_instabox_render(
            spec_path,
            "INSTABOX_RENDER_HF_02",
            fail_out,
            reg_path,
            renderer="hyperframes",
            tmp_dir=fail_tmp,
            cache_dir=hf_cache,
            vieneu_cls=MockVieneu,
            hyperframes_runner=make_mock_hf_runner(fail_tmp),
            repo_root=REPO_ROOT,
        )
        _assert_bridge_v3_manifest_schema(m_fail)
        assert m_fail["status"] == "FAIL" and m_fail["qa_pass"] is False and m_fail["qa_verdict"] == "REWORK"
        assert "MAX_USES_VIOLATION" in m_fail["summary"]
        assert not (fail_out / "INSTABOX_RENDER_HF_02__video.mp4").exists()
        assert len(broll_registry.load_registry(reg_path)["used_media"]) == 4
        assert list(fail_tmp.iterdir()) == []

        # 3. --skip-registry-commit leaves a fresh registry empty
        skip_reg = work_dir / "SKIP_REG.json"
        skip_reg.write_text(json.dumps(broll_registry.create_empty_registry()), encoding="utf-8")
        skip_tmp = work_dir / "skip_tmp"
        skip_out = work_dir / "skip_out"
        m_skip = instabox_render_reel.run_instabox_render(
            spec_path,
            "INSTABOX_RENDER_HF_SKIP",
            skip_out,
            skip_reg,
            renderer="hyperframes",
            tmp_dir=skip_tmp,
            cache_dir=hf_cache,
            skip_registry_commit=True,
            vieneu_cls=MockVieneu,
            hyperframes_runner=make_mock_hf_runner(skip_tmp),
            repo_root=REPO_ROOT,
        )
        assert m_skip["status"] == "DONE" and m_skip["qa_pass"] is True
        assert len(broll_registry.load_registry(skip_reg)["used_media"]) == 0
        assert list(skip_tmp.iterdir()) == []

        # 4. Mid-render error cleanup verification
        err_tmp = work_dir / "err_tmp"
        err_out = work_dir / "err_out"

        def boom_runner(cmd: list[str], env: dict[str, str]) -> None:
            raise RuntimeError("Simulated HyperFrames crash")

        m_err = instabox_render_reel.run_instabox_render(
            spec_path,
            "INSTABOX_RENDER_HF_ERR",
            err_out,
            skip_reg,
            renderer="hyperframes",
            tmp_dir=err_tmp,
            cache_dir=hf_cache,
            vieneu_cls=MockVieneu,
            hyperframes_runner=boom_runner,
            repo_root=REPO_ROOT,
        )
        _assert_bridge_v3_manifest_schema(m_err)
        assert m_err["status"] == "FAIL" and m_err["qa_verdict"] == "REWORK"
        assert "Simulated HyperFrames crash" in m_err["summary"]
        assert len(broll_registry.load_registry(skip_reg)["used_media"]) == 0
        assert list(err_tmp.iterdir()) == []
        print(f"PASS test_instabox_hyperframes_and_fail_closed: dur={m_ok['duration_s']}s")
    finally:
        server.shutdown()
        server.server_close()


def test_instabox_pillow_e2e_and_cli(work_dir: Path) -> None:
    p1 = (
        "Trong vận tải công ten nơ đường biển, việc chọn đúng loại vỏ bốn mươi phít cao giúp doanh nghiệp "
        "tối ưu thể tích chất xếp hàng nhẹ xuất khẩu và giảm chi phí đóng hàng trên mỗi chuyến tàu."
    )
    p2 = (
        "Chiều dài lọt lòng đạt mười hai phảy không ba mét, chiều cao đạt hai phảy sáu chín mét "
        "với sức chứa thực tế hơn bảy mươi sáu mét khối, rất phù hợp cho hàng bao bì và nông sản khô."
    )
    p3 = (
        "Doanh nghiệp nên kiểm tra kỹ sàn gỗ, gioăng cửa kín nước và tem kiểm định an toàn "
        "trước khi tiến hành đóng hàng tại kho trung chuyển để tránh phát sinh hư hỏng dọc đường."
    )
    p4 = (
        "Liên hệ ngay đội ngũ chuyên gia New Way Logistics để được tư vấn phương án vận chuyển đa phương thức "
        "an toàn, đúng tiến độ và tối ưu chi phí nhất cho từng lô hàng xuất nhập khẩu."
    )

    wrapped_spec = {
        "source_task_id": "REELSCRIPT_SRC_99",
        "spec": {
            "schema": "nw-reel-v2",
            "reel_id": "REELSCRIPT_SRC_99",
            "template_id": "TPL_04_LOGISTICS_KNOWLEDGE_2D",
            "title": "Thông số kỹ thuật Container bốn mươi phít cao",
            "bgm_mood": "news_cnn",
            "source_note": "Nguồn: ISO 668 · ISO 1496-2 · Sổ tay Container Lạnh",
            "sources": [
                {"name": "S1", "url": "https://example.com/a"},
                {"name": "S2", "url": "https://example.com/b"},
            ],
            "slides": [
                {
                    "type": "hero",
                    "bg": "container_terminal",
                    "kicker": "Kiến thức 2D",
                    "headline": "Container 40HC",
                    "highlight": "tối ưu thể tích",
                    "chips": [{"name": "40'HC", "trend": "flat"}],
                    "parts": [{"display": "Chọn đúng vỏ container 40HC cho hàng nhẹ.", "tts": p1}],
                },
                {
                    "type": "container_2d_spec",
                    "bg": "port_aerial",
                    "kicker": "Thông số kỹ thuật",
                    "headline": "Kích thước 40HC",
                    "highlight": "76,4 m3",
                    "container_type": "40' HIGH CUBE",
                    "dims": {"length": "12.03m", "height": "2.69m"},
                    "specs": [{"label": "Thể tích", "value": "76.4 m3", "note": "Tối ưu hàng nhẹ"}],
                    "parts": [{"display": "Chiều dài 12,03m, cao 2,69m, thể tích 76,4 m3.", "tts": p2}],
                },
                {
                    "type": "bullets",
                    "bg": "trucks_highway",
                    "kicker": "Kiểm tra vỏ",
                    "headline": "Ba điểm cần kiểm",
                    "highlight": "trước khi đóng hàng",
                    "bullets": [{"icon": "▸", "text": "Sàn gỗ, gioăng cửa, tem kiểm định"}],
                    "parts": [{"display": "Kiểm tra sàn gỗ, gioăng cửa và tem kiểm định.", "tts": p3}],
                },
                {
                    "type": "cta",
                    "bg": "port_cranes_sunset",
                    "tagline": "NEWWAY Logistics — Vận tải đa phương thức",
                    "parts": [{"display": "Liên hệ New Way Logistics ngay hôm nay.", "tts": p4}],
                },
            ],
        },
    }
    spec_path = work_dir / "pillow_wrapped_reel.json"
    spec_path.write_text(json.dumps(wrapped_spec, ensure_ascii=False), encoding="utf-8")

    reg_path = work_dir / "PILLOW_MEDIA_REGISTRY.json"
    reg_path.write_text(json.dumps(broll_registry.create_empty_registry()), encoding="utf-8")

    class FastFakeVieneu:
        sample_rate = 48000

        def __init__(self, precision: str = "fp32", **kw: Any) -> None:
            self.precision = precision

        def infer(self, text: str, ref_audio: str = "", denoise: bool = True) -> np.ndarray:
            return _make_speech_like_wave(len(text), duration_s=1.2, sr=48000)

    pillow_tmp = work_dir / "pillow_tmp"
    pillow_cache = work_dir / "pillow_cache"
    pillow_out = work_dir / "pillow_out"
    m = instabox_render_reel.run_instabox_render(
        spec_path,
        "INSTABOX_RENDER_PLW_01",
        pillow_out,
        reg_path,
        renderer="pillow",
        precision="fp32",
        tmp_dir=pillow_tmp,
        cache_dir=pillow_cache,
        vieneu_cls=FastFakeVieneu,
        repo_root=REPO_ROOT,
    )
    _assert_bridge_v3_manifest_schema(m)
    assert m["status"] == "DONE" and m["qa_pass"] is True and m["qa_verdict"] == "PASS"
    assert m["source_task_id"] == "REELSCRIPT_SRC_99"
    assert m["renderer"] == "pillow"
    assert m["template_id"] == "TPL_04_LOGISTICS_KNOWLEDGE_2D"

    expected_out_names = {
        "INSTABOX_RENDER_PLW_01__video.mp4",
        "INSTABOX_RENDER_PLW_01__qa_grid.png",
        "INSTABOX_RENDER_PLW_01__thumb.jpg",
        "INSTABOX_RENDER_PLW_01__qa.json",
        "INSTABOX_RENDER_PLW_01__report.md",
        "INSTABOX_RENDER_PLW_01.json",
    }
    actual_out_names = {p.name for p in pillow_out.iterdir()}
    assert actual_out_names == expected_out_names, actual_out_names
    assert Image.open(pillow_out / "INSTABOX_RENDER_PLW_01__qa_grid.png").size == (1080, 1920)
    assert Image.open(pillow_out / "INSTABOX_RENDER_PLW_01__thumb.jpg").size == (1080, 1920)
    assert list(pillow_tmp.iterdir()) == []

    # Subprocess CLI verification: missing registry must fail closed (exit 1), write FAIL manifest, and clean tmp
    cli_tmp = work_dir / "cli_tmp"
    cli_out = work_dir / "cli_out"
    cli_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "instabox_render_reel.py"),
            "--spec",
            str(spec_path),
            "--task-id",
            "INSTABOX_RENDER_CLI_FAIL",
            "--outdir",
            str(cli_out),
            "--registry",
            str(work_dir / "DOES_NOT_EXIST_REG.json"),
            "--renderer",
            "pillow",
            "--tmp-dir",
            str(cli_tmp),
            "--cache-dir",
            str(pillow_cache),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert cli_proc.returncode == 1
    cli_manifest = json.loads((cli_out / "INSTABOX_RENDER_CLI_FAIL.json").read_text(encoding="utf-8"))
    _assert_bridge_v3_manifest_schema(cli_manifest)
    assert cli_manifest["status"] == "FAIL" and cli_manifest["qa_verdict"] == "REWORK"
    assert cli_manifest["source_task_id"] == "REELSCRIPT_SRC_99"
    assert list(cli_tmp.iterdir()) == []
    print(f"PASS test_instabox_pillow_e2e_and_cli: dur={m['duration_s']}s rss={m['peak_rss_mib']}MiB")


def test_format_usd_display_and_compact_labels() -> None:
    assert reel_v2.format_usd_display is vm_render_reel.format_usd_display
    assert reel_v2.compact_display_label is vm_render_reel.compact_display_label

    usd_cases = [
        ("2.480 USD", "$2,480"),
        ("2,150 USD", "$2,150"),
        ("420 USD", "$420"),
        ("$2.480", "$2,480"),
        ("$2,480", "$2,480"),
        ("2.480,50 USD", "$2,480.50"),
        ("2,480.50 USD", "$2,480.50"),
        ("$2.480 USD", "$2,480"),
        ("2.100–2.480 USD", "$2,100–$2,480"),
        ("giữ ở 420 USD.", "giữ ở $420."),
        ("quanh 2.480 USD mỗi container.", "quanh $2,480 mỗi container."),
    ]
    for raw, expected in usd_cases:
        got = reel_v2.format_usd_display(raw)
        assert got == expected, f"{raw!r} -> {got!r} != {expected!r}"

    unchanged_cases = [
        "2,4 triệu",
        "-18,5% chi phí",
        "+2,7%",
        "2,3 ngày",
        "Cước tham chiếu (USD / 40ft)",
        "USD / container",
        "1,5 triệu USD",
        "620–640K",
    ]
    for val in unchanged_cases:
        assert reel_v2.format_usd_display(val) == val, val

    assert reel_v2.compact_display_label("TP. Hồ Chí Minh → Trung Quốc") == "TP. HCM → Trung Quốc"
    assert reel_v2.compact_display_label("Thành phố Hồ Chí Minh -> Bờ Tây Mỹ") == "TP. HCM → Bờ Tây Mỹ"

    tts_line_1 = (
        "Tại Hải Phòng, giá cước giữ ở bốn trăm hai mươi đô la Mỹ một công ten nơ "
        "và duy trì quanh hai ngàn bốn trăm tám mươi đô la Mỹ mỗi chuyến biển dài."
    )
    tts_line_2 = (
        "Từ Thành phố Hồ Chí Minh đi Trung Quốc giữ mức ổn định "
        "theo báo cáo thị trường vận tải biển quốc tế tuần này."
    )
    spec_in = {
        "schema": "nw-reel-v2",
        "reel_id": "USD_NORM_01",
        "slides": [
            {
                "type": "bullets",
                "kicker": "Biến động",
                "headline": "Ba yếu tố",
                "highlight": "dẫn dắt giá cước",
                "badge": {"label": "Mức tham chiếu", "value": "2.480 USD"},
                "bullets": [{"icon": "▸", "text": "Giá neo quanh 2.480 USD mỗi chuyến", "note": "Giữ ở 420 USD."}],
                "parts": [{"display": "Mức giá giữ ở 420 USD.", "tts": tts_line_1}],
            },
            {
                "type": "freight_chart",
                "kicker": "So sánh",
                "headline": "So sánh cước",
                "highlight": "các tuyến chủ lực",
                "chart_title": "Cước tham chiếu (USD / 40ft)",
                "unit": "USD / container",
                "bars": [
                    {"route": "TP. Hồ Chí Minh → Trung Quốc", "note": "Tuyến nội Á ngắn", "rate": "420 USD", "pct": 30, "trend": "flat", "label": "Đi ngang"},
                    {"route": "Hải Phòng → Bờ Tây Mỹ", "note": "Xuyên Thái Bình Dương", "rate": "2.480 USD", "pct": 92, "trend": "up", "label": "+2,7%"},
                ],
                "parts": [{"display": "Cước giữ quanh 2.480 USD mỗi container.", "tts": tts_line_2}],
            },
            {
                "type": "price_table",
                "kicker": "Bảng giá",
                "headline": "Điểm nhấn",
                "highlight": "sản lượng cảng biển",
                "table_title": "Tuyến tham chiếu",
                "unit": "USD / container",
                "rows": [
                    {"name": "TP. Hồ Chí Minh → Cảng đích", "note": "Tuyến biển dài", "price": "$2.480", "trend": "flat", "label": "Đi ngang"},
                ],
                "parts": [{"display": "Giá ổn định ở 2,150 USD.", "tts": tts_line_2}],
            },
        ],
    }
    timings_in = {
        "fps": 30,
        "total_s": 10.0,
        "slides": [
            {"start_s": 0.0, "end_s": 3.5, "parts": [{"start_s": 0.2, "speech_end_s": 2.5, "end_s": 3.5, "display": "Mức giá giữ ở 420 USD."}]},
            {"start_s": 3.5, "end_s": 7.0, "parts": [{"start_s": 3.7, "speech_end_s": 6.0, "end_s": 7.0, "display": "Cước giữ quanh 2.480 USD mỗi container."}]},
            {"start_s": 7.0, "end_s": 10.0, "parts": [{"start_s": 7.2, "speech_end_s": 8.6, "end_s": 10.0, "display": "Giá ổn định ở 2,150 USD."}]},
        ],
    }
    spec_out, tm_out = reel_v2.normalize_spec_display(spec_in, timings_in)
    assert spec_out["slides"][0]["badge"]["value"] == "$2,480"
    assert spec_out["slides"][0]["parts"][0]["display"] == "Mức giá giữ ở $420."
    assert spec_out["slides"][0]["parts"][0]["tts"] == tts_line_1
    assert spec_out["slides"][1]["chart_title"] == "Cước tham chiếu (USD / 40ft)"
    assert spec_out["slides"][1]["unit"] == "USD / container"
    assert spec_out["slides"][1]["bars"][0]["route"] == "TP. HCM → Trung Quốc"
    assert spec_out["slides"][1]["bars"][0]["rate"] == "$420"
    assert spec_out["slides"][1]["bars"][1]["rate"] == "$2,480"
    assert spec_out["slides"][1]["parts"][0]["display"] == "Cước giữ quanh $2,480 mỗi container."
    assert spec_out["slides"][1]["parts"][0]["tts"] == tts_line_2
    assert spec_out["slides"][2]["rows"][0]["name"] == "TP. HCM → Cảng đích"
    assert spec_out["slides"][2]["rows"][0]["price"] == "$2,480"
    assert tm_out is not None
    assert tm_out["slides"][0]["parts"][0]["display"] == "Mức giá giữ ở $420."
    assert tm_out["slides"][1]["parts"][0]["display"] == "Cước giữ quanh $2,480 mỗi container."
    assert tm_out["slides"][2]["parts"][0]["display"] == "Giá ổn định ở $2,150."
    assert vn_tts_guard.audit_spec(spec_out, require_geo=False)["pass"] is True
    print("PASS test_format_usd_display_and_compact_labels")


def test_hyperframes_html_usd_and_typography(work_dir: Path) -> None:
    tts_ok = (
        "Tại Hải Phòng, giá cước giữ ở bốn trăm hai mươi đô la Mỹ mỗi chuyến "
        "và cước xuyên Thái Bình Dương duy trì quanh hai ngàn bốn trăm tám mươi đô la Mỹ."
    )
    spec_hf = {
        "schema": "nw-reel-v2",
        "reel_id": "HF_TYPO_TEST_01",
        "template_id": "TPL_03_LOGISTICS_INSIGHT",
        "title": "So sánh cước vận tải biển quốc tế",
        "source_note": "Nguồn kiểm thử NEWWAY · Giá tham khảo",
        "slides": [
            {
                "type": "bullets",
                "bg": "container_terminal",
                "kicker": "Thị trường",
                "headline": "Ba yếu tố",
                "highlight": "dẫn dắt giá cước",
                "badge": {"label": "Cước tham chiếu", "value": "2.480 USD"},
                "bullets": [{"icon": "▸", "text": "Mức cước giữ ở 420 USD trên tuyến ngắn", "note": "Giảm -18,5% chi phí"}],
                "parts": [{"display": "Giá tuyến ngắn giữ ở 420 USD.", "tts": tts_ok}],
            },
            {
                "type": "freight_chart",
                "bg": "port_aerial",
                "kicker": "Bảng so sánh",
                "headline": "So sánh cước",
                "highlight": "các tuyến chủ lực",
                "chart_title": "Cước tham chiếu (USD / 40ft)",
                "unit": "USD / container",
                "bars": [
                    {"route": "Cái Mép → Los Angeles", "note": "Xuyên Thái Bình Dương", "rate": "2.480 USD", "pct": 92, "trend": "up", "label": "+2,7%"},
                    {"route": "Hải Phòng → Rotterdam", "note": "Tuyến biển dài", "rate": "2,150 USD", "pct": 80, "trend": "down", "label": "-1,4%"},
                    {"route": "TP. Hồ Chí Minh → Trung Quốc", "note": "Tuyến nội Á ngắn", "rate": "420 USD", "pct": 28, "trend": "flat", "label": "Đi ngang"},
                ],
                "parts": [{"display": "Giá cước duy trì quanh 2.480 USD mỗi container.", "tts": tts_ok}],
            },
            {
                "type": "stats",
                "bg": "ship_unloading_crane",
                "kicker": "Cảng biển",
                "headline": "Điểm nhấn",
                "highlight": "sản lượng cảng biển",
                "stats": [
                    {"label": "Hàng container cả nước", "note": "Sản lượng thông qua", "value": "2,4 triệu", "unit": "TEU / tháng", "delta": "+9,3% YoY", "dir": "up"},
                    {"label": "Thời gian nằm bãi bình quân", "note": "Tại cảng chính", "value": "2,3 ngày", "unit": "mỗi container", "delta": "-0,4 ngày", "dir": "down"},
                ],
                "parts": [{"display": "Sản lượng đạt 2,4 triệu TEU mỗi tháng.", "tts": tts_ok}],
            },
            {
                "type": "price_table",
                "bg": "port_cranes_sunset",
                "kicker": "Chi tiết tuyến",
                "headline": "Bảng giá cước",
                "highlight": "cập nhật tuần mới",
                "table_title": "Cước tham chiếu (USD / 40ft)",
                "unit": "USD / container",
                "rows": [
                    {"name": "TP. Hồ Chí Minh → Trung Quốc", "note": "Xuyên Thái Bình Dương", "price": "2.480 USD", "trend": "flat", "label": "Đi ngang"},
                ],
                "parts": [{"display": "Theo dõi New Way Logistics mỗi tuần.", "tts": tts_ok}],
            },
        ],
    }

    spec_p = work_dir / "hf_typo_spec.json"
    tm_p = work_dir / "hf_typo_timings.json"
    proj_dir = work_dir / "hf_typo_proj"
    spec_p.write_text(json.dumps(spec_hf, ensure_ascii=False), encoding="utf-8")

    reel_v2.cmd_fake(argparse.Namespace(spec=str(spec_p), cps=15.0, out_timings=str(tm_p)))
    reel_v2.cmd_build(
        argparse.Namespace(
            spec=str(spec_p),
            timings=str(tm_p),
            template=str(REPO_ROOT / "templates" / "nw_reel_v2"),
            out_dir=str(proj_dir),
            skip_media_dl=True,
        )
    )

    html_txt = (proj_dir / "index.html").read_text(encoding="utf-8")
    reel_data_txt = (proj_dir / "reel-data.js").read_text(encoding="utf-8")

    # Separate block headline & highlight lines with data-fit-line
    for line_txt in (
        "Ba yếu tố",
        "dẫn dắt giá cước",
        "So sánh cước",
        "các tuyến chủ lực",
        "Điểm nhấn",
        "sản lượng cảng biển",
    ):
        assert f'data-fit-line="1"' in html_txt and f">{line_txt}</span>" in html_txt, line_txt
    assert "Ba yếu tố <span" not in html_txt
    assert "So sánh cước <span" not in html_txt
    assert "Điểm nhấn <span" not in html_txt

    # USD prefix formatting + unit preservation
    for expected_usd in ("$2,480", "$2,150", "$420"):
        assert expected_usd in html_txt, f"Missing {expected_usd} in built HTML"
    for bad_usd in ("2.480 USD", "2,150 USD", "420 USD"):
        assert bad_usd not in html_txt, f"Unformatted {bad_usd} leaked into HTML"
    assert "Cước tham chiếu (USD / 40ft)" in html_txt
    assert "USD / container" in html_txt
    assert "2,4 triệu" in html_txt and "2,3 ngày" in html_txt and "-18,5% chi phí" in html_txt

    # Stacked single-line route + note inside freight_chart and price_table
    assert '<div class="fbar-left"><div class="fbar-route" data-fit-line="1"' in html_txt
    assert ">TP. HCM → Trung Quốc</div><div class=\"fbar-note\" data-fit-line=\"1\"" in html_txt
    assert ">Xuyên Thái Bình Dương</div>" in html_txt
    assert '<div class="pname"><div class="pname-main" data-fit-line="1"' in html_txt
    assert '<span class="trend flat">Đi ngang</span>' in html_txt

    # CSS & deterministic JS hooks
    for css_tok in (
        "white-space: nowrap",
        "flex-shrink: 0",
        "font-variant-numeric: tabular-nums",
        "text-wrap: balance",
        "fitSingleLine",
        "document.fonts.ready",
    ):
        assert css_tok in html_txt, f"Missing {css_tok!r} in index.html"

    # Subtitle display formatted, tts untouched
    assert "giữ ở $420." in reel_data_txt
    assert "quanh $2,480 mỗi container." in reel_data_txt
    assert tts_ok in reel_data_txt
    print("PASS test_hyperframes_html_usd_and_typography")


def test_pillow_usd_compact_and_single_line_fit() -> None:
    assets = vm_render_reel.AssetPack(template_dir=REPO_ROOT / "templates" / "nw_reel_v2")

    # Single-line fit preserves max_size on short labels and shrinks long labels within max_w
    f_short, sz_short = vm_render_reel.fit_font_single_line("Ba yếu tố", assets, "BeVietnamPro", 900, 64, 34, 948)
    assert sz_short == 64 and vm_render_reel._mixed_text_w("Ba yếu tố", f_short, assets.mono(700, sz_short)) <= 948

    long_route = "Thành phố Hồ Chí Minh → Cảng nước sâu Rotterdam Bắc Âu"
    compact_route = vm_render_reel.compact_display_label(long_route)
    assert compact_route.startswith("TP. HCM → ")
    f_long, sz_long = vm_render_reel.fit_font_single_line(compact_route, assets, "BeVietnamPro", 800, 32, 18, 420)
    assert 18 <= sz_long < 32
    assert vm_render_reel._mixed_text_w(compact_route, f_long, assets.mono(700, sz_long)) <= 420

    tts_ok = "Tại cảng biển, giá cước giữ ở bốn trăm hai mươi đô la Mỹ một công ten nơ."
    sample_spec = {
        "schema": "nw-reel-v2",
        "reel_id": "PLW_TYPO_01",
        "template_id": "TPL_03_LOGISTICS_INSIGHT",
        "slides": [
            {
                "type": "freight_chart",
                "kicker": "Cước biển",
                "headline": "So sánh cước",
                "highlight": "các tuyến chủ lực",
                "chart_title": "Cước tham chiếu (USD / 40ft)",
                "unit": "USD / container",
                "bars": [
                    {"route": "TP. Hồ Chí Minh → Trung Quốc", "note": "Tuyến nội Á ngắn", "rate": "420 USD", "pct": 30, "trend": "flat", "label": "Đi ngang"},
                    {"route": "Cái Mép → Bờ Tây Mỹ", "note": "Xuyên Thái Bình Dương", "rate": "2.480 USD", "pct": 95, "trend": "up", "label": "+2,7%"},
                ],
                "parts": [{"display": "Cước giữ ở 420 USD và quanh 2.480 USD.", "tts": tts_ok}],
            },
            {
                "type": "price_table",
                "kicker": "Bảng giá",
                "headline": "Ba yếu tố",
                "highlight": "dẫn dắt giá cước",
                "table_title": "Tuyến tham chiếu",
                "unit": "USD / container",
                "rows": [
                    {"name": "TP. Hồ Chí Minh → Trung Quốc", "note": "Xuyên Thái Bình Dương", "price": "2,150 USD", "trend": "flat", "label": "Đi ngang"},
                ],
                "parts": [{"display": "Giá giữ ở 2,150 USD.", "tts": tts_ok}],
            },
            {
                "type": "stats",
                "kicker": "Sản lượng",
                "headline": "Điểm nhấn",
                "highlight": "sản lượng cảng biển",
                "stats": [
                    {"label": "Hàng container cả nước", "note": "Sản lượng thông qua", "value": "2,4 triệu", "unit": "TEU / tháng", "delta": "+9,3% YoY", "dir": "up"},
                    {"label": "Thời gian nằm bãi bình quân", "note": "Tại cảng chính", "value": "2,3 ngày", "unit": "mỗi container", "delta": "-0,4 ngày", "dir": "down"},
                ],
                "parts": [{"display": "Sản lượng đạt 2,4 triệu TEU.", "tts": tts_ok}],
            },
            {
                "type": "bullets",
                "kicker": "Điểm chính",
                "headline": "Ba yếu tố",
                "highlight": "dẫn dắt giá cước",
                "badge": {"label": "Cước tham chiếu", "value": "2.480 USD"},
                "bullets": [{"icon": "▸", "text": "Mức cước giữ ở 420 USD", "note": "Giảm -18,5% chi phí"}],
                "parts": [{"display": "Giữ ở 420 USD.", "tts": tts_ok}],
            },
        ],
    }
    for s_idx in range(len(sample_spec["slides"])):
        im = vm_render_reel.render_slide_frame(sample_spec, s_idx, active_focus_idx=0, assets=assets)
        assert im.size == (1080, 1920) and im.mode == "RGB"
        assert im.getextrema() != ((0, 0), (0, 0), (0, 0))

    kara_tm = {
        "slides": [
            {
                "parts": [
                    {"start_s": 0.2, "speech_end_s": 2.2, "end_s": 2.5, "display": "Cước giữ ở 420 USD. Quanh 2.480 USD mỗi chuyến."}
                ]
            }
        ]
    }
    _, k_words, _ = vm_render_reel.karaoke_state_at(kara_tm, 0.8)
    assert "$420." in k_words and "$2,480" in k_words
    assert sample_spec["slides"][0]["parts"][0]["tts"] == tts_ok
    print("PASS test_pillow_usd_compact_and_single_line_fit")


def test_silent_cta_mode(work_dir: Path) -> None:
    """Verify Silent CTA mode (Item #177 / NWL #176) and 100% legacy spoken CTA compatibility."""
    import copy

    good_tts = (
        "Tại cảng Hải Phòng, sản lượng hàng hóa đạt mười hai ngàn tiu mỗi tuần, "
        "tăng hai phảy bảy phần trăm so với cùng kỳ tháng trước nhờ tuyến kết nối mới."
    )
    good_tts_2 = (
        "Phân hỗn hợp nờ pê ka hiệu ba con cò giữ giá ổn định tại khu vực Đồng bằng sông Cửu Long, "
        "đáp ứng ba phần tư nhu cầu vận chuyển đường thủy nội địa của doanh nghiệp."
    )
    good_tts_3 = (
        "Doanh nghiệp xuất nhập khẩu tại Thành phố Hồ Chí Minh chủ động đặt chỗ vận tải đa phương thức "
        "để tối ưu chi phí kho bãi và bảo đảm tiến độ giao nhận hàng hóa an toàn."
    )
    spoken_cta_tts = (
        "Theo dõi kênh của New Way Logistics để cập nhật bản tin thị trường vận tải biển mỗi tuần."
    )

    def _base_spec(cta_slide: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema": "nw-reel-v2",
            "reel_id": "TEST_SILENT_CTA_177",
            "title": "Bản tin vận tải biển tuần mới",
            "voice": "vi_male_nhat_phong",
            "template_id": "TPL_04_LOGISTICS_KNOWLEDGE_2D",
            "bgm_mood": "news_cnn",
            "source_note": "Nguồn: Hải quan & NEWWAY Logistics",
            "sources": [
                {"name": "Cục Hàng hải", "url": "https://example.com/a"},
                {"name": "NEWWAY Desk", "url": "https://example.com/b"},
            ],
            "slides": [
                {
                    "type": "hero",
                    "bg": "port_aerial",
                    "kicker": "Hải Phòng",
                    "headline": "Sản lượng container tăng",
                    "highlight": "Hải Phòng bứt phá",
                    "chips": [{"name": "Hải Phòng", "trend": "up", "label": "+2,7%"}],
                    "parts": [
                        {"display": "Tại Hải Phòng, sản lượng đạt 12.000 TEU tăng 2,7%.", "tts": good_tts},
                        {"display": "Tuyến vận tải đa phương thức duy trì nhịp tăng trưởng ổn định.", "tts": good_tts_2},
                    ],
                },
                {
                    "type": "bullets",
                    "bg": "container_terminal",
                    "kicker": "ĐBSCL",
                    "headline": "Kết nối đường thủy nội địa",
                    "bullets": [{"icon": "▸", "text": "NPK Ba Con Cò ổn định", "note": "Tây Nam Bộ"}],
                    "parts": [
                        {"display": "Phân NPK Ba Con Cò giữ nhịp ổn định tại ĐBSCL.", "tts": good_tts_2},
                        {"display": "Doanh nghiệp tại TP. HCM tối ưu kho bãi và giao nhận.", "tts": good_tts_3},
                    ],
                },
                {
                    "type": "stats",
                    "bg": "barge_tug",
                    "kicker": "TP. HCM",
                    "headline": "Chỉ số vận tải khu vực",
                    "stats": [{"label": "Sản lượng", "value": "12.000", "unit": "TEU", "delta": "+2,7%", "dir": "up"}],
                    "parts": [
                        {"display": "Chỉ số vận tải tại TP. HCM tăng 2,7% đạt 3/4 kế hoạch.", "tts": good_tts_3},
                        {"display": "Cảng Hải Phòng giữ ổn định 12.000 TEU mỗi tuần.", "tts": good_tts},
                    ],
                },
                cta_slide,
            ],
        }

    # 1. Legacy spoken CTA: 100% backward compatible (no silent / hold_s keys injected)
    legacy_cta = {
        "type": "cta",
        "bg": "port_cranes_sunset",
        "tagline": "Vận tải đa phương thức NEWWAY Logistics",
        "note": "Theo dõi @newwaylogisticsjsc mỗi tuần",
        "parts": [{"display": "Theo dõi NEWWAY Logistics mỗi tuần.", "tts": spoken_cta_tts}],
    }
    legacy_san, legacy_warn = reel_spec.sanitize(_base_spec(legacy_cta))
    assert legacy_warn == [], f"Unexpected legacy CTA warnings: {legacy_warn}"
    assert "silent" not in legacy_san["slides"][-1]
    assert "hold_s" not in legacy_san["slides"][-1]
    assert len(legacy_san["slides"][-1]["parts"]) == 1
    guard_legacy = vn_tts_guard.audit_spec(legacy_san, require_geo=False)
    assert guard_legacy["pass"] and guard_legacy["error_count"] == 0 and guard_legacy["warning_count"] == 0

    legacy_flat = reel_v2.flat_parts(legacy_san)
    assert len(legacy_flat) == 7
    legacy_tm = reel_v2.build_timings(legacy_san, [2.0] * len(legacy_flat))
    assert "silent" not in legacy_tm["slides"][-1]
    assert len(legacy_tm["slides"][-1]["parts"]) == 1
    assert legacy_tm["slides"][-1]["parts"][-1]["end_s"] == legacy_tm["total_s"]

    # 2. Silent CTA with explicit hold_s=2.8 and parts=[]
    silent_cta = {
        "type": "cta",
        "bg": "port_cranes_sunset",
        "tagline": "Vận tải đa phương thức NEWWAY Logistics",
        "note": "Theo dõi @newwaylogisticsjsc mỗi tuần",
        "silent": True,
        "hold_s": 2.8,
        "parts": [],
    }
    silent_san, silent_warn = reel_spec.sanitize(_base_spec(silent_cta))
    assert silent_warn == [], f"Unexpected silent CTA warnings: {silent_warn}"
    cta_out = silent_san["slides"][-1]
    assert cta_out["silent"] is True
    assert cta_out["hold_s"] == 2.8
    assert cta_out["parts"] == []
    guard_silent = vn_tts_guard.audit_spec(silent_san, require_geo=False)
    assert guard_silent["pass"] and guard_silent["error_count"] == 0 and guard_silent["warning_count"] == 0

    # 3. Silent CTA with omitted parts and omitted/None hold_s -> defaults to parts=[], hold_s=2.8
    for hold_variant in ({}, {"hold_s": None}):
        omitted_cta = {
            "type": "cta",
            "bg": "port_cranes_sunset",
            "tagline": "NEWWAY Logistics",
            "note": "Cập nhật mỗi tuần",
            "silent": True,
            **hold_variant,
        }
        san_om, warn_om = reel_spec.sanitize(_base_spec(omitted_cta))
        assert warn_om == [], f"Unexpected warnings for omitted silent CTA: {warn_om}"
        assert san_om["slides"][-1]["silent"] is True
        assert san_om["slides"][-1]["hold_s"] == 2.8
        assert san_om["slides"][-1]["parts"] == []

    # 4. hold_s clamping (1.5..5.0) & invalid non-numeric rejection
    san_lo, _ = reel_spec.sanitize(_base_spec({**silent_cta, "hold_s": 0.4}))
    assert san_lo["slides"][-1]["hold_s"] == 1.5
    san_hi, _ = reel_spec.sanitize(_base_spec({**silent_cta, "hold_s": 9.9}))
    assert san_hi["slides"][-1]["hold_s"] == 5.0
    for bad_hold in ("fast", "2.8", True, [2.8], float("nan"), float("inf")):
        try:
            reel_spec.sanitize(_base_spec({**silent_cta, "hold_s": bad_hold}))
            raise AssertionError(f"Expected Reject for invalid hold_s={bad_hold!r}")
        except reel_spec.Reject:
            pass

    # 5. Fail-closed rejections: silent=True + non-empty parts, non-silent CTA empty parts, normal slide empty parts
    try:
        reel_spec.sanitize(_base_spec({**silent_cta, "parts": [{"display": "Xin chào.", "tts": "Xin chào."}]}))
        raise AssertionError("Expected Reject when silent=True has non-empty parts")
    except reel_spec.Reject:
        pass

    for non_silent_empty in (
        {"type": "cta", "bg": "port_cranes_sunset", "tagline": "NW", "parts": []},
        {"type": "cta", "bg": "port_cranes_sunset", "tagline": "NW", "silent": False, "parts": []},
    ):
        try:
            reel_spec.sanitize(_base_spec(non_silent_empty))
            raise AssertionError(f"Expected Reject for non-silent empty CTA: {non_silent_empty}")
        except reel_spec.Reject:
            pass

    bad_normal = _base_spec(silent_cta)
    bad_normal["slides"][1]["parts"] = []
    bad_normal["slides"][1]["silent"] = True
    try:
        reel_spec.sanitize(bad_normal)
        raise AssertionError("Expected Reject for normal slide with empty parts")
    except reel_spec.Reject:
        pass

    # 6. reel_v2.load_spec, flat_parts, build_timings, cmd_assemble
    scta_dir = work_dir / "silent_cta"
    scta_dir.mkdir(parents=True, exist_ok=True)
    spec_path = scta_dir / "silent_spec.json"
    spec_path.write_text(json.dumps(silent_san, ensure_ascii=False, indent=2), encoding="utf-8")
    loaded = reel_v2.load_spec(spec_path)
    assert loaded["slides"][-1]["parts"] == []

    # load_spec also accepts omitted parts on silent CTA, and rejects non-silent empty CTA / silent with non-empty parts
    omitted_path = scta_dir / "silent_omitted.json"
    omitted_raw = copy.deepcopy(silent_san)
    del omitted_raw["slides"][-1]["parts"]
    omitted_path.write_text(json.dumps(omitted_raw, ensure_ascii=False), encoding="utf-8")
    assert reel_v2.load_spec(omitted_path)["slides"][-1]["parts"] == []

    bad_load_path = scta_dir / "bad_non_silent_empty.json"
    bad_load = copy.deepcopy(legacy_san)
    bad_load["slides"][-1]["parts"] = []
    bad_load_path.write_text(json.dumps(bad_load, ensure_ascii=False), encoding="utf-8")
    try:
        reel_v2.load_spec(bad_load_path)
        raise AssertionError("Expected load_spec AssertionError for non-silent empty CTA")
    except AssertionError:
        pass

    bad_silent_nonempty_path = scta_dir / "bad_silent_nonempty.json"
    bad_s_ne = copy.deepcopy(legacy_san)
    bad_s_ne["slides"][-1]["silent"] = True
    bad_silent_nonempty_path.write_text(json.dumps(bad_s_ne, ensure_ascii=False), encoding="utf-8")
    try:
        reel_v2.load_spec(bad_silent_nonempty_path)
        raise AssertionError("Expected load_spec AssertionError for silent CTA with non-empty parts")
    except AssertionError:
        pass

    flat = reel_v2.flat_parts(loaded)
    assert len(flat) == 6
    assert all(p["slide"] < 3 for p in flat)

    # build_timings checks (default 2.8, clamping 1.5..5.0)
    durs = [2.0] * len(flat)
    tm = reel_v2.build_timings(loaded, durs)
    last_sl = tm["slides"][-1]
    assert last_sl["parts"] == []
    assert last_sl["silent"] is True
    assert last_sl["end_s"] == tm["total_s"]
    assert abs((last_sl["end_s"] - last_sl["start_s"]) - 2.8) <= (1.0 / reel_v2.FPS + 0.005)
    prev_end = tm["slides"][-2]["end_s"]
    assert abs(last_sl["start_s"] - prev_end) <= 0.002

    clamped_lo_spec = copy.deepcopy(loaded)
    clamped_lo_spec["slides"][-1]["hold_s"] = 0.2
    tm_lo = reel_v2.build_timings(clamped_lo_spec, durs)
    assert abs((tm_lo["slides"][-1]["end_s"] - tm_lo["slides"][-1]["start_s"]) - 1.5) <= (1.0 / reel_v2.FPS + 0.005)

    clamped_hi_spec = copy.deepcopy(loaded)
    clamped_hi_spec["slides"][-1]["hold_s"] = 8.0
    tm_hi = reel_v2.build_timings(clamped_hi_spec, durs)
    assert abs((tm_hi["slides"][-1]["end_s"] - tm_hi["slides"][-1]["start_s"]) - 5.0) <= (1.0 / reel_v2.FPS + 0.005)

    # cmd_assemble synthetic WAV test confirming duration == total_s with trailing digital silence
    chunks_dir = scta_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    for idx, _ in enumerate(flat):
        wav = _make_speech_like_wave(seed=70 + idx, duration_s=1.8, sr=reel_v2.SR)
        pcm = np.clip(np.round(wav * 32767.0), -32768, 32767).astype("<i2")
        with wave.open(str(chunks_dir / f"chunk_{idx:02d}.wav"), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(reel_v2.SR)
            wf.writeframes(pcm.tobytes())

    asm_wav = scta_dir / "voice_assembled.wav"
    asm_tm_path = scta_dir / "timings_assembled.json"
    reel_v2.cmd_assemble(
        argparse.Namespace(
            spec=str(spec_path),
            chunks_dir=str(chunks_dir),
            out_wav=str(asm_wav),
            out_timings=str(asm_tm_path),
        )
    )
    asm_tm = json.loads(asm_tm_path.read_text(encoding="utf-8"))
    with wave.open(str(asm_wav), "rb") as wf:
        sr_out = wf.getframerate()
        n_frames = wf.getnframes()
        raw_pcm = np.frombuffer(wf.readframes(n_frames), dtype="<i2")
    wav_dur = n_frames / float(sr_out)
    assert abs(wav_dur - float(asm_tm["total_s"])) <= 0.002, (wav_dur, asm_tm["total_s"])
    cta_start_idx = int(math.ceil(asm_tm["slides"][-1]["start_s"] * sr_out))
    tail_pcm = raw_pcm[cta_start_idx:]
    assert len(tail_pcm) >= int(2.7 * sr_out)
    assert int(np.max(np.abs(tail_pcm))) == 0, "Expected pure silence during Silent CTA hold"

    # Mix assembled silent-CTA WAV with real BGM to verify smooth fade-out to EOF
    bgm_file = REPO_ROOT / "assets" / "bgm" / "news_cnn.mp3"
    if bgm_file.is_file():
        mixed_wav = scta_dir / "mixed_silent_cta.wav"
        mix_res = mix_broadcast_audio.mix_broadcast(
            asm_wav, bgm_file, float(asm_tm["total_s"]), mixed_wav, target_lufs=-14.0, bgm_rel_db=-10.5
        )
        assert mix_res["tail_gap_to_eof_s"] <= 0.15, mix_res
        assert mix_res["output_lufs"] is not None and abs(mix_res["output_lufs"] - (-14.0)) <= 1.0, mix_res

    # 7. vieneu_tts_worker.synthesize_spec_to_master handles Silent CTA without error
    class _FakeVieneuSilent:
        sample_rate = 24000

        def __init__(self, precision: str = "int8", **kwargs: Any) -> None:
            self.precision = precision

        def infer(self, text: str, ref_audio: str | None = None, denoise: bool = True) -> tuple[np.ndarray, int]:
            return _make_speech_like_wave(seed=len(text), duration_s=1.2, sr=24000), 24000

    vt_wav = scta_dir / "vt_voice_48k.wav"
    vt_tm_path = scta_dir / "vt_timings.json"
    vt_meta = vieneu_tts_worker.synthesize_spec_to_master(
        silent_san,
        out_wav=vt_wav,
        out_timings=vt_tm_path,
        tmp_dir=scta_dir / "vt_tmp",
        cache_dir=scta_dir / "vt_cache",
        vieneu_cls=_FakeVieneuSilent,
        repo_root=REPO_ROOT,
    )
    vt_tm = json.loads(vt_tm_path.read_text(encoding="utf-8"))
    assert vt_meta["parts"] == 6
    assert vt_tm["slides"][-1]["silent"] is True and vt_tm["slides"][-1]["parts"] == []
    assert abs(vt_meta["audio_sec"] - float(vt_tm["total_s"])) <= 0.05

    # 8. vm_render_reel karaoke skipping & frame verification
    cta_mid_t = (asm_tm["slides"][-1]["start_s"] + asm_tm["slides"][-1]["end_s"]) / 2.0
    k_key, k_words, k_act = vm_render_reel.karaoke_state_at(asm_tm, cta_mid_t)
    assert (k_key, k_words, k_act) == ("", [], 0), (k_key, k_words, k_act)
    # Spoken slide still produces karaoke words
    _, sp_words, _ = vm_render_reel.karaoke_state_at(asm_tm, asm_tm["slides"][0]["parts"][0]["start_s"] + 0.3)
    assert len(sp_words) > 0

    assets = vm_render_reel.AssetPack()
    frame_silent = vm_render_reel.render_slide_frame(
        silent_san, 3, progress01=0.95, assets=assets, follow_on=True, slide_timing=asm_tm["slides"][-1]
    )
    frame_spoken = vm_render_reel.render_slide_frame(
        legacy_san, 3, progress01=0.95, assets=assets, follow_on=True, slide_timing=legacy_tm["slides"][-1]
    )
    # Build exact expected no-karaoke reference for silent CTA
    theme_name = vm_render_reel.detect_theme(silent_san)
    bg_ref = vm_render_reel.build_blueprint_backdrop(theme_name)
    ov_ref = vm_render_reel.render_static_overlay(silent_san, 3, 0, assets, follow_on=True, include_scrim=True)
    ov_no_kara = vm_render_reel.paint_karaoke_and_progress(
        ov_ref, [], 0, 0.95, theme_name, assets, show_karaoke=False
    )
    frame_ref = Image.alpha_composite(bg_ref, ov_no_kara).convert("RGB")

    # Karaoke box region: (56, 1488, 1024, 1708)
    kara_box = (56, 1488, 1024, 1708)
    arr_silent = np.asarray(frame_silent.crop(kara_box), dtype=np.int16)
    arr_ref = np.asarray(frame_ref.crop(kara_box), dtype=np.int16)
    arr_spoken = np.asarray(frame_spoken.crop(kara_box), dtype=np.int16)
    assert int(np.max(np.abs(arr_silent - arr_ref))) == 0, "Silent CTA must NOT draw karaoke subtitle box"
    assert int(np.max(np.abs(arr_spoken - arr_silent))) > 150, "Spoken CTA MUST still draw karaoke subtitle box"

    # Full E2E Pure Pillow render with Silent CTA slide
    mini_silent_spec = copy.deepcopy(silent_san)
    mini_silent_spec["reel_id"] = "TEST_E2E_SILENT_CTA"
    mini_silent_spec["slides"] = [silent_san["slides"][0], silent_san["slides"][-1]]
    mini_silent_spec["slides"][0]["parts"] = [silent_san["slides"][0]["parts"][0]]
    mini_tm = reel_v2.build_timings(mini_silent_spec, [2.0])
    mini_wav = scta_dir / "mini_voice.wav"
    mini_pcm = _make_speech_like_wave(seed=99, duration_s=2.0, sr=24000)
    mini_total_n = int(round(mini_tm["total_s"] * 24000))
    mini_buf = np.zeros(mini_total_n, dtype=np.float32)
    p0_idx = int(round(mini_tm["slides"][0]["parts"][0]["start_s"] * 24000))
    mini_buf[p0_idx : p0_idx + len(mini_pcm)] = mini_pcm
    with wave.open(str(mini_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(np.clip(np.round(mini_buf * 32767.0), -32768, 32767).astype("<i2").tobytes())

    e2e_out = scta_dir / "e2e_render"
    manifest = vm_render_reel.render_reel_vm(
        mini_silent_spec,
        mini_tm,
        mini_wav,
        e2e_out,
        tmp_dir=scta_dir / "e2e_tmp",
        repo_root=REPO_ROOT,
    )
    assert manifest["qa"]["pass"], manifest["qa"]
    assert Path(manifest["artifacts"]["mp4"]["path"]).is_file()

    # Verify HyperFrames index.html also guards Silent CTA karaoke hiding
    idx_html = (REPO_ROOT / "templates" / "nw_reel_v2" / "index.html").read_text(encoding="utf-8")
    assert "isSilentCta" in idx_html and "karaBox.style.display = 'none'" in idx_html
    print("PASS test_silent_cta_mode")


def test_workflows_ssot() -> None:
    nw_wf = (REPO_ROOT / ".github" / "workflows" / "nw-reel-v2.yml").read_text(encoding="utf-8")
    ci_wf = (REPO_ROOT / ".github" / "workflows" / "ci-lint-opsec.yml").read_text(encoding="utf-8")
    assert "repository_dispatch" not in nw_wf
    assert "workflow_dispatch" in nw_wf
    assert "Code & Templates SSOT" in nw_wf
    assert "test_vm_pipeline.py" in ci_wf and "pull_request" in ci_wf
    assert "scripts/opsec_guard.py --scan-repo" in ci_wf
    print("PASS test_workflows_ssot")


def main() -> None:
    base_dir = _make_test_base_dir()
    with tempfile.TemporaryDirectory(prefix="vm_suite_", dir=str(base_dir)) as td:
        work_dir = Path(td)
        test_py_compile()
        test_broadcast_v31_restored()
        test_vn_tts_guard()
        test_format_usd_display_and_compact_labels()
        test_hyperframes_html_usd_and_typography(work_dir)
        test_pillow_usd_compact_and_single_line_fit()
        test_broll_registry_fail_closed(work_dir)
        test_vieneu_tts_worker(work_dir)
        test_broadcast_bgm_fades_and_eof(work_dir)
        test_broadcast_bgm_tail_regression_r1_r2(work_dir)
        test_vm_render_reel_all_pillars_and_e2e(work_dir)
        test_instabox_cli_and_helpers(work_dir)
        test_instabox_hyperframes_and_fail_closed(work_dir)
        test_instabox_pillow_e2e_and_cli(work_dir)
        test_silent_cta_mode(work_dir)
        test_workflows_ssot()
    print("ALL_VM_PIPELINE_TESTS_PASS")


if __name__ == "__main__":
    main()
