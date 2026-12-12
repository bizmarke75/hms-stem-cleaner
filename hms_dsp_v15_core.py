# Save as: C:\github\projects\hms-stem-cleaner\hms_dsp_v15_core.py
# Self-Test (All 3) : python.exe -u C:\github\projects\hms-stem-cleaner\hms_dsp_v15_core.py --self-test
# Single Func Test  : python.exe -u C:\github\projects\hms-stem-cleaner\hms_dsp_v15_core.py --self-test --func 3

import math
import sys
import traceback
from typing import Dict, Tuple

import numpy as np

# Prefer SciPy zero-phase SOS filters & polyphase resampling; fall back cleanly to pure NumPy
try:
    from scipy.signal import butter, resample_poly, sosfiltfilt
    _HAS_SCIPY = True
except ImportError:
    _HAS_SCIPY = False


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


def run_selftest() -> bool:
    """Run all localized hms_dsp_v15_core self-tests (Functions 1–4)."""
    return all([
        run_function_1_self_test(),
        run_function_2_self_test(),
        run_function_3_self_test(),
        run_function_4_self_test(),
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

        all_ok = bool(results) and all(results)
        print("\n" + "=" * 75)
        print(f"[{'SUCCESS' if all_ok else 'ERROR'}] hms_dsp_v15_core.py self-test suite finished -> {'ALL PASSED' if all_ok else 'FAILED'}")
        print("=" * 75)
        sys.exit(0 if all_ok else 1)

    print("[INFO] Run with --self-test (or --self-test --func 1|2|3) to verify Track 1 DSP functions.")