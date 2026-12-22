# Save as: C:\github\projects\hms-stem-cleaner\hms_dsp_v15_core.py
# Self-Test (All 3) : python.exe -u C:\github\projects\hms-stem-cleaner\hms_dsp_v15_core.py --self-test
# Single Func Test  : python.exe -u C:\github\projects\hms-stem-cleaner\hms_dsp_v15_core.py --self-test --func 3

import logging
import math
import os
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)

# Prefer SciPy zero-phase SOS filters & polyphase resampling; fall back cleanly to pure NumPy
try:
    from scipy.signal import butter, resample_poly, sosfilt, sosfiltfilt
    _HAS_SCIPY = True
except ImportError:
    _HAS_SCIPY = False

# ==============================================================================
# TRACK 6 (v1.9.0): 5-BAND MASTER FINISHING EQ & GENRE TONE PROFILES
# ==============================================================================
MASTER_EQ_MIN_DB = -6.0
MASTER_EQ_MAX_DB = 6.0
MASTER_EQ_TILT_MIN_DB = -3.0
MASTER_EQ_TILT_MAX_DB = 3.0
MASTER_EQ_MATCH_MAX_DB = 4.5

MASTER_EQ_BANDS: Tuple[Dict[str, object], ...] = (
    {"key": "v19_eq_low_db", "label": "Low / Sub", "type": "lowshelf", "freq_hz": 65.0, "q": 0.707, "range_hz": (35.0, 130.0)},
    {"key": "v19_eq_mud_db", "label": "Low-Mid Mud", "type": "peaking", "freq_hz": 280.0, "q": 1.10, "range_hz": (150.0, 500.0)},
    {"key": "v19_eq_presence_db", "label": "Mid Presence", "type": "peaking", "freq_hz": 2200.0, "q": 1.00, "range_hz": (1100.0, 3400.0)},
    {"key": "v19_eq_bite_db", "label": "Upper Bite", "type": "peaking", "freq_hz": 5000.0, "q": 1.20, "range_hz": (3400.0, 7500.0)},
    {"key": "v19_eq_air_db", "label": "Top-End Air", "type": "highshelf", "freq_hz": 11000.0, "q": 0.707, "range_hz": (7500.0, 16500.0)},
)

MASTER_EQ_PRESETS: Dict[str, Dict[str, object]] = {
    "flat": {
        "label": "Flat / Neutral",
        "description": "Zero EQ shaping (transparent pass-through).",
        "v19_eq_low_db": 0.0,
        "v19_eq_mud_db": 0.0,
        "v19_eq_presence_db": 0.0,
        "v19_eq_bite_db": 0.0,
        "v19_eq_air_db": 0.0,
        "v19_eq_tilt_db": 0.0,
    },
    "industrial_metal": {
        "label": "Industrial / Alt-Metal",
        "description": "Tight sub punch, scooped 280 Hz mud, 2.2-5 kHz vocal/guitar bite, controlled top.",
        "v19_eq_low_db": 1.5,
        "v19_eq_mud_db": -2.2,
        "v19_eq_presence_db": 1.2,
        "v19_eq_bite_db": 1.6,
        "v19_eq_air_db": 0.8,
        "v19_eq_tilt_db": 0.3,
    },
    "acoustic_rock": {
        "label": "Acoustic / Dynamic Rock",
        "description": "Natural warm low-mids, open acoustic body, silky 11 kHz air without scoop.",
        "v19_eq_low_db": 0.8,
        "v19_eq_mud_db": -1.0,
        "v19_eq_presence_db": 0.8,
        "v19_eq_bite_db": 0.5,
        "v19_eq_air_db": 1.6,
        "v19_eq_tilt_db": 0.2,
    },
    "dark_synth_pop": {
        "label": "Modern Dark Synth / Pop",
        "description": "Deep 65 Hz sub foundation, clean low-mids, glossy modern 11 kHz air.",
        "v19_eq_low_db": 2.2,
        "v19_eq_mud_db": -1.8,
        "v19_eq_presence_db": 0.6,
        "v19_eq_bite_db": 1.0,
        "v19_eq_air_db": 2.2,
        "v19_eq_tilt_db": 0.5,
    },
    "hiphop_sub": {
        "label": "Hip-Hop / Sub-Heavy",
        "description": "Weighty sub shelf, forward vocal clarity at 2.2 kHz, crisp top-end sheen.",
        "v19_eq_low_db": 2.8,
        "v19_eq_mud_db": -1.5,
        "v19_eq_presence_db": 1.5,
        "v19_eq_bite_db": 0.8,
        "v19_eq_air_db": 1.8,
        "v19_eq_tilt_db": 0.0,
    },
    "warm_vintage": {
        "label": "Warm Analog / Vintage",
        "description": "Gentle low-end analog bloom with smoothed upper-mid harshness.",
        "v19_eq_low_db": 1.4,
        "v19_eq_mud_db": 0.4,
        "v19_eq_presence_db": 0.5,
        "v19_eq_bite_db": -1.2,
        "v19_eq_air_db": -1.4,
        "v19_eq_tilt_db": -0.8,
    },
}


# ==============================================================================
# INTERNAL HELPERS: ZERO-PHASE FILTERS, 4x TRUE-PEAK & LOOKAHEAD GAIN COMPUTER
# ==============================================================================
def _extract_zero_phase_band(
    signal_1d: np.ndarray,
    sample_rate: int,
    band_low_hz: float,
    band_high_hz: float,
) -> Tuple[np.ndarray, str]:
    """Extracts [band_low_hz, band_high_hz] with zero phase shift."""
    nyquist = sample_rate * 0.5
    lo = max(20.0, min(float(band_low_hz), nyquist * 0.85))
    hi = max(lo + 50.0, min(float(band_high_hz), nyquist * 0.95))

    if _HAS_SCIPY and signal_1d.size > 64:
        sos = butter(2, [lo, hi], btype="bandpass", fs=sample_rate, output="sos")
        filtered = sosfiltfilt(sos, signal_1d.astype(np.float64))
        return filtered.astype(np.float32), "scipy_sosfiltfilt"

    n = signal_1d.size
    spec = np.fft.rfft(signal_1d.astype(np.float64))
    freqs = np.fft.rfftfreq(n, d=1.0 / float(sample_rate))

    mask = np.zeros_like(freqs, dtype=np.float64)
    mask[(freqs >= lo) & (freqs <= hi)] = 1.0

    lo_skirt_start = lo * 0.7071
    lo_zone = (freqs >= lo_skirt_start) & (freqs < lo)
    if np.any(lo_zone):
        t = (freqs[lo_zone] - lo_skirt_start) / max(lo - lo_skirt_start, 1e-6)
        mask[lo_zone] = 0.5 * (1.0 - np.cos(np.pi * t))

    hi_skirt_end = min(nyquist, hi * 1.4142)
    hi_zone = (freqs > hi) & (freqs <= hi_skirt_end)
    if np.any(hi_zone):
        t = (freqs[hi_zone] - hi) / max(hi_skirt_end - hi, 1e-6)
        mask[hi_zone] = 0.5 * (1.0 + np.cos(np.pi * t))

    return np.fft.irfft(spec * mask, n=n).astype(np.float32), "numpy_rfft_fallback"


def _extract_zero_phase_lowpass(
    signal_1d: np.ndarray,
    sample_rate: int,
    cutoff_hz: float,
) -> Tuple[np.ndarray, str]:
    """Zero-phase 24 dB/oct Linkwitz-Riley-equivalent low-pass filter."""
    nyquist = sample_rate * 0.5
    fc = max(30.0, min(float(cutoff_hz), nyquist * 0.45))

    if _HAS_SCIPY and signal_1d.size > 64:
        sos = butter(2, fc, btype="lowpass", fs=sample_rate, output="sos")
        low = sosfiltfilt(sos, signal_1d.astype(np.float64))
        return low.astype(np.float32), "scipy_lr4_sosfiltfilt"

    n = signal_1d.size
    spec = np.fft.rfft(signal_1d.astype(np.float64))
    freqs = np.fft.rfftfreq(n, d=1.0 / float(sample_rate))
    mask = 1.0 / (1.0 + np.power(freqs / fc, 4))
    return np.fft.irfft(spec * mask, n=n).astype(np.float32), "numpy_lr4_rfft_fallback"


def _apply_zero_phase_highpass(
    signal_1d: np.ndarray,
    sample_rate: int,
    cutoff_hz: float,
) -> np.ndarray:
    """Zero-phase 24 dB/oct sub-sonic rumble high-pass filter."""
    if cutoff_hz <= 0.0:
        return signal_1d
    nyquist = sample_rate * 0.5
    fc = max(10.0, min(float(cutoff_hz), nyquist * 0.25))

    if _HAS_SCIPY and signal_1d.size > 64:
        sos = butter(2, fc, btype="highpass", fs=sample_rate, output="sos")
        return sosfiltfilt(sos, signal_1d.astype(np.float64)).astype(np.float32)

    n = signal_1d.size
    spec = np.fft.rfft(signal_1d.astype(np.float64))
    freqs = np.fft.rfftfreq(n, d=1.0 / float(sample_rate))
    ratio = np.where(freqs > 0.0, fc / np.maximum(freqs, 1e-6), 1e6)
    mask = 1.0 / (1.0 + np.power(ratio, 4))
    mask[0] = 0.0
    return np.fft.irfft(spec * mask, n=n).astype(np.float32)


def _compute_chunked_true_peak_envelope(
    stereo: np.ndarray,
    sample_rate: int,
    oversample: int = 4,
) -> Tuple[np.ndarray, float, str]:
    """Computes stereo-linked 1x True Peak envelope in 2-second overlapped chunks."""
    n_samples = stereo.shape[0]
    os_factor = max(1, int(oversample))
    if os_factor == 1:
        env = np.max(np.abs(stereo), axis=1).astype(np.float32)
        return env, float(np.max(env)) if env.size else 0.0, "1x_sample_peak"

    chunk_len = max(4096, int(sample_rate * 2))
    pad = 256
    tp_env = np.empty(n_samples, dtype=np.float32)
    global_tp = 0.0
    backend = "scipy_resample_poly" if _HAS_SCIPY else "numpy_fft_sinc"

    for start in range(0, n_samples, chunk_len):
        end = min(n_samples, start + chunk_len)
        cur_len = end - start

        src_start = max(0, start - pad)
        src_end = min(n_samples, end + pad)
        left_zeros = pad - (start - src_start)
        right_zeros = pad - (src_end - end)

        block = stereo[src_start:src_end]
        if left_zeros > 0 or right_zeros > 0:
            block = np.pad(block, ((left_zeros, right_zeros), (0, 0)), mode="constant")

        if _HAS_SCIPY:
            os_block = resample_poly(block.astype(np.float64), up=os_factor, down=1, axis=0)
        else:
            m = block.shape[0]
            even_pad = 1 if (m % 2 == 1) else 0
            b_fft = np.pad(block, ((0, even_pad), (0, 0)), mode="constant") if even_pad else block
            m_even = b_fft.shape[0]
            spec = np.fft.rfft(b_fft.astype(np.float64), axis=0)
            m_os = m_even * os_factor
            spec_os = np.zeros((m_os // 2 + 1, 2), dtype=np.complex128)
            spec_os[: spec.shape[0], :] = spec
            spec_os[spec.shape[0] - 1, :] *= 0.5
            os_block = np.fft.irfft(spec_os, n=m_os, axis=0) * float(os_factor)

        crop_start = pad * os_factor
        crop_end = (pad + cur_len) * os_factor
        cropped = os_block[crop_start:crop_end]
        stereo_max = np.max(np.abs(cropped), axis=1)
        per_sample_tp = np.max(stereo_max.reshape(cur_len, os_factor), axis=1).astype(np.float32)

        tp_env[start:end] = per_sample_tp
        blk_peak = float(np.max(per_sample_tp))
        if blk_peak > global_tp:
            global_tp = blk_peak

    return tp_env, global_tp, backend


def _build_limiter_gain_curve(
    tp_env: np.ndarray,
    sample_rate: int,
    ceiling_lin: float,
    lookahead_ms: float,
    release_ms: float,
) -> np.ndarray:
    """
    Computes a click-free lookahead + exponential-release gain curve in [0.0, 1.0].
    Regions whose True Peak stays below `ceiling_lin` receive an exact 1.0 multiplier.
    """
    n_samples = tp_env.size
    hop = max(8, int(round(sample_rate * 0.001)))  # 1.0 ms frames
    hop_sec = hop / float(sample_rate)
    n_frames = int(math.ceil(n_samples / float(hop)))

    pad_len = n_frames * hop - n_samples
    tp_padded = np.pad(tp_env, (0, pad_len), mode="constant") if pad_len > 0 else tp_env
    frame_tp = np.max(tp_padded.reshape(n_frames, hop), axis=1)

    # Lookahead peak hold so causal attack finishes BEFORE each transient arrives
    la_frames = max(2, int(math.ceil(max(1.0, float(lookahead_ms)))))
    held = frame_tp.copy()
    for offset in range(-1, la_frames + 1):
        if offset == 0:
            continue
        if offset > 0 and offset < n_frames:
            held[:-offset] = np.maximum(held[:-offset], frame_tp[offset:])
        elif offset < 0:
            shift = -offset
            if shift < n_frames:
                held[shift:] = np.maximum(held[shift:], frame_tp[:-shift])

    # Smooth exponential release across held control frames
    rel_coeff = math.exp(-hop_sec / max(release_ms / 1000.0, 1e-3))
    rel_env = np.empty(n_frames, dtype=np.float32)
    env_val = 0.0
    for idx in range(n_frames):
        cur = float(held[idx])
        if cur >= env_val:
            env_val = cur
        else:
            env_val = cur + rel_coeff * (env_val - cur)
        rel_env[idx] = env_val

    raw_gain = np.minimum(1.0, ceiling_lin / np.maximum(rel_env, 1e-12)).astype(np.float64)

    # Causal moving-average attack ramp; snap >= 0.999999 back to exact 1.0 for bit-exact quiet bypass
    kernel = np.full(la_frames, 1.0 / float(la_frames), dtype=np.float64)
    padded_g = np.pad(raw_gain, (la_frames - 1, 0), constant_values=1.0)
    smooth_gain_frames = np.convolve(padded_g, kernel, mode="valid")
    smooth_gain_frames = np.where(smooth_gain_frames >= 0.999999, 1.0, smooth_gain_frames)

    frame_centers = np.minimum(n_samples - 1, (np.arange(n_frames, dtype=np.float64) + 0.5) * hop)
    sample_gain = np.interp(np.arange(n_samples, dtype=np.float64), frame_centers, smooth_gain_frames)
    sample_gain = np.where(sample_gain >= 0.999999, 1.0, sample_gain).astype(np.float32)
    return sample_gain


# ==============================================================================
# FUNCTION 1: VOICE-ACTIVATED DYNAMIC MUSIC DUCKING (SOLO-SAFE CARVING)
# ==============================================================================
def apply_voice_activated_music_ducking(
    music_stereo: np.ndarray,
    vocals_stereo: np.ndarray,
    sample_rate: int,
    threshold_db: float = -34.0,
    knee_range_db: float = 18.0,
    max_duck_db: float = -3.5,
    attack_ms: float = 15.0,
    release_ms: float = 140.0,
    band_low_hz: float = 350.0,
    band_high_hz: float = 3600.0,
    side_duck_ratio: float = 0.30,
) -> Tuple[np.ndarray, Dict[str, object]]:
    """
    Dynamically carves a vocal presence pocket out of the Music bus ONLY while the
    isolated Vocals stem is active above `threshold_db`.
    """
    print("=" * 75)
    print(
        f"[RUN] Function 1 (apply_voice_activated_music_ducking): "
        f"band={band_low_hz:.0f}-{band_high_hz:.0f} Hz | thresh={threshold_db:.1f} dB | "
        f"max_duck={-abs(max_duck_db):.2f} dB | atk={attack_ms:.0f}ms rel={release_ms:.0f}ms"
    )
    print("=" * 75)

    try:
        music = np.asarray(music_stereo, dtype=np.float32)
        if music.ndim != 2 or music.shape[1] != 2 or music.shape[0] == 0:
            raise ValueError(f"music_stereo must have non-empty shape (N, 2), got {music.shape}")
        n_samples = music.shape[0]

        vocals = np.asarray(vocals_stereo, dtype=np.float32)
        if vocals.ndim == 2 and vocals.shape[1] >= 1:
            vocal_mono = np.mean(vocals, axis=1)
        elif vocals.ndim == 1:
            vocal_mono = vocals
        else:
            raise ValueError(f"vocals_stereo must be 1D or 2D, got {vocals.shape}")

        if vocal_mono.size < n_samples:
            vocal_mono = np.pad(vocal_mono, (0, n_samples - vocal_mono.size), mode="constant")
        elif vocal_mono.size > n_samples:
            vocal_mono = vocal_mono[:n_samples]

        duck_db_neg = -abs(float(max_duck_db))
        side_ratio = float(np.clip(side_duck_ratio, 0.0, 1.0))
        knee_span = max(1.0, float(knee_range_db))

        hop_samples = max(16, int(round(sample_rate * 0.005)))
        hop_sec = hop_samples / float(sample_rate)
        n_frames = int(math.ceil(n_samples / float(hop_samples)))

        pad_len = n_frames * hop_samples - n_samples
        v_padded = np.pad(vocal_mono, (0, pad_len), mode="constant") if pad_len > 0 else vocal_mono
        v_frames = v_padded.reshape(n_frames, hop_samples)

        frame_rms = np.sqrt(np.mean(v_frames * v_frames, axis=1) + 1e-18)
        frame_db = 20.0 * np.log10(frame_rms + 1e-12)
        raw_activity = np.clip((frame_db - float(threshold_db)) / knee_span, 0.0, 1.0)

        alpha_atk = 1.0 - math.exp(-hop_sec / max(attack_ms / 1000.0, 1e-4))
        alpha_rel = 1.0 - math.exp(-hop_sec / max(release_ms / 1000.0, 1e-4))

        smooth_activity = np.empty(n_frames, dtype=np.float32)
        env_state = 0.0
        for idx in range(n_frames):
            target = float(raw_activity[idx])
            coeff = alpha_atk if target > env_state else alpha_rel
            env_state += coeff * (target - env_state)
            if env_state < 1e-5 and target == 0.0:
                env_state = 0.0
            smooth_activity[idx] = env_state

        frame_centers = np.minimum(n_samples - 1, (np.arange(n_frames, dtype=np.float64) + 0.5) * hop_samples)
        sample_env = np.interp(np.arange(n_samples, dtype=np.float64), frame_centers, smooth_activity).astype(np.float32)

        active_mask = sample_env > 0.02
        vocal_active_pct = round(float(np.mean(active_mask)) * 100.0, 2)

        if float(np.max(sample_env)) <= 1e-5:
            stats = {
                "filter_backend": "bypass_no_vocal_activity",
                "vocal_active_pct": 0.0,
                "avg_mid_duck_db_when_active": 0.0,
                "peak_mid_duck_db": 0.0,
                "peak_side_duck_db": 0.0,
            }
            print("[INFO] Vocals stayed below threshold — Music bus passed through untouched.")
            return music.copy(), stats

        mid = 0.5 * (music[:, 0] + music[:, 1])
        side = 0.5 * (music[:, 0] - music[:, 1])

        mid_band, backend_name = _extract_zero_phase_band(mid, sample_rate, band_low_hz, band_high_hz)
        side_band, _ = _extract_zero_phase_band(side, sample_rate, band_low_hz, band_high_hz)

        mid_duck_db_curve = duck_db_neg * sample_env
        side_duck_db_curve = (duck_db_neg * side_ratio) * sample_env

        mid_gain = np.power(10.0, mid_duck_db_curve / 20.0).astype(np.float32)
        side_gain = np.power(10.0, side_duck_db_curve / 20.0).astype(np.float32)

        mid_out = mid - (1.0 - mid_gain) * mid_band
        side_out = side - (1.0 - side_gain) * side_band

        out_stereo = np.empty_like(music, dtype=np.float32)
        out_stereo[:, 0] = mid_out + side_out
        out_stereo[:, 1] = mid_out - side_out

        avg_active_duck = round(float(np.mean(mid_duck_db_curve[active_mask])), 2) if np.any(active_mask) else 0.0
        peak_mid_duck = round(float(np.min(mid_duck_db_curve)), 2)
        peak_side_duck = round(float(np.min(side_duck_db_curve)), 2)

        stats = {
            "filter_backend": backend_name,
            "vocal_active_pct": vocal_active_pct,
            "avg_mid_duck_db_when_active": avg_active_duck,
            "peak_mid_duck_db": peak_mid_duck,
            "peak_side_duck_db": peak_side_duck,
        }
        print(
            f"[SUCCESS] Voice-Activated Ducking complete ({backend_name}) -> "
            f"Vocals active {vocal_active_pct:.1f}% | Avg Mid carve {avg_active_duck:.2f} dB | "
            f"Peak Mid {peak_mid_duck:.2f} dB | Peak Side {peak_side_duck:.2f} dB"
        )
        return out_stereo, stats
    except Exception:
        print("[ERROR] Function 1 (apply_voice_activated_music_ducking) failed:")
        print(traceback.format_exc())
        raise


# ==============================================================================
# FUNCTION 2: SUB-145 Hz BASS MONO & LOW-END WEIGHT RECOVERY
# ==============================================================================
def apply_sub_bass_mono_and_weight(
    stereo_audio: np.ndarray,
    sample_rate: int,
    crossover_hz: float = 145.0,
    mono_blend: float = 1.0,
    sub_weight_db: float = 1.0,
    sub_rumble_hpf_hz: float = 25.0,
) -> Tuple[np.ndarray, Dict[str, object]]:
    """
    Splits stereo audio at `crossover_hz` via a zero-phase 24 dB/oct crossover,
    collapses sub-crossover Side energy to mono, filters sub-25 Hz rumble, and
    restores gentle low-end weight while leaving >145 Hz stereo width untouched.
    """
    clamped_blend = float(np.clip(mono_blend, 0.0, 1.0))
    clamped_weight = float(np.clip(sub_weight_db, -3.0, 3.0))

    print("=" * 75)
    print(
        f"[RUN] Function 2 (apply_sub_bass_mono_and_weight): "
        f"xover={crossover_hz:.1f} Hz | mono_blend={clamped_blend*100:.0f}% | "
        f"sub_weight={clamped_weight:+.2f} dB | rumble_hpf={sub_rumble_hpf_hz:.1f} Hz"
    )
    print("=" * 75)

    try:
        audio = np.asarray(stereo_audio, dtype=np.float32)
        if audio.ndim != 2 or audio.shape[1] != 2 or audio.shape[0] == 0:
            raise ValueError(f"stereo_audio must have non-empty shape (N, 2), got {audio.shape}")

        low_l, backend_name = _extract_zero_phase_lowpass(audio[:, 0], sample_rate, crossover_hz)
        low_r, _ = _extract_zero_phase_lowpass(audio[:, 1], sample_rate, crossover_hz)

        high_l = audio[:, 0] - low_l
        high_r = audio[:, 1] - low_r

        denom_before = float(np.sqrt(np.sum(low_l.astype(np.float64) ** 2) * np.sum(low_r.astype(np.float64) ** 2))) + 1e-18
        corr_before = round(float(np.sum(low_l.astype(np.float64) * low_r.astype(np.float64)) / denom_before), 4)

        mid_low = 0.5 * (low_l + low_r)
        side_low = 0.5 * (low_l - low_r)
        side_rms_before = float(np.sqrt(np.mean(side_low * side_low) + 1e-18))

        if sub_rumble_hpf_hz > 0.0:
            mid_low = _apply_zero_phase_highpass(mid_low, sample_rate, sub_rumble_hpf_hz)

        weight_lin = float(10.0 ** (clamped_weight / 20.0))
        mid_low_out = mid_low * weight_lin
        side_low_out = side_low * (1.0 - clamped_blend)

        new_low_l = mid_low_out + side_low_out
        new_low_r = mid_low_out - side_low_out

        out_stereo = np.empty_like(audio, dtype=np.float32)
        out_stereo[:, 0] = high_l + new_low_l
        out_stereo[:, 1] = high_r + new_low_r

        side_rms_after = float(np.sqrt(np.mean(side_low_out * side_low_out) + 1e-18))
        side_red_db = round(20.0 * math.log10((side_rms_after + 1e-12) / (side_rms_before + 1e-12)), 2)

        denom_after = float(np.sqrt(np.sum(new_low_l.astype(np.float64) ** 2) * np.sum(new_low_r.astype(np.float64) ** 2))) + 1e-18
        corr_after = round(float(np.sum(new_low_l.astype(np.float64) * new_low_r.astype(np.float64)) / denom_after), 4)

        stats = {
            "filter_backend": backend_name,
            "crossover_hz": float(crossover_hz),
            "mono_blend": clamped_blend,
            "sub_weight_db": clamped_weight,
            "low_phase_corr_before": corr_before,
            "low_phase_corr_after": corr_after,
            "low_side_reduction_db": side_red_db,
        }
        print(
            f"[SUCCESS] Sub-Bass Mono & Weight complete ({backend_name}) -> "
            f"Low Phase Corr: {corr_before:+.3f} -> {corr_after:+.3f} | "
            f"Low Side Cut: {side_red_db:+.1f} dB | Sub Weight: {clamped_weight:+.2f} dB"
        )
        return out_stereo, stats
    except Exception:
        print("[ERROR] Function 2 (apply_sub_bass_mono_and_weight) failed:")
        print(traceback.format_exc())
        raise


# ==============================================================================
# FUNCTION 3: 4x OVERSAMPLED TRUE-PEAK LOOKAHEAD LIMITER (-0.5 / -1.0 dBTP)
# ==============================================================================
def apply_true_peak_limiter(
    stereo_audio: np.ndarray,
    sample_rate: int,
    ceiling_dbtp: float = -0.5,
    input_drive_db: float = 0.0,
    lookahead_ms: float = 3.0,
    release_ms: float = 65.0,
    oversample: int = 4,
) -> Tuple[np.ndarray, Dict[str, object]]:
    """
    Transparent stereo-linked 4x oversampled True-Peak lookahead limiter.
    Uses a localized second catch pass if modulation nudges the ceiling so quiet
    passages remain 100% bit-exact (zero global trim).
    """
    safe_ceiling_dbtp = min(-0.1, float(ceiling_dbtp))
    ceiling_lin = float(10.0 ** (safe_ceiling_dbtp / 20.0))
    drive_lin = float(10.0 ** (float(input_drive_db) / 20.0))
    os_factor = max(1, int(oversample))

    print("=" * 75)
    print(
        f"[RUN] Function 3 (apply_true_peak_limiter): "
        f"ceiling={safe_ceiling_dbtp:.2f} dBTP | drive={input_drive_db:+.2f} dB | "
        f"lookahead={lookahead_ms:.1f}ms | release={release_ms:.0f}ms | {os_factor}x OS"
    )
    print("=" * 75)

    try:
        audio = np.asarray(stereo_audio, dtype=np.float32)
        if audio.ndim != 2 or audio.shape[1] != 2 or audio.shape[0] == 0:
            raise ValueError(f"stereo_audio must have non-empty shape (N, 2), got {audio.shape}")

        driven = (audio * drive_lin).astype(np.float32) if abs(input_drive_db) > 1e-6 else audio.copy()
        in_sample_peak_db = round(20.0 * math.log10(float(np.max(np.abs(driven))) + 1e-12), 2)

        # 1. Measure 4x oversampled True Peak envelope across entire track
        tp_env, in_tp_lin, os_backend = _compute_chunked_true_peak_envelope(driven, sample_rate, os_factor)
        in_tp_dbtp = round(20.0 * math.log10(in_tp_lin + 1e-12), 2)

        if in_tp_lin <= ceiling_lin:
            stats = {
                "oversample_backend": os_backend,
                "oversample_factor": os_factor,
                "ceiling_dbtp": safe_ceiling_dbtp,
                "input_sample_peak_dbfs": in_sample_peak_db,
                "input_true_peak_dbtp": in_tp_dbtp,
                "output_sample_peak_dbfs": in_sample_peak_db,
                "output_true_peak_dbtp": in_tp_dbtp,
                "max_gain_reduction_db": 0.0,
                "engaged_pct": 0.0,
            }
            print(f"[INFO] Input True Peak ({in_tp_dbtp:+.2f} dBTP) already below ceiling ({safe_ceiling_dbtp:.2f} dBTP) — zero GR.")
            return driven, stats

        # 2. Primary transparent lookahead/release pass
        total_gain = _build_limiter_gain_curve(tp_env, sample_rate, ceiling_lin, lookahead_ms, release_ms)
        out_stereo = (driven * total_gain[:, None]).astype(np.float32)

        # 3. Verify 4x True Peak & apply LOCALIZED catch pass only where overshoot occurred (quiet areas stay exact 1.0)
        out_tp_env, out_tp_lin, _ = _compute_chunked_true_peak_envelope(out_stereo, sample_rate, os_factor)
        for _ in range(2):
            if out_tp_lin <= ceiling_lin:
                break
            catch_gain = _build_limiter_gain_curve(
                out_tp_env,
                sample_rate,
                ceiling_lin * 0.997,  # -0.026 dB localized safety margin only on overshoot bursts
                lookahead_ms=2.0,
                release_ms=35.0,
            )
            out_stereo = (out_stereo * catch_gain[:, None]).astype(np.float32)
            total_gain = (total_gain * catch_gain).astype(np.float32)
            out_tp_env, out_tp_lin, _ = _compute_chunked_true_peak_envelope(out_stereo, sample_rate, os_factor)

        out_sample_peak_db = round(20.0 * math.log10(float(np.max(np.abs(out_stereo))) + 1e-12), 2)
        out_tp_dbtp = round(20.0 * math.log10(out_tp_lin + 1e-12), 2)
        max_gr_db = round(20.0 * math.log10(float(np.min(total_gain)) + 1e-12), 2)
        engaged_pct = round(float(np.mean(total_gain < 0.995)) * 100.0, 2)

        stats = {
            "oversample_backend": os_backend,
            "oversample_factor": os_factor,
            "ceiling_dbtp": safe_ceiling_dbtp,
            "input_sample_peak_dbfs": in_sample_peak_db,
            "input_true_peak_dbtp": in_tp_dbtp,
            "output_sample_peak_dbfs": out_sample_peak_db,
            "output_true_peak_dbtp": out_tp_dbtp,
            "max_gain_reduction_db": max_gr_db,
            "engaged_pct": engaged_pct,
        }
        print(
            f"[SUCCESS] True-Peak Limiter complete ({os_backend}) -> "
            f"In: {in_tp_dbtp:+.2f} dBTP -> Out: {out_tp_dbtp:+.2f} dBTP (Sample {out_sample_peak_db:+.2f} dBFS) | "
            f"Max GR: {max_gr_db:.2f} dB | Active: {engaged_pct:.1f}%"
        )
        return out_stereo, stats
    except Exception:
        print("[ERROR] Function 3 (apply_true_peak_limiter) failed:")
        print(traceback.format_exc())
        raise


# ==============================================================================
# FUNCTION 4: IN-MEMORY AUTO-TARGET LUFS STAGE (PRE-LIMITER BS.1770-4 MAKEUP)
# ==============================================================================
AUTO_LUFS_MIN_TARGET: float = -20.0
AUTO_LUFS_MAX_TARGET: float = -10.0
AUTO_LUFS_DEFAULT_TARGET: float = -16.0
AUTO_LUFS_MAX_MAKEUP_DB: float = 12.0
AUTO_LUFS_SILENCE_FLOOR_LUFS: float = -60.0


def apply_auto_target_lufs(
    stereo_audio: np.ndarray,
    sample_rate: int,
    target_lufs: float = AUTO_LUFS_DEFAULT_TARGET,
    enabled: bool = True,
    max_makeup_db: float = AUTO_LUFS_MAX_MAKEUP_DB,
    silence_floor_lufs: float = AUTO_LUFS_SILENCE_FLOOR_LUFS,
) -> Tuple[np.ndarray, Dict[str, object]]:
    """Measure pre-limiter BS.1770-4 stereo loudness and apply clamped in-memory makeup gain.

    Designed to sit directly before ``apply_true_peak_limiter()`` in both
    ``2. Full Live Clean`` and ``3. Glue Master Only`` so rendered masters hit
    ``target_lufs`` without extra disk reglues while strictly respecting the
    subsequent 4x true-peak ceiling.

    Args:
        stereo_audio: Stereo float32 buffer of shape ``(N, 2)``.
        sample_rate: Audio sample rate in Hz.
        target_lufs: Desired integrated stereo loudness in LUFS (clamped ``-20.0`` to ``-10.0``).
        enabled: When ``False``, returns an unchanged float32 copy (legacy passthrough).
        max_makeup_db: Symmetric makeup clamp in dB (default ``12.0`` -> ``[-12.0, +12.0]``).
        silence_floor_lufs: Buffers below this threshold skip makeup gain safely (default ``-60.0``).

    Returns:
        Tuple ``(adjusted_stereo_nx2, stats_dict)``.
    """
    try:
        audio = np.asarray(stereo_audio, dtype=np.float32)
        if audio.ndim != 2 or audio.shape[1] != 2 or audio.shape[0] == 0:
            raise ValueError(f"stereo_audio must have non-empty shape (N, 2), got {audio.shape}")
        sr_int = int(sample_rate)
        if sr_int <= 0:
            raise ValueError(f"sample_rate must be positive, got {sample_rate}")

        safe_target = max(AUTO_LUFS_MIN_TARGET, min(AUTO_LUFS_MAX_TARGET, float(target_lufs)))
        safe_clamp = abs(float(max_makeup_db))

        if not bool(enabled):
            stats: Dict[str, object] = {
                "enabled": False,
                "applied": False,
                "skipped_reason": "disabled",
                "pre_limiter_lufs": None,
                "target_lufs": round(safe_target, 2),
                "makeup_db": 0.0,
                "gain_linear": 1.0,
            }
            return audio.copy(), stats

        from hms_wav_telemetry import compute_k_weighted_lufs_stereo

        pre_lufs = float(compute_k_weighted_lufs_stereo(audio[:, 0], audio[:, 1], sr_int))
        if not math.isfinite(pre_lufs) or pre_lufs < float(silence_floor_lufs):
            print(
                f"[INFO] Auto-Target LUFS: buffer is near-silent (pre={pre_lufs:.2f} LUFS < "
                f"{float(silence_floor_lufs):.1f} LUFS) — skipping makeup gain."
            )
            stats = {
                "enabled": True,
                "applied": False,
                "skipped_reason": "near_silent",
                "pre_limiter_lufs": round(pre_lufs, 2) if math.isfinite(pre_lufs) else -70.0,
                "target_lufs": round(safe_target, 2),
                "makeup_db": 0.0,
                "gain_linear": 1.0,
            }
            return audio.copy(), stats

        raw_makeup = safe_target - pre_lufs
        makeup_db = max(-safe_clamp, min(safe_clamp, raw_makeup))
        gain_lin = float(10.0 ** (makeup_db / 20.0))
        adjusted = np.ascontiguousarray(audio * gain_lin, dtype=np.float32)

        print(
            f"[INFO] Auto-Target LUFS: pre={pre_lufs:.2f} -> target={safe_target:.2f} "
            f"(makeup {makeup_db:+.2f} dB)"
        )
        stats = {
            "enabled": True,
            "applied": True,
            "skipped_reason": "",
            "pre_limiter_lufs": round(pre_lufs, 2),
            "target_lufs": round(safe_target, 2),
            "makeup_db": round(makeup_db, 2),
            "gain_linear": round(gain_lin, 6),
        }
        return adjusted, stats
    except Exception:
        print("[ERROR] Function 4 (apply_auto_target_lufs) failed:")
        print(traceback.format_exc())
        raise


# ==============================================================================
# FUNCTION 5: 5-BAND MASTER FINISHING EQ + TONE TILT (RBJ BIQUAD / WEB-AUDIO MATCH)
# ==============================================================================
def normalize_master_eq_params(eq_params: Optional[Dict[str, object]] = None) -> Dict[str, object]:
    """Normalize and safely clamp Track 6 Master Finishing EQ parameters.

    Parameters:
        eq_params: Optional dictionary containing ``v19_master_eq_enable``,
            ``v19_master_eq_preset``, band gain keys (``v19_eq_*_db``), and
            ``v19_eq_match_strength``.

    Returns:
        Normalized dictionary with safe numeric bounds and valid preset string.
    """
    src = eq_params if isinstance(eq_params, dict) else {}
    raw_preset = str(src.get("v19_master_eq_preset", "flat") or "flat").strip().lower()
    valid_presets = set(MASTER_EQ_PRESETS.keys()) | {"custom", "matched_slot_a"}
    preset = raw_preset if raw_preset in valid_presets else "flat"

    def _safe_float(val: object, low: float, high: float, default: float = 0.0, decimals: int = 2) -> float:
        if isinstance(val, bool) or val is None:
            return default
        try:
            num = float(val)
            if not math.isfinite(num):
                return default
        except (TypeError, ValueError):
            return default
        return round(max(low, min(high, num)), decimals)

    preset_defaults = MASTER_EQ_PRESETS.get(preset, MASTER_EQ_PRESETS["flat"])
    out: Dict[str, object] = {
        "v19_master_eq_enable": bool(src.get("v19_master_eq_enable", False)),
        "v19_master_eq_preset": preset,
        "v19_eq_match_strength": _safe_float(src.get("v19_eq_match_strength", 75.0), 0.0, 100.0, default=75.0, decimals=1),
    }
    for band in MASTER_EQ_BANDS:
        key = str(band["key"])
        fallback = float(preset_defaults.get(key, 0.0)) if key not in src else 0.0
        raw_val = src.get(key, fallback)
        out[key] = _safe_float(raw_val, MASTER_EQ_MIN_DB, MASTER_EQ_MAX_DB, default=0.0, decimals=2)

    tilt_fallback = float(preset_defaults.get("v19_eq_tilt_db", 0.0)) if "v19_eq_tilt_db" not in src else 0.0
    out["v19_eq_tilt_db"] = _safe_float(
        src.get("v19_eq_tilt_db", tilt_fallback),
        MASTER_EQ_TILT_MIN_DB,
        MASTER_EQ_TILT_MAX_DB,
        default=0.0,
        decimals=2,
    )
    return out


def _rbj_biquad_sos(
    filter_type: str,
    freq_hz: float,
    gain_db: float,
    q: float,
    sample_rate: int,
) -> np.ndarray:
    """Compute a single RBJ Audio EQ Cookbook SOS section matching Web Audio ``BiquadFilterNode``.

    Parameters:
        filter_type: One of ``"lowshelf"``, ``"highshelf"``, or ``"peaking"``.
        freq_hz: Center or shelf corner frequency in Hz.
        gain_db: Boost/cut gain in decibels.
        q: Filter Q factor (used by ``"peaking"``; shelves use Web Audio S=1.0 slope).
        sample_rate: Audio sample rate in Hz.

    Returns:
        1D ``float64`` array ``[b0, b1, b2, 1.0, a1, a2]`` suitable for ``scipy.signal.sosfilt``.
    """
    nyquist = float(sample_rate) * 0.5
    fc = max(15.0, min(float(freq_hz), nyquist * 0.92))
    g_db = float(gain_db)
    if abs(g_db) < 1e-4:
        return np.array([1.0, 0.0, 0.0, 1.0, 0.0, 0.0], dtype=np.float64)

    a_amp = 10.0 ** (g_db / 40.0)
    w0 = 2.0 * math.pi * fc / float(sample_rate)
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)

    if filter_type == "peaking":
        safe_q = max(0.15, float(q))
        alpha = sin_w0 / (2.0 * safe_q)
        b0 = 1.0 + alpha * a_amp
        b1 = -2.0 * cos_w0
        b2 = 1.0 - alpha * a_amp
        a0 = 1.0 + alpha / a_amp
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha / a_amp
    elif filter_type == "lowshelf":
        # Web Audio BiquadFilterNode lowshelf uses slope S=1.0 -> 2*sqrt(A)*alpha = sqrt(2*A)*sin(w0)
        beta = math.sqrt(2.0 * a_amp) * sin_w0
        b0 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cos_w0 + beta)
        b1 = 2.0 * a_amp * ((a_amp - 1.0) - (a_amp + 1.0) * cos_w0)
        b2 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cos_w0 - beta)
        a0 = (a_amp + 1.0) + (a_amp - 1.0) * cos_w0 + beta
        a1 = -2.0 * ((a_amp - 1.0) + (a_amp + 1.0) * cos_w0)
        a2 = (a_amp + 1.0) + (a_amp - 1.0) * cos_w0 - beta
    elif filter_type == "highshelf":
        beta = math.sqrt(2.0 * a_amp) * sin_w0
        b0 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cos_w0 + beta)
        b1 = -2.0 * a_amp * ((a_amp - 1.0) + (a_amp + 1.0) * cos_w0)
        b2 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cos_w0 - beta)
        a0 = (a_amp + 1.0) - (a_amp - 1.0) * cos_w0 + beta
        a1 = 2.0 * ((a_amp - 1.0) - (a_amp + 1.0) * cos_w0)
        a2 = (a_amp + 1.0) - (a_amp - 1.0) * cos_w0 - beta
    else:
        raise ValueError(f"Unsupported biquad filter_type: {filter_type!r}")

    return np.array([b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0], dtype=np.float64)


def _apply_sos_numpy_fallback(stereo_nx2: np.ndarray, sos_matrix: np.ndarray) -> np.ndarray:
    """Apply an SOS cascade via frequency-domain complex response when SciPy is unavailable."""
    n_samples = stereo_nx2.shape[0]
    freqs_rad = 2.0 * math.pi * np.fft.rfftfreq(n_samples, d=1.0)
    z_m1 = np.exp(-1j * freqs_rad)
    z_m2 = z_m1 * z_m1
    h_total = np.ones_like(z_m1, dtype=np.complex128)
    for row in sos_matrix:
        b0, b1, b2, a0, a1, a2 = row
        num = b0 + b1 * z_m1 + b2 * z_m2
        den = a0 + a1 * z_m1 + a2 * z_m2
        h_total *= num / np.where(np.abs(den) > 1e-12, den, 1e-12)

    out = np.empty_like(stereo_nx2, dtype=np.float32)
    for ch in range(stereo_nx2.shape[1]):
        spec = np.fft.rfft(stereo_nx2[:, ch].astype(np.float64))
        out[:, ch] = np.fft.irfft(spec * h_total, n=n_samples).astype(np.float32)
    return out


def apply_master_finishing_eq(
    stereo_audio: np.ndarray,
    sample_rate: int,
    eq_params: Optional[Dict[str, object]] = None,
    enabled: Optional[bool] = None,
) -> Tuple[np.ndarray, Dict[str, object]]:
    """Apply the Track 6 5-Band Master Finishing EQ + Tone Tilt to stereo audio.

    Designed to run inside ``render_master_mixdown()`` after master bus glue and
    before Auto-Target LUFS and the 4x Oversampled True-Peak Limiter.

    Parameters:
        stereo_audio: Input stereo audio array of shape ``(N, 2)``.
        sample_rate: Sample rate in Hz (must be positive).
        eq_params: Dict with ``v19_master_eq_enable``, ``v19_master_eq_preset``,
            ``v19_eq_low_db``, ``v19_eq_mud_db``, ``v19_eq_presence_db``,
            ``v19_eq_bite_db``, ``v19_eq_air_db``, and ``v19_eq_tilt_db``.
        enabled: Optional explicit enable override (defaults to ``eq_params["v19_master_eq_enable"]``).

    Returns:
        Tuple ``(processed_stereo_nx2, stats_dict)``.
    """
    try:
        audio = np.asarray(stereo_audio, dtype=np.float32)
        if audio.ndim != 2 or audio.shape[1] != 2 or audio.shape[0] == 0:
            raise ValueError(f"stereo_audio must have non-empty shape (N, 2), got {audio.shape}")
        sr_int = int(sample_rate)
        if sr_int <= 0:
            raise ValueError(f"sample_rate must be positive, got {sample_rate}")

        norm = normalize_master_eq_params(eq_params)
        is_enabled = bool(norm["v19_master_eq_enable"]) if enabled is None else bool(enabled)

        sos_rows: List[np.ndarray] = []
        applied_bands: Dict[str, float] = {}
        if is_enabled:
            for band in MASTER_EQ_BANDS:
                key = str(band["key"])
                gain = float(norm[key])
                applied_bands[key] = gain
                if abs(gain) >= 0.02:
                    sos_rows.append(
                        _rbj_biquad_sos(
                            str(band["type"]),
                            float(band["freq_hz"]),
                            gain,
                            float(band["q"]),
                            sr_int,
                        )
                    )
            tilt_db = float(norm["v19_eq_tilt_db"])
            applied_bands["v19_eq_tilt_db"] = tilt_db
            if abs(tilt_db) >= 0.02:
                # Balanced tilt centered at 1 kHz: positive = brighter, negative = warmer
                sos_rows.append(_rbj_biquad_sos("lowshelf", 1000.0, -tilt_db, 0.5, sr_int))
                sos_rows.append(_rbj_biquad_sos("highshelf", 1000.0, tilt_db, 0.5, sr_int))

        if not is_enabled or not sos_rows:
            reason = "disabled" if not is_enabled else "flat_zero_db"
            return audio.copy(), {
                "enabled": is_enabled,
                "applied": False,
                "skipped_reason": reason,
                "preset": norm["v19_master_eq_preset"],
                "active_sections": 0,
                "bands": applied_bands,
                "filter_backend": "bypass",
            }

        sos_matrix = np.vstack(sos_rows)
        if _HAS_SCIPY:
            processed = sosfilt(sos_matrix, audio.astype(np.float64), axis=0).astype(np.float32)
            backend = "scipy_rbj_sosfilt"
        else:
            processed = _apply_sos_numpy_fallback(audio, sos_matrix)
            backend = "numpy_rbj_fft_fallback"

        if not np.all(np.isfinite(processed)):
            raise FloatingPointError("Master Finishing EQ produced non-finite samples")

        processed = np.ascontiguousarray(processed, dtype=np.float32)
        print(
            f"[INFO] Master Finishing EQ ({norm['v19_master_eq_preset']}): "
            f"Low={applied_bands.get('v19_eq_low_db', 0.0):+.1f} | "
            f"Mud={applied_bands.get('v19_eq_mud_db', 0.0):+.1f} | "
            f"Pres={applied_bands.get('v19_eq_presence_db', 0.0):+.1f} | "
            f"Bite={applied_bands.get('v19_eq_bite_db', 0.0):+.1f} | "
            f"Air={applied_bands.get('v19_eq_air_db', 0.0):+.1f} | "
            f"Tilt={applied_bands.get('v19_eq_tilt_db', 0.0):+.1f} dB ({backend})"
        )
        return processed, {
            "enabled": True,
            "applied": True,
            "skipped_reason": "",
            "preset": norm["v19_master_eq_preset"],
            "active_sections": int(sos_matrix.shape[0]),
            "bands": applied_bands,
            "filter_backend": backend,
        }
    except Exception:
        logger.exception("Function 5 (apply_master_finishing_eq) failed")
        print("[ERROR] Function 5 (apply_master_finishing_eq) failed:")
        print(traceback.format_exc())
        raise


# ==============================================================================
# FUNCTION 6: 1-CLICK REFERENCE TRACK EQ MATCHER ("MATCH SLOT A TONE")
# ==============================================================================
def _measure_5band_spectrum_db(stereo_nx2: np.ndarray, sample_rate: int) -> Tuple[Dict[str, float], bool]:
    """Measure active-frame average power (dB) across the 5 Master EQ octave bands."""
    audio = np.asarray(stereo_nx2, dtype=np.float32)
    mono = (0.5 * (audio[:, 0] + audio[:, 1])).astype(np.float64)
    if mono.size == 0 or float(np.max(np.abs(mono))) < 1e-5:
        return {str(b["key"]): -90.0 for b in MASTER_EQ_BANDS}, False

    sr = int(sample_rate)
    fft_size = 4096
    hop = 2048
    if mono.size < fft_size:
        padded = np.pad(mono, (0, fft_size - mono.size), mode="constant")
        frames = padded[np.newaxis, :]
    else:
        # Cap frame count evenly across the song so 5-minute WAVs analyze in <150ms
        n_total = (mono.size - fft_size) // hop + 1
        max_frames = 220
        stride = max(1, n_total // max_frames)
        starts = range(0, mono.size - fft_size + 1, hop * stride)
        frames = np.stack([mono[s : s + fft_size] for s in starts], axis=0)

    rms_per_frame = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)
    active_mask = rms_per_frame > (10.0 ** (-45.0 / 20.0))
    active_frames = frames[active_mask] if np.any(active_mask) else frames
    if active_frames.shape[0] == 0:
        return {str(b["key"]): -90.0 for b in MASTER_EQ_BANDS}, False

    window = np.hanning(fft_size)[np.newaxis, :]
    spec_power = np.abs(np.fft.rfft(active_frames * window, axis=1)) ** 2
    avg_power = np.mean(spec_power, axis=0)
    freqs = np.fft.rfftfreq(fft_size, d=1.0 / float(sr))

    band_db: Dict[str, float] = {}
    for band in MASTER_EQ_BANDS:
        lo_hz, hi_hz = band["range_hz"]  # type: ignore[misc]
        mask = (freqs >= float(lo_hz)) & (freqs <= min(float(hi_hz), sr * 0.48))
        if not np.any(mask):
            band_db[str(band["key"])] = -90.0
        else:
            band_energy = float(np.mean(avg_power[mask])) + 1e-18
            band_db[str(band["key"])] = 10.0 * math.log10(band_energy)

    return band_db, True


def compute_reference_eq_match(
    reference_stereo: np.ndarray,
    target_stereo: np.ndarray,
    reference_sr: int,
    target_sr: int,
    strength_pct: float = 75.0,
    max_band_db: float = MASTER_EQ_MATCH_MAX_DB,
) -> Dict[str, object]:
    """Compute a loudness-normalized 5-band EQ match curve from a reference track to a target mix.

    Normalizes both tracks by their own 5-band median energy so overall loudness
    differences between Slot A (reference) and Slot B (target mix) never skew the curve.

    Parameters:
        reference_stereo: Reference track stereo array ``(N, 2)`` (Slot A).
        target_stereo: Target mix stereo array ``(M, 2)`` (Slot B or rendered master).
        reference_sr: Reference sample rate in Hz.
        target_sr: Target sample rate in Hz.
        strength_pct: Match intensity from ``0.0`` to ``100.0`` (default ``75.0``).
        max_band_db: Symmetric per-band clamp in dB (default ``4.5`` -> ``[-4.5, +4.5]``).

    Returns:
        Dict with ``status``, ``preset``, ``strength_pct``, ``bands``,
        ``raw_delta_db``, ``reference_profile_db``, and ``target_profile_db``.
    """
    ref_arr = np.asarray(reference_stereo, dtype=np.float32)
    tgt_arr = np.asarray(target_stereo, dtype=np.float32)
    if ref_arr.ndim != 2 or ref_arr.shape[1] != 2 or ref_arr.shape[0] == 0:
        raise ValueError(f"reference_stereo must have non-empty shape (N, 2), got {ref_arr.shape}")
    if tgt_arr.ndim != 2 or tgt_arr.shape[1] != 2 or tgt_arr.shape[0] == 0:
        raise ValueError(f"target_stereo must have non-empty shape (N, 2), got {tgt_arr.shape}")

    ref_spec, ref_ok = _measure_5band_spectrum_db(ref_arr, int(reference_sr))
    tgt_spec, tgt_ok = _measure_5band_spectrum_db(tgt_arr, int(target_sr))
    if not ref_ok or not tgt_ok:
        return {
            "status": "error",
            "message": "Reference or target audio is near-silent; cannot compute reliable EQ match.",
            "preset": "flat",
            "bands": {str(b["key"]): 0.0 for b in MASTER_EQ_BANDS},
        }

    keys = [str(b["key"]) for b in MASTER_EQ_BANDS]
    ref_median = float(np.median([ref_spec[k] for k in keys]))
    tgt_median = float(np.median([tgt_spec[k] for k in keys]))

    strength = max(0.0, min(100.0, float(strength_pct))) / 100.0
    clamp_db = max(0.5, min(MASTER_EQ_MAX_DB, abs(float(max_band_db))))

    raw_delta: Dict[str, float] = {}
    matched_bands: Dict[str, float] = {}
    for k in keys:
        delta = (ref_spec[k] - ref_median) - (tgt_spec[k] - tgt_median)
        raw_delta[k] = round(delta, 2)
        scaled = max(-clamp_db, min(clamp_db, delta * strength))
        matched_bands[k] = round(scaled, 1)

    matched_bands["v19_eq_tilt_db"] = 0.0
    return {
        "status": "ok",
        "preset": "matched_slot_a",
        "strength_pct": round(strength * 100.0, 1),
        "bands": matched_bands,
        "raw_delta_db": raw_delta,
        "reference_profile_db": {k: round(ref_spec[k] - ref_median, 2) for k in keys},
        "target_profile_db": {k: round(tgt_spec[k] - tgt_median, 2) for k in keys},
    }


def _load_wav_stereo_nx2(wav_path: str) -> Tuple[np.ndarray, int]:
    """Load an audio WAV/FLAC/MP3 file into a contiguous ``(N, 2) float32`` array."""
    clean = str(wav_path or "").strip()
    if not clean or not os.path.isfile(clean) or os.path.getsize(clean) <= 0:
        raise FileNotFoundError(f"Audio file missing or empty: {clean}")

    try:
        from pedalboard.io import AudioFile

        with AudioFile(clean) as af:
            sr = int(af.samplerate)
            buf = af.read(af.frames)
        if buf.ndim == 1:
            stereo = np.column_stack((buf, buf))
        elif buf.shape[0] == 1:
            stereo = np.column_stack((buf[0], buf[0]))
        else:
            stereo = buf[:2, :].T
        return np.ascontiguousarray(stereo, dtype=np.float32), sr
    except Exception:
        from hms_wav_telemetry import read_pcm_wav_channels

        decoded = read_pcm_wav_channels(clean)
        if decoded.get("status") != "ok":
            raise ValueError(decoded.get("message") or f"Failed decoding WAV: {clean}")
        left = np.asarray(decoded["left"], dtype=np.float32)
        right = np.asarray(decoded["right"], dtype=np.float32)
        return np.ascontiguousarray(np.column_stack((left, right)), dtype=np.float32), int(decoded["sample_rate"])


def match_reference_wav_eq(
    reference_wav_path: str,
    target_wav_path: str,
    strength_pct: float = 75.0,
    max_band_db: float = MASTER_EQ_MATCH_MAX_DB,
) -> Dict[str, object]:
    """Compute a 5-band Reference EQ Match directly from two audio file paths on disk.

    Parameters:
        reference_wav_path: Path to the Slot A reference audio file.
        target_wav_path: Path to the cleaned target master mix WAV.
        strength_pct: Match intensity (0–100%, default 75%).
        max_band_db: Symmetric per-band clamp in dB (default 4.5 dB).

    Returns:
        Structured match result dictionary including per-band dB gains and filenames.
    """
    try:
        ref_nx2, ref_sr = _load_wav_stereo_nx2(reference_wav_path)
        tgt_nx2, tgt_sr = _load_wav_stereo_nx2(target_wav_path)
        res = compute_reference_eq_match(
            reference_stereo=ref_nx2,
            target_stereo=tgt_nx2,
            reference_sr=ref_sr,
            target_sr=tgt_sr,
            strength_pct=strength_pct,
            max_band_db=max_band_db,
        )
        res["reference_file"] = os.path.basename(reference_wav_path)
        res["target_file"] = os.path.basename(target_wav_path)
        res["reference_path"] = os.path.normpath(reference_wav_path)
        res["target_path"] = os.path.normpath(target_wav_path)
        return res
    except Exception as exc:
        logger.warning("match_reference_wav_eq failed: %s", exc)
        return {
            "status": "error",
            "message": str(exc),
            "preset": "flat",
            "bands": {str(b["key"]): 0.0 for b in MASTER_EQ_BANDS},
        }


# ==============================================================================
# ISOLATED SELF-TEST DRIVERS (FUNCTIONS 1, 2 & 3)
# ==============================================================================
def _band_rms_db(sig_1d: np.ndarray, sr: int, target_hz: float, bw_hz: float = 25.0) -> float:
    """Measures narrow-band RMS energy (dBFS) around `target_hz` via Hann-windowed FFT."""
    spec = np.abs(np.fft.rfft(sig_1d.astype(np.float64) * np.hanning(sig_1d.size)))
    freqs = np.fft.rfftfreq(sig_1d.size, d=1.0 / sr)
    mask = (freqs >= max(1.0, target_hz - bw_hz)) & (freqs <= target_hz + bw_hz)
    energy = float(np.sqrt(np.mean(spec[mask] ** 2))) + 1e-12
    return 20.0 * math.log10(energy)


def run_function_1_self_test() -> bool:
    print("\n[RUN] Self-Test 1: apply_voice_activated_music_ducking")
    try:
        sr, dur = 44100, 6.0
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)
        chug_100 = 0.35 * np.sin(2.0 * np.pi * 100.0 * t)
        mid_1500 = 0.35 * np.sin(2.0 * np.pi * 1500.0 * t)
        side_2000 = 0.25 * np.sin(2.0 * np.pi * 2000.0 * t)
        music = np.column_stack((chug_100 + mid_1500 + side_2000, chug_100 + mid_1500 - side_2000)).astype(np.float32)

        voc_env = np.where((t >= 2.0) & (t < 4.0), 0.50, 0.0)
        vocals_mono = (voc_env * np.sin(2.0 * np.pi * 650.0 * t)).astype(np.float32)
        vocals = np.column_stack((vocals_mono, vocals_mono))

        out, stats = apply_voice_activated_music_ducking(music, vocals, sr)

        intro_diff = float(np.max(np.abs(out[int(0.1 * sr) : int(1.8 * sr)] - music[int(0.1 * sr) : int(1.8 * sr)])))
        assert intro_diff < 1e-6, f"Intro altered: {intro_diff}"

        s_a, e_a = int(2.4 * sr), int(3.8 * sr)
        orig_mid = 0.5 * (music[s_a:e_a, 0] + music[s_a:e_a, 1])
        proc_mid = 0.5 * (out[s_a:e_a, 0] + out[s_a:e_a, 1])
        orig_side = 0.5 * (music[s_a:e_a, 0] - music[s_a:e_a, 1])
        proc_side = 0.5 * (out[s_a:e_a, 0] - out[s_a:e_a, 1])

        d100 = _band_rms_db(proc_mid, sr, 100.0) - _band_rms_db(orig_mid, sr, 100.0)
        d1500 = _band_rms_db(proc_mid, sr, 1500.0) - _band_rms_db(orig_mid, sr, 1500.0)
        d2000 = _band_rms_db(proc_side, sr, 2000.0) - _band_rms_db(orig_side, sr, 2000.0)
        assert abs(d100) < 0.25 and -3.9 <= d1500 <= -3.0 and -1.5 <= d2000 <= -0.7

        outro_diff = float(np.max(np.abs(out[int(5.0 * sr) : int(5.9 * sr)] - music[int(5.0 * sr) : int(5.9 * sr)])))
        assert outro_diff < 1e-3, f"Outro failed to release: {outro_diff}"

        print(f"[SUCCESS] Self-Test 1 PASSED ({stats['filter_backend']}) -> intro={intro_diff:.1e} | 100Hz={d100:+.2f}dB | 1.5kHz={d1500:+.2f}dB | Side={d2000:+.2f}dB")
        return True
    except Exception:
        print("[ERROR] Self-Test 1 FAILED:")
        print(traceback.format_exc())
        return False


def run_function_2_self_test() -> bool:
    print("\n[RUN] Self-Test 2: apply_sub_bass_mono_and_weight")
    try:
        sr, dur = 44100, 4.0
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)

        rumble_15 = 0.12 * np.sin(2.0 * np.pi * 15.0 * t)
        sub_70_l = 0.40 * np.sin(2.0 * np.pi * 70.0 * t)
        sub_70_r = 0.10 * np.sin(2.0 * np.pi * 70.0 * t)
        wide_1800 = 0.25 * np.sin(2.0 * np.pi * 1800.0 * t)

        stereo = np.column_stack((rumble_15 + sub_70_l + wide_1800, rumble_15 + sub_70_r - wide_1800)).astype(np.float32)

        out, stats = apply_sub_bass_mono_and_weight(
            stereo_audio=stereo,
            sample_rate=sr,
            crossover_hz=145.0,
            mono_blend=1.0,
            sub_weight_db=1.2,
            sub_rumble_hpf_hz=25.0,
        )

        s, e = int(0.5 * sr), int(3.5 * sr)
        orig_mid = 0.5 * (stereo[s:e, 0] + stereo[s:e, 1])
        proc_mid = 0.5 * (out[s:e, 0] + out[s:e, 1])
        orig_side = 0.5 * (stereo[s:e, 0] - stereo[s:e, 1])
        proc_side = 0.5 * (out[s:e, 0] - out[s:e, 1])

        d70_side = _band_rms_db(proc_side, sr, 70.0, bw_hz=10.0) - _band_rms_db(orig_side, sr, 70.0, bw_hz=10.0)
        d70_mid = _band_rms_db(proc_mid, sr, 70.0, bw_hz=10.0) - _band_rms_db(orig_mid, sr, 70.0, bw_hz=10.0)
        d15_mid = _band_rms_db(proc_mid, sr, 15.0, bw_hz=4.0) - _band_rms_db(orig_mid, sr, 15.0, bw_hz=4.0)
        d1800_side = _band_rms_db(proc_side, sr, 1800.0, bw_hz=25.0) - _band_rms_db(orig_side, sr, 1800.0, bw_hz=25.0)

        print(
            f"[INFO] Check 2 -> 70Hz Side={d70_side:+.1f} dB | 70Hz Mid={d70_mid:+.2f} dB | "
            f"15Hz Rumble={d15_mid:+.1f} dB | 1.8kHz Side={d1800_side:+.2f} dB"
        )
        assert d70_side < -25.0, f"70 Hz Side did not collapse to mono: {d70_side:+.1f} dB"
        assert 0.7 <= d70_mid <= 1.5, f"70 Hz Mid weight outside expected range: {d70_mid:+.2f} dB"
        assert d15_mid < -12.0, f"15 Hz rumble was not filtered: {d15_mid:+.1f} dB"
        assert abs(d1800_side) < 0.25, f"1.8 kHz wide stereo guitars were altered: {d1800_side:+.2f} dB"

        print(f"[SUCCESS] Self-Test 2 PASSED 100% ({stats['filter_backend']}).")
        return True
    except Exception:
        print("[ERROR] Self-Test 2 FAILED:")
        print(traceback.format_exc())
        return False


def run_function_3_self_test() -> bool:
    print("\n[RUN] Self-Test 3: apply_true_peak_limiter")
    try:
        sr, dur = 44100, 4.0
        n = int(sr * dur)
        idx = np.arange(n, dtype=np.float64)
        t = idx / float(sr)

        sig = 0.125 * np.sin(2.0 * np.pi * 220.0 * t)
        isp_mask = (t >= 1.5) & (t < 2.5)
        isp_wave = (0.99 / math.sin(math.pi / 4.0)) * np.sin(0.5 * np.pi * idx + math.pi / 4.0)
        sig = np.where(isp_mask, isp_wave, sig)

        burst_mask = (t >= 2.8) & (t < 3.3)
        sig = np.where(burst_mask, 1.50 * np.sin(2.0 * np.pi * 440.0 * t), sig)

        stereo = np.column_stack((sig, sig)).astype(np.float32)

        out, stats = apply_true_peak_limiter(
            stereo_audio=stereo,
            sample_rate=sr,
            ceiling_dbtp=-0.5,
            input_drive_db=0.0,
            lookahead_ms=3.0,
            release_ms=65.0,
            oversample=4,
        )

        quiet_diff = float(np.max(np.abs(out[int(0.1 * sr) : int(0.9 * sr)] - stereo[int(0.1 * sr) : int(0.9 * sr)])))
        print(f"[INFO] Check 3 -> quiet_diff={quiet_diff:.8f} | In TP={stats['input_true_peak_dbtp']:+.2f} dBTP -> Out TP={stats['output_true_peak_dbtp']:+.2f} dBTP")
        assert quiet_diff < 1e-5, f"Quiet intro was modified by limiter: diff={quiet_diff}"
        assert stats["input_true_peak_dbtp"] >= 2.5, f"4x oversampler missed inter-sample peak: {stats['input_true_peak_dbtp']}"
        assert stats["output_true_peak_dbtp"] <= -0.45, f"Output True Peak exceeded -0.5 dBTP ceiling: {stats['output_true_peak_dbtp']}"
        assert stats["output_sample_peak_dbfs"] <= -0.45, f"Output sample peak exceeded ceiling: {stats['output_sample_peak_dbfs']}"
        assert not np.any(np.isnan(out)) and not np.any(np.isinf(out)), "Output contains NaN/Inf!"

        print(f"[SUCCESS] Self-Test 3 PASSED 100% ({stats['oversample_backend']}).")
        return True
    except Exception:
        print("[ERROR] Self-Test 3 FAILED:")
        print(traceback.format_exc())
        return False


def run_function_4_self_test() -> bool:
    """Verify in-memory Auto-Target LUFS accuracy, true-peak ceiling, silence guard, and bypass."""
    print("\n[RUN] Self-Test 4: apply_auto_target_lufs")
    try:
        from hms_wav_telemetry import compute_k_weighted_lufs_stereo

        sr, dur = 44100, 4.0
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)
        base_tone = (
            0.5 * np.sin(2.0 * np.pi * 220.0 * t)
            + 0.35 * np.sin(2.0 * np.pi * 660.0 * t)
            + 0.15 * np.sin(2.0 * np.pi * 1760.0 * t)
        )
        base_stereo = np.column_stack((base_tone, base_tone)).astype(np.float32)
        base_lufs = float(compute_k_weighted_lufs_stereo(base_stereo[:, 0], base_stereo[:, 1], sr))
        scale_to_m22 = float(10.0 ** ((-22.0 - base_lufs) / 20.0))
        quiet_master = np.ascontiguousarray(base_stereo * scale_to_m22, dtype=np.float32)

        # 1. Enabled: -22.0 LUFS -> -16.0 LUFS + 4x True-Peak ceiling -0.5 dBTP
        driven, lufs_stats = apply_auto_target_lufs(quiet_master, sr, target_lufs=-16.0, enabled=True)
        limited, lim_stats = apply_true_peak_limiter(driven, sr, ceiling_dbtp=-0.5, oversample=4)
        final_lufs = float(compute_k_weighted_lufs_stereo(limited[:, 0], limited[:, 1], sr))
        assert lufs_stats["applied"] is True, lufs_stats
        assert abs(final_lufs - (-16.0)) <= 0.5, f"Final LUFS drifted: {final_lufs:.2f}"
        assert float(lim_stats["output_true_peak_dbtp"]) <= -0.45, lim_stats

        # 2. Near-silent buffer skips makeup gain safely
        silent = np.full_like(quiet_master, 1e-5, dtype=np.float32)
        silent_out, silent_stats = apply_auto_target_lufs(silent, sr, target_lufs=-16.0, enabled=True)
        assert silent_stats["applied"] is False and silent_stats["skipped_reason"] == "near_silent", silent_stats
        assert float(np.max(np.abs(silent_out - silent))) == 0.0

        # 3. Disabled preserves exact legacy audio
        bypass_out, bypass_stats = apply_auto_target_lufs(quiet_master, sr, target_lufs=-16.0, enabled=False)
        assert bypass_stats["applied"] is False and bypass_stats["skipped_reason"] == "disabled", bypass_stats
        assert float(np.max(np.abs(bypass_out - quiet_master))) == 0.0

        print(
            f"[SUCCESS] Self-Test 4 PASSED 100% -> In={lufs_stats['pre_limiter_lufs']} LUFS "
            f"-> Out={final_lufs:.2f} LUFS | TP={lim_stats['output_true_peak_dbtp']:+.2f} dBTP"
        )
        return True
    except Exception:
        print("[ERROR] Self-Test 4 FAILED:")
        print(traceback.format_exc())
        return False


def run_function_5_self_test() -> bool:
    """Verify 5-Band Master Finishing EQ frequency accuracy, Tone Tilt, bypass, and clamping."""
    print("\n[RUN] Self-Test 5: apply_master_finishing_eq")
    try:
        sr, dur = 44100, 3.0
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)
        tone = (
            0.22 * np.sin(2.0 * np.pi * 65.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 280.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 2200.0 * t)
            + 0.20 * np.sin(2.0 * np.pi * 11000.0 * t)
        )
        stereo = np.column_stack((tone, tone)).astype(np.float32)

        # 1. Bypass must preserve exact audio bit-for-bit
        byp_out, byp_stats = apply_master_finishing_eq(
            stereo, sr, {"v19_master_eq_enable": False, "v19_eq_low_db": 4.0}
        )
        assert byp_stats["applied"] is False and byp_stats["skipped_reason"] == "disabled", byp_stats
        assert float(np.max(np.abs(byp_out - stereo))) == 0.0

        # 2. Active preset/custom EQ boosts 65 Hz & 11 kHz, cuts 280 Hz
        eq_out, eq_stats = apply_master_finishing_eq(
            stereo,
            sr,
            {
                "v19_master_eq_enable": True,
                "v19_master_eq_preset": "custom",
                "v19_eq_low_db": 3.5,
                "v19_eq_mud_db": -3.5,
                "v19_eq_presence_db": 0.0,
                "v19_eq_bite_db": 0.0,
                "v19_eq_air_db": 3.5,
                "v19_eq_tilt_db": 0.0,
            },
        )
        assert eq_stats["applied"] is True and eq_stats["active_sections"] == 3, eq_stats
        s, e = int(0.3 * sr), int(2.7 * sr)
        d65 = _band_rms_db(eq_out[s:e, 0], sr, 65.0, bw_hz=12.0) - _band_rms_db(stereo[s:e, 0], sr, 65.0, bw_hz=12.0)
        d280 = _band_rms_db(eq_out[s:e, 0], sr, 280.0, bw_hz=20.0) - _band_rms_db(stereo[s:e, 0], sr, 280.0, bw_hz=20.0)
        d11k = _band_rms_db(eq_out[s:e, 0], sr, 11000.0, bw_hz=120.0) - _band_rms_db(stereo[s:e, 0], sr, 11000.0, bw_hz=120.0)
        assert d65 > 1.2, f"Expected 65 Hz low-shelf boost, got {d65:+.2f} dB"
        assert d280 < -2.2, f"Expected 280 Hz mud cut, got {d280:+.2f} dB"
        assert d11k > 1.5, f"Expected 11 kHz air boost, got {d11k:+.2f} dB"

        # 3. Positive Tone Tilt brightens 11 kHz relative to 65 Hz
        tilt_out, tilt_stats = apply_master_finishing_eq(
            stereo,
            sr,
            {"v19_master_eq_enable": True, "v19_eq_tilt_db": 2.5},
        )
        assert tilt_stats["applied"] is True
        dt_lo = _band_rms_db(tilt_out[s:e, 0], sr, 65.0, bw_hz=12.0) - _band_rms_db(stereo[s:e, 0], sr, 65.0, bw_hz=12.0)
        dt_hi = _band_rms_db(tilt_out[s:e, 0], sr, 11000.0, bw_hz=120.0) - _band_rms_db(stereo[s:e, 0], sr, 11000.0, bw_hz=120.0)
        assert dt_hi - dt_lo > 2.5, f"Tone tilt did not brighten highs over lows: lo={dt_lo:+.2f}, hi={dt_hi:+.2f}"

        # 4. Out-of-range normalization clamp
        norm = normalize_master_eq_params({"v19_master_eq_preset": "unknown", "v19_eq_low_db": 99.0, "v19_eq_tilt_db": -99.0})
        assert norm["v19_master_eq_preset"] == "flat"
        assert norm["v19_eq_low_db"] == MASTER_EQ_MAX_DB
        assert norm["v19_eq_tilt_db"] == MASTER_EQ_TILT_MIN_DB

        print(
            f"[SUCCESS] Self-Test 5 PASSED 100% ({eq_stats['filter_backend']}) -> "
            f"65Hz={d65:+.2f}dB | 280Hz={d280:+.2f}dB | 11kHz={d11k:+.2f}dB | TiltDelta={dt_hi - dt_lo:+.2f}dB"
        )
        return True
    except Exception:
        print("[ERROR] Self-Test 5 FAILED:")
        print(traceback.format_exc())
        return False


def run_function_6_self_test() -> bool:
    """Verify Reference Track EQ Match spectral convergence, loudness invariance, and error paths."""
    print("\n[RUN] Self-Test 6: compute_reference_eq_match & match_reference_wav_eq")
    try:
        import wave

        sr, dur = 44100, 2.0
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)
        # Reference track: clean low-mids, bright 11 kHz air (and intentionally 6 dB quieter overall)
        ref_sig = 0.5 * (
            0.22 * np.sin(2.0 * np.pi * 70.0 * t)
            + 0.14 * np.sin(2.0 * np.pi * 280.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 2200.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 5000.0 * t)
            + 0.28 * np.sin(2.0 * np.pi * 11000.0 * t)
        )
        # Target track: muddy at 280 Hz and dull at 11 kHz
        tgt_sig = (
            0.22 * np.sin(2.0 * np.pi * 70.0 * t)
            + 0.42 * np.sin(2.0 * np.pi * 280.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 2200.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 5000.0 * t)
            + 0.09 * np.sin(2.0 * np.pi * 11000.0 * t)
        )
        ref_stereo = np.column_stack((ref_sig, ref_sig)).astype(np.float32)
        tgt_stereo = np.column_stack((tgt_sig, tgt_sig)).astype(np.float32)

        match = compute_reference_eq_match(ref_stereo, tgt_stereo, sr, sr, strength_pct=80.0)
        assert match["status"] == "ok", match
        bands = match["bands"]
        assert float(bands["v19_eq_mud_db"]) < -1.5, f"Expected mud cut for muddy target, got {bands}"
        assert float(bands["v19_eq_air_db"]) > 1.5, f"Expected air boost for dull target, got {bands}"
        for k in ("v19_eq_low_db", "v19_eq_mud_db", "v19_eq_presence_db", "v19_eq_bite_db", "v19_eq_air_db"):
            assert -MASTER_EQ_MATCH_MAX_DB <= float(bands[k]) <= MASTER_EQ_MATCH_MAX_DB

        # File-based match in isolated tempdir + missing-file guard
        with tempfile.TemporaryDirectory(prefix="hms_eq_match_test_") as tmp_dir:
            ref_wav = Path(tmp_dir) / "slot_a_ref.wav"
            tgt_wav = Path(tmp_dir) / "slot_b_mix.wav"
            for p, arr in ((ref_wav, ref_stereo), (tgt_wav, tgt_stereo)):
                pcm16 = (np.clip(arr, -1.0, 1.0) * 32767.0).astype(np.int16).ravel()
                with wave.open(str(p), "wb") as wf:
                    wf.setnchannels(2)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(pcm16.tobytes())

            wav_res = match_reference_wav_eq(str(ref_wav), str(tgt_wav), strength_pct=75.0)
            assert wav_res["status"] == "ok" and wav_res["preset"] == "matched_slot_a", wav_res
            assert wav_res["reference_file"] == "slot_a_ref.wav"

            err_res = match_reference_wav_eq(str(Path(tmp_dir) / "missing.wav"), str(tgt_wav))
            assert err_res["status"] == "error", err_res

        print(f"[SUCCESS] Self-Test 6 PASSED 100% -> Matched bands={bands}")
        return True
    except Exception:
        print("[ERROR] Self-Test 6 FAILED:")
        print(traceback.format_exc())
        return False


def run_selftest() -> bool:
    """Run all localized hms_dsp_v15_core self-tests (Functions 1–6)."""
    return all([
        run_function_1_self_test(),
        run_function_2_self_test(),
        run_function_3_self_test(),
        run_function_4_self_test(),
        run_function_5_self_test(),
        run_function_6_self_test(),
    ])


if __name__ == "__main__":
    if "--self-test" in sys.argv or "--selftest" in sys.argv:
        target = None
        if "--func" in sys.argv:
            f_idx = sys.argv.index("--func")
            if f_idx + 1 < len(sys.argv):
                target = sys.argv[f_idx + 1].strip()

        results = []
        if target in (None, "1"):
            results.append(run_function_1_self_test())
        if target in (None, "2"):
            results.append(run_function_2_self_test())
        if target in (None, "3"):
            results.append(run_function_3_self_test())
        if target in (None, "4"):
            results.append(run_function_4_self_test())
        if target in (None, "5"):
            results.append(run_function_5_self_test())
        if target in (None, "6"):
            results.append(run_function_6_self_test())

        all_ok = bool(results) and all(results)
        print("\n" + "=" * 75)
        print(f"[{'SUCCESS' if all_ok else 'ERROR'}] hms_dsp_v15_core.py self-test suite finished -> {'ALL PASSED' if all_ok else 'FAILED'}")
        print("=" * 75)
        sys.exit(0 if all_ok else 1)

    print("[INFO] Run with --self-test (or --self-test --func 1|2|3|4|5|6) to verify DSP functions.")