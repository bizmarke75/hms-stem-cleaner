"""Multi-song EP batch mastering queue with BS.1770-4 LUFS matching and Pedalboard export.

Processes an ordered queue of song folders or master audio files, matches each
track to a unified target integrated loudness (LUFS) under a 4x oversampled
True-Peak ceiling, and atomically exports 24-bit WAV, 24-bit FLAC, and/or
320 kbps MP3 masters plus an atomic ``EP_BATCH_MANIFEST.json``.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
from pedalboard.io import AudioFile

import hms_dsp_v15_core as dsp_core
import hms_wav_telemetry as wav_telemetry

logger = logging.getLogger(__name__)

SUPPORTED_INPUT_EXTENSIONS = {".wav", ".flac", ".mp3", ".m4a", ".ogg"}
SUPPORTED_EXPORT_FORMATS = ("wav", "flac", "mp3")
DEFAULT_TARGET_LUFS = -14.0
DEFAULT_CEILING_DBTP = -1.0


# ==============================================================================
# ATOMIC I/O HELPERS (ZERO-BYTE PROTECTED)
# ==============================================================================
def atomic_write_json(target_path: os.PathLike[str] | str, payload: Any) -> Path:
    """Atomically write JSON with flush, fsync, non-zero verification, and os.replace.

    Args:
        target_path: Destination JSON file path.
        payload: JSON-serializable object.

    Returns:
        Resolved ``Path`` of the committed JSON file.

    Raises:
        ValueError: If serialized output is empty.
        OSError: If writing or replacing fails.
    """
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, indent=2, default=str).encode("utf-8")
    if not raw:
        raise ValueError(f"Refusing to write 0 bytes to {target}")
    tmp_path = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        with tmp_path.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise IOError(f"Atomic JSON write produced 0 bytes: {tmp_path}")
        os.replace(tmp_path, target)
        return target.resolve()
    except Exception:
        logger.exception("atomic_write_json failed for %s", target)
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _ensure_stereo_ch_first(audio_buffer: np.ndarray) -> np.ndarray:
    """Normalize a 1D or 2D audio array into contiguous float32 ``(2, N)`` shape."""
    arr = np.asarray(audio_buffer, dtype=np.float32)
    if arr.size == 0:
        raise ValueError("Audio buffer is empty (0 samples).")
    if arr.ndim == 1:
        arr = np.vstack([arr, arr])
    elif arr.ndim == 2:
        if arr.shape[0] == 1:
            arr = np.vstack([arr, arr])
        elif arr.shape[0] > 2 and arr.shape[1] in (1, 2):
            arr = arr.T
            if arr.shape[0] == 1:
                arr = np.vstack([arr, arr])
        elif arr.shape[0] > 2:
            arr = arr[:2, :]
    else:
        raise ValueError(f"Unsupported audio buffer shape: {arr.shape}")
    return np.ascontiguousarray(arr, dtype=np.float32)


def export_audio_atomic(
    target_path: os.PathLike[str] | str,
    audio_ch_first: np.ndarray,
    sample_rate: int,
    fmt: str = "wav",
    bit_depth: int = 24,
    mp3_quality: int = 320,
) -> Path:
    """Atomically write stereo audio in WAV, FLAC, or MP3 format via Pedalboard.

    Args:
        target_path: Final output audio path.
        audio_ch_first: Stereo float32 NumPy buffer shaped ``(2, N)``.
        sample_rate: Audio sample rate in Hz (must be > 0).
        fmt: Output format: ``"wav"``, ``"flac"``, or ``"mp3"``.
        bit_depth: PCM bit depth for WAV/FLAC (16 or 24).
        mp3_quality: MP3 bitrate/quality (e.g. 320 kbps).

    Returns:
        Resolved ``Path`` of the committed output audio file.

    Raises:
        ValueError: On unsupported format, invalid sample rate, or empty buffer.
        IOError: If the staged file fails non-zero byte verification.
    """
    clean_fmt = str(fmt or "").strip().lower().lstrip(".")
    if clean_fmt not in SUPPORTED_EXPORT_FORMATS:
        raise ValueError(f"Unsupported export format '{fmt}'. Expected one of {SUPPORTED_EXPORT_FORMATS}.")
    sr = int(sample_rate)
    if sr <= 0:
        raise ValueError(f"Invalid sample rate: {sample_rate}")

    stereo = _ensure_stereo_ch_first(audio_ch_first)
    target = Path(target_path)
    if target.suffix.lower() != f".{clean_fmt}":
        target = target.with_suffix(f".{clean_fmt}")
    target.parent.mkdir(parents=True, exist_ok=True)

    # Pedalboard infers encoder from file extension, so keep the real extension at the end.
    tmp_path = target.with_name(f".{target.stem}.tmp_{os.getpid()}.{clean_fmt}")
    try:
        writer_kwargs: Dict[str, Any] = {
            "samplerate": sr,
            "num_channels": int(stereo.shape[0]),
        }
        if clean_fmt in ("wav", "flac"):
            writer_kwargs["bit_depth"] = 16 if int(bit_depth) == 16 else 24
        else:
            writer_kwargs["quality"] = int(max(128, min(320, int(mp3_quality))))

        with AudioFile(str(tmp_path), "w", **writer_kwargs) as af:
            af.write(stereo)

        if not tmp_path.is_file() or tmp_path.stat().st_size <= 44:
            raise IOError(f"Staged {clean_fmt.upper()} export failed non-zero integrity check: {tmp_path}")

        # Flush file buffers to disk before atomic commit (Windows requires writable mode for fsync)
        with tmp_path.open("r+b") as verify_fh:
            verify_fh.flush()
            os.fsync(verify_fh.fileno())
        os.replace(tmp_path, target)
        return target.resolve()
    except Exception:
        logger.exception("export_audio_atomic failed for %s (%s)", target, clean_fmt)
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def read_audio_validated(audio_path: os.PathLike[str] | str) -> Tuple[np.ndarray, int]:
    """Validate and load an audio file into a stereo float32 ``(2, N)`` buffer.

    Args:
        audio_path: Existing non-zero audio file path.

    Returns:
        ``(stereo_ch_first, sample_rate)``.

    Raises:
        FileNotFoundError: If file does not exist.
        ValueError: If file is 0 bytes, has invalid sample rate, or 0 frames.
    """
    path = Path(audio_path)
    if not path.is_file():
        raise FileNotFoundError(f"Audio file not found: {path}")
    if path.stat().st_size <= 0:
        raise ValueError(f"Audio file is empty (0 bytes): {path}")

    with AudioFile(str(path)) as af:
        sr = int(af.samplerate)
        frames = int(af.frames)
        if sr <= 0 or frames <= 0:
            raise ValueError(f"Invalid audio stream metadata (sr={sr}, frames={frames}) in {path}")
        buf = af.read(frames)

    return _ensure_stereo_ch_first(buf), sr


# ==============================================================================
# BS.1770-4 LOUDNESS MEASUREMENT & TRUE-PEAK MATCHING
# ==============================================================================
def measure_integrated_lufs(audio_ch_first: np.ndarray, sample_rate: int) -> float:
    """Measure ITU-R BS.1770-4 integrated stereo loudness (LUFS).

    Args:
        audio_ch_first: Stereo buffer shaped ``(2, N)``.
        sample_rate: Sample rate in Hz.

    Returns:
        Integrated loudness in LUFS (float).
    """
    stereo = _ensure_stereo_ch_first(audio_ch_first)
    return float(wav_telemetry.compute_k_weighted_lufs_stereo(stereo[0], stereo[1], int(sample_rate)))


def match_master_loudness(
    audio_ch_first: np.ndarray,
    sample_rate: int,
    target_lufs: float = DEFAULT_TARGET_LUFS,
    ceiling_dbtp: float = DEFAULT_CEILING_DBTP,
    max_iterations: int = 4,
    tolerance_lu: float = 0.25,
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Iteratively level-match a stereo master to ``target_lufs`` under a 4x True-Peak ceiling.

    Args:
        audio_ch_first: Input stereo buffer shaped ``(2, N)``.
        sample_rate: Sample rate in Hz.
        target_lufs: Target integrated loudness (clamped to ``[-24.0, -5.0]`` LUFS).
        ceiling_dbtp: True-Peak limiter ceiling (clamped to ``[-3.0, -0.1]`` dBTP).
        max_iterations: Maximum convergence iterations.
        tolerance_lu: Convergence threshold in LU.

    Returns:
        ``(matched_ch_first, stats_dict)``.
    """
    sr = int(sample_rate)
    if sr <= 0:
        raise ValueError(f"Invalid sample rate: {sample_rate}")

    stereo = _ensure_stereo_ch_first(audio_ch_first)
    safe_target = max(-24.0, min(-5.0, float(target_lufs)))
    safe_ceiling = max(-3.0, min(-0.1, float(ceiling_dbtp)))

    input_lufs = measure_integrated_lufs(stereo, sr)
    frames_first = np.ascontiguousarray(stereo.T, dtype=np.float32)

    # Guard against boosting pure digital silence
    if input_lufs <= -69.5 or not math.isfinite(input_lufs):
        limited_t, lim_stats = dsp_core.apply_true_peak_limiter(
            frames_first, sr, ceiling_dbtp=safe_ceiling, input_drive_db=0.0
        )
        return np.ascontiguousarray(limited_t.T, dtype=np.float32), {
            "input_lufs": round(input_lufs, 2),
            "output_lufs": round(input_lufs, 2),
            "target_lufs": round(safe_target, 2),
            "delta_lu": 0.0,
            "applied_drive_db": 0.0,
            "output_true_peak_dbtp": float(lim_stats["output_true_peak_dbtp"]),
            "max_gain_reduction_db": float(lim_stats["max_gain_reduction_db"]),
            "iterations": 1,
            "skipped_silent": True,
        }

    drive_db = max(-24.0, min(18.0, safe_target - input_lufs))
    best_audio_t = frames_first
    best_lufs = input_lufs
    best_stats: Dict[str, Any] = {}
    best_err = float("inf")
    iterations_run = 0

    for idx in range(1, max(1, int(max_iterations)) + 1):
        iterations_run = idx
        candidate_t, lim_stats = dsp_core.apply_true_peak_limiter(
            frames_first,
            sr,
            ceiling_dbtp=safe_ceiling,
            input_drive_db=drive_db,
        )
        candidate_ch = np.ascontiguousarray(candidate_t.T, dtype=np.float32)
        out_lufs = measure_integrated_lufs(candidate_ch, sr)
        err = safe_target - out_lufs

        if abs(err) < best_err:
            best_err = abs(err)
            best_audio_t = candidate_t
            best_lufs = out_lufs
            best_stats = lim_stats
            best_drive = drive_db

        if abs(err) <= float(tolerance_lu):
            break

        # Damped step when limiter is already engaging heavily to prevent overshoot
        gr_abs = abs(float(lim_stats.get("max_gain_reduction_db", 0.0)))
        step_scale = 0.85 if gr_abs > 3.0 else 1.0
        next_drive = max(-24.0, min(18.0, drive_db + err * step_scale))
        if abs(next_drive - drive_db) < 0.05:
            break
        drive_db = next_drive

    final_ch = np.ascontiguousarray(best_audio_t.T, dtype=np.float32)
    return final_ch, {
        "input_lufs": round(input_lufs, 2),
        "output_lufs": round(best_lufs, 2),
        "target_lufs": round(safe_target, 2),
        "delta_lu": round(best_lufs - safe_target, 2),
        "applied_drive_db": round(best_drive, 2),
        "output_true_peak_dbtp": float(best_stats.get("output_true_peak_dbtp", safe_ceiling)),
        "max_gain_reduction_db": float(best_stats.get("max_gain_reduction_db", 0.0)),
        "iterations": iterations_run,
        "skipped_silent": False,
    }


# ==============================================================================
# TRACK DISCOVERY & SINGLE-TRACK EXECUTION
# ==============================================================================
def _find_master_audio_in_dir(song_dir: Path) -> Optional[Path]:
    """Find the most authoritative rendered master WAV inside a song folder."""
    if not song_dir.is_dir():
        return None
    candidates = [
        p for p in song_dir.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_INPUT_EXTENSIONS and p.stat().st_size > 0
    ]
    masters = [p for p in candidates if "master_mix" in p.name.lower()]
    if masters:
        return sorted(masters, key=lambda p: p.name.casefold())[0]
    return None


def _has_stem_audio(song_dir: Path) -> bool:
    """Return True if a folder contains stem audio files directly or inside bus subfolders."""
    if not song_dir.is_dir():
        return False
    for child in song_dir.iterdir():
        if child.is_file() and child.suffix.lower() in SUPPORTED_INPUT_EXTENSIONS and child.stat().st_size > 0:
            return True
        if child.is_dir() and child.name.lower() in ("vocals", "rhythm", "music"):
            if any(
                f.is_file() and f.suffix.lower() in SUPPORTED_INPUT_EXTENSIONS and f.stat().st_size > 0
                for f in child.iterdir()
            ):
                return True
    return False


def discover_album_tracks(folder_path: os.PathLike[str] | str) -> List[Dict[str, Any]]:
    """Discover processable EP/album track entries inside a root folder.

    Scans immediate subfolders (song workspaces with stems or master mixes) and
    top-level audio files deterministically.

    Args:
        folder_path: Album root folder or individual song folder.

    Returns:
        Sorted list of ``{"song_name", "path", "kind", "master_path"}`` descriptors.
    """
    root = Path(folder_path).resolve()
    if not root.is_dir():
        return []

    entries: List[Dict[str, Any]] = []
    # Check immediate child song directories first
    for child in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
        if child.is_dir() and not child.name.startswith((".", "_")) and not child.name.endswith("_Unused_Passes"):
            master = _find_master_audio_in_dir(child)
            if master or _has_stem_audio(child):
                entries.append({
                    "song_name": child.name.removesuffix("_Stems") or child.name,
                    "path": str(child),
                    "kind": "song_dir",
                    "master_path": str(master) if master else "",
                })

    # Also include top-level master/audio files if no subfolders matched (or mixed album folder)
    if not entries:
        for child in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
            if child.is_file() and child.suffix.lower() in SUPPORTED_INPUT_EXTENSIONS and child.stat().st_size > 0:
                entries.append({
                    "song_name": child.stem,
                    "path": str(child),
                    "kind": "audio_file",
                    "master_path": str(child),
                })

    return entries


def normalize_export_formats(formats: Optional[Iterable[str]]) -> List[str]:
    """Validate and deduplicate requested export formats."""
    if not formats:
        return ["wav"]
    cleaned: List[str] = []
    for item in formats:
        fmt = str(item or "").strip().lower().lstrip(".")
        if fmt not in SUPPORTED_EXPORT_FORMATS:
            raise ValueError(f"Unsupported export format '{item}'. Valid: {SUPPORTED_EXPORT_FORMATS}")
        if fmt not in cleaned:
            cleaned.append(fmt)
    return cleaned or ["wav"]


def process_batch_track(
    source_path: os.PathLike[str] | str,
    output_root: os.PathLike[str] | str,
    *,
    target_lufs: float = DEFAULT_TARGET_LUFS,
    ceiling_dbtp: float = DEFAULT_CEILING_DBTP,
    export_formats: Sequence[str] = ("wav", "flac", "mp3"),
    mode: str = "master_match",
    mix_settings: Optional[Dict[str, Any]] = None,
    bit_depth: int = 24,
    mp3_quality: int = 320,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Process one EP track: optional full clean, LUFS matching, and multi-format atomic export.

    Args:
        source_path: Song stems directory or master audio file path.
        output_root: Root directory where exported masters are written.
        target_lufs: Target BS.1770-4 integrated loudness in LUFS.
        ceiling_dbtp: 4x oversampled True-Peak ceiling in dBTP.
        export_formats: Subset of ``("wav", "flac", "mp3")``.
        mode: ``"master_match"`` (level-match existing master/audio) or ``"clean_and_match"``
            (run HMS VST3 stem cleanup + master render first for song folders).
        mix_settings: Optional fallback mix overrides for ``clean_and_match``.
        bit_depth: PCM bit depth for WAV/FLAC (16 or 24).
        mp3_quality: Bitrate for MP3 export (128-320).
        log_callback: Log sink callback.

    Returns:
        Structured per-track report dictionary.
    """
    src = Path(source_path).resolve()
    out_root = Path(output_root).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    formats = normalize_export_formats(export_formats)

    song_name = src.stem if src.is_file() else (src.name.removesuffix("_Stems") or src.name)
    report: Dict[str, Any] = {
        "song_name": song_name,
        "source_path": str(src),
        "status": "error",
        "sample_rate": 0,
        "input_lufs": None,
        "output_lufs": None,
        "target_lufs": round(float(target_lufs), 2),
        "output_true_peak_dbtp": None,
        "applied_drive_db": 0.0,
        "exports": {},
        "error": "",
    }

    try:
        if not src.exists():
            raise FileNotFoundError(f"Batch track path does not exist: {src}")

        master_audio_path: Optional[Path] = None
        if src.is_file():
            master_audio_path = src
        elif src.is_dir():
            if mode == "clean_and_match":
                log_callback(f"[RUN] [{song_name}] Running HMS VST3 Clean + Master Render...")
                import hms_stem_cleaner_app as hms_app
                import hms_mix_json_manager as mix_mgr

                settings = dict(mix_settings or {})
                saved = mix_mgr.load_song_mix_json(str(src), log_callback=lambda _: None)
                if isinstance(saved, dict):
                    merged = dict(saved)
                    merged.update({k: v for k, v in settings.items() if v is not None})
                    settings = merged

                summary = hms_app.execute_stem_cleanup(
                    source_dir=str(src),
                    dest_root=str(out_root / "_Cleaned_Stems"),
                    dry_run=False,
                    move_source_files=False,
                    render_master=True,
                    vocal_gate_db=float(settings.get("vocal_gate_db", -33.0)),
                    bus_weights=settings.get("bus_weights"),
                    vst_overrides=settings.get("vst_overrides"),
                    stem_overrides=settings.get("stem_overrides"),
                )
                dest_song = Path(summary.get("dest_song_dir") or "")
                master_audio_path = _find_master_audio_in_dir(dest_song) if dest_song.is_dir() else None
                if master_audio_path is None:
                    raise RuntimeError(f"HMS cleanup did not produce a master WAV for '{song_name}'.")
            else:
                master_audio_path = _find_master_audio_in_dir(src)
                if master_audio_path is None:
                    raise FileNotFoundError(
                        f"No *_MASTER_MIX audio found inside '{src}'. Switch mode to 'clean_and_match' or select a master WAV."
                    )

        assert master_audio_path is not None
        log_callback(f"[RUN] [{song_name}] Reading master audio: {master_audio_path.name}")
        audio_ch, sr = read_audio_validated(master_audio_path)

        log_callback(
            f"[RUN] [{song_name}] Matching loudness -> target {float(target_lufs):.1f} LUFS "
            f"(ceiling {float(ceiling_dbtp):.1f} dBTP)..."
        )
        matched_audio, stats = match_master_loudness(
            audio_ch,
            sr,
            target_lufs=target_lufs,
            ceiling_dbtp=ceiling_dbtp,
        )

        track_out_dir = out_root / song_name
        track_out_dir.mkdir(parents=True, exist_ok=True)
        exports: Dict[str, str] = {}
        for fmt in formats:
            dest_file = track_out_dir / f"{song_name}_EP_MASTER.{fmt}"
            written = export_audio_atomic(
                dest_file,
                matched_audio,
                sr,
                fmt=fmt,
                bit_depth=bit_depth,
                mp3_quality=mp3_quality,
            )
            exports[fmt] = str(written)
            log_callback(f"[SUCCESS] [{song_name}] Exported {fmt.upper()} -> {written.name}")

        report.update({
            "status": "ok",
            "sample_rate": sr,
            "input_lufs": stats["input_lufs"],
            "output_lufs": stats["output_lufs"],
            "target_lufs": stats["target_lufs"],
            "delta_lu": stats["delta_lu"],
            "applied_drive_db": stats["applied_drive_db"],
            "output_true_peak_dbtp": stats["output_true_peak_dbtp"],
            "max_gain_reduction_db": stats["max_gain_reduction_db"],
            "exports": exports,
        })
        log_callback(
            f"[SUCCESS] [{song_name}] {stats['input_lufs']:.2f} -> {stats['output_lufs']:.2f} LUFS "
            f"| TP {stats['output_true_peak_dbtp']:.2f} dBTP"
        )
        return report
    except Exception as exc:
        logger.exception("process_batch_track failed for %s", src)
        report["error"] = str(exc)
        log_callback(f"[ERROR] [{song_name}] Batch processing failed: {exc}")
        return report


# ==============================================================================
# SEQUENTIAL EP BATCH MASTER QUEUE
# ==============================================================================
class EPBatchMasterQueue:
    """Thread-safe sequential multi-song EP mastering queue."""

    def __init__(self) -> None:
        self._job_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._state_lock = threading.Lock()
        self._state: Dict[str, Any] = {
            "running": False,
            "current_index": 0,
            "total_tracks": 0,
            "current_track": "",
            "output_root": "",
            "manifest_path": "",
            "target_lufs": DEFAULT_TARGET_LUFS,
            "ceiling_dbtp": DEFAULT_CEILING_DBTP,
            "export_formats": list(SUPPORTED_EXPORT_FORMATS),
            "results": [],
            "summary": {},
            "error": "",
            "logs": [],
        }

    def _log(self, msg: str) -> None:
        print(msg)
        with self._state_lock:
            self._state["logs"].append(msg)
            if len(self._state["logs"]) > 300:
                self._state["logs"] = self._state["logs"][-300:]

    def get_status(self) -> Dict[str, Any]:
        """Return a thread-safe snapshot of the batch queue state."""
        with self._state_lock:
            return {
                **self._state,
                "results": list(self._state["results"]),
                "logs": list(self._state["logs"]),
                "summary": dict(self._state["summary"]),
                "export_formats": list(self._state["export_formats"]),
            }

    def cancel(self) -> Dict[str, str]:
        """Signal the batch worker to stop after the active track completes."""
        self._cancel_event.set()
        self._log("[INFO] EP Batch cancellation requested. Stopping after active track finishes.")
        return {"status": "ok", "message": "EP Batch cancellation signal sent."}

    def start_batch(
        self,
        items: Sequence[str],
        output_root: str,
        *,
        target_lufs: float = DEFAULT_TARGET_LUFS,
        ceiling_dbtp: float = DEFAULT_CEILING_DBTP,
        export_formats: Sequence[str] = ("wav", "flac", "mp3"),
        mode: str = "master_match",
        mix_settings: Optional[Dict[str, Any]] = None,
        bit_depth: int = 24,
        mp3_quality: int = 320,
    ) -> Dict[str, Any]:
        """Validate batch inputs upfront and launch the sequential EP mastering worker."""
        cleaned_items = [str(p).strip() for p in (items or []) if str(p).strip()]
        if not cleaned_items:
            return {"status": "error", "message": "Add at least one track or song folder to the EP batch queue."}
        out_dir = str(output_root or "").strip()
        if not out_dir:
            return {"status": "error", "message": "Select an Output Folder for the EP batch export."}
        if mode not in ("master_match", "clean_and_match"):
            return {"status": "error", "message": f"Unsupported batch mode: {mode}"}

        try:
            formats = normalize_export_formats(export_formats)
            safe_lufs = max(-24.0, min(-5.0, float(target_lufs)))
            safe_ceiling = max(-3.0, min(-0.1, float(ceiling_dbtp)))
        except (TypeError, ValueError) as exc:
            return {"status": "error", "message": str(exc)}

        missing = [p for p in cleaned_items if not os.path.exists(p)]
        if missing:
            return {"status": "error", "message": f"Missing batch input path(s): {missing[0]}"}

        if not self._job_lock.acquire(blocking=False):
            return {"status": "error", "message": "EP Batch Queue is already running."}

        self._cancel_event.clear()
        norm_out = str(Path(out_dir).resolve())
        with self._state_lock:
            self._state.update({
                "running": True,
                "current_index": 0,
                "total_tracks": len(cleaned_items),
                "current_track": "Initializing EP batch...",
                "output_root": norm_out,
                "manifest_path": "",
                "target_lufs": safe_lufs,
                "ceiling_dbtp": safe_ceiling,
                "export_formats": formats,
                "results": [],
                "summary": {},
                "error": "",
                "logs": [
                    f"[RUN] EP Batch Queue started: {len(cleaned_items)} track(s) | "
                    f"Target={safe_lufs:.1f} LUFS | Ceiling={safe_ceiling:.1f} dBTP | Formats={formats}"
                ],
            })

        worker = threading.Thread(
            target=self._run_worker,
            args=(cleaned_items, norm_out, safe_lufs, safe_ceiling, formats, mode, dict(mix_settings or {}), bit_depth, mp3_quality),
            daemon=True,
        )
        worker.start()
        return {
            "status": "ok",
            "total_tracks": len(cleaned_items),
            "output_root": norm_out,
            "message": f"Started EP Batch Queue for {len(cleaned_items)} track(s).",
        }

    def _run_worker(
        self,
        items: List[str],
        output_root: str,
        target_lufs: float,
        ceiling_dbtp: float,
        formats: List[str],
        mode: str,
        mix_settings: Dict[str, Any],
        bit_depth: int,
        mp3_quality: int,
    ) -> None:
        results: List[Dict[str, Any]] = []
        try:
            for idx, item_path in enumerate(items, start=1):
                if self._cancel_event.is_set():
                    self._log("[INFO] EP Batch Queue cancelled by user.")
                    break
                label = Path(item_path).name
                with self._state_lock:
                    self._state["current_index"] = idx
                    self._state["current_track"] = label

                track_res = process_batch_track(
                    item_path,
                    output_root,
                    target_lufs=target_lufs,
                    ceiling_dbtp=ceiling_dbtp,
                    export_formats=formats,
                    mode=mode,
                    mix_settings=mix_settings,
                    bit_depth=bit_depth,
                    mp3_quality=mp3_quality,
                    log_callback=self._log,
                )
                results.append(track_res)
                with self._state_lock:
                    self._state["results"] = list(results)

            ok_tracks = [r for r in results if r.get("status") == "ok" and r.get("output_lufs") is not None]
            lufs_vals = [float(r["output_lufs"]) for r in ok_tracks]
            tp_vals = [float(r["output_true_peak_dbtp"]) for r in ok_tracks if r.get("output_true_peak_dbtp") is not None]
            summary = {
                "completed_tracks": len(ok_tracks),
                "failed_tracks": len(results) - len(ok_tracks),
                "cancelled": self._cancel_event.is_set(),
                "avg_lufs": round(sum(lufs_vals) / len(lufs_vals), 2) if lufs_vals else None,
                "lufs_spread_lu": round(max(lufs_vals) - min(lufs_vals), 2) if len(lufs_vals) >= 2 else 0.0,
                "max_true_peak_dbtp": round(max(tp_vals), 2) if tp_vals else None,
            }

            manifest = {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "mode": mode,
                "target_lufs": target_lufs,
                "ceiling_dbtp": ceiling_dbtp,
                "export_formats": formats,
                "output_root": output_root,
                "summary": summary,
                "tracks": results,
            }
            manifest_path = atomic_write_json(Path(output_root) / "EP_BATCH_MANIFEST.json", manifest)
            with self._state_lock:
                self._state["summary"] = summary
                self._state["manifest_path"] = str(manifest_path)
            self._log(
                f"[SUCCESS] EP Batch complete ({summary['completed_tracks']}/{len(results)} OK) "
                f"| Avg={summary['avg_lufs']} LUFS | Spread={summary['lufs_spread_lu']} LU -> {manifest_path}"
            )
        except Exception as exc:
            logger.exception("EPBatchMasterQueue worker halted")
            with self._state_lock:
                self._state["error"] = str(exc)
            self._log(f"[ERROR] EP Batch Queue halted: {exc}")
        finally:
            with self._state_lock:
                self._state["running"] = False
            self._job_lock.release()


SHARED_BATCH_QUEUE = EPBatchMasterQueue()


# ==============================================================================
# MANDATORY MODULE SELF-TEST (--selftest)
# ==============================================================================
def run_selftest() -> bool:
    """Run isolated self-tests for LUFS matching, Pedalboard WAV/FLAC/MP3 export, and EP batch queue."""
    print("[RUN] hms_batch_master self-test")
    try:
        sr = 44100
        dur = 2.0
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)
        # Build two tracks with very different raw loudness (~ -22 LUFS vs ~ -8 LUFS)
        quiet_wave = (0.09 * np.sin(2.0 * np.pi * 440.0 * t) + 0.04 * np.sin(2.0 * np.pi * 880.0 * t)).astype(np.float32)
        loud_wave = (0.45 * np.sin(2.0 * np.pi * 330.0 * t) + 0.18 * np.sin(2.0 * np.pi * 660.0 * t)).astype(np.float32)
        quiet_stereo = np.vstack([quiet_wave, quiet_wave])
        loud_stereo = np.vstack([loud_wave, loud_wave])

        with tempfile.TemporaryDirectory(prefix="hms_batch_master_test_") as tmp:
            root = Path(tmp)
            in_dir = root / "album_in"
            out_dir = root / "album_out"
            in_dir.mkdir()

            track_a = export_audio_atomic(in_dir / "01_Quiet_Track.wav", quiet_stereo, sr, fmt="wav")
            track_b = export_audio_atomic(in_dir / "02_Loud_Track.wav", loud_stereo, sr, fmt="wav")
            zero_wav = in_dir / "03_Zero.wav"
            zero_wav.write_bytes(b"")

            # Edge cases
            zero_err = False
            try:
                read_audio_validated(zero_wav)
            except ValueError:
                zero_err = True
            assert zero_err, "read_audio_validated must reject 0-byte files"

            bad_fmt = False
            try:
                normalize_export_formats(["ogg"])
            except ValueError:
                bad_fmt = True
            assert bad_fmt, "normalize_export_formats must reject unsupported formats"

            discovered = discover_album_tracks(in_dir)
            assert len(discovered) == 2, f"Expected 2 valid non-zero tracks, got {discovered}"

            queue = EPBatchMasterQueue()
            assert queue.start_batch([], str(out_dir))["status"] == "error"
            assert queue.start_batch([str(root / "missing.wav")], str(out_dir))["status"] == "error"

            res = queue.start_batch(
                items=[str(track_a), str(track_b)],
                output_root=str(out_dir),
                target_lufs=-14.0,
                ceiling_dbtp=-1.0,
                export_formats=["wav", "flac", "mp3"],
                mode="master_match",
            )
            assert res["status"] == "ok", res

            deadline = time.monotonic() + 30.0
            while queue.get_status()["running"] and time.monotonic() < deadline:
                time.sleep(0.1)

            st = queue.get_status()
            assert not st["running"] and not st["error"], st
            assert st["summary"]["completed_tracks"] == 2, st["summary"]
            assert st["summary"]["failed_tracks"] == 0, st["summary"]
            assert st["summary"]["lufs_spread_lu"] <= 0.6, f"EP LUFS spread too wide: {st['summary']}"

            for tr in st["results"]:
                assert tr["status"] == "ok", tr
                assert abs(tr["output_lufs"] - (-14.0)) <= 0.5, tr
                assert tr["output_true_peak_dbtp"] <= -0.9, tr
                for fmt in ("wav", "flac", "mp3"):
                    exp_path = Path(tr["exports"][fmt])
                    assert exp_path.is_file() and exp_path.stat().st_size > 44, exp_path
                    buf, loaded_sr = read_audio_validated(exp_path)
                    assert loaded_sr == sr and buf.shape[0] == 2 and buf.shape[1] > 0

            manifest_path = Path(st["manifest_path"])
            assert manifest_path.is_file()
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            assert len(manifest["tracks"]) == 2
            assert not list(out_dir.rglob("*.tmp*"))

        print("[SUCCESS] hms_batch_master self-test PASSED 100%.")
        return True
    except Exception:
        logger.exception("hms_batch_master self-test failed")
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HMS EP Batch Master & Multi-Format Exporter")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    args = parser.parse_args()
    if args.selftest:
        sys.exit(0 if run_selftest() else 1)
    parser.print_help()
