import json
from pathlib import Path
import numpy as np
import soundfile as sf
import librosa
import pyloudnorm as pyln


def analyze_wav_telemetry(wav_path: str) -> dict:
    p = Path(wav_path)
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"WAV file not found: {wav_path}")

    data, sr = sf.read(str(p), dtype="float32", always_2d=True)
    samples, channels = data.shape
    duration_sec = samples / sr if sr > 0 else 0.0
    mono = np.mean(data, axis=1)

    # Loudness & Peaks
    meter = pyln.Meter(sr)
    integrated_lufs = float(meter.integrated_loudness(data))
    lra = float(meter.loudness_range(data)) if duration_sec >= 3.0 else 0.0

    peak_lin = float(np.max(np.abs(data))) if samples > 0 else 0.0
    peak_dbfs = float(20.0 * np.log10(peak_lin)) if peak_lin > 0 else -120.0
    rms_lin = float(np.sqrt(np.mean(data ** 2))) if samples > 0 else 0.0
    rms_dbfs = float(20.0 * np.log10(rms_lin)) if rms_lin > 0 else -120.0
    crest_db = float(peak_dbfs - rms_dbfs)
    clipped_pct = float(np.mean(np.abs(data) >= 0.9999) * 100.0) if samples > 0 else 0.0

    # Stereo Width & Phase Correlation
    if channels >= 2:
        left, right = data[:, 0], data[:, 1]
        mid, side = 0.5 * (left + right), 0.5 * (left - right)
        side_e = float(np.sum(side ** 2))
        mid_e = float(np.sum(mid ** 2))
        width_pct = float(np.clip((side_e / (mid_e + side_e + 1e-12)) * 200.0, 0.0, 100.0))
        denom = float(np.sqrt(np.sum(left ** 2) * np.sum(right ** 2)))
        phase_corr = float(np.sum(left * right) / denom) if denom > 0 else 1.0
    else:
        width_pct = 0.0
        phase_corr = 1.0

    # Spectral & Tempo Features
    centroid_arr = librosa.feature.spectral_centroid(y=mono, sr=sr)[0]
    rolloff_arr = librosa.feature.spectral_rolloff(y=mono, sr=sr, roll_percent=0.85)[0]
    tempo, _ = librosa.beat.beat_track(y=mono, sr=sr)
    tempo_val = float(np.asarray(tempo).item()) if np.size(tempo) > 0 else 0.0

    hop_sec = max(1, int(round(duration_sec / 120.0))) if duration_sec > 0 else sr
    hop_samples = hop_sec * sr
    stft_mag = np.abs(librosa.stft(mono, n_fft=2048, hop_length=hop_samples))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=2048)
    power = stft_mag ** 2

    total_power = float(np.sum(power)) + 1e-12
    low_pct = float(np.sum(power[freqs < 250.0]) / total_power * 100.0)
    mid_pct = float(np.sum(power[(freqs >= 250.0) & (freqs < 4000.0)]) / total_power * 100.0)
    high_pct = float(np.sum(power[freqs >= 4000.0]) / total_power * 100.0)

    # 1-second RMS energy series for UI chart
    rms_series = []
    for start in range(0, samples, sr):
        chunk = mono[start : start + sr]
        if len(chunk) > 0:
            val = float(np.sqrt(np.mean(chunk ** 2)))
            rms_series.append(round(20.0 * np.log10(max(val, 1e-7)), 2))

    # Downsampled spectral energy profile (8 frequency bins x N time frames) for UI heatmap
    band_edges = [50, 140, 320, 680, 1500, 3200, 7000, 14000, 20000]
    heatmap = []
    for b in range(len(band_edges) - 1):
        mask = (freqs >= band_edges[b]) & (freqs < band_edges[b + 1])
        band_frame = np.mean(power[mask], axis=0) if np.any(mask) else np.zeros(power.shape[1])
        band_db = 10.0 * np.log10(np.maximum(band_frame, 1e-12))
        norm = np.clip((band_db + 80.0) / 80.0, 0.0, 1.0)
        heatmap.append([round(float(x), 3) for x in norm])

    return {
        "file": p.name,
        "path": str(p.resolve()),
        "sample_rate_hz": sr,
        "channels": channels,
        "duration_sec": round(duration_sec, 2),
        "integrated_lufs": round(integrated_lufs, 2),
        "loudness_range_lu": round(lra, 2),
        "rms_dbfs": round(rms_dbfs, 2),
        "peak_dbfs": round(peak_dbfs, 2),
        "crest_factor_db": round(crest_db, 2),
        "clipped_samples_pct": round(clipped_pct, 4),
        "stereo_width_pct": round(width_pct, 1),
        "phase_correlation": round(phase_corr, 2),
        "mean_centroid_hz": round(float(np.mean(centroid_arr)), 1),
        "rolloff_85_khz": round(float(np.mean(rolloff_arr)) / 1000.0, 2),
        "estimated_bpm": round(tempo_val, 1),
        "low_mid_high_pct": f"{round(low_pct, 1)}% / {round(mid_pct, 1)}% / {round(high_pct, 1)}%",
        "rms_1s_dbfs": rms_series,
        "spectral_heatmap": heatmap,
    }


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: python hms_telemetry_bridge.py <path_to_wav>")
        raise SystemExit(1)
    print(json.dumps(analyze_wav_telemetry(sys.argv[1]), indent=2))

# === HMS_BRIDGE_HOTZONE_WRAPPER_V1_4_1 ===
def _hms_compute_hotzone_for_bridge(wav_path: str) -> dict:
    try:
        from upgrade_telemetry_hotzone_v141 import compute_wav_hotzone
        return compute_wav_hotzone(wav_path)
    except Exception:
        return {}

if "analyze_wav_telemetry" in globals() and not getattr(analyze_wav_telemetry, "__hms_hz_wrapped__", False):
    _orig_analyze_wav_telemetry = analyze_wav_telemetry
    def analyze_wav_telemetry(*args, **kwargs):
        res = _orig_analyze_wav_telemetry(*args, **kwargs)
        try:
            wav_arg = kwargs.get("wav_path") or kwargs.get("file_path") or (args[0] if args else None)
            if isinstance(res, dict) and wav_arg:
                hz = _hms_compute_hotzone_for_bridge(str(wav_arg))
                if hz:
                    res["hotzone"] = hz
                    if isinstance(res.get("report"), dict):
                        res["report"]["hotzone"] = hz
                    if isinstance(res.get("data"), dict):
                        res["data"]["hotzone"] = hz
                    print(f"[SUCCESS] Hotzone -> {hz['start_sec']}s to {hz['end_sec']}s | Window RMS {hz['window_rms_db']} dB | Peak {hz['window_peak_dbfs']} dBFS")
        except Exception as _hz_err:
            print(f"[ERROR] Hotzone enrichment skipped: {_hz_err}")
        return res
    analyze_wav_telemetry.__hms_hz_wrapped__ = True

# === HMS_BRIDGE_CLASS_GRAPH_HOOK_V1_4_1 ===
def _hms_enrich_telemetry_dict(res: dict, wav_path: str) -> dict:
    try:
        from fix_telemetry_graphs_v141 import compute_full_graph_telemetry
        g = compute_full_graph_telemetry(str(wav_path))
        if not g:
            return res
        # Populate canonical keys + all legacy UI aliases
        res["rms_curve_db"] = g["rms_curve_db"]
        res["rms_curve"] = g["rms_curve_db"]
        res["rms_timeline"] = g["rms_curve_db"]
        res["peak_curve_db"] = g["peak_curve_db"]
        res["spectral_heatmap_16"] = g["spectral_heatmap_16"]
        res["spectral_heatmap"] = g["spectral_heatmap_16"]
        res["heatmap"] = g["spectral_heatmap_16"]
        res["hotzone"] = g["hotzone"]
        res["hot_zone"] = g["hotzone"]
        for sub_key in ("report", "data", "metrics"):
            if isinstance(res.get(sub_key), dict):
                res[sub_key].update(g)
        hz = g["hotzone"]
        print(f"[SUCCESS] Graph & Hotzone DSP -> {len(g['rms_curve_db'])} bins | Hotzone {hz['start_sec']}s-{hz['end_sec']}s ({hz['window_rms_db']} dB RMS, {hz['window_peak_dbfs']} dBFS peak)")
    except Exception as _err:
        print(f"[ERROR] Graph telemetry enrichment failed: {_err}")
    return res

if "attach_telemetry_to_launcher" in globals() and not getattr(attach_telemetry_to_launcher, "__hms_graph_hooked__", False):
    _orig_attach_telemetry = attach_telemetry_to_launcher
    def attach_telemetry_to_launcher(bridge_cls, *args, **kwargs):
        out = _orig_attach_telemetry(bridge_cls, *args, **kwargs)
        orig_method = getattr(bridge_cls, "analyze_wav_telemetry", None)
        if callable(orig_method) and not getattr(orig_method, "__hms_graph_wrapped__", False):
            def _wrapped_analyze_wav_telemetry(self, wav_path=None, *m_args, **m_kwargs):
                res = orig_method(self, wav_path, *m_args, **m_kwargs)
                target_wav = wav_path or m_kwargs.get("wav_path") or m_kwargs.get("file_path")
                if isinstance(res, dict) and target_wav:
                    res = _hms_enrich_telemetry_dict(res, target_wav)
                return res
            _wrapped_analyze_wav_telemetry.__hms_graph_wrapped__ = True
            setattr(bridge_cls, "analyze_wav_telemetry", _wrapped_analyze_wav_telemetry)
            print("[SUCCESS] Wrapped HMSWebDawBridge.analyze_wav_telemetry with RMS Curve, 16-Band Heatmap & Hotzone DSP.")
        return out
    attach_telemetry_to_launcher.__hms_graph_hooked__ = True
