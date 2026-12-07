#!/usr/bin/env python3
"""Broadcast-grade CNN/BBC newsroom audio mixer for NEWWAY Media Engine v3.1.

Gain-staged deterministic broadcast mixing pipeline (immune to FFmpeg 6/7/9
filtergraph multithreaded sidechaincompress/amix early-EOF & PTS truncation):
1. Voice input (`voice_24k.wav` / `voice_48k.wav`) -> single-input FFmpeg decode to
   48kHz stereo PCM16, sample-exact aligned to `dur`, calibrated to `-14.0 LUFS`
   so sidechain detection and BGM relative gain remain consistent.
2. BGM input (Mixkit stock MP3) -> trailing digital silence probed & stripped before
   single-input FFmpeg vocal-pocket EQ (HPF 60Hz, LPF 10.5kHz, -2.5dB @ 2.2kHz) +
   subtle compression, seamlessly crossfade-looped/trimmed to exact `n_samples` in
   NumPy, and loudness-leveled POST-EQ to `-14 LUFS` baseline so EVERY soundtrack
   (`news_cnn`, `market_pulse`, `breaking_news`) achieves vivid, consistent presence.
3. Deterministic NumPy DSP: BGM attenuated to -10.5 dB below voice during pauses/CTA,
   gently sidechain-ducked under speech with a monotonic sidechain-hold crossfade
   into fade-out (`0%` post-speech swell), and shaped with Broadcast v3.1 fades
   `fade_in_s = min(1.8, max(0.6, dur * 0.10))` (`qua`) and
   `fade_out_s = min(2.8, max(1.2, dur * 0.14))` (`hsin`) to exact EOF sample.
4. Closed-loop pure linear EBU R128 mastering (`-14.0 LUFS`) with chunked 4x-oversampled
   Catmull-Rom true-peak ceiling (`TP <= -1.5 dBTP`) and runtime tail telemetry
   (`tail_last_nonzero_s`, `tail_gap_to_eof_s`).
"""
import argparse
import json
import math
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

SR = 48000
_CHUNK_FRAMES = 65536


def run(cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-800:]}")
    return proc


def measure_loudnorm(wav_path: Path, target_lufs: float = -14.0) -> dict:
    p = run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", str(wav_path),
        "-af", f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11:print_format=json",
        "-f", "null", "-",
    ])
    s_idx = p.stderr.rfind("{")
    e_idx = p.stderr.rfind("}")
    if s_idx < 0 or e_idx <= s_idx:
        raise RuntimeError("Failed to parse loudnorm stats")
    return json.loads(p.stderr[s_idx:e_idx + 1])


def _measure_ebur128(wav_path: Path) -> tuple[float | None, float | None]:
    """Measure integrated LUFS and True Peak (dBTP) via FFmpeg ebur128 summary."""
    p = run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", str(wav_path),
        "-filter_complex", "ebur128=peak=true", "-f", "null", "-",
    ])
    tail = p.stderr[p.stderr.rfind("Summary:"):]
    i_match = re.search(r"I:\s+(-?[\d.]+) LUFS", tail)
    tp_match = re.search(r"Peak:\s+(-?[\d.]+) dBFS", tail)
    return (
        float(i_match.group(1)) if i_match else None,
        float(tp_match.group(1)) if tp_match else None,
    )


def _probe_bgm_active_end(bgm_path: Path) -> float:
    """Return duration before trailing digital silence so loops never hit -120 dBFS gaps."""
    pr = run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nk=1:nw=1", str(bgm_path),
    ])
    src_dur = float(pr.stdout.strip())
    sd = run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", str(bgm_path),
        "-af", "silencedetect=n=-50dB:d=0.25", "-f", "null", "-",
    ])
    starts = [float(x) for x in re.findall(r"silence_start:\s*([0-9.]+)", sd.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([0-9.]+)", sd.stderr)]
    active_end = src_dur
    if starts:
        last_st = starts[-1]
        if len(ends) < len(starts) or (ends and abs(ends[-1] - src_dur) < 0.25):
            if last_st > 5.0:
                active_end = max(5.0, last_st - 0.05)
    return active_end


def compute_fade_params(duration_s: float) -> tuple[float, float, float]:
    """Compute safely clamped Broadcast v3.1 `(fade_in_s, fade_out_s, fade_out_st)`."""
    dur = max(1.0, float(duration_s))
    fade_in_s = round(min(1.8, max(0.6, dur * 0.10)), 3)
    fade_out_s = round(min(2.8, max(1.2, dur * 0.14)), 3)
    if fade_in_s + fade_out_s > dur * 0.85:
        scale = (dur * 0.85) / (fade_in_s + fade_out_s)
        fade_in_s = round(max(0.2, fade_in_s * scale), 3)
        fade_out_s = round(max(0.3, fade_out_s * scale), 3)
    fade_out_st = max(0.0, round(dur - fade_out_s, 3))
    return fade_in_s, fade_out_s, fade_out_st


def _read_stereo_wav_f32(wav_path: Path) -> np.ndarray:
    """Read a 48kHz 16-bit PCM WAV into a contiguous `(N, 2)` float32 array in `[-1, 1]`."""
    with wave.open(str(wav_path), "rb") as wf:
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)
    if sw != 2 or sr != SR:
        raise ValueError(f"Expected {SR}Hz 16-bit PCM WAV at {wav_path}, got {sr}Hz {sw * 8}-bit")
    arr = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    arr *= np.float32(1.0 / 32768.0)
    arr = arr.reshape(-1, nch)
    if nch == 1:
        arr = np.column_stack([arr[:, 0], arr[:, 0]])
    elif nch > 2:
        arr = arr[:, :2]
    return np.ascontiguousarray(arr, dtype=np.float32)


def _write_stereo_wav_pcm16(
    wav_path: Path, samples: np.ndarray, sr: int = SR, scale: float = 1.0
) -> tuple[float, float]:
    """Stream `(N, 2)` float samples to PCM16 stereo WAV and return `(last_nz_s, gap_s)`."""
    arr = np.asarray(samples)
    if arr.ndim == 1:
        arr = np.column_stack([arr, arr])
    n_frames = int(arr.shape[0])
    wav_path.parent.mkdir(parents=True, exist_ok=True)

    last_nz_idx = -1
    f_scale = float(scale)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        for start in range(0, n_frames, _CHUNK_FRAMES):
            end = min(n_frames, start + _CHUNK_FRAMES)
            blk = arr[start:end].astype(np.float64, copy=True)
            if f_scale != 1.0:
                blk *= f_scale
            np.clip(blk, -1.0, 1.0, out=blk)
            blk *= 32767.0
            np.rint(blk, out=blk)
            np.clip(blk, -32768.0, 32767.0, out=blk)
            pcm = blk.astype("<i2")
            wf.writeframes(pcm.tobytes())
            nz = np.flatnonzero(np.max(np.abs(pcm), axis=1) > 0)
            if len(nz):
                last_nz_idx = start + int(nz[-1])

    out_dur = n_frames / float(sr)
    last_nz_s = round((last_nz_idx + 1) / float(sr), 6) if last_nz_idx >= 0 else 0.0
    gap_s = round(max(0.0, out_dur - last_nz_s), 6)
    return last_nz_s, gap_s


def _fit_exact_samples(arr: np.ndarray, n_samples: int) -> np.ndarray:
    """Pad trailing silence or slice `(N, C)` array to exact `n_samples` length."""
    if arr.shape[0] == n_samples:
        return arr
    if arr.shape[0] > n_samples:
        return np.ascontiguousarray(arr[:n_samples])
    out = np.zeros((n_samples, arr.shape[1]), dtype=arr.dtype)
    if arr.shape[0] > 0:
        out[: arr.shape[0]] = arr
    return out


def _loop_bgm_exact(bgm_clean: np.ndarray, n_samples: int, sr: int = SR) -> np.ndarray:
    """Seamlessly loop or trim clean 48kHz stereo BGM to exact `n_samples` with 50ms crossfades."""
    src_len = bgm_clean.shape[0]
    if src_len <= 0:
        return np.zeros((n_samples, 2), dtype=np.float32)
    if src_len >= n_samples:
        return np.ascontiguousarray(bgm_clean[:n_samples])

    xf = min(int(round(0.05 * sr)), src_len // 4)
    out = np.zeros((n_samples, 2), dtype=np.float32)
    first_len = min(src_len, n_samples)
    out[:first_len] = bgm_clean[:first_len]
    if xf <= 0:
        pos = src_len
        while pos < n_samples:
            chunk = min(src_len, n_samples - pos)
            out[pos : pos + chunk] = bgm_clean[:chunk]
            pos += src_len
        return out

    w_out = (0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, xf, endpoint=False)))).astype(np.float32)
    w_in = np.float32(1.0) - w_out
    step = src_len - xf
    pos = step
    while pos < n_samples:
        ov = min(xf, n_samples - pos)
        out[pos : pos + ov] = (
            out[pos : pos + ov] * w_out[:ov, None]
            + bgm_clean[:ov] * w_in[:ov, None]
        )
        body_start = pos + xf
        if body_start < n_samples:
            body_len = min(step, n_samples - body_start)
            out[body_start : body_start + body_len] = bgm_clean[xf : xf + body_len]
        pos += step
    return out


def _compute_sidechain_gain(
    voice: np.ndarray, fade_out_st: float, fade_out_s: float, sr: int = SR
) -> np.ndarray:
    """Compute smooth 2ms-hop ducking envelope with monotonic tail hold (`0%` post-speech swell)."""
    n_samples = voice.shape[0]
    hop = 96  # 2 ms control blocks at 48 kHz
    ctrl_sr = float(sr) / hop
    n_blk = max(1, (n_samples + hop - 1) // hop)

    # Compute 2ms block powers in bounded ~2s chunks so peak memory stays minimal.
    blk_pwr = np.zeros(n_blk, dtype=np.float64)
    chunk_blks = 1024
    for b0 in range(0, n_blk, chunk_blks):
        b1 = min(n_blk, b0 + chunk_blks)
        s0 = b0 * hop
        s1 = min(n_samples, b1 * hop)
        seg = voice[s0:s1].astype(np.float64)
        pwr = 0.5 * (seg[:, 0] * seg[:, 0] + seg[:, 1] * seg[:, 1])
        need = (b1 - b0) * hop
        if len(pwr) < need:
            pwr = np.concatenate([pwr, np.zeros(need - len(pwr), dtype=np.float64)])
        blk_pwr[b0:b1] = pwr.reshape(b1 - b0, hop).mean(axis=1)

    kernel = np.ones(5, dtype=np.float64) / 5.0
    v_pwr = np.convolve(blk_pwr, kernel, mode="same")
    v_rms = np.sqrt(np.maximum(v_pwr, 0.0))

    t_blk = (np.arange(n_blk, dtype=np.float64) + 0.5) * (hop / float(sr))
    sc_xfade = round(max(0.05, min(0.25, fade_out_s * 0.25)), 3)
    sc_hold_rms = 0.16

    key = v_rms
    m_xf = (t_blk >= fade_out_st) & (t_blk < fade_out_st + sc_xfade)
    if np.any(m_xf):
        u = np.clip((t_blk[m_xf] - fade_out_st) / sc_xfade, 0.0, 1.0)
        v_part = v_rms[m_xf] * 0.5 * (1.0 + np.cos(math.pi * u))
        hold_part = sc_hold_rms * u
        key[m_xf] = np.hypot(v_part, hold_part)
    m_hold = t_blk >= fade_out_st + sc_xfade
    if np.any(m_hold):
        key[m_hold] = sc_hold_rms

    alpha_atk = 1.0 - math.exp(-1.0 / (0.025 * ctrl_sr))
    alpha_rel = 1.0 - math.exp(-1.0 / (0.360 * ctrl_sr))
    env = np.empty(n_blk, dtype=np.float64)
    cur = 0.0
    for k in range(n_blk):
        x = float(key[k])
        cur += (alpha_atk if x > cur else alpha_rel) * (x - cur)
        env[k] = cur

    threshold = 0.065
    ratio = 1.55
    slope = 1.0 - 1.0 / ratio
    min_gr = 10.0 ** (-4.5 / 20.0)
    gr_blk = np.ones(n_blk, dtype=np.float64)
    above = env > threshold
    gr_blk[above] = np.maximum(min_gr, (env[above] / threshold) ** (-slope))

    # Guarantee zero post-speech BGM release swell during the entire fade-out window.
    start_k = int(np.searchsorted(t_blk, fade_out_st, side="left"))
    if start_k < n_blk:
        anchor = max(0, start_k - 1)
        gr_blk[anchor:] = np.minimum.accumulate(gr_blk[anchor:])

    out_gain = np.empty(n_samples, dtype=np.float32)
    block_centers = (np.arange(n_blk, dtype=np.float64) + 0.5) * hop - 0.5
    for start in range(0, n_samples, _CHUNK_FRAMES):
        end = min(n_samples, start + _CHUNK_FRAMES)
        idx = np.arange(start, end, dtype=np.float64)
        out_gain[start:end] = np.interp(idx, block_centers, gr_blk).astype(np.float32)
    return out_gain


def _compute_bgm_fade_envelope(
    n_samples: int, fade_in_s: float, fade_out_s: float, fade_out_st: float, sr: int = SR
) -> np.ndarray:
    """Compute Broadcast v3.1 `qua` fade-in and `hsin` fade-out amplitude envelope."""
    env = np.ones(n_samples, dtype=np.float32)
    inv_sr = 1.0 / float(sr)
    for start in range(0, n_samples, _CHUNK_FRAMES):
        end = min(n_samples, start + _CHUNK_FRAMES)
        t = np.arange(start, end, dtype=np.float64) * inv_sr
        if fade_in_s > 0.0 and (start * inv_sr) < fade_in_s:
            m_in = t < fade_in_s
            u_in = np.clip(t[m_in] / fade_in_s, 0.0, 1.0)
            env[start:end][m_in] *= (u_in * u_in).astype(np.float32)
        if fade_out_s > 0.0 and (end * inv_sr) >= fade_out_st:
            m_out = t >= fade_out_st
            u_out = np.clip((t[m_out] - fade_out_st) / fade_out_s, 0.0, 1.0)
            env[start:end][m_out] *= (0.5 * (1.0 + np.cos(math.pi * u_out))).astype(np.float32)
    return env


def _estimate_true_peak_4x(stereo: np.ndarray) -> np.ndarray:
    """Estimate 4x-oversampled Catmull-Rom inter-sample true peak in bounded chunks."""
    n_samples = stereo.shape[0]
    tp_env = np.empty(n_samples, dtype=np.float32)
    win = np.zeros((_CHUNK_FRAMES + 3, 2), dtype=np.float64)
    for start in range(0, n_samples, _CHUNK_FRAMES):
        end = min(n_samples, start + _CHUNK_FRAMES)
        c = end - start
        left_src = max(0, start - 1)
        right_src = min(n_samples, end + 2)
        dst_off = 1 - (start - left_src)
        win[: c + 3].fill(0.0)
        win[dst_off : dst_off + (right_src - left_src)] = stereo[left_src:right_src]

        x0 = win[0:c]
        x1 = win[1 : c + 1]
        x2 = win[2 : c + 2]
        x3 = win[3 : c + 3]

        pk = np.abs(x1)
        np.maximum(pk, np.abs((-9.0 * x0 + 111.0 * x1 + 29.0 * x2 - 3.0 * x3) / 128.0), out=pk)
        np.maximum(pk, np.abs((-x0 + 9.0 * x1 + 9.0 * x2 - x3) / 16.0), out=pk)
        np.maximum(pk, np.abs((-3.0 * x0 + 29.0 * x1 + 111.0 * x2 - 9.0 * x3) / 128.0), out=pk)
        tp_env[start:end] = np.max(pk, axis=1).astype(np.float32)
    return tp_env


def _apply_true_peak_limiter(
    stereo: np.ndarray, ceiling: float = 0.815, sr: int = SR, out: np.ndarray | None = None
) -> np.ndarray:
    """Apply smooth lookahead true-peak limiting without altering quiet tails (`gain == 1.0`)."""
    tp_env = _estimate_true_peak_4x(stereo)
    if float(np.max(tp_env)) <= ceiling:
        if out is not None:
            if out is not stereo:
                np.copyto(out, stereo)
            return out
        return stereo

    n_samples = stereo.shape[0]
    g_req = np.minimum(np.float32(1.0), np.float32(ceiling) / np.maximum(tp_env, np.float32(1e-12)))
    del tp_env

    hop = 48  # 1 ms lookahead blocks at 48 kHz
    n_blk = max(1, (n_samples + hop - 1) // hop)
    pad_len = n_blk * hop - n_samples
    if pad_len > 0:
        g_padded = np.concatenate([g_req, np.ones(pad_len, dtype=np.float32)])
    else:
        g_padded = g_req
    g_blk = g_padded.reshape(n_blk, hop).min(axis=1).astype(np.float64)
    del g_padded

    g_ext = np.concatenate([np.ones(1, dtype=np.float64), g_blk, np.ones(2, dtype=np.float64)])
    g_la = np.minimum(
        np.minimum(g_ext[0:n_blk], g_ext[1 : n_blk + 1]),
        np.minimum(g_ext[2 : n_blk + 2], g_ext[3 : n_blk + 3]),
    )

    alpha_rel = 1.0 - math.exp(-1.0 / (0.040 * (float(sr) / hop)))
    g_smooth = np.empty(n_blk, dtype=np.float64)
    cur = 1.0
    for k in range(n_blk):
        target = float(g_la[k])
        if target < cur:
            cur = target
        else:
            cur += alpha_rel * (target - cur)
        g_smooth[k] = cur

    block_centers = (np.arange(n_blk, dtype=np.float64) + 0.5) * hop - 0.5
    dst = out if out is not None else np.empty_like(stereo)
    for start in range(0, n_samples, _CHUNK_FRAMES):
        end = min(n_samples, start + _CHUNK_FRAMES)
        g_interp = np.interp(np.arange(start, end, dtype=np.float64), block_centers, g_smooth)
        g_final = np.minimum(g_interp, g_req[start:end]).astype(np.float32)
        np.multiply(stereo[start:end], g_final[:, None], out=dst[start:end])
    return dst


def measure_tail_telemetry(pcm_i16: np.ndarray, sr: int = SR) -> tuple[float, float]:
    """Return `(tail_last_nonzero_s, tail_gap_to_eof_s)` for PCM16 sample array."""
    arr = np.asarray(pcm_i16)
    n_frames = int(arr.shape[0]) if arr.ndim >= 1 else 0
    if n_frames == 0:
        return 0.0, 0.0
    out_dur = n_frames / float(sr)
    mag = np.max(np.abs(arr), axis=1) if arr.ndim > 1 else np.abs(arr)
    nz = np.flatnonzero(mag > 0)
    last_nz_s = round((int(nz[-1]) + 1) / float(sr), 6) if len(nz) else 0.0
    gap_s = round(max(0.0, out_dur - last_nz_s), 6)
    return last_nz_s, gap_s


def mix_broadcast(voice_wav: Path, bgm_path: Path | None, duration_s: float, out_wav: Path,
                  target_lufs: float = -14.0, bgm_rel_db: float = -10.5) -> dict:
    dur = max(1.0, float(duration_s))
    n_samples = max(SR, int(round(dur * SR)))
    fade_in_s, fade_out_s, fade_out_st = compute_fade_params(dur)
    fade_in_curve = "qua"
    fade_out_curve = "hsin"
    out_wav.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="nw_mix_") as td:
        td_p = Path(td)
        voice_48k_wav = td_p / "voice_48k_stereo.wav"
        run([
            "ffmpeg", "-hide_banner", "-y",
            "-i", str(voice_wav),
            "-af", "aresample=48000,aformat=channel_layouts=stereo",
            "-ar", str(SR), "-ac", "2", "-c:a", "pcm_s16le",
            str(voice_48k_wav),
        ])
        mix_buf = _fit_exact_samples(_read_stereo_wav_f32(voice_48k_wav), n_samples)

        bgm_has_energy = False
        if bgm_path and bgm_path.exists():
            vm = measure_loudnorm(voice_wav, target_lufs=target_lufs)
            v_in_i = float(vm["input_i"])
            voice_pre_db = (
                round(max(-24.0, min(24.0, target_lufs - v_in_i)), 2)
                if (math.isfinite(v_in_i) and v_in_i > -60.0)
                else 0.0
            )
            if voice_pre_db != 0.0:
                mix_buf *= np.float32(10.0 ** (voice_pre_db / 20.0))

            # Step 1: Single-input decode + vocal-pocket EQ + subtle compression of active BGM.
            active_end = _probe_bgm_active_end(bgm_path)
            bgm_clean_wav = td_p / "bgm_clean.wav"
            clean_dur = min(active_end, dur + 0.5)
            run([
                "ffmpeg", "-hide_banner", "-y",
                "-i", str(bgm_path),
                "-af", (
                    f"aresample=48000,aformat=channel_layouts=stereo,asetpts=N/SR/TB,"
                    f"atrim=0:{clean_dur:.6f},asetpts=N/SR/TB,"
                    f"highpass=f=60,lowpass=f=10500,equalizer=f=2200:t=q:w=1.4:g=-2.5,"
                    f"acompressor=threshold=-20dB:ratio=2.5:attack=15:release=180:makeup=2"
                ),
                "-ar", str(SR), "-ac", "2", "-c:a", "pcm_s16le",
                str(bgm_clean_wav),
            ])
            bgm_arr = _loop_bgm_exact(_read_stereo_wav_f32(bgm_clean_wav), n_samples, sr=SR)
            bgm_eq_wav = td_p / "bgm_eq.wav"
            _write_stereo_wav_pcm16(bgm_eq_wav, bgm_arr, sr=SR)

            bm = measure_loudnorm(bgm_eq_wav, target_lufs=target_lufs)
            bm_i = float(bm["input_i"])
            bgm_has_energy = math.isfinite(bm_i) and bm_i > -60.0
            bgm_gain_adj = (
                round(target_lufs - bm_i + bgm_rel_db, 2)
                if bgm_has_energy
                else round(bgm_rel_db, 2)
            )

            # Step 2: Deterministic sample-exact ducking, hold, and qua/hsin fades in NumPy.
            sc_gain = _compute_sidechain_gain(mix_buf, fade_out_st, fade_out_s, sr=SR)
            fade_env = _compute_bgm_fade_envelope(
                n_samples, fade_in_s, fade_out_s, fade_out_st, sr=SR
            )
            bgm_gain_lin = np.float32(10.0 ** (bgm_gain_adj / 20.0))
            for start in range(0, n_samples, _CHUNK_FRAMES):
                end = min(n_samples, start + _CHUNK_FRAMES)
                env_blk = sc_gain[start:end] * fade_env[start:end] * bgm_gain_lin
                mix_buf[start:end] += bgm_arr[start:end] * env_blk[:, None]
            del bgm_arr, sc_gain, fade_env
        else:
            bgm_gain_adj = 0.0

        # Step 3: Closed-loop linear EBU R128 mastering + 4x true-peak ceiling (-1.5 dBTP).
        raw_mix = td_p / "mix_raw.wav"
        raw_peak = float(np.max(np.abs(mix_buf)))
        pre_scale = (0.95 / raw_peak) if raw_peak > 0.95 else 1.0
        pre_scale_db = 20.0 * math.log10(pre_scale)
        _write_stereo_wav_pcm16(raw_mix, mix_buf, sr=SR, scale=pre_scale)

        m = measure_loudnorm(raw_mix, target_lufs=target_lufs)
        in_i_scaled = float(m["input_i"])
        if math.isfinite(in_i_scaled) and in_i_scaled > -60.0:
            in_i_true = in_i_scaled - pre_scale_db
            gain_db = max(-24.0, min(24.0, target_lufs - in_i_true))
        else:
            gain_db = 0.0

        tp_limit = 0.815
        out_lufs: float | None = None
        out_tp: float | None = None
        tail_last_nonzero_s = 0.0
        tail_gap_to_eof_s = 0.0
        work_buf = np.empty_like(mix_buf)
        for _ in range(3):
            np.multiply(mix_buf, np.float32(10.0 ** (gain_db / 20.0)), out=work_buf)
            _apply_true_peak_limiter(work_buf, ceiling=tp_limit, sr=SR, out=work_buf)
            tail_last_nonzero_s, tail_gap_to_eof_s = _write_stereo_wav_pcm16(out_wav, work_buf, sr=SR)
            out_lufs, out_tp = _measure_ebur128(out_wav)
            lufs_ok = (
                out_lufs is None
                or not math.isfinite(out_lufs)
                or abs(out_lufs - target_lufs) <= 0.25
            )
            tp_ok = out_tp is None or not math.isfinite(out_tp) or out_tp <= -1.55
            if lufs_ok and tp_ok:
                break
            if not tp_ok and out_tp is not None:
                tp_limit *= 10.0 ** ((-1.70 - out_tp) / 20.0)
            if not lufs_ok and out_lufs is not None:
                adj = max(-6.0, min(6.0, target_lufs - out_lufs))
                gain_db = max(-24.0, min(24.0, gain_db + adj))
        del work_buf, mix_buf

    if bgm_path and bgm_path.exists() and bgm_has_energy:
        if tail_gap_to_eof_s > 0.35:
            raise RuntimeError(
                f"Premature BGM tail zeroing detected: tail_last_nonzero_s={tail_last_nonzero_s:.4f}s, "
                f"dur={dur:.4f}s, tail_gap_to_eof_s={tail_gap_to_eof_s:.4f}s (> 0.35s)"
            )
        if tail_gap_to_eof_s > 0.15:
            print(
                f"WARN: mix_broadcast tail_gap_to_eof_s={tail_gap_to_eof_s:.4f}s > 0.15s "
                f"(last_nonzero={tail_last_nonzero_s:.4f}s / dur={dur:.4f}s)",
                file=sys.stderr,
            )

    return {
        "out_wav": str(out_wav),
        "bgm_used": str(bgm_path) if (bgm_path and bgm_path.exists()) else None,
        "bgm_gain_adj_db": bgm_gain_adj,
        "duration_s": round(dur, 3),
        "fade_in_s": fade_in_s,
        "fade_out_s": fade_out_s,
        "fade_in_curve": fade_in_curve,
        "fade_out_curve": fade_out_curve,
        "target_lufs": target_lufs,
        "output_lufs": out_lufs,
        "output_tp_dbtp": out_tp,
        "pass1_input_i": m.get("input_i"),
        "pass1_input_tp": m.get("input_tp"),
        "tail_last_nonzero_s": tail_last_nonzero_s,
        "tail_gap_to_eof_s": tail_gap_to_eof_s,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--voice", required=True, help="Voice WAV (24kHz mono, -14 LUFS)")
    ap.add_argument("--bgm", default="", help="Optional BGM MP3/WAV path")
    ap.add_argument("--bgm-config", default="", help="Optional bgm_config.json generated by reel_v2.py build")
    ap.add_argument("--duration", type=float, required=True)
    ap.add_argument("--lufs", type=float, default=-14.0)
    ap.add_argument("--bgm-rel-db", type=float, default=-10.5)
    ap.add_argument("--out", required=True, help="Mastered 48kHz stereo WAV output")
    a = ap.parse_args()

    bgm_file = Path(a.bgm) if a.bgm else None
    if not bgm_file and a.bgm_config and Path(a.bgm_config).exists():
        cfg = json.loads(Path(a.bgm_config).read_text(encoding="utf-8"))
        if cfg.get("bgm_enabled") and cfg.get("bgm_path"):
            bgm_file = Path(cfg["bgm_path"])

    res = mix_broadcast(Path(a.voice), bgm_file, a.duration, Path(a.out),
                        target_lufs=a.lufs, bgm_rel_db=a.bgm_rel_db)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
