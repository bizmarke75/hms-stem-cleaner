# Save as: C:\github\projects\hms-stem-cleaner\test_v15_track1_render.py
# Self-Test  : python.exe -u C:\github\projects\hms-stem-cleaner\test_v15_track1_render.py --self-test
# Clean Stems: python.exe -u C:\github\projects\hms-stem-cleaner\test_v15_track1_render.py "C:\audio\Before the Static Takes Me - usesuno.com\stems recovered\dest\stems_recovered"
# Raw Stems  : python.exe -u C:\github\projects\hms-stem-cleaner\test_v15_track1_render.py "C:\audio\Before the Static Takes Me - usesuno.com\stems recovered"

import inspect
import os
import sys
import tempfile
import traceback
import wave
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

REPO_DIR = Path(r"C:\github\projects\hms-stem-cleaner")
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from hms_dsp_v15_core import (
    apply_sub_bass_mono_and_weight,
    apply_true_peak_limiter,
    apply_voice_activated_music_ducking,
)


# ==============================================================================
# INTERNAL AUDIO I/O: 16/24/32-BIT STEREO WAV READER & ATOMIC 24-BIT WRITER
# ==============================================================================
def _read_stereo_wav(wav_path: Path) -> Tuple[np.ndarray, int]:
    """Reads PCM (or Pedalboard-supported float) WAV into float32 stereo shape (N, 2)."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            n_ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())

        if sw == 2:
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        elif sw == 3:
            b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
            vals = (
                b[:, 0].astype(np.int32)
                | (b[:, 1].astype(np.int32) << 8)
                | (b[:, 2].astype(np.int32) << 16)
            )
            vals = np.where(vals >= 0x800000, vals - 0x1000000, vals)
            arr = vals.astype(np.float32) / 8388608.0
        elif sw == 4:
            arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
        else:
            raise ValueError(f"Unsupported PCM sample width: {sw} bytes")

        if n_ch == 1:
            stereo = np.column_stack((arr, arr))
        else:
            usable = (arr.size // n_ch) * n_ch
            stereo = arr[:usable].reshape(-1, n_ch)[:, :2]
        return np.ascontiguousarray(stereo, dtype=np.float32), sr
    except wave.Error:
        from pedalboard.io import AudioFile
        with AudioFile(str(wav_path)) as af:
            data = af.read(af.frames).T.astype(np.float32)
            sr = af.samplerate
        if data.ndim == 1 or data.shape[1] == 1:
            mono = data.ravel()
            data = np.column_stack((mono, mono))
        return np.ascontiguousarray(data[:, :2], dtype=np.float32), sr


def _write_24bit_stereo_wav_atomic(out_path: Path, stereo: np.ndarray, sample_rate: int) -> None:
    """Writes float32 stereo (N, 2) atomically to a 24-bit PCM WAV file."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".tmp.wav")

    clipped = np.clip(stereo, -1.0, 1.0 - (1.0 / 8388608.0))
    ints = np.round(clipped * 8388607.0).astype(np.int32).ravel()
    pcm24 = ints.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()

    with wave.open(str(tmp_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(3)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm24)

    os.replace(tmp_path, out_path)


def _is_skipped_dir(path: Path, root: Path) -> bool:
    """Returns True if any relative parent directory is a vault, quarantine, backup, or nested dest."""
    skip_dirs = ("_hms_rollback", "quarantine", "backup", "archive", "unused", "excluded", "dest")
    try:
        rel_parts = [p.lower() for p in path.relative_to(root).parts[:-1]]
    except ValueError:
        return False
    return any(any(tok in part for tok in skip_dirs) for part in rel_parts)


def _classify_bus(wav_path: Path, root: Path) -> str:
    """Routes a stem into Vocals, Rhythm, or Music using both filename and relative subfolder name."""
    try:
        rel_str = " ".join(wav_path.relative_to(root).parts).lower()
    except ValueError:
        rel_str = wav_path.stem.lower()

    if any(k in rel_str for k in ("vocal", "vox", "lead", "backing", "karaoke")):
        return "Vocals"
    if any(k in rel_str for k in ("rhythm", "drum", "kick", "snare", "bass", "perc", "toms", "cymbal")):
        return "Rhythm"
    return "Music"


# ==============================================================================
# FUNCTION 1: DISCOVER & ROUTE STEMS (DIRECT, SUBFOLDERS, OR GLUED-BUS FALLBACK)
# ==============================================================================
def discover_song_stems(stem_dir: Path) -> Dict[str, List[Path]]:
    """
    Locates routable stems inside `stem_dir` using three safe tiers:
      Tier 1: Direct top-level stem WAVs (prefers *_CLEAN.wav over raw stems).
      Tier 2: Recursive bus subfolders (Vocals/, Rhythm/, Music/, etc.), skipping vaults/quarantine/dest.
      Tier 3: Glued bus stems (*_GLUED.wav) if individual stems were consolidated.
    """
    print("=" * 75)
    print(f"[RUN] Function 1 (discover_song_stems): scanning -> {stem_dir}")
    print("=" * 75)
    buses: Dict[str, List[Path]] = {"Vocals": [], "Rhythm": [], "Music": []}

    try:
        if not stem_dir.is_dir():
            raise FileNotFoundError(f"Stem folder not found: {stem_dir}")

        always_skip = ("master_mix", "preview", "v15_track1", "chorus_slice")
        direct_wavs = sorted(stem_dir.glob("*.wav"))
        nested_wavs = sorted(w for w in stem_dir.rglob("*.wav") if not _is_skipped_dir(w, stem_dir))

        # Tier 1: Direct stem files (excluding *_GLUED and master/preview outputs)
        tier1 = [w for w in direct_wavs if not any(t in w.stem.lower() for t in always_skip + ("glued",))]
        # Tier 2: Subfolder stem files (excluding *_GLUED and vaults/dest/quarantine)
        tier2 = [w for w in nested_wavs if not any(t in w.stem.lower() for t in always_skip + ("glued",))]
        # Tier 3: Consolidated *_GLUED.wav bus files
        tier3 = [w for w in nested_wavs if "glued" in w.stem.lower() and not any(t in w.stem.lower() for t in always_skip)]

        if tier1:
            candidates, source_tier = tier1, "Tier 1 (Direct Stems)"
        elif tier2:
            candidates, source_tier = tier2, "Tier 2 (Bus Subfolders)"
        elif tier3:
            candidates, source_tier = tier3, "Tier 3 (Glued Bus Stems)"
        else:
            found_names = [str(w.relative_to(stem_dir)) for w in stem_dir.rglob("*.wav")]
            print(f"[INFO] WAV files seen under {stem_dir}: {found_names if found_names else '(none)'}")
            raise RuntimeError(f"No routable stem WAVs found inside {stem_dir}")

        clean_only = [w for w in candidates if w.stem.lower().endswith("_clean")]
        chosen = clean_only if clean_only else candidates
        print(f"[INFO] Matched {source_tier} -> routing {len(chosen)} file(s)")

        for w in chosen:
            buses[_classify_bus(w, stem_dir)].append(w)

        for bus_name, files in buses.items():
            names = [str(f.relative_to(stem_dir)) for f in files] if files else ["(none)"]
            print(f"[INFO]   {bus_name:<7} ({len(files)}): {', '.join(names)}")

        print("[SUCCESS] Stem routing complete.")
        return buses
    except Exception:
        print("[ERROR] Function 1 (discover_song_stems) failed:")
        print(traceback.format_exc())
        raise


# ==============================================================================
# FUNCTION 2: NON-DESTRUCTIVE v1.5.0 TRACK 1 RENDER PIPELINE
# ==============================================================================
def render_v15_track1_preview(
    stem_dir: Path,
    output_wav: Path,
    bus_weights: Optional[Dict[str, float]] = None,
    duck_max_db: float = -3.2,
    sub_xover_hz: float = 145.0,
    sub_weight_db: float = 1.4,
    ceiling_dbtp: float = -0.5,
    master_drive_db: float = 1.5,
) -> Dict[str, object]:
    """Sums routed stems into 3 buses and applies Track 1 DSP (Ducking -> Sub-Mono -> 4x TP Limiter)."""
    weights = bus_weights or {"Vocals": 1.05, "Rhythm": 1.08, "Music": 0.96}
    print("\n" + "=" * 75)
    print(f"[RUN] Function 2 (render_v15_track1_preview): target -> {output_wav.name}")
    print("=" * 75)

    try:
        buses = discover_song_stems(stem_dir)
        sample_rate: Optional[int] = None
        max_len = 0
        loaded_stems: Dict[str, List[np.ndarray]] = {"Vocals": [], "Rhythm": [], "Music": []}

        for bus_name, paths in buses.items():
            for p in paths:
                audio, sr = _read_stereo_wav(p)
                if sample_rate is None:
                    sample_rate = sr
                elif sr != sample_rate:
                    raise ValueError(f"Sample-rate mismatch: {p.name} is {sr} Hz, expected {sample_rate} Hz")
                max_len = max(max_len, audio.shape[0])
                loaded_stems[bus_name].append(audio)

        assert sample_rate is not None and max_len > 0

        bus_buffers: Dict[str, np.ndarray] = {}
        for bus_name, arrays in loaded_stems.items():
            acc = np.zeros((max_len, 2), dtype=np.float32)
            for arr in arrays:
                acc[: arr.shape[0], :] += arr
            bus_buffers[bus_name] = acc

        vocals_bus = bus_buffers["Vocals"]
        rhythm_bus = bus_buffers["Rhythm"]
        music_bus = bus_buffers["Music"]

        # Function 1: Voice-Activated Dynamic Music Ducking
        duck_stats: Dict[str, object] = {}
        if buses["Music"] and buses["Vocals"]:
            music_bus, duck_stats = apply_voice_activated_music_ducking(
                music_stereo=music_bus,
                vocals_stereo=vocals_bus,
                sample_rate=sample_rate,
                threshold_db=-34.0,
                knee_range_db=18.0,
                max_duck_db=duck_max_db,
                attack_ms=15.0,
                release_ms=140.0,
                band_low_hz=350.0,
                band_high_hz=3600.0,
                side_duck_ratio=0.30,
            )

        master = (
            vocals_bus * float(weights.get("Vocals", 1.05))
            + rhythm_bus * float(weights.get("Rhythm", 1.08))
            + music_bus * float(weights.get("Music", 0.96))
        ).astype(np.float32)

        # Function 2: Sub-145 Hz Bass Mono & Weight Recovery
        master, mono_stats = apply_sub_bass_mono_and_weight(
            stereo_audio=master,
            sample_rate=sample_rate,
            crossover_hz=sub_xover_hz,
            mono_blend=1.0,
            sub_weight_db=sub_weight_db,
            sub_rumble_hpf_hz=25.0,
        )

        # Function 3: 4x Oversampled True-Peak Lookahead Limiter
        master, lim_stats = apply_true_peak_limiter(
            stereo_audio=master,
            sample_rate=sample_rate,
            ceiling_dbtp=ceiling_dbtp,
            input_drive_db=master_drive_db,
            lookahead_ms=3.0,
            release_ms=65.0,
            oversample=4,
        )

        _write_24bit_stereo_wav_atomic(output_wav, master, sample_rate)
        size_mb = round(output_wav.stat().st_size / (1024 * 1024), 2)
        print(f"[SUCCESS] Wrote 24-bit v1.5.0 Track 1 Preview -> {output_wav} ({size_mb} MB @ {sample_rate} Hz)")

        return {
            "output_wav": str(output_wav),
            "sample_rate": sample_rate,
            "duration_sec": round(max_len / float(sample_rate), 2),
            "duck_stats": duck_stats,
            "mono_stats": mono_stats,
            "limiter_stats": lim_stats,
        }
    except Exception:
        print("[ERROR] Function 2 (render_v15_track1_preview) failed:")
        print(traceback.format_exc())
        raise


# ==============================================================================
# FUNCTION 3: SIDE-BY-SIDE TELEMETRY COMPARISON (ORIGINAL vs v1.4.1 vs v1.5.0)
# ==============================================================================
def _analyze_with_hms_telemetry(wav_path: Path) -> Dict[str, object]:
    """Calls hms_wav_telemetry using its high-level entrypoint or channel-reader pair."""
    import hms_wav_telemetry as wt

    if hasattr(wt, "analyze_wav_telemetry"):
        res = wt.analyze_wav_telemetry(str(wav_path))
        if isinstance(res, dict):
            return res.get("metrics", res)

    pcm = wt.read_pcm_wav_channels(str(wav_path))
    sig = inspect.signature(wt.compute_telemetry_metrics)
    if isinstance(pcm, tuple) and len(sig.parameters) >= 2:
        return wt.compute_telemetry_metrics(pcm[0], pcm[1])
    return wt.compute_telemetry_metrics(pcm)


def compare_mix_telemetry(targets: List[Tuple[str, Path]]) -> None:
    """Runs hms_wav_telemetry on each existing WAV and prints a side-by-side table."""
    print("\n" + "=" * 95)
    print("[RUN] Function 3 (compare_mix_telemetry): Original vs v1.4.1 vs v1.5.0 Track 1")
    print("=" * 95)
    try:
        rows = []
        for label, path in targets:
            if not path.is_file():
                print(f"[INFO] Skipping missing comparison file ({label}): {path}")
                continue
            rows.append((label, _analyze_with_hms_telemetry(path)))

        if not rows:
            return

        print(f"\n{'MIX VERSION':<28} | {'LUFS':>7} | {'PEAK':>8} | {'LOW%':>5} | {'MID%':>5} | {'HI%':>5} | {'WIDTH':>6} | {'PHASE':>6}")
        print("-" * 98)
        for label, m in rows:
            lufs = float(m.get("lufs", m.get("integrated_lufs", m.get("loudness_lufs", 0.0))))
            peak = float(m.get("peak_dbfs", m.get("peak_db", 0.0)))
            low = float(m.get("low_pct", m.get("band_low_pct", 0.0)))
            mid = float(m.get("mid_pct", m.get("band_mid_pct", 0.0)))
            hi = float(m.get("high_pct", m.get("band_high_pct", 0.0)))
            width = float(m.get("stereo_width_pct", m.get("width_pct", 0.0)))
            phase = float(m.get("phase_correlation", m.get("phase_corr", 0.0)))
            print(f"{label:<28} | {lufs:>7.2f} | {peak:>6.2f}dB | {low:>5.1f} | {mid:>5.1f} | {hi:>5.1f} | {width:>5.1f}% | {phase:>+6.2f}")
        print("-" * 98)
        print("[SUCCESS] Side-by-side telemetry comparison complete.")
    except Exception:
        print("[ERROR] Function 3 (compare_mix_telemetry) failed:")
        print(traceback.format_exc())


# ==============================================================================
# ISOLATED SELF-TEST DRIVER (DIRECT + SUBFOLDER + GLUED FALLBACK)
# ==============================================================================
def run_isolated_self_test() -> bool:
    print("[RUN] Running isolated self-test for test_v15_track1_render.py...")
    try:
        sr, dur = 44100, 2.0
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)
        voc = np.where((t >= 0.5) & (t < 1.5), 0.45 * np.sin(2 * np.pi * 600 * t), 0.0).astype(np.float32)
        bass = (0.40 * np.sin(2 * np.pi * 75 * t)).astype(np.float32)
        gtr_l = (0.35 * np.sin(2 * np.pi * 1200 * t)).astype(np.float32)
        gtr_r = (-0.35 * np.sin(2 * np.pi * 1200 * t)).astype(np.float32)

        # Test Tier 2 (nested bus subfolders) + Tier 3 (glued fallback)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _write_24bit_stereo_wav_atomic(tmp / "Vocals" / "track_CLEAN.wav", np.column_stack((voc, voc)), sr)
            _write_24bit_stereo_wav_atomic(tmp / "Rhythm" / "track_CLEAN.wav", np.column_stack((bass, bass * 0.2)), sr)
            _write_24bit_stereo_wav_atomic(tmp / "Music" / "track_CLEAN.wav", np.column_stack((gtr_l, gtr_r)), sr)
            out_wav = tmp / "nested_v15_TRACK1_PREVIEW.wav"
            res = render_v15_track1_preview(tmp, out_wav, ceiling_dbtp=-0.5, master_drive_db=0.0)
            assert out_wav.is_file() and res["limiter_stats"]["output_true_peak_dbtp"] <= -0.45

        with tempfile.TemporaryDirectory() as tmpdir2:
            tmp2 = Path(tmpdir2)
            _write_24bit_stereo_wav_atomic(tmp2 / "song_Vocals_GLUED.wav", np.column_stack((voc, voc)), sr)
            _write_24bit_stereo_wav_atomic(tmp2 / "song_Rhythm_GLUED.wav", np.column_stack((bass, bass * 0.2)), sr)
            _write_24bit_stereo_wav_atomic(tmp2 / "song_Music_GLUED.wav", np.column_stack((gtr_l, gtr_r)), sr)
            out_wav2 = tmp2 / "glued_v15_TRACK1_PREVIEW.wav"
            res2 = render_v15_track1_preview(tmp2, out_wav2, ceiling_dbtp=-0.5, master_drive_db=0.0)
            assert out_wav2.is_file() and res2["limiter_stats"]["output_true_peak_dbtp"] <= -0.45

        print("[SUCCESS] test_v15_track1_render.py isolated self-test PASSED 100% (Tier 2 + Tier 3).")
        return True
    except Exception:
        print("[ERROR] Isolated self-test FAILED:")
        print(traceback.format_exc())
        return False


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(0 if run_isolated_self_test() else 1)

    song_root = Path(r"C:\audio\Before the Static Takes Me - usesuno.com")
    raw_dir = song_root / "stems recovered"
    clean_dir = raw_dir / "dest" / "stems_recovered"

    targets: List[Tuple[str, Path]] = [
        ("Original (Suno)", song_root / "Before the Static Takes Me.wav"),
        ("v1.4.1 Master Mix", clean_dir / "stems_recovered_MASTER_MIX.wav"),
    ]

    if len(sys.argv) > 1:
        custom_dir = Path(sys.argv[1])
        out_wav = custom_dir / "Before_the_Static_v15_TRACK1_PREVIEW.wav"
        render_v15_track1_preview(custom_dir, out_wav)
        targets.append(("v1.5.0 Track 1 Preview", out_wav))
    else:
        # Render from BOTH cleaned/glued stems (dest\stems_recovered) and raw stems (stems recovered)
        for tag, folder in [("v1.5.0 Track 1 (CLEAN)", clean_dir), ("v1.5.0 Track 1 (RAW)", raw_dir)]:
            if folder.is_dir():
                try:
                    suffix = "CLEAN" if folder == clean_dir else "RAW"
                    out_wav = folder / f"Before_the_Static_v15_TRACK1_{suffix}_PREVIEW.wav"
                    render_v15_track1_preview(folder, out_wav)
                    targets.append((tag, out_wav))
                except Exception as exc:
                    print(f"[INFO] Skipped {folder}: {exc}")

    compare_mix_telemetry(targets)