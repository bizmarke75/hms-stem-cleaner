# Save as: C:\github\projects\hms-stem-cleaner\hms_wav_telemetry.py
# Test   : python.exe C:\github\projects\hms-stem-cleaner\hms_wav_telemetry.py --test
# Wire   : python.exe C:\github\projects\hms-stem-cleaner\hms_wav_telemetry.py --wire-launcher

import argparse
import json
import logging
import math
import os
import py_compile
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

TELEMETRY_RUNTIME_HTML_NAME = "_hms_web_daw_telemetry_runtime.html"


def _resolve_telemetry_runtime_ui_dir(
    local_appdata_override: Optional[str] = None,
) -> Path:
    """Resolve a verified writable directory for generated telemetry runtime HTML.

    Delegates to ``hms_runtime_paths.resolve_writable_runtime_ui_dir`` so runtime
    HTML is stored under ``%LOCALAPPDATA%\\HMS Studio Suite\\runtime_ui`` (with a
    ``tempfile.gettempdir()`` fallback) and never next to a read-only install HTML.

    Args:
        local_appdata_override: Optional root directory override for isolated tests.

    Returns:
        Verified writable ``Path`` to the ``runtime_ui`` directory.
    """
    try:
        from hms_runtime_paths import resolve_writable_runtime_ui_dir
        return resolve_writable_runtime_ui_dir(local_appdata_override=local_appdata_override)
    except Exception as exc:
        logger.warning("Falling back to direct runtime_ui resolution: %s", exc)

    local_appdata = (
        local_appdata_override
        or os.environ.get("LOCALAPPDATA")
        or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    )
    candidates = [
        Path(os.path.normpath(os.path.join(local_appdata, "HMS Studio Suite", "runtime_ui"))),
        Path(os.path.normpath(os.path.join(tempfile.gettempdir(), "HMS Studio Suite", "runtime_ui"))),
    ]
    for candidate in candidates:
        probe = candidate / f".write_probe_{os.getpid()}_{time.time_ns()}.tmp"
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            with probe.open("wb") as fh:
                fh.write(b"ok")
                fh.flush()
                os.fsync(fh.fileno())
            probe.unlink()
            return candidate.resolve()
        except OSError:
            if probe.exists():
                try:
                    probe.unlink()
                except OSError:
                    pass
    raise PermissionError(
        f"No writable telemetry runtime_ui directory available (tried: {[str(c) for c in candidates]})"
    )


def _atomic_write_text(target_path: Path, content: str) -> Path:
    """Atomically write non-empty UTF-8 text via sibling temp file, fsync, and os.replace.

    Args:
        target_path: Destination file path inside a writable directory.
        content: Non-empty UTF-8 text payload.

    Returns:
        Resolved ``Path`` of the committed target file.

    Raises:
        ValueError: If ``content`` is empty.
        IOError: If the temporary file has zero bytes after flushing.
    """
    encoded = content.encode("utf-8")
    if not encoded:
        raise ValueError(f"Refusing to write 0 bytes to {target_path}")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f"{target_path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with tmp_path.open("wb") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise IOError(f"Atomic text write produced 0 bytes: {tmp_path}")
        os.replace(tmp_path, target_path)
        return target_path.resolve()
    except Exception:
        logger.exception("Atomic text write failed for %s", target_path)
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

try:
    import numpy as _np
except ImportError:
    _np = None


# ==============================================================================
# FUNCTION 1: RIFF/WAV PCM & FLOAT DECODER (NO HARDCODED DEFAULT FILE)
# ==============================================================================
def read_pcm_wav_channels(wav_path):
    """
    Reads an explicitly browsed WAV file (8/16/24/32-bit PCM, 32-bit IEEE Float,
    or Pedalboard/libsndfile WAVE_FORMAT_EXTENSIBLE 0xFFFE) and returns normalized
    float samples in [-1.0, 1.0].

    Args:
        wav_path (str): Explicit path to a user-selected .wav file. Never defaults.

    Returns:
        dict: {
            "status": "ok" | "error",
            "file_name": str,
            "wav_path": str,
            "sample_rate": int,
            "bits_per_sample": int,
            "duration_sec": float,
            "mono": list[float],
            "left": list[float],
            "right": list[float],
            "message": str (on error)
        }
    """
    print(f"[RUN] read_pcm_wav_channels: validating path -> {wav_path!r}")
    try:
        # 1. Strict guard: reject empty strings or missing paths (zero default WAV fallbacks)
        clean_path = str(wav_path or "").strip()
        if not clean_path or not os.path.isfile(clean_path):
            msg = "No WAV file loaded. Click 'Browse WAV' and select a .wav file first."
            print(f"[ERROR] {msg} (received: {clean_path!r})")
            return {"status": "error", "message": msg}

        # 2. Read raw file bytes and confirm RIFF/WAVE container signature
        with open(clean_path, "rb") as fh:
            raw = fh.read()

        if len(raw) < 44 or raw[0:4] != b"RIFF" or raw[8:12] != b"WAVE":
            raise ValueError("Selected file is not a valid RIFF/WAVE (.wav) file.")

        # 3. Walk RIFF chunks to locate 'fmt ' header and 'data' payload
        offset = 12
        audio_format = 1
        n_channels = 2
        sample_rate = 44100
        bits_per_sample = 16
        data_bytes = None

        while offset + 8 <= len(raw):
            chunk_id = raw[offset : offset + 4]
            chunk_size = struct.unpack_from("<I", raw, offset + 4)[0]
            body_start = offset + 8

            if chunk_id == b"fmt " and body_start + 16 <= len(raw):
                audio_format, n_channels, sample_rate, _, _, bits_per_sample = struct.unpack_from(
                    "<HHIIHH", raw, body_start
                )
                # Unwrap WAVE_FORMAT_EXTENSIBLE (0xFFFE) SubFormat GUID (1=PCM, 3=IEEE Float)
                if audio_format == 0xFFFE and chunk_size >= 40 and body_start + 26 <= len(raw):
                    audio_format = struct.unpack_from("<H", raw, body_start + 24)[0]
            elif chunk_id == b"data":
                data_bytes = raw[body_start : body_start + chunk_size]
                break

            # RIFF chunks are word-aligned; odd sizes have 1 padding byte
            offset = body_start + chunk_size + (chunk_size & 1)

        if data_bytes is None or len(data_bytes) == 0:
            raise ValueError("WAV file contains no audio 'data' chunk.")

        bytes_per_sample = max(1, bits_per_sample // 8)
        frame_bytes = bytes_per_sample * n_channels
        n_frames = len(data_bytes) // frame_bytes
        usable_bytes = n_frames * frame_bytes
        payload = data_bytes[:usable_bytes]

        fmt_label = "IEEE Float" if audio_format == 3 else "PCM"
        print(
            f"[INFO] WAV header: {n_channels}ch | {bits_per_sample}-bit {fmt_label} | "
            f"{sample_rate} Hz | {n_frames} frames"
        )

        # 4. Unpack little-endian samples and determine normalization divisor
        total_samples = n_frames * n_channels
        if audio_format == 3 and bits_per_sample == 32:
            unpacked = struct.unpack(f"<{total_samples}f", payload)
            divisor = 1.0
        elif audio_format == 1 and bits_per_sample == 16:
            unpacked = struct.unpack(f"<{total_samples}h", payload)
            divisor = 32768.0
        elif audio_format == 1 and bits_per_sample == 32:
            unpacked = struct.unpack(f"<{total_samples}i", payload)
            divisor = 2147483648.0
        elif audio_format == 1 and bits_per_sample == 8:
            # 8-bit PCM is unsigned [0..255], centered at 128
            unpacked = [b - 128 for b in payload]
            divisor = 128.0
        elif audio_format == 1 and bits_per_sample == 24:
            # 24-bit signed little-endian requires manual bit-23 sign extension
            unpacked = []
            for idx in range(0, usable_bytes, 3):
                val = payload[idx] | (payload[idx + 1] << 8) | (payload[idx + 2] << 16)
                if val & 0x800000:
                    val |= ~0xFFFFFF
                unpacked.append(val)
            divisor = 8388608.0
        else:
            raise ValueError(f"Unsupported WAV encoding: format={audio_format}, bits={bits_per_sample}")

        # 5. De-interleave L/R channels (or mirror mono) and normalize to [-1.0, 1.0]
        if n_channels >= 2:
            left = [unpacked[i] / divisor for i in range(0, total_samples, n_channels)]
            right = [unpacked[i + 1] / divisor for i in range(0, total_samples, n_channels)]
        else:
            left = [v / divisor for v in unpacked]
            right = list(left)

        # Mid-channel sum (0.5 * (L + R)) for loudness and spectral calculations
        mono = [0.5 * (l_val + r_val) for l_val, r_val in zip(left, right)]
        duration_sec = round(len(mono) / float(max(1, sample_rate)), 3)

        print(f"[SUCCESS] Decoded {len(mono)} frames ({duration_sec}s) from {os.path.basename(clean_path)}")
        return {
            "status": "ok",
            "file_name": os.path.basename(clean_path),
            "wav_path": clean_path,
            "sample_rate": sample_rate,
            "bits_per_sample": bits_per_sample,
            "duration_sec": duration_sec,
            "mono": mono,
            "left": left,
            "right": right,
        }
    except Exception:
        err = traceback.format_exc()
        print(f"[ERROR] read_pcm_wav_channels failed:\n{err}")
        return {"status": "error", "message": err}


# ==============================================================================
# FUNCTION 2: DSP TELEMETRY, RMS CURVE & 16-BAND SPECTRAL HEATMAP ENGINE
# ==============================================================================
# === HMS_BS1770_METER_CALIBRATION_V1 ===
def compute_k_weighted_lufs_stereo(left, right, sr):
    """
    Computes ITU-R BS.1770-4 integrated stereo loudness (LUFS) using sample-rate
    exact two-stage K-weighting (acoustic high-shelf + RLB high-pass) evaluated
    via Parseval's theorem across overlapping ~370ms gating blocks with
    absolute (-70 LUFS) and relative (-10 LU) gating.

    Args:
        left (numpy.ndarray): Left channel float samples in [-1.0, 1.0].
        right (numpy.ndarray): Right channel float samples in [-1.0, 1.0].
        sr (int): Sample rate in Hz (e.g., 44100 or 48000).

    Returns:
        float: Integrated stereo loudness in LUFS.
    """
    print(f"[RUN] compute_k_weighted_lufs_stereo: calculating BS.1770-4 LUFS @ {sr} Hz...")
    try:
        n_samples = min(len(left), len(right))
        if n_samples == 0 or sr <= 0:
            return -70.0

        # Use 16384-sample radix-2 FFT blocks (~371ms @ 44.1kHz, ~341ms @ 48kHz) for fast vectorized DSP
        block_len = 16384 if n_samples >= 16384 else max(256, 1 << (n_samples.bit_length() - 1))
        hop_len = max(1, block_len // 2)  # 50% overlap for smooth gating accuracy
        freqs = _np.fft.rfftfreq(block_len, d=1.0 / float(sr))

        # Stage 1: ITU-R BS.1770-4 high-shelf pre-filter (+4.0 dB above ~1.68 kHz)
        db = 3.999843853973347
        f0_1 = 1681.974450955533
        q_1 = 0.7071752369554196
        k1 = math.tan(math.pi * f0_1 / float(sr))
        vh = 10.0 ** (db / 20.0)
        vb = vh ** 0.4996667741545416
        a0_1 = 1.0 + k1 / q_1 + k1 * k1
        b0_1 = (vh + vb * k1 / q_1 + k1 * k1) / a0_1
        b1_1 = 2.0 * (k1 * k1 - vh) / a0_1
        b2_1 = (vh - vb * k1 / q_1 + k1 * k1) / a0_1
        a1_1 = 2.0 * (k1 * k1 - 1.0) / a0_1
        a2_1 = (1.0 - k1 / q_1 + k1 * k1) / a0_1

        # Stage 2: ITU-R BS.1770-4 RLB high-pass filter (~38.1 Hz rolloff)
        f0_2 = 38.13547087602444
        q_2 = 0.5003270373238773
        k2 = math.tan(math.pi * f0_2 / float(sr))
        a0_2 = 1.0 + k2 / q_2 + k2 * k2
        b0_2 = 1.0 / a0_2
        b1_2 = -2.0 / a0_2
        b2_2 = 1.0 / a0_2
        a1_2 = 2.0 * (k2 * k2 - 1.0) / a0_2
        a2_2 = (1.0 - k2 / q_2 + k2 * k2) / a0_2

        # Evaluate combined filter response |H1(z) * H2(z)|^2 on the unit circle z = exp(j*2*pi*f/sr)
        z1 = _np.exp(-1j * 2.0 * math.pi * freqs / float(sr))
        z2 = z1 * z1
        h1 = (b0_1 + b1_1 * z1 + b2_1 * z2) / (1.0 + a1_1 * z1 + a2_1 * z2)
        h2 = (b0_2 + b1_2 * z1 + b2_2 * z2) / (1.0 + a1_2 * z1 + a2_2 * z2)
        k_gain_sq = _np.abs(h1 * h2) ** 2

        # Parseval energy weights for real FFT: DC & Nyquist count 1x, interior bins count 2x
        parseval_w = _np.full(freqs.shape, 2.0, dtype=_np.float64)
        parseval_w[0] = 1.0
        parseval_w[-1] = 1.0
        energy_kernel = (parseval_w * k_gain_sq) / float(block_len * block_len)

        # Compute K-weighted stereo power (z_L + z_R) across overlapping blocks in small RAM-safe chunks
        starts = list(range(0, max(1, n_samples - block_len + 1), hop_len))
        block_powers = []
        chunk_size = 64
        for idx in range(0, len(starts), chunk_size):
            batch_starts = starts[idx : idx + chunk_size]
            batch_l = _np.empty((len(batch_starts), block_len), dtype=_np.float64)
            batch_r = _np.empty((len(batch_starts), block_len), dtype=_np.float64)
            for row_i, s_pos in enumerate(batch_starts):
                seg_l = left[s_pos : s_pos + block_len]
                seg_r = right[s_pos : s_pos + block_len]
                if seg_l.size == block_len:
                    batch_l[row_i] = seg_l
                    batch_r[row_i] = seg_r
                else:
                    batch_l[row_i] = 0.0
                    batch_r[row_i] = 0.0
                    batch_l[row_i, : seg_l.size] = seg_l
                    batch_r[row_i, : seg_r.size] = seg_r

            spec_l = _np.fft.rfft(batch_l, axis=1)
            spec_r = _np.fft.rfft(batch_r, axis=1)
            # Stereo BS.1770 channel weights: G_L = 1.0, G_R = 1.0 (sum of channel powers)
            pwr_l = _np.sum((spec_l.real * spec_l.real + spec_l.imag * spec_l.imag) * energy_kernel, axis=1)
            pwr_r = _np.sum((spec_r.real * spec_r.real + spec_r.imag * spec_r.imag) * energy_kernel, axis=1)
            block_powers.append(pwr_l + pwr_r)

        z_all = _np.concatenate(block_powers)
        l_blocks = -0.691 + 10.0 * _np.log10(_np.maximum(z_all, 1e-12))

        # Gate 1: Absolute threshold (-70.0 LUFS)
        abs_mask = l_blocks > -70.0
        if not _np.any(abs_mask):
            return -70.0

        ungated_lufs = -0.691 + 10.0 * math.log10(max(float(_np.mean(z_all[abs_mask])), 1e-12))
        rel_thresh = ungated_lufs - 10.0

        # Gate 2: Relative threshold (-10.0 LU below ungated loudness)
        rel_mask = abs_mask & (l_blocks > rel_thresh)
        final_pwr = float(_np.mean(z_all[rel_mask])) if _np.any(rel_mask) else float(_np.mean(z_all[abs_mask]))
        integrated_lufs = round(-0.691 + 10.0 * math.log10(max(final_pwr, 1e-12)), 2)

        print(f"[SUCCESS] BS.1770-4 Integrated Stereo Loudness -> {integrated_lufs} LUFS ({len(starts)} blocks)")
        return integrated_lufs
    except Exception:
        print(f"[ERROR] compute_k_weighted_lufs_stereo failed:\n{traceback.format_exc()}")
        return -70.0
# === /HMS_BS1770_METER_CALIBRATION_V1 ===

def compute_telemetry_metrics(pcm_data):
    """
    Computes mix telemetry metrics, an RMS dBFS timeline curve, and a 16-band
    log-spaced spectral heatmap from decoded stereo/mono PCM audio.

    Args:
        pcm_data (dict): Output dictionary from read_pcm_wav_channels().

    Returns:
        dict: {
            "status": "ok" | "error",
            "metrics": dict,
            "rms_curve": list[float],
            "rms_db_curve": list[float],
            "heatmap": list[list[float]],
            "message": str (on error)
        }
    """
    print("[RUN] compute_telemetry_metrics: validating input PCM dictionary...")
    try:
        if not isinstance(pcm_data, dict) or pcm_data.get("status") != "ok":
            msg = "Invalid pcm_data input: upstream WAV decode did not return status='ok'."
            print(f"[ERROR] {msg}")
            return {"status": "error", "message": msg}

        sr = int(pcm_data.get("sample_rate", 44100))
        mono_raw = pcm_data.get("mono") or []
        left_raw = pcm_data.get("left") or mono_raw
        right_raw = pcm_data.get("right") or mono_raw

        n_samples = len(mono_raw)
        if n_samples == 0 or sr <= 0:
            raise ValueError("PCM audio buffer is empty or has invalid sample_rate.")

        duration_sec = round(n_samples / float(sr), 2)
        print(
            f"[INFO] Analyzing '{pcm_data.get('file_name', '')}' "
            f"({duration_sec}s @ {sr} Hz, backend={'numpy' if _np is not None else 'stdlib'})"
        )

        # Target 24..120 timeline slices for crisp <canvas> RMS & heatmap rendering
        num_frames = min(120, max(24, int(duration_sec * 2)))
        frame_len = max(1, n_samples // num_frames)
        heatmap_bins = 16

        if _np is not None:
            mono = _np.asarray(mono_raw, dtype=_np.float64)
            left = _np.asarray(left_raw, dtype=_np.float64)
            right = _np.asarray(right_raw, dtype=_np.float64)

            # Sample peak across L/R -> dBFS
            peak_amp = float(max(_np.max(_np.abs(left)), _np.max(_np.abs(right))))
            peak_dbfs = round(20.0 * math.log10(max(peak_amp, 1e-7)), 2)

            # Calibrated ITU-R BS.1770-4 stereo K-weighted gated loudness (matches studio LUFS meters)
            approx_lufs = compute_k_weighted_lufs_stereo(left, right, sr)

            # Stereo phase correlation: dot(L, R) / (||L|| * ||R||), range [-1.0, +1.0]
            norm_l = float(_np.linalg.norm(left))
            norm_r = float(_np.linalg.norm(right))
            phase_corr = round(
                max(-1.0, min(1.0, float(_np.dot(left, right)) / max(1e-9, norm_l * norm_r))),
                2,
            )

            # Mid/Side stereo width %: Side RMS / (Mid RMS + Side RMS) * 100
            mid_sig = 0.5 * (left + right)
            side_sig = 0.5 * (left - right)
            mid_rms = float(_np.sqrt(_np.mean(mid_sig * mid_sig)))
            side_rms = float(_np.sqrt(_np.mean(side_sig * side_sig)))
            stereo_width_pct = round(
                max(0.0, min(100.0, (side_rms / max(1e-9, mid_rms + side_rms)) * 100.0)),
                1,
            )

            # Precompute log-spaced frequency edges (40 Hz -> Nyquist) for 16-bin heatmap
            fft_size = 2048
            window = _np.hanning(fft_size)
            freqs = _np.fft.rfftfreq(fft_size, d=1.0 / sr)
            max_hz = min(18000.0, sr * 0.48)
            bin_edges = _np.geomspace(40.0, max_hz, heatmap_bins + 1)

            # Band masks: Low (20-250 Hz), Mid (250-4000 Hz), High (4000-20000 Hz)
            low_mask = (freqs >= 20.0) & (freqs < 250.0)
            mid_mask = (freqs >= 250.0) & (freqs < 4000.0)
            high_mask = (freqs >= 4000.0) & (freqs <= 20000.0)

            rms_curve = []
            rms_db_curve = []
            heatmap = []
            low_energy = mid_energy = high_energy = 0.0
            centroid_num = centroid_den = 0.0

            for f_idx in range(num_frames):
                seg = mono[f_idx * frame_len : (f_idx + 1) * frame_len]
                if seg.size == 0:
                    continue

                f_rms = float(_np.sqrt(_np.mean(seg * seg)))
                rms_curve.append(round(f_rms, 5))
                f_db = 20.0 * math.log10(max(f_rms, 1e-6))
                rms_db_curve.append(round(max(-60.0, min(0.0, f_db)), 2))

                # Centered 2048-sample windowed FFT slice (zero-padded if shorter)
                if seg.size >= fft_size:
                    mid_pt = (seg.size - fft_size) // 2
                    fft_slice = seg[mid_pt : mid_pt + fft_size] * window
                else:
                    padded = _np.zeros(fft_size, dtype=_np.float64)
                    padded[: seg.size] = seg
                    fft_slice = padded * window

                mag = _np.abs(_np.fft.rfft(fft_slice))
                power = mag * mag

                low_energy += float(_np.sum(power[low_mask]))
                mid_energy += float(_np.sum(power[mid_mask]))
                high_energy += float(_np.sum(power[high_mask]))
                # Power-weighted spectral centroid inside audible 20Hz-20kHz band (prevents high-end fizz skew)
                audible_mask = (freqs >= 20.0) & (freqs <= 20000.0)
                centroid_num += float(_np.sum(freqs[audible_mask] * power[audible_mask]))
                centroid_den += float(_np.sum(power[audible_mask]))

                row = []
                for b in range(heatmap_bins):
                    b_mask = (freqs >= bin_edges[b]) & (freqs < bin_edges[b + 1])
                    if _np.any(b_mask):
                        bin_mag = float(_np.mean(mag[b_mask])) / (fft_size * 0.25)
                        bin_db = 20.0 * math.log10(max(bin_mag, 1e-5))
                        norm_val = max(0.0, min(1.0, (bin_db + 65.0) / 65.0))
                    else:
                        norm_val = 0.0
                    row.append(round(norm_val, 3))
                heatmap.append(row)

            total_band = max(1e-12, low_energy + mid_energy + high_energy)
            low_pct = round(100.0 * low_energy / total_band, 1)
            mid_pct = round(100.0 * mid_energy / total_band, 1)
            high_pct = round(max(0.0, 100.0 - low_pct - mid_pct), 1)
            centroid_hz = round(centroid_num / max(1e-9, centroid_den), 1)
        else:
            # Pure-Python stdlib fallback if NumPy is not installed
            peak_amp = max((max(abs(l_v), abs(r_v)) for l_v, r_v in zip(left_raw, right_raw)), default=1e-6)
            peak_dbfs = round(20.0 * math.log10(max(peak_amp, 1e-7)), 2)

            mean_rms = math.sqrt(sum(s * s for s in mono_raw) / n_samples)
            approx_lufs = round(20.0 * math.log10(max(mean_rms, 1e-7)) - 0.691, 2)

            dot_lr = sum(l_v * r_v for l_v, r_v in zip(left_raw, right_raw))
            norm_l = math.sqrt(sum(l_v * l_v for l_v in left_raw))
            norm_r = math.sqrt(sum(r_v * r_v for r_v in right_raw))
            phase_corr = round(max(-1.0, min(1.0, dot_lr / max(1e-9, norm_l * norm_r))), 2)

            mid_rms = math.sqrt(sum((0.5 * (l_v + r_v)) ** 2 for l_v, r_v in zip(left_raw, right_raw)) / n_samples)
            side_rms = math.sqrt(sum((0.5 * (l_v - r_v)) ** 2 for l_v, r_v in zip(left_raw, right_raw)) / n_samples)
            stereo_width_pct = round(
                max(0.0, min(100.0, (side_rms / max(1e-9, mid_rms + side_rms)) * 100.0)),
                1,
            )

            rms_curve = []
            rms_db_curve = []
            heatmap = []
            low_energy = mid_energy = high_energy = 0.0

            for f_idx in range(num_frames):
                seg = mono_raw[f_idx * frame_len : (f_idx + 1) * frame_len]
                if not seg:
                    continue
                f_rms = math.sqrt(sum(s * s for s in seg) / len(seg))
                rms_curve.append(round(f_rms, 5))
                rms_db_curve.append(round(max(-60.0, min(0.0, 20.0 * math.log10(max(f_rms, 1e-6)))), 2))

                zcr = sum(1 for i in range(1, len(seg)) if (seg[i - 1] >= 0) != (seg[i] >= 0)) / len(seg)
                low_w = max(0.05, 1.0 - min(0.9, zcr * 6.0))
                high_w = min(0.95, zcr * 4.5)
                mid_w = max(0.05, 1.0 - 0.5 * (low_w + high_w))
                low_energy += f_rms * low_w
                mid_energy += f_rms * mid_w
                high_energy += f_rms * high_w

                row = []
                for b in range(heatmap_bins):
                    ratio = b / max(1, heatmap_bins - 1)
                    env = (
                        low_w * math.exp(-((ratio - 0.15) ** 2) / 0.04)
                        + mid_w * math.exp(-((ratio - 0.48) ** 2) / 0.05)
                        + high_w * math.exp(-((ratio - 0.82) ** 2) / 0.06)
                    )
                    row.append(round(max(0.0, min(1.0, (f_rms * 4.2) * (0.35 + 0.65 * env))), 3))
                heatmap.append(row)

            total_band = max(1e-9, low_energy + mid_energy + high_energy)
            low_pct = round(100.0 * low_energy / total_band, 1)
            mid_pct = round(100.0 * mid_energy / total_band, 1)
            high_pct = round(max(0.0, 100.0 - low_pct - mid_pct), 1)
            centroid_hz = round((low_pct * 190.0 + mid_pct * 950.0 + high_pct * 3800.0) / 100.0, 1)

        # Tempo estimation: 20ms onset-strength autocorrelation across 65..165 BPM
        bpm_hop = max(1, int(sr * 0.02))
        n_bpm_hops = n_samples // bpm_hop
        est_bpm = 0.0
        if n_bpm_hops >= 40:
            if _np is not None:
                trimmed = mono[: n_bpm_hops * bpm_hop].reshape(n_bpm_hops, bpm_hop)
                env = _np.sqrt(_np.mean(trimmed * trimmed, axis=1))
                onset = _np.maximum(0.0, _np.diff(env))
                onset = onset - _np.mean(onset)
            else:
                env = [
                    math.sqrt(sum(s * s for s in mono_raw[i * bpm_hop : (i + 1) * bpm_hop]) / bpm_hop)
                    for i in range(n_bpm_hops)
                ]
                onset = [max(0.0, env[i] - env[i - 1]) for i in range(1, len(env))]
                mean_o = sum(onset) / len(onset)
                onset = [x - mean_o for x in onset]

            hop_sec = bpm_hop / float(sr)
            min_lag = max(1, int(round(60.0 / (165.0 * hop_sec))))
            max_lag = min(len(onset) // 2, max(min_lag + 1, int(round(60.0 / (65.0 * hop_sec)))))

            if max_lag > min_lag:
                best_lag = min_lag
                best_score = -1e18
                for lag in range(min_lag, max_lag):
                    if _np is not None:
                        score = float(_np.dot(onset[:-lag], onset[lag:]))
                    else:
                        score = sum(onset[i] * onset[i + lag] for i in range(len(onset) - lag))
                    if score > best_score:
                        best_score = score
                        best_lag = lag

                est_bpm = 60.0 / (best_lag * hop_sec)
                while est_bpm < 70.0:
                    est_bpm *= 2.0
                while est_bpm > 155.0:
                    est_bpm /= 2.0
                est_bpm = round(est_bpm, 1)

        metrics = {
            "file_name": pcm_data.get("file_name", ""),
            "wav_path": pcm_data.get("wav_path", ""),
            "sample_rate": sr,
            "bits_per_sample": int(pcm_data.get("bits_per_sample", 16)),
            "duration_sec": duration_sec,
            "bpm": est_bpm,
            "lufs": approx_lufs,
            "peak_dbfs": peak_dbfs,
            "centroid_hz": centroid_hz,
            "bands_pct": {"low": low_pct, "mid": mid_pct, "high": high_pct},
            "stereo_width_pct": stereo_width_pct,
            "phase_correlation": phase_corr,
        }

        print(
            f"[SUCCESS] Telemetry -> {metrics['bpm']} BPM | {metrics['lufs']} LUFS | "
            f"{metrics['peak_dbfs']} dBFS | {metrics['centroid_hz']} Hz | "
            f"L/M/H {low_pct}/{mid_pct}/{high_pct}% | Width {stereo_width_pct}% | Phase {phase_corr:+.2f}"
        )
        return {
            "status": "ok",
            "metrics": metrics,
            "rms_curve": rms_curve,
            "rms_db_curve": rms_db_curve,
            "heatmap": heatmap,
        }
    except Exception:
        err = traceback.format_exc()
        print(f"[ERROR] compute_telemetry_metrics failed:\n{err}")
        return {"status": "error", "message": err}


# ==============================================================================
# FUNCTION 3: BASELINE DELTA COMPARATOR
# ==============================================================================
def compare_against_baseline(metrics, baseline=None):
    """
    Computes signed metric deltas between a scanned WAV's telemetry and a
    reference baseline. With no reference, deltas remain zero until one is set.

    Args:
        metrics (dict): 'metrics' dict returned by compute_telemetry_metrics().
        baseline (dict | None): Optional metrics dictionary, typically A/B slot A.

    Returns:
        dict: {"status": "ok" | "error", "baseline": dict, "deltas": dict}
    """
    print("[RUN] compare_against_baseline: computing signed metric deltas...")
    try:
        if not isinstance(metrics, dict) or "lufs" not in metrics:
            raise ValueError("Invalid metrics dictionary supplied to compare_against_baseline().")

        has_baseline = isinstance(baseline, dict) and bool(baseline)
        if baseline is not None and not isinstance(baseline, dict):
            raise ValueError("Baseline must be a metrics dictionary or None.")
        ref = dict(baseline) if has_baseline else {
            "label": "No A/B baseline set",
            "bpm": 0.0,
            "lufs": 0.0,
            "peak_dbfs": 0.0,
            "centroid_hz": 0.0,
            "bands_pct": {"low": 0.0, "mid": 0.0, "high": 0.0},
            "stereo_width_pct": 0.0,
            "phase_correlation": 0.0,
        }
        cur_bands = metrics.get("bands_pct") or {"low": 0.0, "mid": 0.0, "high": 0.0}
        ref_bands = ref.get("bands_pct") or {"low": 0.0, "mid": 0.0, "high": 0.0}

        deltas = {
            "bpm": 0.0,
            "lufs": 0.0,
            "peak_dbfs": 0.0,
            "centroid_hz": 0.0,
            "bands_pct": {"low": 0.0, "mid": 0.0, "high": 0.0},
            "stereo_width_pct": 0.0,
            "phase_correlation": 0.0,
        } if not has_baseline else {
            "bpm": round(float(metrics["bpm"]) - float(ref["bpm"]), 1),
            "lufs": round(float(metrics["lufs"]) - float(ref["lufs"]), 2),
            "peak_dbfs": round(float(metrics["peak_dbfs"]) - float(ref["peak_dbfs"]), 2),
            "centroid_hz": round(float(metrics["centroid_hz"]) - float(ref["centroid_hz"]), 1),
            "bands_pct": {
                "low": round(float(cur_bands["low"]) - float(ref_bands["low"]), 1),
                "mid": round(float(cur_bands["mid"]) - float(ref_bands["mid"]), 1),
                "high": round(float(cur_bands["high"]) - float(ref_bands["high"]), 1),
            },
            "stereo_width_pct": round(float(metrics["stereo_width_pct"]) - float(ref["stereo_width_pct"]), 1),
            "phase_correlation": round(float(metrics["phase_correlation"]) - float(ref["phase_correlation"]), 2),
        }
        if has_baseline:
            print(
                f"[SUCCESS] A/B baseline deltas -> BPM {deltas['bpm']:+.1f} | LUFS {deltas['lufs']:+.2f} | "
                f"Peak {deltas['peak_dbfs']:+.2f} dB | Centroid {deltas['centroid_hz']:+.1f} Hz"
            )
        else:
            print("[INFO] No A/B baseline set; comparison deltas start at zero.")
        return {"status": "ok", "baseline": ref, "deltas": deltas}
    except Exception:
        err = traceback.format_exc()
        print(f"[ERROR] compare_against_baseline failed:\n{err}")
        return {"status": "error", "message": err}


# ==============================================================================
# FUNCTION 4: WEB DAW TELEMETRY TAB INJECTOR & LAUNCHER BRIDGE HOOK
# ==============================================================================
TELEMETRY_UI_BLOCK = r"""
<!-- HMS_MODULAR_TELEMETRY_TAB_V1_4 -->
<style>
  /* Legacy tab bar fallback (only used if HTML lacks native v1.4 tabs) */
  #hms-daw-tab-bar { display:flex; align-items:center; gap:8px; padding:8px 16px 0 16px; background:#07090e; }
  .hms-tab-btn { background:#0d111a; color:#94a3b8; border:1px solid #1e293b; border-bottom:none; border-radius:8px 8px 0 0; padding:8px 16px; font-size:12px; font-weight:800; letter-spacing:0.8px; cursor:pointer; }
  .hms-tab-btn.active { background:#131926; color:#00f0ff; border-color:#00f0ff; }

  /* Keep #tab-panel-telemetry free of display:none so v1.4 tab classes control visibility */
  #tab-panel-telemetry { padding:12px 16px 18px 16px; }

  /* Self-contained v1.4-matched styles (immune to Tailwind / browser button resets) */
  #hms-telemetry-module-root.hms-tel-grid { display:grid; grid-template-columns:1.45fr 1fr; gap:14px; color:#f1f5f9; font-family:'Segoe UI', system-ui, sans-serif; }
  @media (max-width: 1100px) { #hms-telemetry-module-root.hms-tel-grid { grid-template-columns:1fr; } }

  #hms-telemetry-module-root .hms-tel-card { background:#0d1320; border:1px solid #1e293b; border-radius:10px; padding:14px 16px; display:flex; flex-direction:column; gap:10px; box-shadow:0 6px 20px rgba(0,0,0,0.4); }
  #hms-telemetry-module-root .panel-header { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:10px; border-bottom:1px solid #1e293b; padding-bottom:10px; }
  #hms-telemetry-module-root .panel-title { font-size:12px; font-weight:800; text-transform:uppercase; letter-spacing:0.9px; color:#34d399; }
  #hms-telemetry-module-root .field-label { display:block; font-size:11px; font-weight:700; color:#94a3b8; letter-spacing:0.4px; margin-top:2px; }
  #hms-telemetry-module-root .hms-tel-toolbar { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }

  /* Read-only WAV path box */
  #hms-telemetry-module-root #telemetryWavPathInput {
    background:#070a10 !important;
    color:#e2e8f0 !important;
    border:1px solid #334155 !important;
    border-radius:6px !important;
    padding:6px 10px !important;
    font-family:Consolas, monospace !important;
    font-size:12px !important;
    min-width:240px;
    outline:none;
  }

  /* Base button shape inside Telemetry tab */
  #hms-telemetry-module-root button {
    display:inline-flex !important;
    align-items:center !important;
    justify-content:center !important;
    gap:6px !important;
    padding:6px 13px !important;
    border-radius:6px !important;
    font-size:12px !important;
    font-weight:700 !important;
    letter-spacing:0.3px !important;
    cursor:pointer !important;
    transition:all 0.15s ease !important;
    white-space:nowrap !important;
  }

  /* Browse WAV -> Steel Blue (matches Load WAV / Master button) */
  #hms-telemetry-module-root #telemetryPickWavBtn {
    background:#172554 !important;
    color:#dbeafe !important;
    border:1px solid #3b82f6 !important;
  }
  #hms-telemetry-module-root #telemetryPickWavBtn:hover {
    background:#1d4ed8 !important;
    box-shadow:0 0 10px rgba(59,130,246,0.45) !important;
  }

  /* Pull from A/B Deck -> Violet (matches Test Stem Signal button) */
  #hms-telemetry-module-root #telemetryPullAbBtn {
    background:#2e1065 !important;
    color:#ede9fe !important;
    border:1px solid #8b5cf6 !important;
  }
  #hms-telemetry-module-root #telemetryPullAbBtn:hover {
    background:#6d28d9 !important;
    box-shadow:0 0 10px rgba(139,92,246,0.45) !important;
  }

  /* Scan WAV -> Emerald Neon (matches PLAY & active TELEMETRY accent) */
  #hms-telemetry-module-root #telemetryRunScanBtn {
    background:#064e3b !important;
    color:#6ee7b7 !important;
    border:1px solid #10b981 !important;
  }
  #hms-telemetry-module-root #telemetryRunScanBtn:hover {
    background:#059669 !important;
    color:#ffffff !important;
    box-shadow:0 0 12px rgba(16,185,129,0.5) !important;
  }

  #hms-telemetry-module-root .hms-tel-canvas { width:100%; height:145px; background:#05080f; border:1px solid #1e293b; border-radius:7px; display:block; }
  #hms-telemetry-module-root .hms-tel-table { width:100%; border-collapse:collapse; font-family:Consolas, monospace; font-size:12px; color:#e2e8f0; }
  #hms-telemetry-module-root .hms-tel-table th, #hms-telemetry-module-root .hms-tel-table td { border-bottom:1px solid #1e293b; padding:7px 8px; text-align:left; }
  #hms-telemetry-module-root .hms-tel-table th { color:#38bdf8; font-size:11px; text-transform:uppercase; }
  #hms-telemetry-module-root #telemetryStatusLine { font-family:Consolas, monospace; font-size:11px; color:#94a3b8; background:#070a10; border:1px solid #1e293b; border-radius:6px; padding:6px 10px; }
</style>
<script>
(function () {
  "use strict";

  const NO_AB_BASELINE = {
    label: "No A/B baseline set",
    bpm: 0, lufs: 0, peak_dbfs: 0, centroid_hz: 0,
    bands_pct: { low: 0, mid: 0, high: 0 },
    stereo_width_pct: 0, phase_correlation: 0,
  };

  let pendingLocalFile = null;
  let telemetryBaseline = null;
  let lastTelemetryReport = null;

  function logSafe(msg, level) {
    if (typeof window.appendLog === "function") window.appendLog(msg, level || "info");
    else console.log("[HMS-TELEMETRY]", msg);
  }

  function clearHardcodedDefaults() {
    // Never pre-fill a hardcoded track folder or WAV filename on startup
    const songDirEl = document.getElementById("songDirInput");
    if (songDirEl && /sensory_bleed/i.test(songDirEl.value || "")) {
      songDirEl.value = "";
      songDirEl.placeholder = "Browse to select a song stems folder...";
    }
    const telInput = document.getElementById("telemetryWavPathInput");
    if (telInput) {
      telInput.value = "";
      telInput.placeholder = "No WAV loaded — click Browse WAV...";
    }
  }

  function drawRmsCurve(rmsDbCurve) {
    const canvas = document.getElementById("telemetryRmsCanvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width, h = canvas.height;
    ctx.fillStyle = "#05080f";
    ctx.fillRect(0, 0, w, h);

    // Subtle dB reference lines (-48, -36, -24, -12 dBFS)
    ctx.strokeStyle = "rgba(30, 41, 59, 0.7)";
    ctx.lineWidth = 1;
    for (let g = 1; g <= 3; g++) {
      const y = (h * g) / 4;
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
    }

    if (!Array.isArray(rmsDbCurve) || rmsDbCurve.length < 2) return;
    ctx.strokeStyle = "#00f0ff";
    ctx.lineWidth = 2;
    ctx.beginPath();
    rmsDbCurve.forEach((db, idx) => {
      const x = (idx / (rmsDbCurve.length - 1)) * w;
      const norm = Math.max(0, Math.min(1, (db + 60) / 60));
      const y = h - norm * (h - 14) - 7;
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }

  function drawHeatmap(heatmap) {
    const canvas = document.getElementById("telemetryHeatmapCanvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width, h = canvas.height;
    ctx.fillStyle = "#05080f";
    ctx.fillRect(0, 0, w, h);

    if (!Array.isArray(heatmap) || !heatmap.length) return;
    const cols = heatmap.length;
    const rows = heatmap[0].length || 16;
    const cw = w / cols;
    const ch = h / rows;

    for (let t = 0; t < cols; t++) {
      for (let b = 0; b < rows; b++) {
        const v = Math.max(0, Math.min(1, heatmap[t][b] || 0));
        const hue = Math.round(215 - v * 200);
        const light = Math.round(10 + v * 48);
        ctx.fillStyle = `hsl(${hue}, 90%, ${light}%)`;
        ctx.fillRect(t * cw, h - (b + 1) * ch, Math.ceil(cw), Math.ceil(ch));
      }
    }
  }

  function fmtSigned(num, decimals, suffix) {
    if (num === null || num === undefined || !Number.isFinite(Number(num))) return "—";
    const n = Number(num);
    return `${n >= 0 ? "+" : ""}${n.toFixed(decimals)}${suffix || ""}`;
  }

  function renderTelemetryResult(data) {
    const m = data.metrics || {};
    const d = data.deltas || {};
    const baseline = data.baseline || NO_AB_BASELINE;
    const bands = m.bands_pct;
    const baseBands = baseline.bands_pct || NO_AB_BASELINE.bands_pct;
    const bandDeltas = d.bands_pct || {};
    lastTelemetryReport = data;

    const badge = document.getElementById("telemetryFileBadge");
    if (badge) badge.textContent = `${m.file_name || "Loaded WAV"} (${m.duration_sec || 0}s @ ${m.sample_rate || 44100}Hz)`;

    const show = (value, suffix) => value === null || value === undefined || !Number.isFinite(Number(value))
      ? "N/A"
      : `${value}${suffix || ""}`;
    document.getElementById("tel-cur-bpm").textContent = show(m.bpm, " BPM");
    document.getElementById("tel-d-bpm").textContent = fmtSigned(d.bpm, 1, "");
    document.getElementById("tel-cur-lufs").textContent = show(m.lufs, m.lufs_estimated ? " LUFS (est.)" : " LUFS");
    document.getElementById("tel-d-lufs").textContent = fmtSigned(d.lufs, 2, "");
    document.getElementById("tel-cur-peak").textContent = show(m.peak_dbfs, " dBFS");
    document.getElementById("tel-d-peak").textContent = fmtSigned(d.peak_dbfs, 2, "");
    document.getElementById("tel-cur-cent").textContent = show(m.centroid_hz, " Hz");
    document.getElementById("tel-d-cent").textContent = fmtSigned(d.centroid_hz, 1, " Hz");
    document.getElementById("tel-cur-bands").textContent = bands
      ? `${show(bands.low, "%")} / ${show(bands.mid, "%")} / ${show(bands.high, "%")}`
      : "N/A";
    document.getElementById("tel-d-bands").textContent =
      `${fmtSigned(bandDeltas.low, 1)} / ${fmtSigned(bandDeltas.mid, 1)} / ${fmtSigned(bandDeltas.high, 1)}`;
    document.getElementById("tel-cur-width").textContent = show(m.stereo_width_pct, "%");
    document.getElementById("tel-d-width").textContent = fmtSigned(d.stereo_width_pct, 1, "%");
    document.getElementById("tel-cur-phase").textContent = fmtSigned(m.phase_correlation, 2, "");
    document.getElementById("tel-d-phase").textContent = fmtSigned(d.phase_correlation, 2, "");
    document.getElementById("tel-base-bpm").textContent = show(baseline.bpm, " BPM");
    document.getElementById("tel-base-lufs").textContent = show(baseline.lufs, " LUFS");
    document.getElementById("tel-base-peak").textContent = show(baseline.peak_dbfs, " dBFS");
    document.getElementById("tel-base-cent").textContent = show(baseline.centroid_hz, " Hz");
    document.getElementById("tel-base-bands").textContent = baseBands
      ? `${show(baseBands.low, "%")} / ${show(baseBands.mid, "%")} / ${show(baseBands.high, "%")}`
      : "N/A";
    document.getElementById("tel-base-width").textContent = show(baseline.stereo_width_pct, "%");
    document.getElementById("tel-base-phase").textContent = fmtSigned(baseline.phase_correlation, 2, "");
    document.getElementById("tel-baseline-label").textContent = baseline.label || "No A/B baseline set";

    drawRmsCurve(data.rms_db_curve || []);
    drawHeatmap(data.heatmap || []);
  }

  function buildTelemetryInnerHtml() {
    return `
      <div id="hms-telemetry-module-root" class="hms-tel-grid">
        <div class="hms-tel-card">
          <div class="panel-header">
            <span class="panel-title">WAV Telemetry — RMS Curve &amp; Spectral Heatmap</span>
            <div class="hms-tel-toolbar">
              <input type="text" id="telemetryWavPathInput" value="" readonly placeholder="No WAV loaded — click Browse WAV..." style="width:260px;" />
              <button type="button" id="telemetryPickWavBtn">Browse WAV</button>
              <button type="button" id="telemetryPullAbBtn" title="Pull the WAV currently loaded in the A/B Deck">Pull from A/B Deck</button>
              <button type="button" id="telemetrySetABaselineBtn">Use A as Baseline</button>
              <button type="button" id="telemetryCompareBBtn">Compare B to A</button>
              <button type="button" id="telemetryResetBaselineBtn">Reset Baseline</button>
              <button type="button" class="btn-cyan" id="telemetryRunScanBtn">Scan WAV</button>
            </div>
          </div>
          <input type="file" id="telemetryLocalWavPicker" accept=".wav,audio/wav" style="display:none;" />
          <div id="telemetryStatusLine">Status: No A/B baseline set; comparison deltas start at zero.</div>

          <label class="field-label">RMS Energy Curve (dBFS over time)</label>
          <canvas id="telemetryRmsCanvas" class="hms-tel-canvas" width="760" height="145"></canvas>

          <label class="field-label">Spectral Heatmap (Time x 16 Log Frequency Bands)</label>
          <canvas id="telemetryHeatmapCanvas" class="hms-tel-canvas" width="760" height="150"></canvas>
        </div>

        <div class="hms-tel-card">
          <div class="panel-header">
            <span class="panel-title" style="color:#ffb800;">Scan vs. A/B Reference</span>
            <span id="telemetryFileBadge" style="font-family:Consolas,monospace;font-size:11px;color:#94a3b8;">No WAV loaded</span>
          </div>
          <div id="tel-baseline-label" style="font-family:Consolas,monospace;font-size:11px;color:#fbbf24;">No A/B baseline set — deltas at zero</div>
          <table class="hms-tel-table">
            <thead>
              <tr><th>Metric</th><th>Loaded WAV</th><th>A Baseline</th><th>Delta vs A</th></tr>
            </thead>
            <tbody>
              <tr><td>Tempo</td><td id="tel-cur-bpm">-</td><td id="tel-base-bpm">0 BPM</td><td id="tel-d-bpm">+0.0</td></tr>
              <tr><td>Loudness</td><td id="tel-cur-lufs">-</td><td id="tel-base-lufs">0 LUFS</td><td id="tel-d-lufs">+0.00</td></tr>
              <tr><td>Peak</td><td id="tel-cur-peak">-</td><td id="tel-base-peak">0 dBFS</td><td id="tel-d-peak">+0.00</td></tr>
              <tr><td>Centroid</td><td id="tel-cur-cent">-</td><td id="tel-base-cent">0 Hz</td><td id="tel-d-cent">+0.0 Hz</td></tr>
              <tr><td>Low / Mid / High</td><td id="tel-cur-bands">-</td><td id="tel-base-bands">0% / 0% / 0%</td><td id="tel-d-bands">+0.0 / +0.0 / +0.0</td></tr>
              <tr><td>Stereo Width</td><td id="tel-cur-width">-</td><td id="tel-base-width">0%</td><td id="tel-d-width">+0.0%</td></tr>
              <tr><td>Phase Corr</td><td id="tel-cur-phase">-</td><td id="tel-base-phase">+0.00</td><td id="tel-d-phase">+0.00</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function zeroTelemetryDeltas() {
    return {
      bpm: 0, lufs: 0, peak_dbfs: 0, centroid_hz: 0,
      bands_pct: { low: 0, mid: 0, high: 0 },
      stereo_width_pct: 0, phase_correlation: 0,
    };
  }

  function getAbSource(slot) {
    return window.__HMS_AB_SOURCES__ && window.__HMS_AB_SOURCES__[slot];
  }

  function isFullDiskPath(path) {
    return Boolean(path && ((path.indexOf(":\\") === 1) || (path.indexOf(":/") === 1) || path.startsWith("/")));
  }

  async function resolveAbSourcePath(slot) {
    const source = getAbSource(slot);
    if (!source) throw new Error(`Load a WAV into A/B slot ${slot} first.`);
    if (isFullDiskPath(source.path)) return source.path;

    const api = window.pywebview && window.pywebview.api;
    if (api && typeof api.resolve_ab_deck_wav === "function") {
      const searchDirs = [];
      document.querySelectorAll('input[type="text"]').forEach((input) => {
        const value = (input.value || "").trim();
        if (input.id !== "telemetryWavPathInput" && /^[A-Za-z]:[\\/]/.test(value) &&
            !/\.wav$/i.test(value) && !searchDirs.includes(value)) searchDirs.push(value);
      });
      const result = await api.resolve_ab_deck_wav({ filename: source.name, search_dirs: searchDirs });
      if (result && result.status === "ok" && isFullDiskPath(result.file_path)) return result.file_path;
      if (typeof api.browse_wav_file === "function") {
        const picked = await api.browse_wav_file(`Locate A/B slot ${slot}: ${source.name}`);
        const pickedName = picked && String(picked.filename || picked.file_path || "").split(/[\\/]/).pop();
        if (picked && picked.status === "ok" && isFullDiskPath(picked.file_path) &&
            pickedName.toLowerCase() === String(source.name || "").toLowerCase()) {
          return picked.file_path;
        }
        if (picked && picked.status === "ok") {
          throw new Error(`Selected WAV does not match slot ${slot} (${source.name}).`);
        }
      }
    }
    throw new Error(`Cannot resolve slot ${slot} to a disk WAV. Use the Telemetry Browse button to select it once.`);
  }

  async function setTelemetryBaselineFromA() {
    const statusEl = document.getElementById("telemetryStatusLine");
    try {
      const source = getAbSource("A");
      const wavPath = await resolveAbSourcePath("A");
      const api = window.pywebview && window.pywebview.api;
      if (!api || typeof api.analyze_wav_telemetry !== "function") {
        throw new Error("Accurate A/B comparison requires the HMS Python telemetry bridge.");
      }
      if (statusEl) statusEl.textContent = `Status: Measuring A baseline — ${source.name}...`;
      const report = await api.analyze_wav_telemetry({ wav_path: wavPath });
      if (!report || report.status !== "ok") throw new Error(report && report.message || "Could not measure slot A.");
      telemetryBaseline = { ...report.metrics, label: `A baseline: ${source.name}` };
      window.__HMS_TELEMETRY_BASELINE__ = telemetryBaseline;
      pendingLocalFile = null;
      document.getElementById("telemetryWavPathInput").value = wavPath;
      renderTelemetryResult({
        ...report,
        baseline: telemetryBaseline,
        deltas: zeroTelemetryDeltas(),
      });
      if (statusEl) statusEl.textContent = `Status: A baseline set from ${source.name}. Load B and compare.`;
      logSafe(`[SUCCESS] Telemetry baseline set from A: ${source.name}`, "ok");
    } catch (error) {
      if (statusEl) statusEl.textContent = `Status: Could not set A baseline — ${error.message}`;
      logSafe(`[ERROR] Could not set A telemetry baseline: ${error.message}`, "err");
    }
  }

  async function compareTelemetrySlotB() {
    const statusEl = document.getElementById("telemetryStatusLine");
    try {
      const source = getAbSource("B");
      const wavPath = await resolveAbSourcePath("B");
      if (!telemetryBaseline) throw new Error("Set slot A as the baseline first.");
      pendingLocalFile = null;
      document.getElementById("telemetryWavPathInput").value = wavPath;
      if (source && source.name && statusEl) {
        statusEl.textContent = `Status: Comparing B — ${source.name} — against A...`;
      }
      await scanLoadedWav();
    } catch (error) {
      if (statusEl) statusEl.textContent = `Status: Could not compare B — ${error.message}`;
      logSafe(`[ERROR] Could not compare B to A: ${error.message}`, "err");
    }
  }

  function resetTelemetryBaseline() {
    telemetryBaseline = null;
    window.__HMS_TELEMETRY_BASELINE__ = null;
    if (lastTelemetryReport) {
      renderTelemetryResult({
        ...lastTelemetryReport,
        baseline: NO_AB_BASELINE,
        deltas: zeroTelemetryDeltas(),
      });
    } else {
      ["tel-base-bpm", "tel-base-lufs", "tel-base-peak", "tel-base-cent", "tel-base-width"].forEach((id) => {
        const cell = document.getElementById(id);
        if (cell) cell.textContent = "0";
      });
      ["tel-d-bpm", "tel-d-lufs", "tel-d-peak", "tel-d-cent", "tel-d-width", "tel-d-phase"].forEach((id) => {
        const cell = document.getElementById(id);
        if (cell) cell.textContent = "+0";
      });
      const baseBands = document.getElementById("tel-base-bands");
      const deltaBands = document.getElementById("tel-d-bands");
      if (baseBands) baseBands.textContent = "0% / 0% / 0%";
      if (deltaBands) deltaBands.textContent = "+0 / +0 / +0";
      const basePhase = document.getElementById("tel-base-phase");
      if (basePhase) basePhase.textContent = "+0.00";
    }
    const label = document.getElementById("tel-baseline-label");
    if (label) label.textContent = NO_AB_BASELINE.label + " — deltas at zero";
    const statusEl = document.getElementById("telemetryStatusLine");
    if (statusEl) statusEl.textContent = "Status: A/B baseline reset; comparison deltas start at zero.";
    logSafe("[INFO] Telemetry A/B baseline reset to zero.", "info");
  }

  async function scanLoadedWav() {
    const wavInput = document.getElementById("telemetryWavPathInput");
    const statusEl = document.getElementById("telemetryStatusLine");
    const wavPath = (wavInput ? wavInput.value : "").trim();

    if (!wavPath) {
      if (statusEl) statusEl.textContent = "Status: Browse and load a .wav file first.";
      logSafe("[ERROR] No WAV loaded. Click 'Browse WAV' first.", "err");
      return;
    }

    if (statusEl) statusEl.textContent = `Status: Scanning ${wavPath.split(/[\\/]/).pop()} ...`;

    // Path 1: Native PyWebView Python bridge (analyze_wav_telemetry)
    const hasDiskPath = (wavPath.indexOf(":\\") === 1) || (wavPath.indexOf(":/") === 1) || wavPath.startsWith("/");
    if (hasDiskPath && window.pywebview && window.pywebview.api && typeof window.pywebview.api.analyze_wav_telemetry === "function") {
      try {
        const res = await window.pywebview.api.analyze_wav_telemetry({
          wav_path: wavPath,
          baseline: telemetryBaseline,
        });
        if (res && res.status === "ok") {
          renderTelemetryResult(res);
          const reference = telemetryBaseline ? ` against ${telemetryBaseline.label}` : " (no reference; deltas at zero)";
          if (statusEl) statusEl.textContent = `Status: Scan complete -> ${res.metrics.file_name}${reference}`;
          logSafe(`[SUCCESS] Telemetry scanned: ${res.metrics.file_name}${reference}`, "ok");
        } else {
          const msg = res ? res.message : "Telemetry scan failed.";
          if (statusEl) statusEl.textContent = `Status: ERROR - ${msg}`;
          logSafe(`[ERROR] ${msg}`, "err");
        }
        return;
      } catch (err) {
        if (statusEl) statusEl.textContent = `Status: Bridge exception - ${err}`;
        logSafe(`[ERROR] Telemetry bridge exception: ${err}`, "err");
        return;
      }
    }

    // Path 2: Standalone Browser fallback when opened outside PyWebView
    if (pendingLocalFile) {
      try {
        const buf = await pendingLocalFile.arrayBuffer();
        const AC = window.AudioContext || window.webkitAudioContext;
        const ctx = new AC();
        const decoded = await ctx.decodeAudioData(buf.slice(0));
        const ch0 = decoded.getChannelData(0);
        const ch1 = decoded.numberOfChannels > 1 ? decoded.getChannelData(1) : ch0;

        let peak = 0, sumSq = 0, dot = 0, nL = 0, nR = 0, midSq = 0, sideSq = 0;
        for (let i = 0; i < ch0.length; i++) {
          const l = ch0[i], r = ch1[i], m = 0.5 * (l + r), s = 0.5 * (l - r);
          const a = Math.max(Math.abs(l), Math.abs(r));
          if (a > peak) peak = a;
          sumSq += m * m; dot += l * r; nL += l * l; nR += r * r;
          midSq += m * m; sideSq += s * s;
        }
        const rmsDbCurve = [];
        const frames = 80;
        const step = Math.max(1, Math.floor(ch0.length / frames));
        for (let f = 0; f < frames; f++) {
          let sq = 0;
          const end = Math.min(ch0.length, (f + 1) * step);
          for (let i = f * step; i < end; i++) {
            const m = 0.5 * (ch0[i] + ch1[i]);
            sq += m * m;
          }
          const r = Math.sqrt(sq / Math.max(1, end - f * step));
          rmsDbCurve.push(Math.max(-60, Math.min(0, 20 * Math.log10(Math.max(r, 1e-6)))));
        }

        const lufs = Number((20 * Math.log10(Math.max(Math.sqrt(sumSq / ch0.length), 1e-7)) - 0.691).toFixed(2));
        const peakDb = Number((20 * Math.log10(Math.max(peak, 1e-7))).toFixed(2));
        const phase = Number(Math.max(-1, Math.min(1, dot / Math.max(1e-9, Math.sqrt(nL) * Math.sqrt(nR)))).toFixed(2));
        const mRms = Math.sqrt(midSq / ch0.length), sRms = Math.sqrt(sideSq / ch0.length);
        const width = Number(((sRms / Math.max(1e-9, mRms + sRms)) * 100).toFixed(1));

        renderTelemetryResult({
          metrics: {
            file_name: pendingLocalFile.name,
            sample_rate: decoded.sampleRate,
            duration_sec: Number(decoded.duration.toFixed(2)),
            bpm: null,
            lufs: lufs,
            lufs_estimated: true,
            peak_dbfs: peakDb,
            centroid_hz: null,
            bands_pct: null,
            stereo_width_pct: width,
            phase_correlation: phase,
          },
          deltas: {
            bpm: null,
            lufs: telemetryBaseline ? Number((lufs - telemetryBaseline.lufs).toFixed(2)) : 0,
            peak_dbfs: telemetryBaseline ? Number((peakDb - telemetryBaseline.peak_dbfs).toFixed(2)) : 0,
            centroid_hz: null,
            bands_pct: { low: null, mid: null, high: null },
            stereo_width_pct: telemetryBaseline ? Number((width - telemetryBaseline.stereo_width_pct).toFixed(1)) : 0,
            phase_correlation: telemetryBaseline ? Number((phase - telemetryBaseline.phase_correlation).toFixed(2)) : 0,
          },
          baseline: telemetryBaseline || NO_AB_BASELINE,
          rms_db_curve: rmsDbCurve,
          heatmap: [],
        });
        if (statusEl) statusEl.textContent = `Status: Browser quick-scan complete (launch via hms_web_daw_launcher.py for full FFT/BPM/heatmap).`;
      } catch (err) {
        if (statusEl) statusEl.textContent = `Status: Browser decode error - ${err}`;
      }
    }
  }

  function mountTelemetryTab() {
    clearHardcodedDefaults();

    let existingPanel = document.getElementById("tab-panel-telemetry");
    if (existingPanel) {
      if (!document.getElementById("hms-telemetry-module-root")) {
        existingPanel.innerHTML = buildTelemetryInnerHtml();
      }
    } else {
      const studioGrid = document.querySelector(".studio-grid");
      if (!studioGrid || !studioGrid.parentNode) return;

      const tabBar = document.createElement("div");
      tabBar.id = "hms-daw-tab-bar";
      tabBar.innerHTML = `
        <button type="button" id="tab-btn-studio" class="hms-tab-btn active">STUDIO MIXER</button>
        <button type="button" id="tab-btn-telemetry" class="hms-tab-btn">TELEMETRY</button>
      `;

      existingPanel = document.createElement("div");
      existingPanel.id = "tab-panel-telemetry";
      existingPanel.innerHTML = buildTelemetryInnerHtml();

      studioGrid.parentNode.insertBefore(tabBar, studioGrid);
      studioGrid.parentNode.insertBefore(existingPanel, studioGrid.nextSibling);

      const btnStudio = document.getElementById("tab-btn-studio");
      const btnTel = document.getElementById("tab-btn-telemetry");
      btnStudio.addEventListener("click", () => {
        btnStudio.classList.add("active");
        btnTel.classList.remove("active");
        studioGrid.style.display = "";
        existingPanel.style.display = "none";
      });
      btnTel.addEventListener("click", () => {
        btnTel.classList.add("active");
        btnStudio.classList.remove("active");
        studioGrid.style.display = "none";
        existingPanel.style.display = "block";
      });
    }

    const wavInput = document.getElementById("telemetryWavPathInput");
    const pickBtn = document.getElementById("telemetryPickWavBtn");
    const scanBtn = document.getElementById("telemetryRunScanBtn");
    const localPicker = document.getElementById("telemetryLocalWavPicker");
    const badge = document.getElementById("telemetryFileBadge");
    const statusEl = document.getElementById("telemetryStatusLine");

    if (localPicker && !localPicker.dataset.hmsBound) {
      localPicker.dataset.hmsBound = "1";
      localPicker.addEventListener("change", (ev) => {
        const f = ev.target.files && ev.target.files[0];
        if (!f) return;
        pendingLocalFile = f;
        if (wavInput) wavInput.value = f.path || f.name;
        if (badge) badge.textContent = `${f.name} (ready)`;
        if (statusEl) statusEl.textContent = `Status: Loaded ${f.name} — click 'Scan WAV'.`;
      });
    }

    if (pickBtn && !pickBtn.dataset.hmsBound) {
      pickBtn.dataset.hmsBound = "1";
      pickBtn.addEventListener("click", async () => {
        // 1. Native PyWebView WAV picker
        if (window.pywebview && window.pywebview.api) {
          const fn = window.pywebview.api.browse_wav_file || window.pywebview.api.browse_song_file;
          if (typeof fn === "function") {
            const res = await fn.call(window.pywebview.api, "Select WAV File for Telemetry");
            if (res && res.status === "ok" && res.file_path) {
              pendingLocalFile = null;
              if (wavInput) wavInput.value = res.file_path;
              const shortName = res.filename || res.file_path.split(/[\\/]/).pop();
              if (badge) badge.textContent = `${shortName} (ready)`;
              if (statusEl) statusEl.textContent = `Status: Loaded ${shortName} — click 'Scan WAV'.`;
              logSafe(`[SUCCESS] Loaded WAV for Telemetry: ${res.file_path}`, "ok");
            }
            return;
          }
        }
        // 2. Local REST API (:8765) browse fallback for Chrome/Brave
        try {
          const r = await fetch("http://127.0.0.1:8765/api/browse_song", { method: "POST" });
          if (r.ok) {
            const res = await r.json();
            if (res && res.status === "ok" && res.file_path) {
              pendingLocalFile = null;
              if (wavInput) wavInput.value = res.file_path;
              const shortName = res.file_path.split(/[\\/]/).pop();
              if (badge) badge.textContent = `${shortName} (ready)`;
              if (statusEl) statusEl.textContent = `Status: Loaded ${shortName} — click 'Scan WAV'.`;
              return;
            }
          }
        } catch (e) {}
        // 3. Browser local file input fallback
        if (localPicker) localPicker.click();
      });
    }

    if (scanBtn && !scanBtn.dataset.hmsBound) {
      scanBtn.dataset.hmsBound = "1";
      scanBtn.addEventListener("click", scanLoadedWav);
    }
    const setBaselineBtn = document.getElementById("telemetrySetABaselineBtn");
    if (setBaselineBtn && !setBaselineBtn.dataset.hmsBound) {
      setBaselineBtn.dataset.hmsBound = "1";
      setBaselineBtn.addEventListener("click", setTelemetryBaselineFromA);
    }
    const compareBBtn = document.getElementById("telemetryCompareBBtn");
    if (compareBBtn && !compareBBtn.dataset.hmsBound) {
      compareBBtn.dataset.hmsBound = "1";
      compareBBtn.addEventListener("click", compareTelemetrySlotB);
    }
    const resetBaselineBtn = document.getElementById("telemetryResetBaselineBtn");
    if (resetBaselineBtn && !resetBaselineBtn.dataset.hmsBound) {
      resetBaselineBtn.dataset.hmsBound = "1";
      resetBaselineBtn.addEventListener("click", resetTelemetryBaseline);
    }
    bindPullFromAbDeckButton();
  }

  // Passive A/B Deck tracker: records latest loaded WAV without auto-filling Telemetry
  if (!window.__HMS_AB_DECK_LATEST__) {
    window.__HMS_AB_DECK_LATEST__ = { file: null, path: "", name: "" };
  }
  if (!window.__HMS_AB_SOURCES__) {
    window.__HMS_AB_SOURCES__ = { A: null, B: null };
  }

  function extractBaseName(raw) {
    return String(raw || "").split("\\").pop().split("/").pop();
  }

  function installPassiveAbDeckListener() {
    if (window.__HMS_AB_DECK_LISTENER_BOUND__) return;
    window.__HMS_AB_DECK_LISTENER_BOUND__ = true;

    window.__HMS_AB_SOURCES__ = window.__HMS_AB_SOURCES__ || { A: null, B: null };
    window.addEventListener("hms-ab-source-loaded", (event) => {
      const detail = event.detail || {};
      if (detail.slot !== "A" && detail.slot !== "B") return;
      window.__HMS_AB_SOURCES__[detail.slot] = {
        file: detail.file || null,
        path: detail.path || "",
        name: detail.name || "",
      };
      if (detail.slot === "A") {
        resetTelemetryBaseline();
        const statusEl = document.getElementById("telemetryStatusLine");
        if (statusEl) statusEl.textContent = `Status: Slot A changed to ${detail.name || "a new WAV"}; set it as the baseline.`;
      }
      window.__HMS_AB_DECK_LATEST__ = {
        file: detail.file || null,
        path: detail.path || "",
        name: detail.name || "",
      };
    });

    // 1. Capture any local .wav picked via Load WAV / Master (ignore Telemetry's own picker)
    document.addEventListener("change", (ev) => {
      const el = ev.target;
      if (!el || el.tagName !== "INPUT" || el.type !== "file") return;
      if (el.id === "telemetryLocalWavPicker") return;
      const f = el.files && el.files[0];
      if (!f || !/\.wav$/i.test(f.name || "")) return;
      window.__HMS_AB_DECK_LATEST__ = {
        file: f,
        path: f.path || "",
        name: f.name,
      };
    }, true);

    // 2. Capture tracks chosen in the A/B dropdown (already carries full Windows disk path)
    document.addEventListener("change", (ev) => {
      const el = ev.target;
      if (!el || el.id !== "hms-ab-track-select" || !el.value) return;
      if (!/\.wav$/i.test(el.value)) return;
      window.__HMS_AB_DECK_LATEST__ = {
        file: null,
        path: el.value,
        name: extractBaseName(el.value),
      };
    }, true);

    // 3. Capture /api/stream_wav?path=... audio sources played in the deck
    const syncFromAudioEl = (el) => {
      if (!el || el.tagName !== "AUDIO") return;
      const src = el.currentSrc || el.src || "";
      const m = src.match(/[?&]path=([^&]+)/i);
      if (m && m[1]) {
        const decodedPath = decodeURIComponent(m[1]);
        if (/\.wav$/i.test(decodedPath)) {
          window.__HMS_AB_DECK_LATEST__ = {
            file: null,
            path: decodedPath,
            name: extractBaseName(decodedPath),
          };
        }
      }
    };
    document.addEventListener("play", (ev) => syncFromAudioEl(ev.target), true);
    document.addEventListener("loadedmetadata", (ev) => syncFromAudioEl(ev.target), true);
  }

  function bindPullFromAbDeckButton() {
    const pullBtn = document.getElementById("telemetryPullAbBtn");
    const wavInput = document.getElementById("telemetryWavPathInput");
    const badge = document.getElementById("telemetryFileBadge");
    const statusEl = document.getElementById("telemetryStatusLine");

    if (!pullBtn || pullBtn.dataset.hmsBound) return;
    pullBtn.dataset.hmsBound = "1";

    pullBtn.addEventListener("click", async () => {
      const latest = window.__HMS_AB_DECK_LATEST__ || { file: null, path: "", name: "" };
      if (!latest.path && !latest.file && !latest.name) {
        if (statusEl) statusEl.textContent = "Status: No WAV is loaded in the A/B Deck yet. Load one there or click 'Browse WAV'.";
        logSafe("[INFO] A/B Deck has no WAV loaded to pull into Telemetry.", "info");
        return;
      }

      // Case A: Full Windows disk path is already known -> ready for Python full FFT/BPM scan
      if (latest.path && (latest.path.indexOf(":\\") === 1 || latest.path.indexOf(":/") === 1 || latest.path.startsWith("/"))) {
        pendingLocalFile = null;
        if (wavInput) wavInput.value = latest.path;
        if (badge) badge.textContent = `${latest.name || extractBaseName(latest.path)} (from A/B Deck)`;
        if (statusEl) statusEl.textContent = `Status: Pulled from A/B Deck -> ${latest.name} (click 'Scan WAV').`;
        logSafe(`[SUCCESS] Pulled A/B Deck WAV into Telemetry: ${latest.path}`, "ok");
        return;
      }

      // Case B: Browser File object from Load WAV / Master -> try resolving full disk path in active folders
      // Collect every populated Windows folder path from any v1.4 or legacy text input
      const searchDirs = [];
      document.querySelectorAll('input[type="text"]').forEach((inp) => {
        if (inp.id === "telemetryWavPathInput") return;
        const v = (inp.value || "").trim();
        if (/^[A-Za-z]:[\\/]/.test(v) && !/\.wav$/i.test(v) && !searchDirs.includes(v)) {
          searchDirs.push(v);
        }
      });

      if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.resolve_ab_deck_wav === "function") {
        try {
          const res = await window.pywebview.api.resolve_ab_deck_wav({
            filename: latest.name,
            search_dirs: searchDirs,
          });
          if (res && res.status === "ok" && res.file_path) {
            pendingLocalFile = null;
            if (wavInput) wavInput.value = res.file_path;
            if (badge) badge.textContent = `${res.filename} (A/B Deck -> disk)`;
            if (statusEl) statusEl.textContent = `Status: Pulled & resolved on disk -> ${res.filename} (click 'Scan WAV').`;
            logSafe(`[SUCCESS] Pulled A/B Deck WAV (disk path resolved): ${res.file_path}`, "ok");
            return;
          }
        } catch (err) {
          logSafe(`[INFO] Disk lookup fallback for A/B Deck WAV: ${err}`, "info");
        }
      }

      // Case C: File lives outside standard audio roots -> prompt native WAV picker once for full disk path
      if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.browse_wav_file === "function") {
        if (statusEl) statusEl.textContent = `Status: '${latest.name}' is outside standard folders — select it once for full FFT heatmap...`;
        const picked = await window.pywebview.api.browse_wav_file(`Locate ${latest.name} for Full FFT Heatmap`);
        if (picked && picked.status === "ok" && picked.file_path) {
          pendingLocalFile = null;
          if (wavInput) wavInput.value = picked.file_path;
          const shortName = picked.filename || extractBaseName(picked.file_path);
          if (badge) badge.textContent = `${shortName} (disk verified)`;
          if (statusEl) statusEl.textContent = `Status: Disk path locked -> ${shortName} (click 'Scan WAV').`;
          logSafe(`[SUCCESS] Disk path resolved via native picker: ${picked.file_path}`, "ok");
          return;
        }
      }

      // Final fallback if user cancels the native locate dialog
      pendingLocalFile = latest.file || null;
      if (wavInput) wavInput.value = latest.name;
      if (badge) badge.textContent = `${latest.name} (memory — no heatmap)`;
      if (statusEl) statusEl.textContent = `Status: Memory mode (no heatmap). Click 'Browse WAV' for full Python FFT scan.`;
      logSafe(`[INFO] Pull fell back to memory mode for: ${latest.name}`, "info");
    });
  }

  installPassiveAbDeckListener();


  if (document.readyState === "loading") {
    window.addEventListener("DOMContentLoaded", mountTelemetryTab);
  } else {
    mountTelemetryTab();
  }
  window.addEventListener("pywebviewready", mountTelemetryTab);
})();
</script>
<!-- /HMS_MODULAR_TELEMETRY_TAB_V1_4 -->
"""


def _sta_winforms_pick_wav(title="Select WAV File for Telemetry"):
    """Topmost STA Windows OpenFileDialog filtered to *.wav (immune to WebView2/Tk deadlocks)."""
    safe_title = str(title or "Select WAV File").replace("'", "''")
    ps_cmd = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$f = New-Object System.Windows.Forms.Form; $f.TopMost = $true; $f.StartPosition = 'CenterScreen'; "
        "$d = New-Object System.Windows.Forms.OpenFileDialog; "
        f"$d.Title = '{safe_title}'; "
        "$d.Filter = 'WAV Audio Files (*.wav)|*.wav|All Files (*.*)|*.*'; "
        "if ($d.ShowDialog($f) -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($d.FileName) }; "
        "$f.Dispose()"
    )
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-STA", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        creationflags=create_no_window,
    )
    return (res.stdout or "").strip()



# === HMS_AB_DECK_PULL_SYNC_V1 ===
def _get_default_audio_search_roots():
    """Returns existing user audio folders to search only after an explicit filename is requested."""
    from pathlib import Path as _Path

    home = _Path.home()
    candidates = [
        r"C:\audio",
        r"H:\suno projects",
        str(home / "OneDrive" / "Documents" / "Image-Line" / "FL Studio" / "Projects"),
        str(home / "Documents" / "Image-Line" / "FL Studio" / "Projects"),
        str(home / "Downloads"),
        str(home / "Music"),
        str(home / "Desktop"),
    ]
    return [os.path.normpath(p) for p in candidates if os.path.isdir(p)]


def resolve_ab_deck_wav_path(filename, search_dirs=None, max_depth=5, timeout_sec=2.5):
    """
    Resolves a WAV filename currently loaded in the A/B Deck to its full disk
    path by checking active UI workspace folders first, then existing local
    audio roots. Strictly rejects empty filenames so no default WAV ever loads.

    Args:
        filename (str): Exact basename of the WAV loaded in the A/B Deck.
        search_dirs (list[str] | None): Active folder paths scraped from the Web DAW UI.
        max_depth (int): Maximum subfolder depth per root directory.
        timeout_sec (float): Wall-clock budget to keep UI clicks responsive.

    Returns:
        dict: {
            "status": "ok" | "not_found" | "error",
            "file_path": str,
            "filename": str,
            "searched_roots": list[str]
        }
    """
    import time as _time

    print(f"[RUN] resolve_ab_deck_wav_path: locating {filename!r} on disk...")
    try:
        # 1. Strict guard: never substitute a default WAV when filename is blank
        clean_name = os.path.basename(str(filename or "").strip())
        if not clean_name:
            msg = "No WAV filename provided by A/B Deck."
            print(f"[ERROR] {msg}")
            return {"status": "error", "file_path": "", "filename": "", "searched_roots": [], "message": msg}

        target_lower = clean_name.lower()
        skip_dirs = {
            ".git", "__pycache__", "node_modules", "build", "dist",
            ".venv", "venv", "$recycle.bin", "system volume information",
        }

        # 2. Build ordered, deduplicated search roots: UI paths first, then local audio roots
        roots = []
        for raw_d in list(search_dirs or []) + _get_default_audio_search_roots():
            d = os.path.normpath(str(raw_d or "").strip())
            if d and os.path.isdir(d) and d not in roots:
                roots.append(d)

        print(f"[INFO] Searching {len(roots)} root(s) (max_depth={max_depth}, timeout={timeout_sec}s): {roots}")
        deadline = _time.monotonic() + float(timeout_sec)

        # 3. Bounded depth-limited walk across roots in priority order
        for root_dir in roots:
            if _time.monotonic() > deadline:
                print(f"[INFO] Search time budget ({timeout_sec}s) reached before scanning {root_dir}.")
                break

            base_depth = root_dir.rstrip(os.sep).count(os.sep)
            for cur_dir, subdirs, files in os.walk(root_dir):
                if _time.monotonic() > deadline:
                    break
                cur_depth = cur_dir.rstrip(os.sep).count(os.sep) - base_depth
                # Prune ignored directories and cap recursion depth
                subdirs[:] = [] if cur_depth >= max_depth else [s for s in subdirs if s.lower() not in skip_dirs]

                for fname in files:
                    if fname.lower() == target_lower:
                        found_path = os.path.normpath(os.path.join(cur_dir, fname))
                        print(f"[SUCCESS] Resolved A/B Deck WAV on disk -> {found_path}")
                        return {
                            "status": "ok",
                            "file_path": found_path,
                            "filename": fname,
                            "searched_roots": roots,
                        }

        print(f"[INFO] '{clean_name}' not found in {len(roots)} root(s).")
        return {"status": "not_found", "file_path": "", "filename": clean_name, "searched_roots": roots}
    except Exception:
        err = traceback.format_exc()
        print(f"[ERROR] resolve_ab_deck_wav_path failed:\n{err}")
        return {"status": "error", "file_path": "", "filename": "", "searched_roots": [], "message": err}
# === /HMS_AB_DECK_PULL_SYNC_V1 ===

def attach_telemetry_to_launcher(launcher_globals):
    """
    Attaches analyze_wav_telemetry() and browse_wav_file() onto HMSWebDawBridge
    and wraps resolve_v1_4_ui_html() inside hms_web_daw_launcher.py so the Web DAW
    loads the TELEMETRY tab with zero hardcoded default WAV paths.

    Args:
        launcher_globals (dict): globals() dictionary from hms_web_daw_launcher.py.
    """
    print("[RUN] attach_telemetry_to_launcher: wiring bridge methods & Web DAW UI hook...")
    try:
        bridge_cls = launcher_globals.get("HMSWebDawBridge")
        if bridge_cls is None:
            raise RuntimeError("HMSWebDawBridge class not found in launcher globals.")

        def browse_wav_file(self, title="Select WAV File for Telemetry"):
            selected = ""
            try:
                win = getattr(self, "_window", None)
                if win is not None and hasattr(win, "create_file_dialog"):
                    try:
                        import webview as _wv
                        dlg_type = getattr(getattr(_wv, "FileDialog", _wv), "OPEN", getattr(_wv, "OPEN_DIALOG", 10))
                        picked = win.create_file_dialog(
                            dlg_type,
                            allow_multiple=False,
                            file_types=("WAV Audio Files (*.wav)", "All files (*.*)"),
                        )
                        if picked:
                            selected = picked[0] if isinstance(picked, (list, tuple)) else str(picked)
                    except Exception as wv_err:
                        print(f"[INFO] pywebview WAV dialog fallback triggered: {wv_err}")

                if not selected:
                    selected = _sta_winforms_pick_wav(title=title)

                if not selected:
                    return {"status": "cancelled", "file_path": "", "filename": ""}

                norm_p = os.path.normpath(selected)
                print(f"[SUCCESS] Browsed WAV for telemetry: {norm_p}")
                return {
                    "status": "ok",
                    "file_path": norm_p,
                    "path": norm_p,
                    "filename": os.path.basename(norm_p),
                }
            except Exception:
                err = traceback.format_exc()
                print(f"[ERROR] browse_wav_file failed:\n{err}")
                return {"status": "error", "file_path": "", "message": err}

        def analyze_wav_telemetry(self, payload=None):
            """Orchestrates Functions 1-3 strictly on an explicitly browsed WAV file."""
            try:
                if isinstance(payload, str):
                    payload = json.loads(payload)
                payload = payload or {}

                wav_path = str(payload.get("wav_path") or payload.get("file_path") or "").strip()
                pcm = read_pcm_wav_channels(wav_path)
                if pcm.get("status") != "ok":
                    return pcm

                tel = compute_telemetry_metrics(pcm)
                if tel.get("status") != "ok":
                    return tel

                cmp_res = compare_against_baseline(tel["metrics"], baseline=payload.get("baseline"))
                if cmp_res.get("status") != "ok":
                    return cmp_res

                return {
                    "status": "ok",
                    "metrics": tel["metrics"],
                    "baseline": cmp_res["baseline"],
                    "deltas": cmp_res["deltas"],
                    "rms_curve": tel["rms_curve"],
                    "rms_db_curve": tel["rms_db_curve"],
                    "heatmap": tel["heatmap"],
                }
            except Exception:
                err = traceback.format_exc()
                print(f"[ERROR] analyze_wav_telemetry failed:\n{err}")
                return {"status": "error", "message": err}

        bridge_cls.browse_wav_file = browse_wav_file

        def resolve_ab_deck_wav(self, payload=None):
            """Bridge wrapper exposing resolve_ab_deck_wav_path() to window.pywebview.api."""
            try:
                if isinstance(payload, str):
                    payload = json.loads(payload)
                payload = payload or {}
                return resolve_ab_deck_wav_path(
                    filename=payload.get("filename", ""),
                    search_dirs=payload.get("search_dirs") or [],
                )
            except Exception:
                err = traceback.format_exc()
                print(f"[ERROR] resolve_ab_deck_wav bridge error:\n{err}")
                return {"status": "error", "file_path": "", "message": err}

        bridge_cls.resolve_ab_deck_wav = resolve_ab_deck_wav

        bridge_cls.analyze_wav_telemetry = analyze_wav_telemetry

        # Wrap resolve_v1_4_ui_html so the runtime Web DAW HTML always carries the TELEMETRY tab
        # and is written atomically into a writable %LOCALAPPDATA% runtime_ui directory (never install_dir).
        orig_resolve = launcher_globals.get("resolve_v1_4_ui_html")
        if callable(orig_resolve) and not getattr(orig_resolve, "_hms_telemetry_wrapped", False):
            def _wrapped_resolve(override_path=None):
                html_path = orig_resolve(override_path)
                try:
                    if html_path and os.path.isfile(html_path):
                        with open(html_path, "r", encoding="utf-8") as fh:
                            src = fh.read()
                        if not src:
                            raise ValueError(f"Resolved Web-DAW HTML is empty: {html_path}")
                        if "HMS_MODULAR_TELEMETRY_TAB_V1_4" not in src and "</body>" in src:
                            patched = src.replace("</body>", TELEMETRY_UI_BLOCK + "\n</body>", 1)
                            runtime_dir = _resolve_telemetry_runtime_ui_dir()
                            runtime_html = _atomic_write_text(
                                runtime_dir / TELEMETRY_RUNTIME_HTML_NAME,
                                patched,
                            )
                            logger.info(
                                "Prepared runtime Web DAW HTML with TELEMETRY tab -> %s",
                                runtime_html,
                            )
                            print(f"[SUCCESS] Prepared runtime Web DAW HTML with TELEMETRY tab -> {runtime_html}")
                            return str(runtime_html)
                except Exception:
                    logger.exception("Telemetry HTML wrapper fallback for %s", html_path)
                    print(f"[ERROR] Telemetry HTML wrapper fallback:\n{traceback.format_exc()}")
                return html_path

            _wrapped_resolve._hms_telemetry_wrapped = True
            launcher_globals["resolve_v1_4_ui_html"] = _wrapped_resolve

        print("[SUCCESS] Attached browse_wav_file, analyze_wav_telemetry, and TELEMETRY tab hook.")
        return True
    except Exception:
        print(f"[ERROR] attach_telemetry_to_launcher failed:\n{traceback.format_exc()}")
        return False


# ==============================================================================
# FUNCTION 5: SAFE, IDEMPOTENT LAUNCHER WIRING UTILITY
# ==============================================================================
LAUNCHER_HOOK_BLOCK = """
# === HMS_WAV_TELEMETRY_HOOK_START ===
try:
    import hms_wav_telemetry as _hms_wav_telemetry
    _hms_wav_telemetry.attach_telemetry_to_launcher(globals())
except Exception:
    print("[ERROR] Failed attaching hms_wav_telemetry to launcher:")
    print(traceback.format_exc())
# === HMS_WAV_TELEMETRY_HOOK_END ===

"""


def wire_into_launcher(launcher_path):
    """
    Safely backs up hms_web_daw_launcher.py, inserts the telemetry hook right
    before `if __name__ == "__main__":`, and validates syntax with py_compile.
    """
    print(f"[RUN] wire_into_launcher: inspecting {launcher_path}")
    try:
        if not os.path.isfile(launcher_path):
            raise FileNotFoundError(f"Launcher not found: {launcher_path}")

        with open(launcher_path, "r", encoding="utf-8") as fh:
            src = fh.read()

        if "HMS_WAV_TELEMETRY_HOOK_START" in src:
            print("[INFO] Telemetry hook is already wired in hms_web_daw_launcher.py.")
            py_compile.compile(launcher_path, doraise=True)
            print("[SUCCESS] Launcher syntax verified 100%.")
            return True

        anchor = 'if __name__ == "__main__":'
        if anchor not in src:
            raise ValueError(f"Could not find anchor `{anchor}` in {launcher_path}")

        # Backup original launcher before editing
        backup_path = launcher_path + ".bak_telemetry"
        shutil.copy2(launcher_path, backup_path)
        print(f"[INFO] Backup created -> {backup_path}")

        updated = src.replace(anchor, LAUNCHER_HOOK_BLOCK + anchor, 1)
        _atomic_write_text(Path(launcher_path), updated)

        # Verify zero syntax errors after patching
        py_compile.compile(launcher_path, doraise=True)
        print(f"[SUCCESS] Wired hms_wav_telemetry into {launcher_path} and verified syntax!")
        return True
    except Exception:
        print(f"[ERROR] wire_into_launcher failed:\n{traceback.format_exc()}")
        return False


# ==============================================================================
# ISOLATED END-TO-END VERIFICATION DRIVER (--test)
# ==============================================================================
def run_self_tests():
    import tempfile
    import wave

    print("=" * 75)
    print("[RUN] Running Full Modular Verification Suite for hms_wav_telemetry.py")
    print("=" * 75)

    # 1. Confirm empty path is strictly blocked (no default WAV filename)
    empty_check = read_pcm_wav_channels("")
    assert empty_check["status"] == "error", "Expected error when no WAV is loaded"

    # 2. Build a synthetic 4-second 100 BPM pulsed stereo 16-bit WAV fixture
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_wav = tmp.name

    try:
        sr = 44100
        duration_s = 4
        beat_period = int(sr * 0.6)  # 100 BPM
        frames = bytearray()
        for n in range(sr * duration_s):
            beat_pos = (n % beat_period) / float(sr)
            env = math.exp(-beat_pos * 18.0)
            s_l = int(0.7 * env * 32767 * math.sin(2.0 * math.pi * 500.0 * n / sr))
            s_r = int(0.56 * env * 32767 * math.sin(2.0 * math.pi * 500.0 * n / sr))
            frames.extend(struct.pack("<hh", s_l, s_r))

        with wave.open(tmp_wav, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(bytes(frames))

        # Verify Functions 1 -> 2 -> 3 end-to-end
        pcm = read_pcm_wav_channels(tmp_wav)
        assert pcm["status"] == "ok"

        tel = compute_telemetry_metrics(pcm)
        assert tel["status"] == "ok"
        assert 96.0 <= tel["metrics"]["bpm"] <= 104.0, f"Unexpected BPM: {tel['metrics']['bpm']}"
        assert len(tel["rms_db_curve"]) >= 24
        assert len(tel["heatmap"]) >= 24 and len(tel["heatmap"][0]) == 16

        cmp_res = compare_against_baseline(tel["metrics"])
        assert cmp_res["status"] == "ok"
        assert "lufs" in cmp_res["deltas"] and "bands_pct" in cmp_res["deltas"]
        assert cmp_res["baseline"]["label"] == "No A/B baseline set"
        assert all(value == 0 for key, value in cmp_res["deltas"].items() if key != "bands_pct")
        assert all(value == 0 for value in cmp_res["deltas"]["bands_pct"].values())
        same_track = compare_against_baseline(tel["metrics"], baseline=tel["metrics"])
        assert same_track["status"] == "ok" and same_track["deltas"]["lufs"] == 0.0

        # Verify Function 4 on a mock launcher namespace
        class _MockBridge:
            pass

        mock_ns = {"HMSWebDawBridge": _MockBridge, "HMS_REPO_DIR": os.path.dirname(tmp_wav)}
        assert attach_telemetry_to_launcher(mock_ns) is True
        bridge_inst = _MockBridge()
        assert bridge_inst.analyze_wav_telemetry({"wav_path": ""})["status"] == "error"
        full_res = bridge_inst.analyze_wav_telemetry({"wav_path": tmp_wav})
        assert full_res["status"] == "ok" and full_res["metrics"]["file_name"] == os.path.basename(tmp_wav)
        reference = dict(full_res["metrics"])
        reference["lufs"] += 1.0
        against_a = bridge_inst.analyze_wav_telemetry({"wav_path": tmp_wav, "baseline": reference})
        assert against_a["status"] == "ok" and against_a["deltas"]["lufs"] == -1.0

        print("[SUCCESS] ALL 4 MODULAR FUNCTIONS + BRIDGE ORCHESTRATION PASSED 100%!")
    finally:
        if os.path.exists(tmp_wav):
            os.remove(tmp_wav)


def run_selftest() -> bool:
    """Run localized module self-tests including writable runtime_ui HTML generation."""
    try:
        run_self_tests()

        # Verify _atomic_write_text rejects empty payloads and writes non-zero files cleanly
        with tempfile.TemporaryDirectory(prefix="hms_telemetry_ui_selftest_") as tmp:
            root = Path(tmp)
            source_dir = root / "readonly_install"
            source_dir.mkdir(parents=True, exist_ok=True)
            source_html = source_dir / "337_west_hms_unified_studio_web_daw_v1.4.html"
            source_html.write_text("<html><body><div>HMS UI</div></body></html>", encoding="utf-8")

            writable_appdata = root / "local_appdata"
            writable_appdata.mkdir(parents=True, exist_ok=True)

            try:
                _atomic_write_text(writable_appdata / "empty.html", "")
                raise AssertionError("_atomic_write_text should reject empty content")
            except ValueError:
                pass

            class _MockBridge:
                pass

            mock_ns = {
                "HMSWebDawBridge": _MockBridge,
                "HMS_REPO_DIR": str(source_dir),
                "resolve_v1_4_ui_html": lambda override_path=None: str(source_html),
            }
            assert attach_telemetry_to_launcher(mock_ns) is True

            prev_localappdata = os.environ.get("LOCALAPPDATA")
            os.environ["LOCALAPPDATA"] = str(writable_appdata)
            try:
                resolved_out = Path(mock_ns["resolve_v1_4_ui_html"]())
            finally:
                if prev_localappdata is None:
                    os.environ.pop("LOCALAPPDATA", None)
                else:
                    os.environ["LOCALAPPDATA"] = prev_localappdata

            expected_dir = (writable_appdata / "HMS Studio Suite" / "runtime_ui").resolve()
            assert resolved_out.parent.resolve() == expected_dir, f"Unexpected parent: {resolved_out}"
            assert resolved_out.name == TELEMETRY_RUNTIME_HTML_NAME
            assert resolved_out.is_file() and resolved_out.stat().st_size > 0
            assert "HMS_MODULAR_TELEMETRY_TAB_V1_4" in resolved_out.read_text(encoding="utf-8")
            assert not (source_dir / TELEMETRY_RUNTIME_HTML_NAME).exists()
            assert not list(expected_dir.glob("*.tmp"))

        print("[SUCCESS] hms_wav_telemetry --selftest PASSED 100%!")
        return True
    except Exception:
        logger.exception("hms_wav_telemetry self-test failed")
        print(f"[ERROR] hms_wav_telemetry self-test failed:\n{traceback.format_exc()}")
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HMS Web DAW Modular WAV Telemetry Engine")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    parser.add_argument("--test", action="store_true", help="Run isolated end-to-end self-tests")
    parser.add_argument(
        "--wire-launcher",
        action="store_true",
        help="Safely back up and hook hms_wav_telemetry into hms_web_daw_launcher.py",
    )
    parser.add_argument(
        "--launcher",
        type=str,
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "hms_web_daw_launcher.py"),
        help="Path to hms_web_daw_launcher.py",
    )
    args = parser.parse_args()

    if args.selftest or args.test:
        sys.exit(0 if run_selftest() else 1)
    elif args.wire_launcher:
        ok = wire_into_launcher(args.launcher)
        raise SystemExit(0 if ok else 1)
    else:
        parser.print_help()

# === HMS_WAV_TELEMETRY_GRAPH_HOOK_V1_4_1 ===
_HMS_LAST_TELEMETRY_WAV_PATH = None

def _hms_attach_graph_payload(target_dict: dict) -> dict:
    global _HMS_LAST_TELEMETRY_WAV_PATH
    if not isinstance(target_dict, dict):
        return target_dict
    wav_candidate = (
        target_dict.get("file_path")
        or target_dict.get("wav_path")
        or target_dict.get("path")
        or _HMS_LAST_TELEMETRY_WAV_PATH
    )
    if not wav_candidate or "rms_curve_db" in target_dict:
        return target_dict
    try:
        from repair_telemetry_isolation_and_graphs_v141 import compute_full_graph_telemetry
        g = compute_full_graph_telemetry(str(wav_candidate))
        if g:
            target_dict["rms_curve_db"] = g["rms_curve_db"]
            target_dict["rms_curve"] = g["rms_curve_db"]
            target_dict["peak_curve_db"] = g["peak_curve_db"]
            target_dict["spectral_heatmap_16"] = g["spectral_heatmap_16"]
            target_dict["spectral_heatmap"] = g["spectral_heatmap_16"]
            target_dict["hotzone"] = g["hotzone"]
            hz = g["hotzone"]
            print(f"[SUCCESS] Graph & Hotzone DSP -> {len(g['rms_curve_db'])} bins | Hotzone {hz['start_sec']}s-{hz['end_sec']}s ({hz['window_rms_db']} dB RMS, {hz['window_peak_dbfs']} dBFS peak)")
    except Exception as _g_err:
        print(f"[ERROR] Graph & Hotzone DSP enrichment failed: {_g_err}")
    return target_dict

if "read_pcm_wav_channels" in globals() and not getattr(read_pcm_wav_channels, "__hms_path_wrapped__", False):
    _orig_read_pcm = read_pcm_wav_channels
    def read_pcm_wav_channels(wav_path, *args, **kwargs):
        global _HMS_LAST_TELEMETRY_WAV_PATH
        _HMS_LAST_TELEMETRY_WAV_PATH = str(wav_path)
        return _orig_read_pcm(wav_path, *args, **kwargs)
    read_pcm_wav_channels.__hms_path_wrapped__ = True

if "compute_telemetry_metrics" in globals() and not getattr(compute_telemetry_metrics, "__hms_metrics_wrapped__", False):
    _orig_compute_metrics = compute_telemetry_metrics
    def compute_telemetry_metrics(*args, **kwargs):
        res = _orig_compute_metrics(*args, **kwargs)
        return _hms_attach_graph_payload(res)
    compute_telemetry_metrics.__hms_metrics_wrapped__ = True

if "compare_against_baseline" in globals() and not getattr(compare_against_baseline, "__hms_baseline_wrapped__", False):
    _orig_compare_baseline = compare_against_baseline
    def compare_against_baseline(*args, **kwargs):
        res = _orig_compare_baseline(*args, **kwargs)
        return _hms_attach_graph_payload(res)
    compare_against_baseline.__hms_baseline_wrapped__ = True
