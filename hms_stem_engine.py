"""Unified HMS stem separation engine (MVSep Free-Tier cloud + extensible provider interface).

Consolidates multi-pass planning, Free-Tier guardrails, atomic .part downloads,
stem role classification, duplicate quarantine, metadata preservation, and the
sequential single-job queue runner.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlparse

import requests

logger = logging.getLogger(__name__)

API_CREATE_URL = "https://mvsep.com/api/separation/create"
API_GET_URL = "https://mvsep.com/api/separation/get"
MVSEP_API_CREATE_URL = API_CREATE_URL
MVSEP_API_GET_URL = API_GET_URL

REQUEST_TIMEOUT: Tuple[int, int] = (15, 120)
UPLOAD_SOCKET_TIMEOUT: float = 600.0
POLL_INTERVAL_SECONDS: int = 10
MAX_POLL_SECONDS: int = 6 * 60 * 60
INTER_PASS_COOLDOWN_SECONDS: int = 3

# MVSep Registered Free Tier guardrails
PREMIUM_BLOCKED_SEP_TYPES = {26, 28, 30}   # Ensemble Vocals/Instrum, Ensemble 5-Stem, Ensemble All-In
PREMIUM_BLOCKED_FORMATS = {4, 5}           # 4 = WAV 32-bit float, 5 = FLAC 24-bit
FREE_ALLOWED_FORMATS = {0, 1, 2}           # 0 = MP3 320, 1 = WAV 16-bit, 2 = FLAC 16-bit
FREE_TIER_MAX_FILE_MB = 100.0

FREE_ALLOWED_OUTPUT_FORMATS: Dict[int, str] = {
    0: "MP3 320 kbps",
    1: "WAV 16-bit (Uncompressed)",
    2: "FLAC 16-bit (Lossless)",
}

SUPPORTED_INDIVIDUAL_STEMS: Tuple[str, ...] = (
    "vocals", "instrumental", "drums", "bass", "guitar", "piano", "other", "drum_kit",
    "lead", "backing",
)

AUDIO_EXTENSIONS = {".wav", ".flac", ".mp3", ".m4a", ".ogg"}

# Track 5A: HMS_Audio Google Drive <-> Colab T4 GPU Bridge contract
COLAB_BRIDGE_DEFAULT_DIR = r"G:\My Drive\HMS_Audio"
COLAB_NOTEBOOK_DEFAULT_URL = "https://colab.research.google.com/drive/1_JZe6hABZHjHydE7vcZgCQeSCxN6UUWO"
COLAB_MANIFEST_SCHEMA = "hms_colab_split_manifest_v1"
COLAB_BRIDGE_AUDIO_EXTENSIONS = {".wav", ".flac", ".mp3", ".m4a"}
COLAB_SPLIT_MODES: Tuple[str, ...] = (
    "Single-Pass BS-Roformer-SW (6 Stems - Recommended)",
    "2-Pass Pro (BS-Roformer Vocals + htdemucs_ft 4-Stem + Residual Fold-Back)",
    "2-Pass Pro (BS-Roformer Vocals + htdemucs_6s 6-Stem + Residual Fold-Back)",
)
COLAB_DEFAULT_SPLIT_MODE = COLAB_SPLIT_MODES[0]
COLAB_ALLOWED_SAMPLE_RATES: Tuple[int, ...] = (44100, 48000)
COLAB_ALLOWED_BIT_DEPTHS: Tuple[int, ...] = (16, 24, 32)
COLAB_DEFAULT_BIT_DEPTH: int = 24
COLAB_POLL_INTERVAL_SECONDS: float = 5.0
COLAB_MAX_POLL_SECONDS: float = 45.0 * 60.0
_COLAB_CONFIG_LOCK = threading.Lock()

STEM_LABELS: Dict[str, str] = {
    "Vocals": "vocals",
    "Lead/Backing Split": "lead_backing",
    "Lead/Backing": "lead_backing",
    "Drums": "drums",
    "DrumSep Kit": "drum_kit",
    "DrumSep": "drum_kit",
    "Bass": "bass",
    "Guitar": "guitar",
    "Piano": "piano",
    "Other_Synths": "other",
}

# Verified HMS Free-Tier MVSep model registry
HMS_MVSEP_MODEL_REGISTRY: Dict[str, Dict[str, Any]] = {
    "bs_roformer_124_band": {
        "label": "BS Roformer 124-Band (Vocals / Instrumental)",
        "sep_type": 40,
        "add_opt1": "171",
        "add_opt2": None,
        "free_tier_safe": True,
    },
    "bs_roformer_sw_6_stem": {
        "label": "BS Roformer SW (6-Stems)",
        "sep_type": 63,
        "add_opt1": None,
        "add_opt2": None,
        "free_tier_safe": True,
    },
    "demucs4_ht_ft": {
        "label": "Demucs4 HT ft",
        "sep_type": 20,
        "add_opt1": "0",
        "add_opt2": None,
        "free_tier_safe": True,
    },
    "drumsep": {
        "label": "DrumSep Standalone",
        "sep_type": 37,
        "add_opt1": None,
        "add_opt2": None,
        "free_tier_safe": True,
    },
}

# Default HMS Multi-Pass Recipe (100% Registered Free Tier compatible)
HMS_FREE_MULTIPASS_RECIPE: Dict[str, Dict[str, Any]] = {
    "pass1_vocals": {
        **HMS_MVSEP_MODEL_REGISTRY["bs_roformer_124_band"],
        "label": "Pass 1: Vocals (BS Roformer 124-Band Standalone)",
        "model_key": "bs_roformer_124_band",
        "input_source": "full_song",
        "keep_stems": ["vocals"],
        "keep_keywords": ["vocal"],
        "exclude_keywords": ["instrum", "no_vocal", "karaoke"],
    },
    "pass2_music": {
        **HMS_MVSEP_MODEL_REGISTRY["bs_roformer_sw_6_stem"],
        "label": "Pass 2: Music (BS Roformer SW 6-Stems)",
        "model_key": "bs_roformer_sw_6_stem",
        "input_source": "full_song",
        "keep_stems": ["guitar", "piano", "other"],
        "keep_keywords": ["guitar", "piano", "other", "synth", "keys"],
        "exclude_keywords": ["vocal", "drum", "bass"],
    },
    "pass3_rhythm": {
        **HMS_MVSEP_MODEL_REGISTRY["demucs4_ht_ft"],
        "label": "Pass 3: Rhythm (Demucs4 HT ft)",
        "model_key": "demucs4_ht_ft",
        "input_source": "full_song",
        "keep_stems": ["drums", "bass"],
        "keep_keywords": ["drum", "bass"],
        "exclude_keywords": ["vocal", "other", "instrum"],
    },
    "pass4_drumsep": {
        **HMS_MVSEP_MODEL_REGISTRY["drumsep"],
        "label": "Pass 4 (Optional): Kit Split (DrumSep Standalone)",
        "model_key": "drumsep",
        "input_source": "isolated_drums",
        "keep_stems": ["drum_kit"],
        "archive_unsplit_drums_after": True,
        "keep_keywords": ["kick", "snare", "tom", "hh", "hihat", "hat", "ride", "crash", "cymbal"],
        "exclude_keywords": [],
    },
}


# ==============================================================================
# ATOMIC I/O & VALIDATION HELPERS
# ==============================================================================
def atomic_write_bytes(target_path: os.PathLike[str] | str, contents: bytes) -> Path:
    """Atomically write non-empty bytes beside ``target_path`` with fsync protection.

    Args:
        target_path: Final destination file path.
        contents: Non-empty byte payload to persist.

    Returns:
        Resolved ``Path`` of the committed file.

    Raises:
        ValueError: If ``contents`` is empty (0-byte protection).
        OSError: If writing, syncing, or atomic replacement fails.
    """
    if not contents:
        raise ValueError(f"Refusing to write 0 bytes to {target_path}")
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("wb") as target_file:
            target_file.write(contents)
            target_file.flush()
            os.fsync(target_file.fileno())
        if not temporary.is_file() or temporary.stat().st_size <= 0:
            raise IOError(f"Atomic write verification failed (0 bytes): {temporary}")
        os.replace(temporary, target)
        return target.resolve()
    except Exception:
        logger.exception("atomic_write_bytes failed for %s", target)
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                logger.warning("Could not remove temp file %s", temporary)
        raise


def atomic_copy_file(
    source_path: os.PathLike[str] | str,
    target_path: os.PathLike[str] | str,
    chunk_size: int = 1024 * 1024,
) -> Path:
    """Atomically copy a non-empty file via sibling temp file, fsync, and os.replace.

    Streams in fixed chunks so large audio files copy reliably without reading
    the entire file into memory. Never mutates ``source_path``.

    Args:
        source_path: Existing non-empty source file path.
        target_path: Destination file path.
        chunk_size: Copy buffer size in bytes (defaults to 1 MiB).

    Returns:
        Resolved ``Path`` of the committed destination file.

    Raises:
        FileNotFoundError: If ``source_path`` does not exist.
        ValueError: If ``source_path`` is 0 bytes.
        IOError: If copied size does not match source or is 0 bytes.
    """
    src = Path(source_path)
    if not src.is_file():
        raise FileNotFoundError(f"Source file not found: {src}")
    expected_size = src.stat().st_size
    if expected_size <= 0:
        raise ValueError(f"Refusing to copy 0-byte source file: {src}")

    dst = Path(target_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    temporary = dst.with_name(f"{dst.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        copied = 0
        with src.open("rb") as src_fh, temporary.open("wb") as dst_fh:
            while True:
                buf = src_fh.read(chunk_size)
                if not buf:
                    break
                dst_fh.write(buf)
                copied += len(buf)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        if not temporary.is_file():
            raise IOError(f"Atomic copy temp file missing after write: {temporary}")
        actual_size = temporary.stat().st_size
        if actual_size <= 0 or actual_size != expected_size or copied != expected_size:
            raise IOError(
                f"Atomic copy size mismatch for {dst}: expected={expected_size}, actual={actual_size}"
            )
        os.replace(temporary, dst)
        return dst.resolve()
    except Exception:
        logger.exception("atomic_copy_file failed (%s -> %s)", src, dst)
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                logger.warning("Could not remove temp copy file %s", temporary)
        raise


def validate_audio_file(file_path: os.PathLike[str] | str) -> Tuple[bool, str]:
    """Validate that an input audio file exists, has non-zero size, and supported extension.

    Args:
        file_path: Candidate audio file path.

    Returns:
        ``(ok, detail)`` where ``detail`` is the resolved path on success or error reason.
    """
    if not file_path or not str(file_path).strip():
        return False, "Missing audio file path."
    candidate = Path(str(file_path).strip()).expanduser()
    if not candidate.is_file():
        return False, f"Audio file not found: {candidate}"
    size_bytes = candidate.stat().st_size
    if size_bytes <= 0:
        return False, f"Audio file is empty (0 bytes): {candidate}"
    ext = candidate.suffix.lower()
    if ext not in AUDIO_EXTENSIONS:
        return False, f"Unsupported audio extension '{ext}'. Supported: {sorted(AUDIO_EXTENSIONS)}"
    return True, str(candidate.resolve())


def read_mvsep_api_token(config_path: Optional[os.PathLike[str] | str] = None) -> str:
    """Read the MVSep API token from env or user config without persisting it in the repo.

    Args:
        config_path: Optional override path for ``.mvsep_hms_config.json``.

    Returns:
        Trimmed MVSep API token string, or empty string if unavailable.
    """
    token = os.environ.get("MVSEP_API_TOKEN", "").strip()
    path = Path(config_path) if config_path else Path.home() / ".mvsep_hms_config.json"
    if path.is_file():
        try:
            with path.open("r", encoding="utf-8") as config_file:
                config = json.load(config_file)
            if isinstance(config, dict):
                token = str(config.get("mvsep_api_token") or config.get("mvsep_token") or token).strip()
        except (OSError, ValueError) as exc:
            logger.warning("Failed reading MVSep config at %s: %s", path, exc)
    return token


def sanitize_windows_filename(raw_name: Any, fallback_name: str = "mvsep_stem.wav") -> str:
    """Clean illegal Windows path characters and query strings from remote filenames.

    Args:
        raw_name: Raw filename or URL basename.
        fallback_name: Fallback filename when ``raw_name`` is empty after sanitization.

    Returns:
        Windows-safe basename preserving the file extension.
    """
    text = str(raw_name or "").split("?", 1)[0].replace("\\", "/")
    base = os.path.basename(text).strip()
    if not base:
        return fallback_name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or fallback_name


def _sanitize_song_folder_stem(raw_name: str) -> str:
    """Normalize a song title into a safe Windows directory prefix."""
    safe = "".join("_" if c in '<>:"/\\|?* ' else c for c in str(raw_name or "")).strip("_")
    return safe or "MVSep_Song"


def default_destination_dir(source_file: os.PathLike[str] | str) -> str:
    """Return ``<source directory>/<song name>_Stems`` for an audio source file.

    Args:
        source_file: Path to the source audio mix.

    Returns:
        Absolute Windows-normalized path to the default stem workspace folder.
    """
    source = Path(os.fspath(source_file)).resolve()
    safe_name = _sanitize_song_folder_stem(source.stem)
    return str(source.parent / f"{safe_name}_Stems")


def resolve_raw_stems_subdir(
    dest_dir: Optional[os.PathLike[str] | str],
    source_file: os.PathLike[str] | str,
) -> Tuple[Path, Path]:
    """Resolve the per-song folder and nested ``<song_name>_stems`` subfolder for a split.

    Given a user-selected destination root ``dest_dir``, creates a song folder named
    after the original audio file (``<dest_dir>/<song_name>``) for the original WAV
    and places all raw split stems inside ``<dest_dir>/<song_name>/<song_name>_stems``.
    Prevents double-nesting if ``dest_dir`` already points to ``<song_name>`` or
    ``<song_name>_stems``.

    Args:
        dest_dir: Optional user-chosen destination root directory.
        source_file: Path to the source audio file being split.

    Returns:
        Tuple ``(song_folder_dir, raw_stems_dir)`` of resolved ``Path`` objects.
    """
    source = Path(os.fspath(source_file)).resolve()
    song_name = _sanitize_song_folder_stem(source.stem)
    raw_dest_text = str(dest_dir or "").strip().strip('"').strip("'")
    if raw_dest_text:
        base_dest = Path(os.path.abspath(raw_dest_text)).resolve()
        lower_name = base_dest.name.lower()
        song_lower = song_name.lower()
        if lower_name in (f"{song_lower}_stems", f"{song_lower}_raw_stems"):
            return base_dest.parent, base_dest
        if lower_name == song_lower:
            return base_dest, base_dest / f"{song_name}_stems"
        song_folder = base_dest / song_name
        return song_folder, song_folder / f"{song_name}_stems"
    song_folder = source.parent / song_name
    return song_folder, song_folder / f"{song_name}_stems"


# ==============================================================================
# FREE-TIER VALIDATION & STEM PLANNING
# ==============================================================================
def validate_mvsep_free_tier_request(
    sep_type: int | str,
    output_format: int | str,
    file_path: Optional[os.PathLike[str] | str] = None,
    free_tier_safe: bool = True,
) -> Dict[str, Any]:
    """Validate an MVSep separation request against Registered Free Tier limits.

    Args:
        sep_type: MVSep separation algorithm ID.
        output_format: MVSep output encoding ID (0, 1, 2, 4, 5).
        file_path: Optional local audio file path to check against the 100 MB cap.
        free_tier_safe: When True, blocks Premium Ensemble models & 24/32-bit formats.

    Returns:
        Dictionary ``{"ok", "reason", "warnings", "sep_type", "output_format"}``.
    """
    warnings: List[str] = []
    try:
        sep_id = int(sep_type)
        fmt_id = int(output_format)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "reason": f"Invalid sep_type ({sep_type!r}) or output_format ({output_format!r}).",
            "warnings": warnings,
        }

    if free_tier_safe:
        verified_types = {
            spec["sep_type"]
            for spec in HMS_MVSEP_MODEL_REGISTRY.values()
            if spec.get("free_tier_safe") is True
        }
        if sep_id in PREMIUM_BLOCKED_SEP_TYPES:
            msg = (
                f"Blocked by Free-Tier Safe Mode: sep_type={sep_id} is a Premium Ensemble model. "
                "Use BS Roformer (40), BS Roformer SW (63), Demucs4 HT (20), or DrumSep (37)."
            )
            logger.error(msg)
            return {"ok": False, "reason": msg, "warnings": warnings, "sep_type": sep_id, "output_format": fmt_id}

        if sep_id not in verified_types:
            msg = f"Blocked by Free-Tier Safe Mode: sep_type={sep_id} is not a verified HMS model."
            logger.error(msg)
            return {"ok": False, "reason": msg, "warnings": warnings, "sep_type": sep_id, "output_format": fmt_id}

        if fmt_id in PREMIUM_BLOCKED_FORMATS or fmt_id not in FREE_ALLOWED_FORMATS:
            msg = (
                f"Blocked by Free-Tier Safe Mode: output_format={fmt_id} requires Premium credits. "
                "Switch to WAV 16-bit (1), FLAC 16-bit (2), or MP3 320 kbps (0)."
            )
            logger.error(msg)
            return {"ok": False, "reason": msg, "warnings": warnings, "sep_type": sep_id, "output_format": fmt_id}

        if file_path:
            fpath = Path(os.fspath(file_path))
            if fpath.is_file():
                size_mb = fpath.stat().st_size / (1024 * 1024)
                ext = fpath.suffix.lower()
                if size_mb > FREE_TIER_MAX_FILE_MB:
                    if ext == ".wav":
                        warnings.append(
                            f"Source WAV is {size_mb:.1f} MB (over 100 MB cap); lossless FLAC pre-compression will shrink it before upload."
                        )
                    else:
                        msg = (
                            f"Blocked by Free-Tier Safe Mode: '{fpath.name}' is {size_mb:.1f} MB "
                            "(max 100 MB on Free Tier)."
                        )
                        logger.error(msg)
                        return {"ok": False, "reason": msg, "warnings": warnings, "sep_type": sep_id, "output_format": fmt_id}

    return {
        "ok": True,
        "reason": "Request verified Free-Tier Safe." if free_tier_safe else "Free-Tier Safe Mode disabled (Pro/Credits mode).",
        "warnings": warnings,
        "sep_type": sep_id,
        "output_format": fmt_id,
    }


def normalize_selected_stems(selected_stems: Optional[Iterable[str]]) -> List[str]:
    """Normalize console labels to the planner's canonical stem identifiers.

    Args:
        selected_stems: Iterable of UI labels or canonical stem keys.

    Returns:
        Deduplicated ordered list of canonical stem keys.
    """
    normalized: List[str] = []
    for stem in selected_stems or []:
        value = str(stem).strip()
        if not value:
            continue
        canonical = STEM_LABELS.get(value, value.lower())
        normalized.extend(("lead", "backing") if canonical == "lead_backing" else (canonical,))
    return list(dict.fromkeys(normalized))


def build_free_tier_stem_plan(
    selected_stems: Sequence[str],
    quality_mode: str = "fast",
    output_format: int | str = 1,
) -> Dict[str, Any]:
    """Map selected individual stems into the minimum ordered Free-Tier MVSep pass sequence.

    Args:
        selected_stems: Canonical stem names to extract.
        quality_mode: ``"fast"`` (minimum passes) or ``"pro"`` (dedicated specialist passes).
        output_format: Free-Tier format ID (0=MP3, 1=WAV 16-bit, 2=FLAC 16-bit).

    Returns:
        Plan dictionary ``{"ok", "reason", "quality_mode", "output_format", "selected_stems", "passes"}``.
    """
    try:
        try:
            fmt_id = int(output_format)
        except (TypeError, ValueError):
            msg = f"Invalid output_format={output_format!r}. Must be 0, 1, or 2."
            logger.error(msg)
            return {"ok": False, "reason": msg, "passes": []}

        if fmt_id not in FREE_ALLOWED_OUTPUT_FORMATS:
            msg = (
                f"Blocked by Free-Tier Guardrail: output_format={fmt_id} is Premium-only "
                "(24-bit FLAC=5 and 32-bit WAV=4 require credits). Use 1 (WAV 16-bit) or 2 (FLAC 16-bit)."
            )
            logger.error(msg)
            return {"ok": False, "reason": msg, "passes": []}

        mode = str(quality_mode or "fast").strip().lower()
        if mode not in ("fast", "pro"):
            msg = f"Invalid quality_mode={quality_mode!r}. Expected 'fast' or 'pro'."
            logger.error(msg)
            return {"ok": False, "reason": msg, "passes": []}

        if not selected_stems:
            msg = "No individual stems selected. Check at least one stem (e.g., vocals, guitar)."
            logger.error(msg)
            return {"ok": False, "reason": msg, "passes": []}

        raw_normalized = [str(s).strip().lower() for s in selected_stems if str(s).strip()]
        unknown = [s for s in raw_normalized if s not in SUPPORTED_INDIVIDUAL_STEMS]
        if unknown:
            msg = f"Unsupported stem name(s): {unknown}. Valid stems: {list(SUPPORTED_INDIVIDUAL_STEMS)}"
            logger.error(msg)
            return {"ok": False, "reason": msg, "passes": []}

        wanted = [s for s in SUPPORTED_INDIVIDUAL_STEMS if s in raw_normalized]
        wanted_set = set(wanted)
        passes: List[Dict[str, Any]] = []

        want_drum_kit = "drum_kit" in wanted_set
        want_unsplit_drums = "drums" in wanted_set

        if mode == "fast":
            if "instrumental" in wanted_set:
                only_vox_inst = wanted_set.issubset({"vocals", "instrumental"})
                keep_list = ["instrumental"]
                if only_vox_inst and "vocals" in wanted_set:
                    keep_list.insert(0, "vocals")
                passes.append({
                    "pass_id": "pass_vox_inst",
                    "label": "BS Roformer 124-Band (Vocals / Instrumental)",
                    "sep_type": 40,
                    "add_opt1": "171",
                    "add_opt2": None,
                    "free_tier_safe": True,
                    "input_source": "full_song",
                    "keep_stems": keep_list,
                    "temp_feed_drums_only": False,
                })

            already_covered = {s for p in passes for s in p["keep_stems"]}
            six_stem_candidates = ["vocals", "drums", "bass", "guitar", "piano", "other"]
            six_stem_keep = [s for s in six_stem_candidates if s in wanted_set and s not in already_covered]
            need_temp_drums = want_drum_kit and ("drums" not in six_stem_keep)
            if six_stem_keep or need_temp_drums:
                passes.append({
                    "pass_id": "pass_6stem_sw",
                    "label": "BS Roformer SW (6-Stems Free Tier)",
                    "sep_type": 63,
                    "add_opt1": None,
                    "add_opt2": None,
                    "free_tier_safe": True,
                    "input_source": "full_song",
                    "keep_stems": list(six_stem_keep),
                    "temp_feed_drums_only": need_temp_drums,
                })
        else:
            vox_keep = [s for s in ("vocals", "instrumental") if s in wanted_set]
            if vox_keep:
                passes.append({
                    "pass_id": "pass1_vocals",
                    "label": "Pass: Vocals/Instrum (BS Roformer 124-Band Standalone)",
                    "sep_type": 40,
                    "add_opt1": "171",
                    "add_opt2": None,
                    "free_tier_safe": True,
                    "input_source": "full_song",
                    "keep_stems": vox_keep,
                    "temp_feed_drums_only": False,
                })

            music_keep = [s for s in ("guitar", "piano", "other") if s in wanted_set]
            if music_keep:
                passes.append({
                    "pass_id": "pass2_music",
                    "label": "Pass: Music (BS Roformer SW 6-Stems)",
                    "sep_type": 63,
                    "add_opt1": None,
                    "add_opt2": None,
                    "free_tier_safe": True,
                    "input_source": "full_song",
                    "keep_stems": music_keep,
                    "temp_feed_drums_only": False,
                })

            rhythm_keep = [s for s in ("drums", "bass") if s in wanted_set]
            need_temp_drums = want_drum_kit and ("drums" not in rhythm_keep)
            if rhythm_keep or need_temp_drums:
                passes.append({
                    "pass_id": "pass3_rhythm",
                    "label": "Pass: Rhythm (Demucs4 HT ft)",
                    "sep_type": 20,
                    "add_opt1": "0",
                    "add_opt2": None,
                    "free_tier_safe": True,
                    "input_source": "full_song",
                    "keep_stems": rhythm_keep,
                    "temp_feed_drums_only": need_temp_drums,
                })

        if want_drum_kit:
            passes.append({
                "pass_id": "pass4_drumsep",
                "label": "Pass: Drum Kit Split (DrumSep Standalone on Isolated Drums)",
                "sep_type": 37,
                "add_opt1": None,
                "add_opt2": None,
                "free_tier_safe": True,
                "input_source": "isolated_drums",
                "keep_stems": ["drum_kit"],
                "archive_unsplit_drums_after": not want_unsplit_drums,
                "temp_feed_drums_only": False,
            })

        for p in passes:
            if p["sep_type"] in PREMIUM_BLOCKED_SEP_TYPES:
                msg = f"Internal safety block: sep_type={p['sep_type']} is Premium-only."
                logger.error(msg)
                return {"ok": False, "reason": msg, "passes": []}

        return {
            "ok": True,
            "reason": f"Planned {len(passes)} Free-Tier sequential pass(es).",
            "quality_mode": mode,
            "output_format": fmt_id,
            "selected_stems": wanted,
            "passes": passes,
        }
    except Exception as exc:
        logger.exception("Unexpected failure inside build_free_tier_stem_plan")
        return {"ok": False, "reason": str(exc), "passes": []}


def plan_selected_stems(
    selected_stems: Optional[Iterable[str]],
    output_format: int | str = 1,
    quality_mode: str = "fast",
    free_tier_safe: bool = True,
) -> Dict[str, Any]:
    """Build and validate a minimum-pass separation plan for user-selected stems.

    Args:
        selected_stems: UI labels or canonical stem identifiers.
        output_format: MVSep format ID (0, 1, 2; 4/5 blocked in Free-Tier Safe Mode).
        quality_mode: ``"fast"`` or ``"pro"``.
        free_tier_safe: Enforce verified Free-Tier models and formats.

    Returns:
        Validated plan dictionary with ``ok``, ``reason``, ``passes``, and ``selected_stems``.
    """
    normalized = normalize_selected_stems(selected_stems)
    if not normalized:
        return {"ok": False, "reason": "No individual stems selected.", "passes": []}

    has_lead_backing = "lead" in normalized or "backing" in normalized
    base_stems = [stem for stem in normalized if stem not in {"lead", "backing"}]
    if has_lead_backing and free_tier_safe:
        return {
            "ok": False,
            "reason": "Lead/Backing Split uses unverified MVSep model 49 and is blocked by Free-Tier Safe Mode.",
            "passes": [],
        }

    if base_stems:
        plan = build_free_tier_stem_plan(base_stems, quality_mode=quality_mode, output_format=output_format)
        if not plan.get("ok"):
            return plan
    else:
        try:
            format_id = int(output_format)
        except (TypeError, ValueError):
            return {"ok": False, "reason": f"Invalid output_format={output_format!r}.", "passes": []}
        if format_id not in FREE_ALLOWED_OUTPUT_FORMATS:
            return {"ok": False, "reason": f"Unsupported output_format={format_id}.", "passes": []}
        plan = {
            "ok": True,
            "reason": "Planned 1 MVSep pass.",
            "quality_mode": str(quality_mode or "fast").strip().lower(),
            "output_format": format_id,
            "selected_stems": [],
            "passes": [],
        }

    if has_lead_backing:
        plan["passes"].append({
            "pass_id": "pass_lead_backing",
            "label": "Mel-Band Roformer Karaoke (Lead / Backing Split)",
            "sep_type": 49,
            "add_opt1": None,
            "add_opt2": None,
            "free_tier_safe": False,
            "input_source": "full_song",
            "keep_stems": ["lead", "backing"],
            "temp_feed_drums_only": False,
        })

    plan["selected_stems"] = normalized
    if free_tier_safe:
        for spec in plan["passes"]:
            check = validate_mvsep_free_tier_request(spec["sep_type"], output_format, free_tier_safe=True)
            if not check.get("ok"):
                return {"ok": False, "reason": check["reason"], "passes": []}
    return plan


# ==============================================================================
# STEM CLASSIFICATION, LISTING, STAGING & METADATA
# ==============================================================================
def classify_mvsep_stem_role(filename: Any) -> str:
    """Classify an audio stem filename into one of the canonical stem roles.

    Ordering prevents substring collisions (``no_vocals``/``instrumental`` before
    ``vocals``; DrumSep kit pieces before generic ``drums``).

    Args:
        filename: File path or basename.

    Returns:
        Canonical role string from ``SUPPORTED_INDIVIDUAL_STEMS``.
    """
    stem_only = os.path.splitext(os.path.basename(str(filename or "")))[0].lower()
    norm = re.sub(r"[^a-z0-9]+", " ", stem_only).strip()

    if "backing" in norm:
        return "backing"
    if "lead" in norm and not any(token in norm for token in ("guitar", "synth", "instrument")):
        return "lead"
    if any(tok in norm for tok in ("no vocal", "no vocals", "instrum", "instrumental", "karaoke", "accompaniment")):
        return "instrumental"

    kit_tokens = ("kick", "snare", "toms", "tom", "hihat", "hi hat", "hh", "ride", "crash", "cymbal", "overhead")
    if any(re.search(rf"\b{re.escape(tok)}\b", norm) for tok in kit_tokens):
        return "drum_kit"

    if any(tok in norm for tok in ("vocal", "acapella", "voice")):
        return "vocals"
    if "drum" in norm:
        return "drums"
    if "bass" in norm:
        return "bass"
    if "guitar" in norm or re.search(r"\bgtr\b", norm):
        return "guitar"
    if "piano" in norm or re.search(r"\bkeys\b", norm) or "keyboard" in norm:
        return "piano"
    return "other"


def _is_duplicate_stem_role(role: str, seen_roles: set[str]) -> bool:
    """Track seen stem roles within a pass and report duplicates (except multi-file drum kits)."""
    if role == "drum_kit":
        return False
    duplicate = role in seen_roles
    seen_roles.add(role)
    return duplicate


def _extract_audio_from_zip(
    zip_path: Path,
    extract_dir: Path,
    log_callback: Callable[[str], None] = print,
) -> List[str]:
    """Safely extract non-empty audio files from a ZIP archive using atomic writes."""
    extracted: List[str] = []
    extract_dir.mkdir(parents=True, exist_ok=True)
    log_callback(f"[RUN] Extracting ZIP archive: {zip_path.name}")
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            safe_member = sanitize_windows_filename(member.filename)
            if Path(safe_member).suffix.lower() not in AUDIO_EXTENSIONS:
                continue
            data = zf.read(member)
            if not data:
                log_callback(f"[INFO] Skipping 0-byte archive member: {safe_member}")
                continue
            out_member = extract_dir / safe_member
            atomic_write_bytes(out_member, data)
            extracted.append(str(out_member))
    return extracted


def stage_pass_stems(
    song_workspace_dir: os.PathLike[str] | str,
    unused_root_dir: os.PathLike[str] | str,
    pass_id: str,
    downloaded_files: Sequence[str],
    keep_keywords: Optional[Sequence[str]] = None,
    exclude_keywords: Optional[Sequence[str]] = None,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Stage target stems for a pass into ``song_workspace_dir`` and archive duplicates outside it.

    Args:
        song_workspace_dir: Active ``<Song>_Stems`` folder scanned by HMS Cleaner.
        unused_root_dir: Sibling folder for archived redundant stems and ZIPs.
        pass_id: Pass identifier prefix.
        downloaded_files: Paths of downloaded audio or ZIP files.
        keep_keywords: Optional keyword allowlist on lowercase basename.
        exclude_keywords: Optional keyword blocklist on lowercase basename.
        log_callback: Log sink callback.

    Returns:
        Dictionary ``{"kept": list[str], "archived": list[str], "isolated_drums": str | None}``.
    """
    exclude_list = list(exclude_keywords or [])
    keep_list = list(keep_keywords or [])
    kept: List[str] = []
    archived: List[str] = []
    isolated_drums: Optional[str] = None

    try:
        workspace = Path(song_workspace_dir)
        pass_unused = Path(unused_root_dir) / pass_id
        workspace.mkdir(parents=True, exist_ok=True)
        pass_unused.mkdir(parents=True, exist_ok=True)

        expanded_files: List[str] = []
        for item in downloaded_files:
            if not item:
                continue
            item_path = Path(item)
            if not item_path.is_file() or item_path.stat().st_size <= 0:
                continue
            if item_path.suffix.lower() == ".zip":
                expanded_files.extend(
                    _extract_audio_from_zip(item_path, pass_unused / "_zip_extract", log_callback)
                )
                shutil.move(str(item_path), str(pass_unused / item_path.name))
            else:
                expanded_files.append(str(item_path))

        for src_path in expanded_files:
            fname = os.path.basename(src_path)
            lower_name = fname.lower()
            matches_keep = (not keep_list) or any(k in lower_name for k in keep_list)
            matches_exclude = any(ex in lower_name for ex in exclude_list)

            if matches_keep and not matches_exclude:
                dest_name = f"{pass_id}_{fname}" if not fname.startswith(f"{pass_id}_") else fname
                dest_path = str(workspace / dest_name)
                shutil.move(src_path, dest_path)
                kept.append(dest_path)
                log_callback(f"[SUCCESS] [{pass_id}] Kept stem -> {dest_name}")
                if "drum" in lower_name and pass_id != "pass4_drumsep":
                    isolated_drums = dest_path
            else:
                arch_path = str(pass_unused / fname)
                shutil.move(src_path, arch_path)
                archived.append(arch_path)
                log_callback(f"[INFO] [{pass_id}] Archived duplicate stem -> {pass_id}/{fname}")

        return {"kept": kept, "archived": archived, "isolated_drums": isolated_drums}
    except Exception as exc:
        logger.exception("Failed staging stems for pass %s", pass_id)
        log_callback(f"[ERROR] Failed staging stems for {pass_id}: {exc}")
        return {"kept": kept, "archived": archived, "isolated_drums": isolated_drums}


def list_destination_wavs(folder_path: os.PathLike[str] | str) -> List[Dict[str, Any]]:
    """List destination WAV files with role and byte-size metadata deterministically.

    Args:
        folder_path: Target song stems folder.

    Returns:
        Case-insensitively sorted list of ``{"name", "full_path", "size", "role"}`` dicts.
    """
    folder = Path(os.fspath(folder_path)).resolve()
    if not folder.is_dir():
        return []
    entries: List[Dict[str, Any]] = []
    for entry in folder.iterdir():
        if entry.is_file() and entry.suffix.lower() == ".wav":
            size = entry.stat().st_size
            entries.append({
                "name": entry.name,
                "full_path": str(entry),
                "size": size,
                "role": classify_mvsep_stem_role(entry.name),
            })
    return sorted(entries, key=lambda item: item["name"].casefold())


def write_stem_metadata(
    source_file: Optional[os.PathLike[str] | str],
    destination_dir: os.PathLike[str] | str,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, str]:
    """Atomically preserve song mix settings and recipe metadata alongside extracted stems.

    Args:
        source_file: Original full-mix audio path (or None during hash recovery).
        destination_dir: Destination ``<Song>_Stems`` directory.
        log_callback: Log sink callback.

    Returns:
        Dictionary with paths ``{"settings_path", "recipe_path"}``.
    """
    destination = Path(destination_dir).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    source_path = Path(source_file).resolve() if source_file else None
    song_name = source_path.stem if source_path else destination.name.removesuffix("_Stems")
    if not song_name:
        song_name = "Recovered_Stems"

    settings_name = f"{song_name}_MIX_SETTINGS.json"
    settings_parent = source_path.parent if source_path else destination
    settings_candidates = list(settings_parent.glob("*_MIX_SETTINGS.json"))
    settings_source = next(
        (path for path in settings_candidates if path.name.casefold() == settings_name.casefold()),
        settings_candidates[0] if settings_candidates else None,
    )
    if settings_source and settings_source.is_file() and settings_source.stat().st_size > 0:
        settings_bytes = settings_source.read_bytes()
    else:
        settings_bytes = json.dumps({
            "song_name": song_name,
            "mix_style": "heavy",
            "vocal_gate_db": -33.0,
            "bus_weights": {"Vocals": 1.08, "Rhythm": 1.04, "Music": 0.90},
            "vst_overrides": {},
            "stem_overrides": {},
        }, indent=2).encode("utf-8")

    settings_path = atomic_write_bytes(destination / settings_name, settings_bytes)

    recipe_path = destination / f"{song_name}.hms_recipe.json"
    source_recipe = (
        source_path.parent / f"{song_name}.hms_recipe.json"
        if source_path else recipe_path
    )
    recipe: Dict[str, Any] = {}
    existing_recipe = recipe_path if recipe_path.is_file() else source_recipe
    if existing_recipe.is_file() and existing_recipe.stat().st_size > 0:
        with existing_recipe.open("r", encoding="utf-8") as recipe_file:
            loaded = json.load(recipe_file)
        if not isinstance(loaded, dict):
            raise ValueError(f"Invalid stem recipe object: {existing_recipe}")
        recipe = loaded

    recipe.setdefault("recipe_name", f"{song_name} HMS Stem Recipe")
    recipe.setdefault("mix_settings", {})
    recipe["stem_extraction"] = {
        "source_file": str(source_path) if source_path else "",
        "destination_dir": str(destination),
        "wav_files": [item["name"] for item in list_destination_wavs(destination)],
    }
    written_recipe = atomic_write_bytes(recipe_path, json.dumps(recipe, indent=2).encode("utf-8"))
    log_callback(f"[SUCCESS] Saved mix settings and recipe metadata in {destination}")
    return {"settings_path": str(settings_path), "recipe_path": str(written_recipe)}


# ==============================================================================
# UPLOAD PRE-COMPRESSION & ATOMIC DOWNLOAD ENGINE
# ==============================================================================
def _prepare_upload_audio(
    file_path: os.PathLike[str] | str,
    log_callback: Callable[[str], None] = print,
) -> Tuple[str, bool, str]:
    """Losslessly pre-compress large (>15 MB) WAV files to temp FLAC before upload."""
    path_str = str(file_path)
    size_mb = os.path.getsize(path_str) / (1024 * 1024)
    ext = os.path.splitext(path_str)[1].lower()
    if ext != ".wav" or size_mb <= 15.0:
        mime = "audio/flac" if ext == ".flac" else "audio/wav"
        return path_str, False, mime
    tmp_flac = ""
    try:
        import soundfile as sf
        log_callback(f"[RUN] Pre-compressing {os.path.basename(path_str)} ({size_mb:.1f} MB WAV -> lossless FLAC)...")
        data, sr = sf.read(path_str, dtype="float32", always_2d=True)
        fd, tmp_flac = tempfile.mkstemp(suffix=".flac", prefix="hms_mp_upload_")
        os.close(fd)
        sf.write(tmp_flac, data, sr, format="FLAC", subtype="PCM_16")
        if os.path.getsize(tmp_flac) <= 0:
            raise IOError("Pre-compressed FLAC is 0 bytes.")
        new_mb = os.path.getsize(tmp_flac) / (1024 * 1024)
        log_callback(f"[SUCCESS] Lossless upload ready: {size_mb:.1f} MB -> {new_mb:.1f} MB")
        return tmp_flac, True, "audio/flac"
    except Exception as ex:
        if tmp_flac and os.path.isfile(tmp_flac):
            try:
                os.remove(tmp_flac)
            except OSError:
                pass
        log_callback(f"[INFO] FLAC pre-compression skipped ({ex}); uploading original WAV.")
        return path_str, False, "audio/wav"


def _atomic_download_file_with_retries(
    url: str,
    dest_path: os.PathLike[str] | str,
    max_retries: int = 3,
    timeout: Tuple[int, int] = (15, 180),
    log_callback: Callable[[str], None] = print,
) -> str:
    """Stream a remote URL to ``<dest_path>.part``, verify bytes & fsync, and swap atomically."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part_path = Path(f"{dest}.part")
    last_err: Optional[Exception] = None

    for attempt in range(1, max(1, int(max_retries)) + 1):
        try:
            if part_path.is_file():
                try:
                    part_path.unlink()
                except OSError:
                    pass

            log_callback(f"[RUN] Downloading '{dest.name}' (attempt {attempt}/{max_retries})...")
            with requests.get(url, stream=True, timeout=timeout, allow_redirects=True) as resp:
                resp.raise_for_status()
                expected_len = resp.headers.get("Content-Length")
                expected_bytes = int(expected_len) if (expected_len and expected_len.isdigit()) else None

                bytes_written = 0
                with part_path.open("wb") as out_f:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if chunk:
                            out_f.write(chunk)
                            bytes_written += len(chunk)
                    out_f.flush()
                    os.fsync(out_f.fileno())

            if bytes_written <= 0:
                raise IOError("Downloaded 0 bytes from server.")
            if expected_bytes is not None and bytes_written < expected_bytes:
                raise IOError(f"Truncated download: got {bytes_written} of {expected_bytes} expected bytes.")

            os.replace(part_path, dest)
            log_callback(f"[SUCCESS] Saved '{dest.name}' ({bytes_written / (1024 * 1024):.2f} MB)")
            return str(dest)
        except Exception as ex:
            last_err = ex
            logger.warning("Download attempt %d/%d failed for %s: %s", attempt, max_retries, dest.name, ex)
            log_callback(f"[ERROR] Download attempt {attempt}/{max_retries} failed for '{dest.name}': {ex}")
            if part_path.is_file():
                try:
                    part_path.unlink()
                except OSError:
                    pass
            if attempt < max_retries:
                backoff = min(2 ** attempt, 8)
                log_callback(f"[INFO] Retrying in {backoff}s...")
                time.sleep(backoff)

    raise RuntimeError(f"Failed downloading '{url}' after {max_retries} attempt(s): {last_err}")


def download_mvsep_job_stems(
    job_hash: str,
    song_workspace_dir: os.PathLike[str] | str,
    unused_root_dir: os.PathLike[str] | str,
    pass_id: str = "manual_recover",
    keep_stems: Optional[Sequence[str]] = None,
    temp_feed_drums_only: bool = False,
    api_get_url: str = MVSEP_API_GET_URL,
    max_retries: int = 3,
    request_timeout: Tuple[int, int] = (15, 180),
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Fetch finished MVSep job links, download atomically with retries, and stage kept stems.

    Args:
        job_hash: MVSep job hash from ``/api/separation/create``.
        song_workspace_dir: Active ``<Song>_Stems`` folder.
        unused_root_dir: Sibling folder for unselected/duplicate stems and archives.
        pass_id: Prefix and archive subfolder for this pass.
        keep_stems: Canonical roles to keep; ``None`` keeps all non-duplicate stems.
        temp_feed_drums_only: Record archived drums path for follow-up DrumSep pass.
        api_get_url: Overrideable status endpoint (for tests).
        max_retries: Max retry attempts for metadata & file downloads.
        request_timeout: ``(connect, read)`` timeout seconds.
        log_callback: Log sink callback.

    Returns:
        Dictionary ``{"ok", "status", "kept", "archived", "isolated_drums", "error"}``.
    """
    result: Dict[str, Any] = {
        "ok": False,
        "status": "error",
        "kept": [],
        "archived": [],
        "isolated_drums": None,
        "error": "",
    }

    try:
        clean_hash = str(job_hash or "").strip()
        if not clean_hash:
            result["error"] = "Missing MVSep job_hash."
            log_callback(f"[ERROR] {result['error']}")
            return result

        meta_json: Optional[Dict[str, Any]] = None
        last_meta_err: Optional[Exception] = None
        for attempt in range(1, max(1, int(max_retries)) + 1):
            try:
                resp = requests.get(api_get_url, params={"hash": clean_hash}, timeout=request_timeout)
                resp.raise_for_status()
                meta_json = resp.json()
                break
            except Exception as ex:
                last_meta_err = ex
                log_callback(f"[ERROR] Metadata fetch attempt {attempt}/{max_retries} failed: {ex}")
                if attempt < max_retries:
                    time.sleep(min(2 ** attempt, 6))

        if meta_json is None:
            result["error"] = f"Could not query MVSep job '{clean_hash}': {last_meta_err}"
            log_callback(f"[ERROR] {result['error']}")
            return result

        job_status = str(meta_json.get("status") or "unknown").lower()
        data_block = meta_json.get("data") if isinstance(meta_json.get("data"), dict) else {}
        result["status"] = job_status

        if job_status != "done":
            msg = data_block.get("message") or f"MVSep job '{clean_hash}' is not done yet (status={job_status})."
            result["error"] = str(msg)
            level = "[INFO]" if job_status in ("waiting", "processing", "distributing", "merging") else "[ERROR]"
            log_callback(f"{level} {msg}")
            return result

        download_specs: List[Tuple[str, str]] = []
        raw_files = data_block.get("files") or meta_json.get("files") or []
        if isinstance(raw_files, list) and raw_files:
            for idx, entry in enumerate(raw_files, start=1):
                if not isinstance(entry, dict):
                    continue
                url = entry.get("url") or entry.get("link") or entry.get("download_url")
                if not url:
                    continue
                raw_name = (
                    entry.get("download")
                    or entry.get("name")
                    or unquote(urlparse(str(url)).path.rsplit("/", 1)[-1])
                    or f"stem_{idx}.wav"
                )
                download_specs.append((str(url), sanitize_windows_filename(raw_name, f"stem_{idx}.wav")))
        elif data_block.get("link"):
            z_url = str(data_block["link"])
            z_name = sanitize_windows_filename(
                unquote(urlparse(z_url).path.rsplit("/", 1)[-1]) or "stems.zip",
                "stems.zip",
            )
            download_specs.append((z_url, z_name))

        if not download_specs:
            result["error"] = f"MVSep reported status='done' for '{clean_hash}', but returned 0 downloadable file links."
            log_callback(f"[ERROR] {result['error']}")
            return result

        workspace = Path(song_workspace_dir)
        pass_unused = Path(unused_root_dir) / pass_id
        tmp_dl_dir = pass_unused / "_dl_staging"
        workspace.mkdir(parents=True, exist_ok=True)
        tmp_dl_dir.mkdir(parents=True, exist_ok=True)

        downloaded_paths: List[str] = []
        for url, safe_name in download_specs:
            saved = _atomic_download_file_with_retries(
                url=url,
                dest_path=tmp_dl_dir / safe_name,
                max_retries=max_retries,
                timeout=request_timeout,
                log_callback=log_callback,
            )
            downloaded_paths.append(saved)

        expanded_audio_files: List[str] = []
        for fpath_str in downloaded_paths:
            fpath = Path(fpath_str)
            if fpath.suffix.lower() == ".zip":
                expanded_audio_files.extend(
                    _extract_audio_from_zip(fpath, pass_unused / "_zip_extracted", log_callback)
                )
                shutil.move(str(fpath), str(pass_unused / fpath.name))
            else:
                expanded_audio_files.append(str(fpath))

        staged = _stage_classified_stems(
            expanded_audio_files=expanded_audio_files,
            workspace=workspace,
            pass_unused=pass_unused,
            pass_id=pass_id,
            keep_stems=keep_stems,
            temp_feed_drums_only=temp_feed_drums_only,
            log_callback=log_callback,
        )
        result["kept"] = staged["kept"]
        result["archived"] = staged["archived"]
        result["isolated_drums"] = staged["isolated_drums"]

        shutil.rmtree(tmp_dl_dir, ignore_errors=True)
        result["ok"] = True
        log_callback(
            f"[SUCCESS] Staged kept={len(result['kept'])} stem(s), "
            f"archived={len(result['archived'])} stem(s) -> {workspace}"
        )
        return result
    except Exception as ex:
        logger.exception("download_mvsep_job_stems failed for job %s", job_hash)
        result["error"] = str(ex)
        log_callback(f"[ERROR] Failed downloading MVSep job '{job_hash}': {ex}")
        return result


def _stage_classified_stems(
    *,
    expanded_audio_files: Sequence[str],
    workspace: Path,
    pass_unused: Path,
    pass_id: str,
    keep_stems: Optional[Sequence[str]],
    temp_feed_drums_only: bool = False,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Classify, deduplicate, keep, or quarantine audio stems into ``workspace``."""
    workspace.mkdir(parents=True, exist_ok=True)
    pass_unused.mkdir(parents=True, exist_ok=True)
    keep_set = {str(s).strip().lower() for s in keep_stems} if keep_stems is not None else None
    kept_roles: set[str] = set()
    kept: List[str] = []
    archived: List[str] = []
    isolated_drums: Optional[str] = None

    for src_audio in expanded_audio_files:
        src_path = Path(src_audio)
        if not src_path.is_file() or src_path.stat().st_size <= 0:
            continue
        fname = sanitize_windows_filename(src_path.name)
        role = classify_mvsep_stem_role(fname)
        should_keep = (keep_set is None) or (role in keep_set)
        duplicate_role = should_keep and _is_duplicate_stem_role(role, kept_roles)

        if should_keep and not duplicate_role:
            dest_name = f"{pass_id}_{fname}" if not fname.startswith(f"{pass_id}_") else fname
            dest_path = str(workspace / dest_name)
            shutil.move(str(src_path), dest_path)
            kept.append(dest_path)
            log_callback(f"[SUCCESS] [{role.upper():<12}] KEPT     -> {dest_name}")
            if role == "drums" and pass_id != "pass4_drumsep":
                isolated_drums = dest_path
        else:
            arch_path = str(pass_unused / fname)
            shutil.move(str(src_path), arch_path)
            archived.append(arch_path)
            quarantine_note = " DUPLICATE" if duplicate_role else ""
            log_callback(f"[INFO]    [{role.upper():<12}] ARCHIVED{quarantine_note} -> {pass_id}/{fname}")
            if role == "drums" and (temp_feed_drums_only or isolated_drums is None):
                isolated_drums = arch_path

    return {"kept": kept, "archived": archived, "isolated_drums": isolated_drums}


# ==============================================================================
# SEPARATION PROVIDER INTERFACE (EXTENSIBLE FOR PHASE 4C OFFLINE BACKEND)
# ==============================================================================
class SeparationProvider:
    """Abstract provider interface for executing a single separation pass."""

    provider_id: str = "base"

    def is_available(self) -> Tuple[bool, str]:
        """Return ``(available, detail)`` describing runtime readiness."""
        return False, "Abstract provider."

    def execute_pass(
        self,
        *,
        api_token: str,
        audio_path: str,
        pass_spec: Dict[str, Any],
        output_format: int,
        workspace_dir: str,
        unused_root_dir: str,
        cancel_event: threading.Event,
        log_callback: Callable[[str], None] = print,
        on_job_hash: Optional[Callable[[str, str], None]] = None,
    ) -> Dict[str, Any]:
        """Execute a single pass and stage resulting stems into ``workspace_dir``."""
        raise NotImplementedError


class MVSepCloudProvider(SeparationProvider):
    """Default MVSep cloud separation provider with Free-Tier safe sequential execution."""

    provider_id: str = "mvsep_cloud"

    def __init__(
        self,
        api_create_url: str = API_CREATE_URL,
        api_get_url: str = API_GET_URL,
        poll_interval: int = POLL_INTERVAL_SECONDS,
        max_poll_seconds: int = MAX_POLL_SECONDS,
    ) -> None:
        self.api_create_url = api_create_url
        self.api_get_url = api_get_url
        self.poll_interval = poll_interval
        self.max_poll_seconds = max_poll_seconds

    def is_available(self) -> Tuple[bool, str]:
        """Check whether MVSep cloud client dependencies are available."""
        return True, "MVSep Cloud API provider ready."

    def _submit_job(
        self,
        api_token: str,
        audio_path: str,
        pass_spec: Dict[str, Any],
        output_format: int,
        log_callback: Callable[[str], None],
    ) -> str:
        """Pre-compress if needed and submit a separation job to MVSep."""
        upload_path, is_temp, mime = _prepare_upload_audio(audio_path, log_callback)
        try:
            form_data: Dict[str, str] = {
                "api_token": api_token,
                "sep_type": str(pass_spec["sep_type"]),
                "output_format": str(output_format),
            }
            if pass_spec.get("add_opt1") not in (None, ""):
                form_data["add_opt1"] = str(pass_spec["add_opt1"])
            if pass_spec.get("add_opt2") not in (None, ""):
                form_data["add_opt2"] = str(pass_spec["add_opt2"])

            base = os.path.splitext(os.path.basename(audio_path))[0]
            ext = os.path.splitext(upload_path)[1].lower()
            with open(upload_path, "rb") as fh:
                resp = requests.post(
                    self.api_create_url,
                    data=form_data,
                    files={"audiofile": (f"{base}{ext}", fh, mime)},
                    timeout=UPLOAD_SOCKET_TIMEOUT,
                )
            if resp.status_code != 200:
                raise RuntimeError(f"MVSep create HTTP {resp.status_code}: {resp.text[:300]}")
            rj = resp.json()
            if not rj.get("success"):
                raise RuntimeError(rj.get("data", {}).get("message", "MVSep rejected separation job."))
            return str(rj["data"]["hash"])
        finally:
            if is_temp and os.path.isfile(upload_path):
                try:
                    os.remove(upload_path)
                except OSError:
                    pass

    def _poll_until_done(
        self,
        job_hash: str,
        cancel_event: threading.Event,
        log_callback: Callable[[str], None],
    ) -> bool:
        """Poll MVSep status until ``done`` or cancelled; raises on failure/timeout."""
        poll_started = time.monotonic()
        while not cancel_event.is_set():
            if time.monotonic() - poll_started > self.max_poll_seconds:
                raise TimeoutError(f"MVSep job {job_hash} exceeded the {self.max_poll_seconds}-second polling limit.")
            if cancel_event.wait(self.poll_interval):
                return False
            try:
                poll = requests.get(self.api_get_url, params={"hash": job_hash}, timeout=REQUEST_TIMEOUT)
                if poll.status_code != 200:
                    log_callback(f"[INFO] Poll HTTP {poll.status_code}; retrying...")
                    continue
                pj = poll.json()
            except Exception as pex:
                log_callback(f"[INFO] Transient poll error ({pex}); retrying...")
                continue

            status = str(pj.get("status") or "unknown").lower()
            dblock = pj.get("data") if isinstance(pj.get("data"), dict) else {}
            if status == "waiting":
                log_callback(
                    f"[INFO] Queue WAITING (order={dblock.get('current_order', '?')}, "
                    f"ahead={dblock.get('queue_count', '?')} | hash={job_hash})"
                )
            elif status in ("processing", "distributing", "merging"):
                log_callback(f"[INFO] GPU Status: {status.upper()} (hash={job_hash})...")
            elif status == "done":
                return True
            elif status in ("failed", "not_found"):
                raise RuntimeError(dblock.get("message", f"MVSep job failed (status={status})"))
        return False

    def execute_pass(
        self,
        *,
        api_token: str,
        audio_path: str,
        pass_spec: Dict[str, Any],
        output_format: int,
        workspace_dir: str,
        unused_root_dir: str,
        cancel_event: threading.Event,
        log_callback: Callable[[str], None] = print,
        on_job_hash: Optional[Callable[[str, str], None]] = None,
    ) -> Dict[str, Any]:
        """Submit, poll, and atomically download/stage a single MVSep cloud pass."""
        pid = str(pass_spec["pass_id"])
        job_hash = self._submit_job(api_token, audio_path, pass_spec, output_format, log_callback)
        if on_job_hash:
            on_job_hash(pid, job_hash)
        log_callback(f"[SUCCESS] Job accepted! Hash={job_hash} (saveable for instant recovery). Polling every {self.poll_interval}s...")

        if not self._poll_until_done(job_hash, cancel_event, log_callback):
            return {"ok": False, "status": "cancelled", "kept": [], "archived": [], "isolated_drums": None, "job_hash": job_hash}

        dl_res = download_mvsep_job_stems(
            job_hash=job_hash,
            song_workspace_dir=workspace_dir,
            unused_root_dir=unused_root_dir,
            pass_id=pid,
            keep_stems=pass_spec.get("keep_stems"),
            temp_feed_drums_only=bool(pass_spec.get("temp_feed_drums_only", False)),
            api_get_url=self.api_get_url,
            max_retries=3,
            log_callback=log_callback,
        )
        dl_res["job_hash"] = job_hash
        return dl_res


LOCAL_AUDIO_SEPARATOR_MODELS: Dict[int, str] = {
    40: "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
    63: "htdemucs_6s.yaml",
    20: "htdemucs_ft.yaml",
    37: "MDX23C-DrumSep-aufr33-jarredou.ckpt",
    49: "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt",
}

LOCAL_FORMAT_NAMES: Dict[int, str] = {
    0: "MP3",
    1: "WAV",
    2: "FLAC",
}


class LocalAudioSeparatorProvider(SeparationProvider):
    """Optional offline stem separation provider powered by ``python-audio-separator``.

    Uses lazy imports so core HMS Studio Suite runs with zero hard dependency on
    PyTorch/ONNX/audio-separator unless the user opts into local offline mode.
    """

    provider_id: str = "local_audio_separator"

    def __init__(
        self,
        model_dir: Optional[os.PathLike[str] | str] = None,
        model_map: Optional[Dict[int, str]] = None,
        separator_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        local_appdata = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        default_cache = Path(local_appdata) / "HMS Studio Suite" / "audio_separator_models"
        self.model_dir = Path(model_dir) if model_dir else default_cache
        self.model_map = dict(LOCAL_AUDIO_SEPARATOR_MODELS)
        if model_map:
            self.model_map.update(model_map)
        self._separator_factory = separator_factory

    def is_available(self) -> Tuple[bool, str]:
        """Return whether the optional ``audio_separator`` package (or injected factory) is ready."""
        if self._separator_factory is not None:
            return True, "Local audio-separator provider ready (injected factory)."
        if importlib.util.find_spec("audio_separator") is not None:
            return True, f"Local offline audio-separator ready (models: {self.model_dir})."
        return (
            False,
            "Optional local backend 'audio-separator' is not installed. "
            "Install with: pip install \"audio-separator[cpu]\" (or \"audio-separator[gpu]\").",
        )

    def _resolve_model_filename(self, sep_type: int) -> str:
        return self.model_map.get(int(sep_type), self.model_map[63])

    def execute_pass(
        self,
        *,
        api_token: str,
        audio_path: str,
        pass_spec: Dict[str, Any],
        output_format: int,
        workspace_dir: str,
        unused_root_dir: str,
        cancel_event: threading.Event,
        log_callback: Callable[[str], None] = print,
        on_job_hash: Optional[Callable[[str, str], None]] = None,
    ) -> Dict[str, Any]:
        """Run one offline pass via ``audio_separator.separator.Separator`` and stage kept stems."""
        available, detail = self.is_available()
        if not available:
            return {"ok": False, "status": "unavailable", "kept": [], "archived": [], "isolated_drums": None, "error": detail}
        if cancel_event.is_set():
            return {"ok": False, "status": "cancelled", "kept": [], "archived": [], "isolated_drums": None, "error": "Cancelled."}

        pid = str(pass_spec["pass_id"])
        sep_type = int(pass_spec.get("sep_type", 63))
        model_name = self._resolve_model_filename(sep_type)
        fmt_name = LOCAL_FORMAT_NAMES.get(int(output_format), "WAV")
        workspace = Path(workspace_dir)
        pass_unused = Path(unused_root_dir) / pid
        local_staging = pass_unused / "_local_staging"
        local_staging.mkdir(parents=True, exist_ok=True)

        try:
            if self._separator_factory is not None:
                separator = self._separator_factory(
                    output_dir=str(local_staging),
                    output_format=fmt_name,
                    model_file_dir=str(self.model_dir),
                )
            else:
                self.model_dir.mkdir(parents=True, exist_ok=True)
                from audio_separator.separator import Separator
                separator = Separator(
                    output_dir=str(local_staging),
                    output_format=fmt_name,
                    model_file_dir=str(self.model_dir),
                )

            log_callback(f"[RUN] [LOCAL] Loading model '{model_name}' (format={fmt_name})...")
            separator.load_model(model_filename=model_name)
            if cancel_event.is_set():
                return {"ok": False, "status": "cancelled", "kept": [], "archived": [], "isolated_drums": None}

            log_callback(f"[RUN] [LOCAL] Separating '{os.path.basename(audio_path)}' offline...")
            raw_outputs = separator.separate(audio_path) or []

            resolved_outputs: List[str] = []
            for item in raw_outputs:
                p = Path(item)
                if not p.is_absolute():
                    p = local_staging / p
                if p.is_file() and p.stat().st_size > 0:
                    resolved_outputs.append(str(p))

            if not resolved_outputs:
                raise RuntimeError(f"Local separator produced 0 non-empty audio files for model '{model_name}'.")

            staged = _stage_classified_stems(
                expanded_audio_files=resolved_outputs,
                workspace=workspace,
                pass_unused=pass_unused,
                pass_id=pid,
                keep_stems=pass_spec.get("keep_stems"),
                temp_feed_drums_only=bool(pass_spec.get("temp_feed_drums_only", False)),
                log_callback=log_callback,
            )
            shutil.rmtree(local_staging, ignore_errors=True)
            log_callback(
                f"[SUCCESS] [LOCAL] Staged kept={len(staged['kept'])} stem(s), "
                f"archived={len(staged['archived'])} stem(s) -> {workspace}"
            )
            return {
                "ok": True,
                "status": "done",
                "kept": staged["kept"],
                "archived": staged["archived"],
                "isolated_drums": staged["isolated_drums"],
                "job_hash": f"local:{model_name}",
                "provider_used": self.provider_id,
            }
        except Exception as exc:
            logger.exception("LocalAudioSeparatorProvider failed on pass %s", pid)
            shutil.rmtree(local_staging, ignore_errors=True)
            return {
                "ok": False,
                "status": "error",
                "kept": [],
                "archived": [],
                "isolated_drums": None,
                "error": str(exc),
            }


class AutoFallbackSeparationProvider(SeparationProvider):
    """Cloud-first provider that falls back to ``LocalAudioSeparatorProvider`` when available."""

    provider_id: str = "auto_fallback"

    def __init__(
        self,
        cloud_provider: Optional[SeparationProvider] = None,
        local_provider: Optional[SeparationProvider] = None,
    ) -> None:
        self.cloud_provider: SeparationProvider = cloud_provider or MVSepCloudProvider()
        self.local_provider: SeparationProvider = local_provider or LocalAudioSeparatorProvider()

    def is_available(self) -> Tuple[bool, str]:
        local_ok, _ = self.local_provider.is_available()
        return True, (
            "Auto Fallback ready (MVSep Cloud + Local offline fallback installed)."
            if local_ok
            else "Auto Fallback ready (MVSep Cloud active; local offline audio-separator not installed)."
        )

    def execute_pass(
        self,
        *,
        api_token: str,
        audio_path: str,
        pass_spec: Dict[str, Any],
        output_format: int,
        workspace_dir: str,
        unused_root_dir: str,
        cancel_event: threading.Event,
        log_callback: Callable[[str], None] = print,
        on_job_hash: Optional[Callable[[str, str], None]] = None,
    ) -> Dict[str, Any]:
        local_ok, local_detail = self.local_provider.is_available()
        if str(api_token or "").strip():
            try:
                cloud_res = self.cloud_provider.execute_pass(
                    api_token=api_token,
                    audio_path=audio_path,
                    pass_spec=pass_spec,
                    output_format=output_format,
                    workspace_dir=workspace_dir,
                    unused_root_dir=unused_root_dir,
                    cancel_event=cancel_event,
                    log_callback=log_callback,
                    on_job_hash=on_job_hash,
                )
                if cloud_res.get("ok") or cloud_res.get("status") == "cancelled":
                    return cloud_res
                cloud_err = cloud_res.get("error", "MVSep Cloud pass failed.")
            except Exception as exc:
                cloud_err = str(exc)

            if not local_ok:
                return {
                    "ok": False,
                    "status": "error",
                    "kept": [],
                    "archived": [],
                    "isolated_drums": None,
                    "error": f"MVSep Cloud failed ({cloud_err}) and local fallback unavailable ({local_detail}).",
                }
            log_callback(f"[INFO] MVSep Cloud failed ({cloud_err}); falling back to local offline audio-separator...")
        elif not local_ok:
            return {
                "ok": False,
                "status": "error",
                "kept": [],
                "archived": [],
                "isolated_drums": None,
                "error": f"Missing MVSep API token and local fallback unavailable ({local_detail}).",
            }
        else:
            log_callback("[INFO] No MVSep API token provided; routing pass directly to local offline audio-separator...")

        return self.local_provider.execute_pass(
            api_token="",
            audio_path=audio_path,
            pass_spec=pass_spec,
            output_format=output_format,
            workspace_dir=workspace_dir,
            unused_root_dir=unused_root_dir,
            cancel_event=cancel_event,
            log_callback=log_callback,
            on_job_hash=on_job_hash,
        )


def resolve_separation_provider(engine_mode: str = "mvsep_cloud") -> SeparationProvider:
    """Resolve an engine mode string into its corresponding ``SeparationProvider``."""
    mode = str(engine_mode or "mvsep_cloud").strip().lower()
    if mode in ("local_offline", "local", "local_audio_separator", "offline"):
        return LocalAudioSeparatorProvider()
    if mode in ("auto_fallback", "auto"):
        return AutoFallbackSeparationProvider()
    return MVSepCloudProvider()


def get_available_separation_providers(
    config_path: Optional[os.PathLike[str] | str] = None,
) -> Dict[str, Any]:
    """Return runtime availability metadata for cloud, local offline, auto-fallback, and Colab bridge providers."""
    cloud = MVSepCloudProvider()
    local = LocalAudioSeparatorProvider()
    auto = AutoFallbackSeparationProvider(cloud_provider=cloud, local_provider=local)
    cloud_ok, cloud_msg = cloud.is_available()
    local_ok, local_msg = local.is_available()
    auto_ok, auto_msg = auto.is_available()
    colab_cfg = load_colab_bridge_config(config_path=config_path)
    colab_root = str(colab_cfg.get("bridge_root") or COLAB_BRIDGE_DEFAULT_DIR)
    colab_exists = bool(colab_cfg.get("bridge_root_exists", False))
    colab_detail = (
        f"Google Drive watch folder ready: {colab_root}"
        if colab_exists
        else f"Watch folder not detected yet ({colab_root}); configure or mount Google Drive for Desktop."
    )
    return {
        "mvsep_cloud": {"available": cloud_ok, "detail": cloud_msg, "requires_token": True},
        "local_offline": {"available": local_ok, "detail": local_msg, "requires_token": False},
        "auto_fallback": {"available": auto_ok, "detail": auto_msg, "requires_token": not local_ok},
        "colab_drive_bridge": {
            "available": colab_exists,
            "detail": colab_detail,
            "requires_token": False,
            "bridge_root": colab_root,
            "notebook_url": colab_cfg.get("notebook_url", COLAB_NOTEBOOK_DEFAULT_URL),
        },
    }


# ==============================================================================
# TRACK 5A: HMS_AUDIO COLAB DRIVE BRIDGE (GOOGLE DRIVE WATCH FOLDER)
# ==============================================================================
def is_path_inside_dir(
    candidate: os.PathLike[str] | str,
    parent: os.PathLike[str] | str,
) -> bool:
    """Return ``True`` if ``candidate`` equals or is nested inside ``parent``."""
    try:
        cand_norm = os.path.normcase(os.path.abspath(os.fspath(candidate)))
        parent_norm = os.path.normcase(os.path.abspath(os.fspath(parent)))
        return os.path.commonpath([cand_norm, parent_norm]) == parent_norm
    except ValueError:
        # Different Windows drive letters (e.g. C:\ vs G:\)
        return False


def validate_local_handoff_destination(
    local_dest_dir: os.PathLike[str] | str,
    bridge_root: Optional[os.PathLike[str] | str] = None,
) -> Tuple[bool, str]:
    """Ensure local stem destination is writable and never inside Google Drive or Program Files.

    Args:
        local_dest_dir: Proposed local destination directory for copied stems.
        bridge_root: Optional Google Drive bridge root to forbid as a DSP target.

    Returns:
        Tuple ``(ok, normalized_path_or_error_message)``.
    """
    raw = str(local_dest_dir or "").strip()
    if not raw:
        return False, "Local destination directory is required (never run DSP inside Google Drive)."
    norm_dest = os.path.normpath(os.path.abspath(raw))
    if bridge_root and str(bridge_root).strip():
        if is_path_inside_dir(norm_dest, str(bridge_root).strip()):
            return (
                False,
                f"Refusing to stage/run local stems inside Google Drive bridge root: {norm_dest}. "
                "Choose a local folder on C:\\ instead.",
            )
    low_dest = norm_dest.lower()
    if "\\my drive\\" in low_dest or low_dest.endswith("\\my drive") or low_dest.startswith("g:\\my drive"):
        return (
            False,
            f"Refusing to run local stem handoff/DSP inside Google Drive ({norm_dest}). "
            "Choose a local folder on C:\\ instead.",
        )
    for pf_env in ("ProgramFiles", "ProgramFiles(x86)"):
        pf_val = os.environ.get(pf_env, "").strip()
        if pf_val and is_path_inside_dir(norm_dest, pf_val):
            return False, f"Refusing to write local stems into read-only Program Files: {norm_dest}"
    return True, norm_dest


def load_colab_bridge_config(
    config_path: Optional[os.PathLike[str] | str] = None,
) -> Dict[str, Any]:
    """Load Colab Drive Bridge settings from ``~/.mvsep_hms_config.json`` with safe defaults.

    Args:
        config_path: Optional config JSON path override for isolated tests.

    Returns:
        Dictionary containing ``bridge_root``, ``notebook_url``, ``split_mode``,
        ``sample_rate``, ``open_notebook_on_split``, ``bridge_root_exists``,
        ``split_modes``, ``sample_rates``, and ``config_path``.
    """
    cfg_file = Path(config_path) if config_path else (Path.home() / ".mvsep_hms_config.json")
    stored: Dict[str, Any] = {}
    try:
        with _COLAB_CONFIG_LOCK:
            if cfg_file.is_file() and cfg_file.stat().st_size > 0:
                parsed = json.loads(cfg_file.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    stored = parsed
    except Exception:
        logger.exception("Failed reading Colab bridge config from %s", cfg_file)

    bridge_root = str(stored.get("colab_bridge_root") or COLAB_BRIDGE_DEFAULT_DIR).strip() or COLAB_BRIDGE_DEFAULT_DIR
    notebook_url = str(stored.get("colab_notebook_url") or COLAB_NOTEBOOK_DEFAULT_URL).strip() or COLAB_NOTEBOOK_DEFAULT_URL
    split_mode = str(stored.get("colab_split_mode") or COLAB_DEFAULT_SPLIT_MODE).strip()
    if split_mode not in COLAB_SPLIT_MODES:
        split_mode = COLAB_DEFAULT_SPLIT_MODE
    try:
        sample_rate = int(stored.get("colab_sample_rate", 44100))
    except (TypeError, ValueError):
        sample_rate = 44100
    if sample_rate not in COLAB_ALLOWED_SAMPLE_RATES:
        sample_rate = 44100
    try:
        bit_depth = int(stored.get("colab_bit_depth", COLAB_DEFAULT_BIT_DEPTH))
    except (TypeError, ValueError):
        bit_depth = COLAB_DEFAULT_BIT_DEPTH
    if bit_depth not in COLAB_ALLOWED_BIT_DEPTHS:
        bit_depth = COLAB_DEFAULT_BIT_DEPTH
    open_on_split = bool(stored.get("colab_open_notebook_on_split", True))

    return {
        "bridge_root": os.path.normpath(bridge_root),
        "notebook_url": notebook_url,
        "split_mode": split_mode,
        "sample_rate": sample_rate,
        "bit_depth": bit_depth,
        "open_notebook_on_split": open_on_split,
        "bridge_root_exists": os.path.isdir(bridge_root),
        "split_modes": list(COLAB_SPLIT_MODES),
        "sample_rates": list(COLAB_ALLOWED_SAMPLE_RATES),
        "bit_depths": list(COLAB_ALLOWED_BIT_DEPTHS),
        "config_path": str(cfg_file),
    }


def save_colab_bridge_config(
    bridge_root: Optional[str] = None,
    notebook_url: Optional[str] = None,
    split_mode: Optional[str] = None,
    sample_rate: Optional[int] = None,
    bit_depth: Optional[int] = None,
    open_notebook_on_split: Optional[bool] = None,
    config_path: Optional[os.PathLike[str] | str] = None,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Atomically merge and persist Colab Drive Bridge settings into ``~/.mvsep_hms_config.json``.

    Preserves all existing API keys and unrelated settings in the config file.

    Args:
        bridge_root: Google Drive watch folder path (e.g. ``G:\\My Drive\\HMS_Audio``).
        notebook_url: Optional Colab notebook URL for cold-start browser launch.
        split_mode: One of ``COLAB_SPLIT_MODES``.
        sample_rate: Output sample rate (``44100`` or ``48000``).
        open_notebook_on_split: Whether to launch the Colab notebook when staging a job.
        config_path: Optional config JSON path override for isolated tests.
        log_callback: Log sink receiving ``[INFO]``/``[SUCCESS]``/``[ERROR]`` lines.

    Returns:
        Dictionary with ``status == "ok"`` and the persisted config fields, or
        ``status == "error"`` with a traceback/message.
    """
    cfg_file = Path(config_path) if config_path else (Path.home() / ".mvsep_hms_config.json")
    try:
        if split_mode is not None:
            clean_mode = str(split_mode).strip()
            if clean_mode not in COLAB_SPLIT_MODES:
                return {
                    "status": "error",
                    "message": f"Unsupported Colab split_mode: {clean_mode!r}. Allowed: {list(COLAB_SPLIT_MODES)}",
                }
        if sample_rate is not None:
            sr_int = int(sample_rate)
            if sr_int not in COLAB_ALLOWED_SAMPLE_RATES:
                return {
                    "status": "error",
                    "message": f"Unsupported Colab sample_rate: {sr_int}. Allowed: {list(COLAB_ALLOWED_SAMPLE_RATES)}",
                }
        if bit_depth is not None:
            bd_int = int(bit_depth)
            if bd_int not in COLAB_ALLOWED_BIT_DEPTHS:
                return {
                    "status": "error",
                    "message": f"Unsupported Colab bit_depth: {bd_int}. Allowed: {list(COLAB_ALLOWED_BIT_DEPTHS)}",
                }
        if notebook_url is not None:
            clean_url = str(notebook_url).strip()
            if clean_url and not (clean_url.startswith("https://") or clean_url.startswith("http://")):
                return {
                    "status": "error",
                    "message": f"Colab notebook URL must start with http:// or https:// (got: {clean_url!r})",
                }

        with _COLAB_CONFIG_LOCK:
            existing: Dict[str, Any] = {}
            if cfg_file.is_file() and cfg_file.stat().st_size > 0:
                parsed = json.loads(cfg_file.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    existing = parsed

            if bridge_root is not None and str(bridge_root).strip():
                existing["colab_bridge_root"] = os.path.normpath(str(bridge_root).strip())
            if notebook_url is not None and str(notebook_url).strip():
                existing["colab_notebook_url"] = str(notebook_url).strip()
            if split_mode is not None:
                existing["colab_split_mode"] = str(split_mode).strip()
            if sample_rate is not None:
                existing["colab_sample_rate"] = int(sample_rate)
            if bit_depth is not None:
                existing["colab_bit_depth"] = int(bit_depth)
            if open_notebook_on_split is not None:
                existing["colab_open_notebook_on_split"] = bool(open_notebook_on_split)

            payload_bytes = json.dumps(existing, indent=2).encode("utf-8")
            atomic_write_bytes(cfg_file, payload_bytes)

        updated = load_colab_bridge_config(config_path=cfg_file)
        log_callback(f"[SUCCESS] Saved Colab Drive Bridge config -> {cfg_file} (root={updated['bridge_root']})")
        return {"status": "ok", **updated}
    except Exception:
        err = traceback.format_exc()
        logger.exception("save_colab_bridge_config failed for %s", cfg_file)
        log_callback(f"[ERROR] Failed saving Colab Drive Bridge config:\n{err}")
        return {"status": "error", "message": err}


def ensure_colab_bridge_folders(bridge_root: os.PathLike[str] | str) -> Dict[str, Path]:
    """Ensure ``Inbox/``, ``Stems/``, and ``Done/`` subdirectories exist inside ``bridge_root``.

    Args:
        bridge_root: Root directory for the Google Drive ``HMS_Audio`` bridge.

    Returns:
        Dictionary mapping ``"root"``, ``"inbox"``, ``"stems"``, and ``"done"`` to ``Path`` objects.

    Raises:
        ValueError: If ``bridge_root`` is empty.
    """
    raw = str(bridge_root or "").strip()
    if not raw:
        raise ValueError("Colab Drive Bridge root folder is empty.")
    root = Path(os.path.normpath(raw))
    inbox = root / "Inbox"
    stems = root / "Stems"
    done = root / "Done"
    for folder in (root, inbox, stems, done):
        folder.mkdir(parents=True, exist_ok=True)
    return {"root": root, "inbox": inbox, "stems": stems, "done": done}


def stage_colab_bridge_job(
    source_audio_path: os.PathLike[str] | str,
    bridge_root: os.PathLike[str] | str,
    split_mode: str = COLAB_DEFAULT_SPLIT_MODE,
    sample_rate: int = 44100,
    bit_depth: int = COLAB_DEFAULT_BIT_DEPTH,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Atomically stage source audio and ``<song_name>_job_request.json`` into ``<bridge_root>\\Inbox\\``.

    Audio is committed via ``atomic_copy_file`` *before* the job request JSON is
    committed via ``atomic_write_bytes`` so the Colab notebook watcher never
    reads a partial audio upload.

    Args:
        source_audio_path: Existing local audio file (``.wav``, ``.flac``, ``.mp3``, ``.m4a``).
        bridge_root: Root path of the Google Drive watch folder (e.g. ``G:\\My Drive\\HMS_Audio``).
        split_mode: Colab v2 notebook split mode label.
        sample_rate: Target stem sample rate (``44100`` or ``48000``).
        log_callback: Log sink receiving structured progress lines.

    Returns:
        Dictionary with ``status == "ok"``, ``song_name``, ``staged_audio_path``,
        ``job_request_path``, ``expected_stems_dir``, ``expected_manifest_path``,
        and ``job_request``, or ``status == "error"`` on validation/I/O failure.
    """
    log_callback(f"[RUN] Colab Bridge: staging job for {source_audio_path} -> {bridge_root}")
    try:
        raw_src = str(source_audio_path or "").strip()
        if not raw_src:
            return {"status": "error", "message": "No source audio file selected."}
        src = Path(os.path.abspath(raw_src))
        if not src.is_file():
            return {"status": "error", "message": f"Source audio file not found: {src}"}
        if src.stat().st_size <= 0:
            return {"status": "error", "message": f"Source audio file is empty (0 bytes): {src}"}
        ext = src.suffix.lower()
        if ext not in COLAB_BRIDGE_AUDIO_EXTENSIONS:
            return {
                "status": "error",
                "message": f"Unsupported Colab Bridge audio format '{ext}'. Supported: {sorted(COLAB_BRIDGE_AUDIO_EXTENSIONS)}",
            }

        clean_mode = str(split_mode or COLAB_DEFAULT_SPLIT_MODE).strip()
        if clean_mode not in COLAB_SPLIT_MODES:
            return {
                "status": "error",
                "message": f"Unsupported Colab split mode: {clean_mode!r}",
            }
        sr_int = int(sample_rate)
        if sr_int not in COLAB_ALLOWED_SAMPLE_RATES:
            return {
                "status": "error",
                "message": f"Unsupported sample rate {sr_int}. Choose 44100 or 48000.",
            }
        bd_int = int(bit_depth)
        if bd_int not in COLAB_ALLOWED_BIT_DEPTHS:
            return {
                "status": "error",
                "message": f"Unsupported WAV bit depth {bd_int}. Choose 16, 24, or 32.",
            }

        folders = ensure_colab_bridge_folders(bridge_root)
        staged_filename = sanitize_windows_filename(src.name, fallback_name=f"hms_track{ext}")
        song_name = _sanitize_song_folder_stem(Path(staged_filename).stem)
        staged_audio_path = folders["inbox"] / staged_filename
        request_path = folders["inbox"] / f"{song_name}_job_request.json"

        log_callback(f"[INFO] Staging audio atomically -> {staged_audio_path}")
        committed_audio = atomic_copy_file(src, staged_audio_path)

        job_request: Dict[str, Any] = {
            "song_name": song_name,
            "source_file": staged_filename,
            "split_mode": clean_mode,
            "sample_rate": sr_int,
            "bit_depth": bd_int,
            "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        committed_req = atomic_write_bytes(
            request_path,
            json.dumps(job_request, indent=2).encode("utf-8"),
        )

        expected_stems_dir = folders["stems"] / f"{song_name}_Stems"
        expected_manifest_path = expected_stems_dir / f"{song_name}_COLAB_SPLIT_MANIFEST.json"
        log_callback(
            f"[SUCCESS] Staged Colab job '{song_name}' in Inbox ({committed_audio.stat().st_size / (1024 * 1024):.2f} MB) -> {committed_req.name}"
        )
        return {
            "status": "ok",
            "song_name": song_name,
            "source_file": staged_filename,
            "staged_audio_path": str(committed_audio),
            "job_request_path": str(committed_req),
            "expected_stems_dir": str(expected_stems_dir),
            "expected_manifest_path": str(expected_manifest_path),
            "job_request": job_request,
        }
    except Exception:
        err = traceback.format_exc()
        logger.exception("stage_colab_bridge_job failed for %s", source_audio_path)
        log_callback(f"[ERROR] Failed staging Colab Drive Bridge job:\n{err}")
        return {"status": "error", "message": err}


def _extract_manifest_stem_entries(manifest_data: Dict[str, Any]) -> List[str]:
    """Extract listed stem filenames/relative paths from a v1 Colab split manifest."""
    raw_stems = manifest_data.get("stems")
    if raw_stems is None:
        raw_stems = manifest_data.get("files") or manifest_data.get("outputs")

    entries: List[str] = []
    if isinstance(raw_stems, list):
        for item in raw_stems:
            if isinstance(item, str) and item.strip():
                entries.append(item.strip())
            elif isinstance(item, dict):
                cand = (
                    item.get("filename")
                    or item.get("file")
                    or item.get("relative_path")
                    or item.get("path")
                    or item.get("name")
                )
                if cand and str(cand).strip():
                    entries.append(str(cand).strip())
    elif isinstance(raw_stems, dict):
        for val in raw_stems.values():
            if isinstance(val, str) and val.strip():
                entries.append(val.strip())
            elif isinstance(val, dict):
                cand = (
                    val.get("filename")
                    or val.get("file")
                    or val.get("relative_path")
                    or val.get("path")
                    or val.get("name")
                )
                if cand and str(cand).strip():
                    entries.append(str(cand).strip())
    return entries


def validate_colab_split_manifest(
    manifest_path: os.PathLike[str] | str,
) -> Dict[str, Any]:
    """Validate a Colab split manifest JSON and verify every listed stem WAV is present and non-zero.

    Args:
        manifest_path: Path to ``<song_name>_COLAB_SPLIT_MANIFEST.json``.

    Returns:
        Dictionary with ``ok: True``, ``manifest``, ``manifest_path``, ``stems_dir``,
        and ``stem_files`` (list of resolved ``Path`` strings), or ``ok: False``
        with ``error``, ``missing``, and ``zero_byte`` diagnostic lists.
    """
    mpath = Path(manifest_path)
    if not mpath.is_file():
        return {"ok": False, "error": f"Manifest not found: {mpath}", "missing": [], "zero_byte": []}
    if mpath.stat().st_size <= 0:
        return {"ok": False, "error": f"Manifest is empty (0 bytes): {mpath}", "missing": [], "zero_byte": []}

    try:
        data = json.loads(mpath.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"Invalid manifest JSON ({mpath}): {exc}", "missing": [], "zero_byte": []}

    if not isinstance(data, dict):
        return {"ok": False, "error": f"Manifest root must be a JSON object: {mpath}", "missing": [], "zero_byte": []}

    schema = str(data.get("schema") or "").strip()
    if schema != COLAB_MANIFEST_SCHEMA:
        return {
            "ok": False,
            "error": f"Unsupported manifest schema {schema!r} (expected {COLAB_MANIFEST_SCHEMA!r}).",
            "missing": [],
            "zero_byte": [],
        }

    entries = _extract_manifest_stem_entries(data)
    if not entries:
        return {
            "ok": False,
            "error": f"Manifest contains no stem WAV entries: {mpath}",
            "missing": [],
            "zero_byte": [],
        }

    stems_dir = mpath.parent.resolve()
    missing: List[str] = []
    zero_byte: List[str] = []
    invalid_ext: List[str] = []
    resolved_stems: List[str] = []
    seen: set[str] = set()

    for raw_entry in entries:
        entry_path = Path(raw_entry)
        candidate = (stems_dir / entry_path.name).resolve() if entry_path.is_absolute() else (stems_dir / entry_path).resolve()
        if not is_path_inside_dir(candidate, stems_dir):
            missing.append(raw_entry)
            continue
        if candidate.suffix.lower() != ".wav":
            invalid_ext.append(raw_entry)
            continue
        if not candidate.is_file():
            missing.append(raw_entry)
            continue
        if candidate.stat().st_size <= 0:
            zero_byte.append(raw_entry)
            continue
        norm_str = str(candidate)
        if norm_str not in seen:
            seen.add(norm_str)
            resolved_stems.append(norm_str)

    if missing or zero_byte or invalid_ext:
        parts: List[str] = []
        if missing:
            parts.append(f"missing stem WAV(s): {missing}")
        if zero_byte:
            parts.append(f"0-byte stem WAV(s): {zero_byte}")
        if invalid_ext:
            parts.append(f"non-WAV stem entry(s): {invalid_ext}")
        return {
            "ok": False,
            "error": "Manifest stem validation failed — " + "; ".join(parts),
            "missing": missing,
            "zero_byte": zero_byte,
            "invalid_ext": invalid_ext,
        }

    return {
        "ok": True,
        "manifest": data,
        "manifest_path": str(mpath.resolve()),
        "stems_dir": str(stems_dir),
        "stem_files": resolved_stems,
    }


def poll_colab_split_manifest(
    stems_dir: os.PathLike[str] | str,
    song_name: str,
    cancel_event: Optional[threading.Event] = None,
    poll_interval_seconds: float = COLAB_POLL_INTERVAL_SECONDS,
    timeout_seconds: float = COLAB_MAX_POLL_SECONDS,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Poll ``<stems_dir>\\<song_name>_COLAB_SPLIT_MANIFEST.json`` until valid stems arrive.

    Args:
        stems_dir: Expected Drive stems folder (``<bridge_root>\\Stems\\<song_name>_Stems``).
        song_name: Sanitized song identifier matching the manifest prefix.
        cancel_event: Optional event checked frequently to abort waiting.
        poll_interval_seconds: Delay between poll checks.
        timeout_seconds: Maximum total wait time (0 performs a single immediate check).
        log_callback: Log sink receiving ``[INFO]``/``[SUCCESS]``/``[ERROR]`` updates.

    Returns:
        Validated manifest result dict with ``ok: True`` and ``stem_files``, or
        ``ok: False`` with ``status`` (``"cancelled"``, ``"timeout"``, or ``"invalid_manifest"``)
        and diagnostic ``error`` message.
    """
    manifest_path = Path(stems_dir) / f"{song_name}_COLAB_SPLIT_MANIFEST.json"
    log_callback(f"[RUN] Polling Colab Drive Bridge for manifest -> {manifest_path}")
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    interval = max(0.05, float(poll_interval_seconds))
    last_validation_error = ""
    poll_count = 0

    while True:
        if cancel_event is not None and cancel_event.is_set():
            log_callback("[INFO] Colab Drive Bridge polling cancelled by user.")
            return {"ok": False, "status": "cancelled", "error": "Cancelled by user."}

        poll_count += 1
        if manifest_path.is_file():
            validation = validate_colab_split_manifest(manifest_path)
            if validation.get("ok"):
                log_callback(
                    f"[SUCCESS] Verified Colab split manifest ({len(validation['stem_files'])} non-zero stem WAVs) -> {manifest_path.name}"
                )
                return {**validation, "status": "done"}
            last_validation_error = str(validation.get("error") or "Manifest validation failed.")
            if poll_count == 1 or poll_count % 6 == 0:
                log_callback(f"[INFO] Manifest detected, waiting for Drive sync to finish: {last_validation_error}")
            if timeout_seconds <= 0:
                return {
                    "ok": False,
                    "status": "invalid_manifest",
                    "error": last_validation_error,
                    "missing": validation.get("missing", []),
                    "zero_byte": validation.get("zero_byte", []),
                }
        elif poll_count == 1 or poll_count % 12 == 0:
            log_callback(f"[INFO] Waiting for Colab T4 GPU output at {manifest_path} ...")

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            err_msg = (
                last_validation_error
                if last_validation_error
                else f"Timed out waiting for Colab manifest: {manifest_path}"
            )
            log_callback(f"[ERROR] {err_msg}")
            return {
                "ok": False,
                "status": "invalid_manifest" if last_validation_error else "timeout",
                "error": err_msg,
            }

        sleep_for = min(interval, remaining)
        if cancel_event is not None:
            if cancel_event.wait(timeout=sleep_for):
                log_callback("[INFO] Colab Drive Bridge polling cancelled by user.")
                return {"ok": False, "status": "cancelled", "error": "Cancelled by user."}
        else:
            time.sleep(sleep_for)


def handoff_colab_stems_to_local(
    drive_stems_dir: os.PathLike[str] | str,
    manifest_path: os.PathLike[str] | str,
    local_dest_dir: os.PathLike[str] | str,
    bridge_root: Optional[os.PathLike[str] | str] = None,
    source_audio_path: Optional[os.PathLike[str] | str] = None,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Atomically copy verified Colab stems and manifest from Google Drive to a local ``C:\\`` folder.

    Never mutates, renames, or deletes files inside ``drive_stems_dir`` and
    blocks writing into Google Drive or Program Files so VST3/Pedalboard DSP
    always runs strictly on local disk.

    Args:
        drive_stems_dir: Source stem directory inside Google Drive ``Stems/``.
        manifest_path: Path to verified ``<song_name>_COLAB_SPLIT_MANIFEST.json``.
        local_dest_dir: Local destination workspace directory (e.g. on ``C:\\``).
        bridge_root: Optional Drive bridge root for safety boundary verification.
        source_audio_path: Optional original source audio path for mix/recipe metadata copy.
        log_callback: Log sink receiving ``[RUN]``/``[INFO]``/``[SUCCESS]``/``[ERROR]`` lines.

    Returns:
        Dictionary with ``status == "ok"``, ``local_stem_dir``, ``manifest_path``,
        ``copied_stems``, and ``stem_count``, or ``status == "error"`` on failure.
    """
    log_callback(f"[RUN] Colab Bridge: copying verified stems atomically -> {local_dest_dir}")
    try:
        dest_ok, dest_norm_or_err = validate_local_handoff_destination(local_dest_dir, bridge_root=bridge_root)
        if not dest_ok:
            log_callback(f"[ERROR] {dest_norm_or_err}")
            return {"status": "error", "message": dest_norm_or_err}

        drive_dir = Path(drive_stems_dir).resolve()
        local_dir = Path(dest_norm_or_err)
        if is_path_inside_dir(local_dir, drive_dir):
            msg = f"Local destination ({local_dir}) cannot be inside Drive stems folder ({drive_dir})."
            log_callback(f"[ERROR] {msg}")
            return {"status": "error", "message": msg}

        validation = validate_colab_split_manifest(manifest_path)
        if not validation.get("ok"):
            err_msg = str(validation.get("error") or "Invalid Colab split manifest.")
            log_callback(f"[ERROR] {err_msg}")
            return {
                "status": "error",
                "message": err_msg,
                "missing": validation.get("missing", []),
                "zero_byte": validation.get("zero_byte", []),
            }

        local_dir.mkdir(parents=True, exist_ok=True)
        copied_stems: List[str] = []
        for stem_str in validation["stem_files"]:
            src_stem = Path(stem_str)
            rel_path = src_stem.relative_to(drive_dir) if is_path_inside_dir(src_stem, drive_dir) else Path(src_stem.name)
            dst_stem = local_dir / rel_path
            committed = atomic_copy_file(src_stem, dst_stem)
            copied_stems.append(str(committed))
            log_callback(f"[INFO] Copied stem -> {committed.name} ({committed.stat().st_size / (1024 * 1024):.2f} MB)")

        src_manifest = Path(validation["manifest_path"])
        local_manifest = atomic_copy_file(src_manifest, local_dir / src_manifest.name)

        if source_audio_path:
            write_stem_metadata(source_audio_path, local_dir, log_callback=log_callback)

        log_callback(
            f"[SUCCESS] Local handoff complete ({len(copied_stems)} stem WAVs + manifest) -> {local_dir}"
        )
        return {
            "status": "ok",
            "local_stem_dir": str(local_dir.resolve()),
            "manifest_path": str(local_manifest),
            "copied_stems": copied_stems,
            "stem_count": len(copied_stems),
            "manifest": validation["manifest"],
        }
    except Exception:
        err = traceback.format_exc()
        logger.exception("handoff_colab_stems_to_local failed (%s -> %s)", drive_stems_dir, local_dest_dir)
        log_callback(f"[ERROR] Colab local handoff failed:\n{err}")
        return {"status": "error", "message": err}


def _resolve_collision_safe_path(target_dir: Path, filename: str) -> Path:
    """Return a non-colliding file path inside ``target_dir`` (appending ``_v2``, ``_v3``, ... if needed)."""
    candidate = target_dir / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    version = 2
    while True:
        alt = target_dir / f"{stem}_v{version}{suffix}"
        if not alt.exists():
            return alt
        version += 1


def _find_colab_done_audio_file(
    done_dir: Path,
    staged_filename: str,
    song_name: Optional[str] = None,
) -> Optional[Path]:
    """Locate the original source audio file inside ``<bridge_root>\\Done\\``."""
    if not done_dir.is_dir():
        return None
    clean_name = str(staged_filename or "").strip()
    if clean_name:
        exact = done_dir / clean_name
        if exact.is_file() and exact.stat().st_size > 0:
            return exact

    wanted_lower = clean_name.lower()
    sanitized_target = _sanitize_song_folder_stem(song_name or Path(clean_name).stem).lower() if (song_name or clean_name) else ""
    candidates: List[Path] = []
    for entry in sorted(done_dir.iterdir()):
        if not entry.is_file() or entry.suffix.lower() not in COLAB_BRIDGE_AUDIO_EXTENSIONS:
            continue
        if entry.stat().st_size <= 0:
            continue
        if wanted_lower and entry.name.lower() == wanted_lower:
            return entry
        if sanitized_target and _sanitize_song_folder_stem(entry.stem).lower() == sanitized_target:
            candidates.append(entry)
    if candidates:
        return max(candidates, key=lambda p: p.stat().st_mtime)
    return None


def move_colab_done_audio_to_dest(
    bridge_root: os.PathLike[str] | str,
    staged_filename: str,
    straight_dest_dir: os.PathLike[str] | str,
    song_name: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
    wait_seconds: float = 3.0,
    poll_interval_seconds: float = 0.25,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Move the completed original audio file from ``<bridge_root>\\Done\\`` into ``straight_dest_dir``.

    Performs an atomic copy + byte-size verification into ``straight_dest_dir`` before
    removing the source file from ``Done\\`` so zero-byte or partial moves cannot occur.

    Args:
        bridge_root: Google Drive bridge root containing ``Done\\``.
        staged_filename: Filename originally staged in ``Inbox\\`` (and moved to ``Done\\`` by Colab).
        straight_dest_dir: Local straight destination folder (parent of the raw stems subfolder).
        song_name: Optional sanitized song title for fallback matching inside ``Done\\``.
        cancel_event: Optional event checked while waiting briefly for Drive sync.
        wait_seconds: Brief wait budget for Google Drive Desktop to finish syncing ``Done\\``.
        poll_interval_seconds: Interval between ``Done\\`` checks while waiting.
        log_callback: Log sink receiving ``[INFO]``/``[SUCCESS]``/``[ERROR]`` updates.

    Returns:
        Dictionary with ``status`` (``"ok"``, ``"not_found"``, or ``"error"``),
        ``moved`` bool, and ``dest_path`` when moved.
    """
    try:
        dest_ok, dest_norm_or_err = validate_local_handoff_destination(straight_dest_dir, bridge_root=bridge_root)
        if not dest_ok:
            log_callback(f"[ERROR] Cannot move Done audio into destination: {dest_norm_or_err}")
            return {"status": "error", "moved": False, "message": dest_norm_or_err}

        done_dir = Path(os.path.abspath(str(bridge_root).strip())) / "Done"
        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        interval = max(0.05, float(poll_interval_seconds))
        found: Optional[Path] = None
        while True:
            found = _find_colab_done_audio_file(done_dir, staged_filename, song_name=song_name)
            if found is not None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (cancel_event is not None and cancel_event.is_set()):
                break
            sleep_for = min(interval, remaining)
            if cancel_event is not None:
                if cancel_event.wait(timeout=sleep_for):
                    break
            else:
                time.sleep(sleep_for)

        if found is None:
            msg = f"Original audio '{staged_filename}' not found in Colab Done box ({done_dir}); skipping move."
            log_callback(f"[INFO] {msg}")
            return {"status": "not_found", "moved": False, "message": msg, "dest_path": ""}

        expected_size = found.stat().st_size
        target_dir = Path(dest_norm_or_err)
        target_dir.mkdir(parents=True, exist_ok=True)
        dest_path = _resolve_collision_safe_path(target_dir, found.name)
        committed = atomic_copy_file(found, dest_path)
        if not committed.is_file() or committed.stat().st_size != expected_size:
            raise IOError(f"Done audio move verification failed for {committed}")

        try:
            found.unlink()
        except OSError as rm_exc:
            logger.warning("Copied Done audio to %s but could not remove source %s: %s", committed, found, rm_exc)
            log_callback(f"[INFO] Copied original WAV -> {committed} (could not remove Drive Done copy: {rm_exc})")
            return {
                "status": "ok",
                "moved": False,
                "copied": True,
                "source_path": str(found),
                "dest_path": str(committed),
            }

        log_callback(f"[SUCCESS] Moved original WAV from Done box -> {committed}")
        return {
            "status": "ok",
            "moved": True,
            "source_path": str(found),
            "dest_path": str(committed),
        }
    except Exception:
        err = traceback.format_exc()
        logger.exception("move_colab_done_audio_to_dest failed (%s -> %s)", staged_filename, straight_dest_dir)
        log_callback(f"[ERROR] Failed moving original WAV from Done box:\n{err}")
        return {"status": "error", "moved": False, "message": err, "dest_path": ""}


# ==============================================================================
# SEQUENTIAL 1-AT-A-TIME STEM QUEUE RUNNER
# ==============================================================================
class SequentialMVSepQueueRunner:
    """Execute separation passes strictly sequentially (max 1 concurrent job).

    Supports both legacy recipe-ID calls (``start_multipass``) and unified
    individual-stem calls (``start_selected_stems``) through one shared atomic
    execution pipeline.
    """

    def __init__(self, provider: Optional[SeparationProvider] = None) -> None:
        self._injected_provider: Optional[SeparationProvider] = provider
        self._provider: SeparationProvider = provider or MVSepCloudProvider()
        self._job_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._state_lock = threading.Lock()
        self._state: Dict[str, Any] = {
            "running": False,
            "provider": self._provider.provider_id,
            "engine_mode": "mvsep_cloud",
            "free_tier_safe": True,
            "current_pass_index": 0,
            "total_passes": 0,
            "current_pass_label": "",
            "song_workspace_dir": "",
            "last_job_hash": "",
            "pass_hashes": [],
            "selected_stems": [],
            "error": "",
            "logs": [],
        }

    def _select_provider_for_run(self, engine_mode: str, api_token: str) -> Tuple[Optional[SeparationProvider], str]:
        """Select and validate the provider for a single queued job."""
        clean_mode = str(engine_mode or "mvsep_cloud").strip().lower()
        if self._injected_provider is not None:
            provider = self._injected_provider
        else:
            provider = resolve_separation_provider(clean_mode)

        available, detail = provider.is_available()
        if not available:
            return None, detail

        needs_token = provider.provider_id == "mvsep_cloud"
        if provider.provider_id == "auto_fallback" and not str(api_token or "").strip():
            local_ok, local_detail = LocalAudioSeparatorProvider().is_available()
            if not local_ok:
                return None, f"Missing MVSep API token and local offline fallback is unavailable ({local_detail})."
        elif needs_token and not str(api_token or "").strip():
            return None, "Missing MVSep API token. Save your token in the API Vault first (or switch to Local Offline mode)."

        return provider, ""

    def _log(self, msg: str) -> None:
        print(msg)
        with self._state_lock:
            self._state["logs"].append(msg)
            if len(self._state["logs"]) > 250:
                self._state["logs"] = self._state["logs"][-250:]

    def get_status(self) -> Dict[str, Any]:
        """Return a thread-safe snapshot of the active separation queue state."""
        with self._state_lock:
            return {
                **self._state,
                "logs": list(self._state["logs"]),
                "pass_hashes": list(self._state["pass_hashes"]),
                "selected_stems": list(self._state["selected_stems"]),
            }

    def cancel(self) -> Dict[str, str]:
        """Signal the active worker to stop after the in-flight HTTP call finishes."""
        self._cancel_event.set()
        self._log("[INFO] Cancellation requested. Stopping after active request returns.")
        return {"status": "ok", "message": "Cancellation signal sent."}

    def start_multipass(
        self,
        api_token: str,
        song_file_path: str,
        pass_ids: Optional[Sequence[str]] = None,
        output_format: int = 1,
        free_tier_safe: bool = True,
        auto_clean: bool = True,
        mix_style: str = "auto",
        mix_settings: Optional[Dict[str, Any]] = None,
        target_dir: Optional[str] = None,
        engine_mode: str = "mvsep_cloud",
    ) -> Dict[str, Any]:
        """Validate recipe passes upfront and launch the unified sequential worker.

        Args:
            api_token: MVSep API token (optional when ``engine_mode='local_offline'``).
            song_file_path: Source audio file path.
            pass_ids: Ordered keys from ``HMS_FREE_MULTIPASS_RECIPE``.
            output_format: Output encoding ID.
            free_tier_safe: Enforce Free-Tier Safe Mode guardrails.
            auto_clean: Automatically run HMS VST3 cleanup after passes finish.
            mix_style: Mix style hint (``auto``, ``heavy``, ``acoustic``).
            mix_settings: Optional mix overrides passed into ``execute_stem_cleanup``.
            target_dir: Optional explicit stem destination directory.
            engine_mode: ``"mvsep_cloud"``, ``"local_offline"``, or ``"auto_fallback"``.

        Returns:
            Status dict ``{"status": "ok"|"error", ...}``.
        """
        selected_passes = list(pass_ids or ["pass1_vocals", "pass2_music", "pass3_rhythm"])
        provider, provider_err = self._select_provider_for_run(engine_mode, api_token)
        if provider is None:
            return {"status": "error", "message": provider_err}
        ok_audio, audio_detail = validate_audio_file(song_file_path)
        if not ok_audio:
            return {"status": "error", "message": audio_detail}

        passes: List[Dict[str, Any]] = []
        collected_stems: List[str] = []
        for pid in selected_passes:
            spec = HMS_FREE_MULTIPASS_RECIPE.get(pid)
            if not spec:
                return {"status": "error", "message": f"Unknown recipe pass ID: {pid}"}
            if free_tier_safe and spec.get("free_tier_safe") is not True:
                return {
                    "status": "error",
                    "message": f"Model '{spec.get('label', pid)}' is not verified for Free-Tier Safe Mode.",
                }
            check = validate_mvsep_free_tier_request(
                sep_type=spec["sep_type"],
                output_format=output_format,
                file_path=audio_detail,
                free_tier_safe=free_tier_safe,
            )
            if not check["ok"]:
                return {"status": "error", "message": check["reason"]}
            pass_entry = dict(spec)
            pass_entry["pass_id"] = pid
            pass_entry["warnings"] = list(check["warnings"])
            passes.append(pass_entry)
            for s in pass_entry.get("keep_stems", []):
                if s not in collected_stems:
                    collected_stems.append(s)

        plan = {
            "ok": True,
            "quality_mode": "pro",
            "output_format": int(output_format),
            "selected_stems": collected_stems,
            "passes": passes,
        }
        return self._launch_plan(
            api_token=str(api_token or "").strip(),
            song_file_path=audio_detail,
            plan=plan,
            free_tier_safe=bool(free_tier_safe),
            auto_clean=bool(auto_clean),
            mix_style=str(mix_style or "auto"),
            mix_settings=dict(mix_settings or {}),
            target_dir=target_dir,
            start_log=f"[RUN] Queued {len(passes)} sequential pass(es) via {provider.provider_id} (Free-Tier Safe={free_tier_safe}).",
            return_plan=False,
            provider=provider,
            engine_mode=engine_mode,
        )

    def start_selected_stems(
        self,
        api_token: str,
        song_file_path: str,
        selected_stems: Sequence[str],
        quality_mode: str = "fast",
        output_format: int = 1,
        auto_clean: bool = True,
        mix_style: str = "auto",
        target_dir: Optional[str] = None,
        free_tier_safe: bool = True,
        mix_settings: Optional[Dict[str, Any]] = None,
        engine_mode: str = "mvsep_cloud",
    ) -> Dict[str, Any]:
        """Plan minimum passes for selected stems and launch the sequential worker.

        Args:
            api_token: MVSep API token (optional when ``engine_mode='local_offline'``).
            song_file_path: Source audio file path.
            selected_stems: Individual stem labels or canonical names.
            quality_mode: ``"fast"`` or ``"pro"``.
            output_format: Output encoding ID.
            auto_clean: Run HMS VST3 auto-clean after separation completes.
            mix_style: Mix style hint.
            target_dir: Optional explicit destination directory.
            free_tier_safe: Enforce Free-Tier guardrails.
            mix_settings: Optional mix settings for auto-clean.
            engine_mode: ``"mvsep_cloud"``, ``"local_offline"``, or ``"auto_fallback"``.

        Returns:
            Status dict including the resolved ``plan`` on success.
        """
        provider, provider_err = self._select_provider_for_run(engine_mode, api_token)
        if provider is None:
            return {"status": "error", "message": provider_err}
        ok_audio, audio_detail = validate_audio_file(song_file_path)
        if not ok_audio:
            return {"status": "error", "message": audio_detail}

        plan = plan_selected_stems(
            selected_stems=selected_stems,
            quality_mode=quality_mode,
            output_format=output_format,
            free_tier_safe=free_tier_safe,
        )
        if not plan.get("ok"):
            return {"status": "error", "message": plan.get("reason", "Invalid Free-Tier stem selection.")}

        for pspec in plan["passes"]:
            check = validate_mvsep_free_tier_request(
                sep_type=pspec["sep_type"],
                output_format=output_format,
                file_path=audio_detail,
                free_tier_safe=free_tier_safe,
            )
            if not check["ok"]:
                return {"status": "error", "message": check["reason"]}
            pspec["warnings"] = list(check["warnings"])

        return self._launch_plan(
            api_token=str(api_token or "").strip(),
            song_file_path=audio_detail,
            plan=plan,
            free_tier_safe=bool(free_tier_safe),
            auto_clean=bool(auto_clean),
            mix_style=str(mix_style or "auto"),
            mix_settings=dict(mix_settings or {}),
            target_dir=target_dir,
            start_log=(
                f"[RUN] Individual Stem Queue ({provider.provider_id}): stems={plan['selected_stems']} | "
                f"mode={quality_mode} | {len(plan['passes'])} pass(es)."
            ),
            return_plan=True,
            provider=provider,
            engine_mode=engine_mode,
        )

    def _launch_plan(
        self,
        *,
        api_token: str,
        song_file_path: str,
        plan: Dict[str, Any],
        free_tier_safe: bool,
        auto_clean: bool,
        mix_style: str,
        mix_settings: Dict[str, Any],
        target_dir: Optional[str],
        start_log: str,
        return_plan: bool,
        provider: Optional[SeparationProvider] = None,
        engine_mode: str = "mvsep_cloud",
    ) -> Dict[str, Any]:
        if not self._job_lock.acquire(blocking=False):
            msg = "MVSep Free-Tier Concurrency Lock: Another job is already running (max 1 concurrent job)."
            self._log(f"[ERROR] {msg}")
            return {"status": "error", "message": msg}

        active_provider = provider or self._provider
        self._cancel_event.clear()
        passes = list(plan["passes"])
        with self._state_lock:
            self._state.update({
                "running": True,
                "provider": active_provider.provider_id,
                "engine_mode": str(engine_mode or "mvsep_cloud"),
                "free_tier_safe": free_tier_safe,
                "current_pass_index": 0,
                "total_passes": len(passes),
                "current_pass_label": "Initializing sequential queue...",
                "song_workspace_dir": "",
                "last_job_hash": "",
                "pass_hashes": [],
                "selected_stems": list(plan.get("selected_stems", [])),
                "error": "",
                "logs": [start_log],
            })

        worker = threading.Thread(
            target=self._run_plan_worker,
            args=(api_token, song_file_path, plan, auto_clean, mix_style, mix_settings, target_dir, active_provider),
            daemon=True,
        )
        worker.start()

        response: Dict[str, Any] = {
            "status": "ok",
            "provider": active_provider.provider_id,
            "total_passes": len(passes),
            "message": (
                f"Queued {len(passes)} pass(es) via {active_provider.provider_id} for {', '.join(plan['selected_stems'])}."
                if return_plan and plan.get("selected_stems")
                else f"Sequential multi-pass queue started ({active_provider.provider_id})."
            ),
        }
        if return_plan:
            response["plan"] = plan
        return response

    def _record_job_hash(self, pass_id: str, job_hash: str) -> None:
        with self._state_lock:
            self._state["last_job_hash"] = job_hash
            self._state.setdefault("pass_hashes", []).append({"pass_id": pass_id, "hash": job_hash})

    def _run_plan_worker(
        self,
        api_token: str,
        song_file_path: str,
        plan: Dict[str, Any],
        auto_clean: bool,
        mix_style: str,
        mix_settings: Dict[str, Any],
        target_dir: Optional[str] = None,
        provider: Optional[SeparationProvider] = None,
    ) -> None:
        active_provider = provider or self._provider
        try:
            workspace_dir = (
                str(Path(target_dir).resolve())
                if target_dir and str(target_dir).strip()
                else default_destination_dir(song_file_path)
            )
            source_path = Path(song_file_path).resolve()
            unused_sibling_dir = str(source_path.parent / f"{_sanitize_song_folder_stem(source_path.stem)}_Stems_Unused_Passes")
            Path(workspace_dir).mkdir(parents=True, exist_ok=True)

            isolated_drums_path: Optional[str] = None
            output_format = int(plan["output_format"])
            passes = list(plan["passes"])

            with self._state_lock:
                self._state["song_workspace_dir"] = workspace_dir

            for idx, pspec in enumerate(passes, start=1):
                if self._cancel_event.is_set():
                    self._log("[INFO] Queue cancelled by user.")
                    return

                pid = str(pspec["pass_id"])
                with self._state_lock:
                    self._state["current_pass_index"] = idx
                    self._state["current_pass_label"] = pspec["label"]

                self._log("=" * 65)
                self._log(f"[RUN] Pass {idx}/{len(passes)}: {pspec['label']} (keep={pspec.get('keep_stems')})")
                for warning in pspec.get("warnings", []):
                    self._log(f"[INFO] {warning}")

                pass_input = song_file_path
                if pspec.get("input_source") == "isolated_drums":
                    if isolated_drums_path and os.path.isfile(isolated_drums_path):
                        pass_input = isolated_drums_path
                        self._log(f"[INFO] Feeding isolated Drums WAV into DrumSep: {os.path.basename(pass_input)}")
                    else:
                        self._log("[ERROR] Skipping DrumSep: isolated Drums stem was not found from prior pass.")
                        continue

                dl_res = active_provider.execute_pass(
                    api_token=api_token,
                    audio_path=pass_input,
                    pass_spec=pspec,
                    output_format=output_format,
                    workspace_dir=workspace_dir,
                    unused_root_dir=unused_sibling_dir,
                    cancel_event=self._cancel_event,
                    log_callback=self._log,
                    on_job_hash=self._record_job_hash,
                )
                if self._cancel_event.is_set() or dl_res.get("status") == "cancelled":
                    return
                if not dl_res.get("ok"):
                    raise RuntimeError(dl_res.get("error", f"Separation pass '{pid}' failed."))

                if dl_res.get("isolated_drums"):
                    isolated_drums_path = dl_res["isolated_drums"]

                if (
                    pid == "pass4_drumsep"
                    and pspec.get("archive_unsplit_drums_after", True)
                    and dl_res.get("kept")
                    and isolated_drums_path
                    and os.path.isfile(isolated_drums_path)
                    and Path(isolated_drums_path).resolve().parent == Path(workspace_dir).resolve()
                ):
                    Path(unused_sibling_dir).mkdir(parents=True, exist_ok=True)
                    shutil.move(
                        isolated_drums_path,
                        str(Path(unused_sibling_dir) / os.path.basename(isolated_drums_path)),
                    )
                    self._log("[INFO] Archived unsplit Drums WAV (replaced by DrumSep kit stems).")

                if idx < len(passes) and not self._cancel_event.is_set() and active_provider.provider_id == "mvsep_cloud":
                    self._log(f"[INFO] Free-Tier 1-job cooldown ({INTER_PASS_COOLDOWN_SECONDS}s) before next pass...")
                    self._cancel_event.wait(INTER_PASS_COOLDOWN_SECONDS)

            if not self._cancel_event.is_set():
                write_stem_metadata(song_file_path, workspace_dir, self._log)
            self._log(f"[SUCCESS] Selected stems ready in: {workspace_dir}")

            if auto_clean and not self._cancel_event.is_set():
                self._log("[RUN] Triggering HMS Stem Cleaner VST3 Auto-Clean + 24-Bit Master...")
                try:
                    import hms_stem_cleaner_app as _hms
                    _hms.execute_stem_cleanup(
                        source_dir=workspace_dir,
                        dest_root=None,
                        dry_run=False,
                        move_source_files=False,
                        render_master=True,
                        vocal_gate_db=float(mix_settings.get("vocal_gate_db", -33.0)),
                        bus_weights=mix_settings.get("bus_weights"),
                        vst_overrides=mix_settings.get("vst_overrides"),
                        stem_overrides=mix_settings.get("stem_overrides"),
                    )
                    self._log("[SUCCESS] HMS Auto-Clean & 24-Bit Master Mixdown complete!")
                except Exception as clean_exc:
                    logger.exception("Post-pass HMS Auto-Clean failed for %s", workspace_dir)
                    self._log(f"[ERROR] Post-pass HMS Auto-Clean failed: {clean_exc}")
        except Exception as ex:
            logger.exception("Stem separation queue halted")
            with self._state_lock:
                self._state["error"] = str(ex)
            self._log(f"[ERROR] Stem separation queue halted: {ex}")
        finally:
            with self._state_lock:
                self._state["running"] = False
            self._job_lock.release()

    def recover_job_hash(
        self,
        job_hash: str,
        target_dir: str = "",
        selected_stems: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Recover finished stems for an existing MVSep job hash into ``target_dir``.

        Args:
            job_hash: Completed MVSep job hash.
            target_dir: Destination folder (defaults to active workspace or ``~/Downloads``).
            selected_stems: Optional stem role allowlist.

        Returns:
            Status dict with ``song_workspace_dir``, ``kept``, and ``archived``.
        """
        clean_hash = str(job_hash or "").strip()
        if not clean_hash:
            return {"status": "error", "message": "Enter a valid MVSep Job Hash to recover."}
        out_dir = str(target_dir or "").strip()
        if not out_dir:
            with self._state_lock:
                out_dir = self._state.get("song_workspace_dir") or ""
        if not out_dir:
            out_dir = str(Path.home() / "Downloads" / f"MVSep_{clean_hash}_Stems")
        out_dir = os.path.normpath(out_dir)
        unused_dir = f"{out_dir}_Unused_Passes"
        keep = normalize_selected_stems(selected_stems) if selected_stems else None

        res = download_mvsep_job_stems(
            job_hash=clean_hash,
            song_workspace_dir=out_dir,
            unused_root_dir=unused_dir,
            pass_id="recovered",
            keep_stems=keep,
            api_get_url=API_GET_URL,
            max_retries=3,
            log_callback=self._log,
        )
        if res.get("ok"):
            write_stem_metadata(None, out_dir, self._log)
            with self._state_lock:
                self._state["song_workspace_dir"] = out_dir
                self._state["last_job_hash"] = clean_hash
            return {
                "status": "ok",
                "song_workspace_dir": out_dir,
                "kept": res["kept"],
                "archived": res["archived"],
                "message": f"Recovered {len(res['kept'])} stem(s) into {out_dir}",
            }
        return {
            "status": "error",
            "message": res.get("error", "Recovery failed."),
            "job_status": res.get("status", "error"),
        }

    def start_colab_bridge_split(
        self,
        song_file_path: str,
        bridge_root: str,
        local_dest_dir: Optional[str] = None,
        split_mode: str = COLAB_DEFAULT_SPLIT_MODE,
        sample_rate: int = 44100,
        bit_depth: int = COLAB_DEFAULT_BIT_DEPTH,
        notebook_url: str = COLAB_NOTEBOOK_DEFAULT_URL,
        open_notebook: bool = False,
        poll_interval_seconds: float = COLAB_POLL_INTERVAL_SECONDS,
        timeout_seconds: float = COLAB_MAX_POLL_SECONDS,
        browser_opener: Optional[Callable[[str], Any]] = None,
        done_wait_seconds: float = 3.0,
    ) -> Dict[str, Any]:
        """Run an end-to-end Colab Drive Bridge split on a background thread using the shared job lock.

        Stages the audio + ``job_request.json`` into ``<bridge_root>\\Inbox\\``,
        optionally opens the Colab notebook in the default browser, polls
        ``<bridge_root>\\Stems\\<song_name>_Stems\\<song_name>_COLAB_SPLIT_MANIFEST.json``,
        atomically copies verified stems into ``<dest_dir>\\<song_name>_Raw_Stems\\``,
        and moves the completed original WAV from ``<bridge_root>\\Done\\`` into
        ``<dest_dir>\\``.

        Returns:
            Status dict ``{"status": "ok"|"error", ...}``.
        """
        raw_src = str(song_file_path or "").strip()
        if not raw_src or not os.path.isfile(raw_src) or os.path.getsize(raw_src) <= 0:
            return {"status": "error", "message": f"Source audio file missing or empty: {raw_src}"}
        if Path(raw_src).suffix.lower() not in COLAB_BRIDGE_AUDIO_EXTENSIONS:
            return {
                "status": "error",
                "message": f"Unsupported audio format for Colab Bridge: {Path(raw_src).suffix}",
            }

        clean_bridge_root = str(bridge_root or COLAB_BRIDGE_DEFAULT_DIR).strip()
        if not clean_bridge_root:
            return {"status": "error", "message": "Google Drive bridge root folder is required."}

        clean_mode = str(split_mode or COLAB_DEFAULT_SPLIT_MODE).strip()
        if clean_mode not in COLAB_SPLIT_MODES:
            return {"status": "error", "message": f"Unsupported Colab split mode: {clean_mode}"}

        try:
            sr_int = int(sample_rate)
        except (TypeError, ValueError):
            return {"status": "error", "message": f"Invalid sample rate: {sample_rate}"}
        if sr_int not in COLAB_ALLOWED_SAMPLE_RATES:
            return {"status": "error", "message": f"Unsupported sample rate {sr_int}. Choose 44100 or 48000."}
        try:
            bd_int = int(bit_depth)
        except (TypeError, ValueError):
            return {"status": "error", "message": f"Invalid WAV bit depth: {bit_depth}"}
        if bd_int not in COLAB_ALLOWED_BIT_DEPTHS:
            return {"status": "error", "message": f"Unsupported WAV bit depth {bd_int}. Choose 16, 24, or 32."}

        straight_dest_path, raw_stems_path = resolve_raw_stems_subdir(local_dest_dir, raw_src)
        straight_ok, straight_norm_or_err = validate_local_handoff_destination(
            straight_dest_path, bridge_root=clean_bridge_root
        )
        if not straight_ok:
            return {"status": "error", "message": straight_norm_or_err}
        dest_ok, dest_norm_or_err = validate_local_handoff_destination(
            raw_stems_path, bridge_root=clean_bridge_root
        )
        if not dest_ok:
            return {"status": "error", "message": dest_norm_or_err}

        if not self._job_lock.acquire(blocking=False):
            msg = "Another stem separation job is already running (max 1 concurrent job)."
            self._log(f"[ERROR] {msg}")
            return {"status": "error", "message": msg}

        self._cancel_event.clear()
        with self._state_lock:
            self._state.update({
                "running": True,
                "provider": "colab_drive_bridge",
                "engine_mode": "colab_drive_bridge",
                "free_tier_safe": True,
                "current_pass_index": 1,
                "total_passes": 3,
                "current_pass_label": "Staging audio & job request to Google Drive Inbox",
                "song_workspace_dir": dest_norm_or_err,
                "straight_dest_dir": straight_norm_or_err,
                "moved_done_audio_path": "",
                "last_job_hash": "",
                "pass_hashes": [],
                "selected_stems": [],
                "error": "",
                "logs": [],
            })

        def _worker() -> None:
            try:
                # Stage 1/3: Atomic staging into Drive Inbox
                staged = stage_colab_bridge_job(
                    source_audio_path=raw_src,
                    bridge_root=clean_bridge_root,
                    split_mode=clean_mode,
                    sample_rate=sr_int,
                    bit_depth=bd_int,
                    log_callback=self._log,
                )
                if staged.get("status") != "ok":
                    raise RuntimeError(staged.get("message", "Failed staging Colab job."))

                if open_notebook and str(notebook_url or "").strip():
                    opener = browser_opener or webbrowser.open
                    try:
                        opener(str(notebook_url).strip())
                        self._log(f"[INFO] Opened Colab notebook in browser -> {notebook_url}")
                    except Exception as nb_err:
                        self._log(f"[ERROR] Could not open Colab notebook URL: {nb_err}")

                if self._cancel_event.is_set():
                    return

                # Stage 2/3: Poll Google Drive Stems/ for v1 manifest & verified non-zero WAVs
                with self._state_lock:
                    self._state["current_pass_index"] = 2
                    self._state["current_pass_label"] = f"Waiting for Colab T4 GPU manifest ({staged['song_name']})"

                polled = poll_colab_split_manifest(
                    stems_dir=staged["expected_stems_dir"],
                    song_name=staged["song_name"],
                    cancel_event=self._cancel_event,
                    poll_interval_seconds=poll_interval_seconds,
                    timeout_seconds=timeout_seconds,
                    log_callback=self._log,
                )
                if not polled.get("ok"):
                    if polled.get("status") == "cancelled":
                        return
                    raise RuntimeError(polled.get("error", "Colab split manifest polling failed."))

                # Stage 3/3: Atomic read-only copy from Google Drive -> local raw stems subfolder
                with self._state_lock:
                    self._state["current_pass_index"] = 3
                    self._state["current_pass_label"] = "Copying verified raw stems & moving Done WAV to destination"

                handoff = handoff_colab_stems_to_local(
                    drive_stems_dir=polled["stems_dir"],
                    manifest_path=polled["manifest_path"],
                    local_dest_dir=dest_norm_or_err,
                    bridge_root=clean_bridge_root,
                    source_audio_path=raw_src,
                    log_callback=self._log,
                )
                if handoff.get("status") != "ok":
                    raise RuntimeError(handoff.get("message", "Local stem handoff failed."))

                done_move = move_colab_done_audio_to_dest(
                    bridge_root=clean_bridge_root,
                    staged_filename=staged["source_file"],
                    straight_dest_dir=straight_norm_or_err,
                    song_name=staged["song_name"],
                    cancel_event=self._cancel_event,
                    wait_seconds=done_wait_seconds,
                    log_callback=self._log,
                )

                with self._state_lock:
                    self._state["song_workspace_dir"] = handoff["local_stem_dir"]
                    self._state["straight_dest_dir"] = straight_norm_or_err
                    self._state["moved_done_audio_path"] = str(done_move.get("dest_path") or "")
                    self._state["current_pass_label"] = "Complete (Colab Drive Bridge)"
                self._log(
                    f"[SUCCESS] Colab Drive Bridge raw stems ready ({handoff['stem_count']} stems) -> {handoff['local_stem_dir']}"
                )
            except Exception as exc:
                err_tb = traceback.format_exc()
                logger.exception("Colab Drive Bridge worker failed")
                self._log(f"[ERROR] Colab Drive Bridge split failed: {exc}\n{err_tb}")
                with self._state_lock:
                    self._state["error"] = str(exc)
            finally:
                with self._state_lock:
                    self._state["running"] = False
                self._job_lock.release()

        threading.Thread(target=_worker, daemon=True).start()
        return {
            "status": "ok",
            "provider": "colab_drive_bridge",
            "engine_mode": "colab_drive_bridge",
            "bridge_root": clean_bridge_root,
            "local_dest_dir": dest_norm_or_err,
            "straight_dest_dir": straight_norm_or_err,
            "message": f"Colab Drive Bridge job started -> {clean_bridge_root}\\Inbox",
        }


# Shared singleton instance used by both PyWebView and REST API (:8765)
SHARED_MULTIPASS_RUNNER = SequentialMVSepQueueRunner()


# ==============================================================================
# MANDATORY MODULE SELF-TEST (--selftest / --self-test)
# ==============================================================================
class _MockPassProvider(SeparationProvider):
    """Network-free provider used exclusively by ``run_selftest()``."""

    provider_id: str = "mock_selftest"

    def is_available(self) -> Tuple[bool, str]:
        return True, "Mock selftest provider ready."

    def execute_pass(
        self,
        *,
        api_token: str,
        audio_path: str,
        pass_spec: Dict[str, Any],
        output_format: int,
        workspace_dir: str,
        unused_root_dir: str,
        cancel_event: threading.Event,
        log_callback: Callable[[str], None] = print,
        on_job_hash: Optional[Callable[[str, str], None]] = None,
    ) -> Dict[str, Any]:
        pid = str(pass_spec["pass_id"])
        fake_hash = f"mock_{pid}_hash"
        if on_job_hash:
            on_job_hash(pid, fake_hash)
        kept: List[str] = []
        for stem_role in pass_spec.get("keep_stems") or ["vocals"]:
            out_file = Path(workspace_dir) / f"{pid}_{stem_role}.wav"
            atomic_write_bytes(out_file, b"RIFFmockwavdata")
            kept.append(str(out_file))
        isolated = next((p for p in kept if "drums" in os.path.basename(p).lower()), None)
        return {
            "ok": True,
            "status": "done",
            "kept": kept,
            "archived": [],
            "isolated_drums": isolated,
            "job_hash": fake_hash,
        }


def run_selftest() -> bool:
    """Run isolated network-free self-tests for ``hms_stem_engine``.

    Returns:
        ``True`` if all assertions pass, ``False`` otherwise.
    """
    print("[RUN] hms_stem_engine self-test")
    try:
        # 1. Planning & Free-Tier Safe Mode guardrails
        single = plan_selected_stems(["Vocals", "Drums", "Bass", "Guitar", "Piano", "Other_Synths"])
        assert single["ok"] and len(single["passes"]) == 1, single
        assert "other" in single["passes"][0]["keep_stems"], "Other_Synths must remain in the six-stem split."

        multi = plan_selected_stems(["Drums", "DrumSep Kit"])
        assert multi["ok"] and len(multi["passes"]) == 2, multi
        assert not plan_selected_stems(["Lead/Backing Split"], free_tier_safe=True)["ok"]
        lead_backing = plan_selected_stems(["Lead/Backing Split"], free_tier_safe=False)
        assert lead_backing["ok"] and lead_backing["passes"][0]["sep_type"] == 49
        assert not plan_selected_stems([])["ok"]

        assert not validate_mvsep_free_tier_request(26, 1, free_tier_safe=True)["ok"]
        assert not validate_mvsep_free_tier_request(999, 1, free_tier_safe=True)["ok"]
        assert not validate_mvsep_free_tier_request(63, 5, free_tier_safe=True)["ok"]
        assert validate_mvsep_free_tier_request(63, 1, free_tier_safe=True)["ok"]

        # 2. Stem role classification & duplicate quarantine
        assert classify_mvsep_stem_role("mix_no_vocals.wav") == "instrumental"
        assert classify_mvsep_stem_role("drums_snare.wav") == "drum_kit"
        assert classify_mvsep_stem_role("karaoke_lead.wav") == "lead"
        assert classify_mvsep_stem_role("karaoke_backing.wav") == "backing"
        seen_roles: set[str] = set()
        assert not _is_duplicate_stem_role("vocals", seen_roles)
        assert _is_duplicate_stem_role("vocals", seen_roles)
        assert not _is_duplicate_stem_role("drum_kit", seen_roles)

        # 3. Isolated I/O, validation, atomic writes, staging, metadata, and runner execution
        with tempfile.TemporaryDirectory(prefix="hms_stem_engine_test_") as tmp:
            tmp_path = Path(tmp)
            source_dir = tmp_path / "source"
            source_dir.mkdir()

            # Edge cases for validate_audio_file & atomic_write_bytes
            assert not validate_audio_file(tmp_path / "missing.wav")[0]
            zero_wav = source_dir / "empty.wav"
            zero_wav.write_bytes(b"")
            assert not validate_audio_file(zero_wav)[0]

            zero_write_blocked = False
            try:
                atomic_write_bytes(tmp_path / "zero.json", b"")
            except ValueError:
                zero_write_blocked = True
            assert zero_write_blocked, "atomic_write_bytes must reject 0-byte writes"

            source_file = source_dir / "song.wav"
            atomic_write_bytes(source_file, b"RIFF1234WAVE")
            assert validate_audio_file(source_file)[0]
            assert default_destination_dir(source_file) == str((source_dir / "song_Stems").resolve())

            # WAV listing determinism
            list_dir = tmp_path / "wav_list"
            list_dir.mkdir()
            for name in ("z_vocals.wav", "a_guitar.wav", "ignore.mp3"):
                atomic_write_bytes(list_dir / name, b"RIFFdata")
            listed = list_destination_wavs(list_dir)
            assert [item["name"] for item in listed] == ["a_guitar.wav", "z_vocals.wav"]
            assert [item["role"] for item in listed] == ["guitar", "vocals"]

            # Metadata preservation
            recipe = {"mix_settings": {"mix_style": "acoustic"}, "track_1_settings": {"enabled": True}}
            atomic_write_bytes(source_dir / "song.hms_recipe.json", json.dumps(recipe).encode("utf-8"))
            settings = {"vst_overrides": {"master_ceiling_db": -0.8}, "stem_overrides": {"Vocals": {"solo": True}}}
            atomic_write_bytes(source_dir / "song_MIX_SETTINGS.json", json.dumps(settings).encode("utf-8"))
            write_stem_metadata(source_file, list_dir, log_callback=lambda _: None)
            saved_recipe = json.loads((list_dir / "song.hms_recipe.json").read_text(encoding="utf-8"))
            saved_settings = json.loads((list_dir / "song_MIX_SETTINGS.json").read_text(encoding="utf-8"))
            assert saved_recipe["mix_settings"] == recipe["mix_settings"]
            assert saved_recipe["track_1_settings"] == recipe["track_1_settings"]
            assert saved_settings == settings

            # stage_pass_stems with ZIP + keyword filtering
            dl_dir = tmp_path / "dl"
            dl_dir.mkdir()
            zpath = dl_dir / "stems.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("track_vocals.wav", b"RIFFvox")
                zf.writestr("track_instrumental.wav", b"RIFFinst")
            staged = stage_pass_stems(
                tmp_path / "staged_ws",
                tmp_path / "staged_unused",
                "pass1_vocals",
                [str(zpath)],
                keep_keywords=["vocal"],
                exclude_keywords=["instrum"],
                log_callback=lambda _: None,
            )
            assert len(staged["kept"]) == 1 and len(staged["archived"]) == 1

            # Unified runner execution via mock provider (selected_stems + multipass)
            mock_runner = SequentialMVSepQueueRunner(provider=_MockPassProvider())
            dest_selected = tmp_path / "out_selected"
            start_res = mock_runner.start_selected_stems(
                api_token="test-token-123456",
                song_file_path=str(source_file),
                selected_stems=["Vocals", "Guitar"],
                quality_mode="fast",
                output_format=1,
                auto_clean=False,
                target_dir=str(dest_selected),
                free_tier_safe=True,
            )
            assert start_res["status"] == "ok", start_res
            deadline = time.monotonic() + 10.0
            while mock_runner.get_status()["running"] and time.monotonic() < deadline:
                time.sleep(0.05)
            st = mock_runner.get_status()
            assert not st["running"] and not st["error"], st
            assert st["last_job_hash"] == "mock_pass_6stem_sw_hash", st
            assert (dest_selected / "song_MIX_SETTINGS.json").is_file()
            assert (dest_selected / "song.hms_recipe.json").is_file()
            assert not list(dest_selected.glob("*.tmp"))

            dest_mp = tmp_path / "out_multipass"
            mp_res = mock_runner.start_multipass(
                api_token="test-token-123456",
                song_file_path=str(source_file),
                pass_ids=["pass1_vocals"],
                output_format=1,
                free_tier_safe=True,
                auto_clean=False,
                target_dir=str(dest_mp),
            )
            assert mp_res["status"] == "ok", mp_res
            deadline = time.monotonic() + 10.0
            while mock_runner.get_status()["running"] and time.monotonic() < deadline:
                time.sleep(0.05)
            mp_st = mock_runner.get_status()
            assert not mp_st["running"] and not mp_st["error"], mp_st
            assert mp_st["last_job_hash"] == "mock_pass1_vocals_hash", mp_st
            assert (dest_mp / "pass1_vocals_vocals.wav").is_file()

            # Phase 4C: LocalAudioSeparatorProvider & AutoFallbackSeparationProvider verification
            providers_meta = get_available_separation_providers()
            assert "mvsep_cloud" in providers_meta and "local_offline" in providers_meta and "auto_fallback" in providers_meta

            class _FakeLocalSeparator:
                def __init__(self, output_dir: str, output_format: str, model_file_dir: str) -> None:
                    self.output_dir = Path(output_dir)
                    self.loaded_model = ""

                def load_model(self, model_filename: str) -> None:
                    self.loaded_model = model_filename

                def separate(self, audio_path: str) -> List[str]:
                    f_vox = self.output_dir / "song_(Vocals).wav"
                    f_inst = self.output_dir / "song_(Instrumental).wav"
                    atomic_write_bytes(f_vox, b"RIFFlocalvox")
                    atomic_write_bytes(f_inst, b"RIFFlocalinst")
                    return [str(f_vox), str(f_inst)]

            local_provider = LocalAudioSeparatorProvider(
                model_dir=tmp_path / "models",
                separator_factory=lambda **kw: _FakeLocalSeparator(**kw),
            )
            local_runner = SequentialMVSepQueueRunner(provider=local_provider)
            dest_local = tmp_path / "out_local"
            loc_res = local_runner.start_selected_stems(
                api_token="",
                song_file_path=str(source_file),
                selected_stems=["Vocals"],
                quality_mode="fast",
                output_format=1,
                auto_clean=False,
                target_dir=str(dest_local),
                engine_mode="local_offline",
            )
            assert loc_res["status"] == "ok", loc_res
            deadline = time.monotonic() + 10.0
            while local_runner.get_status()["running"] and time.monotonic() < deadline:
                time.sleep(0.05)
            loc_st = local_runner.get_status()
            assert not loc_st["running"] and not loc_st["error"], loc_st
            assert loc_st["provider"] == "local_audio_separator"
            assert len(list_destination_wavs(dest_local)) == 1

            class _FailingCloudProvider(SeparationProvider):
                provider_id = "mvsep_cloud"

                def is_available(self) -> Tuple[bool, str]:
                    return True, "Mock failing cloud"

                def execute_pass(self, **kwargs: Any) -> Dict[str, Any]:
                    raise ConnectionError("Simulated offline network")

            auto_provider = AutoFallbackSeparationProvider(
                cloud_provider=_FailingCloudProvider(),
                local_provider=local_provider,
            )
            auto_runner = SequentialMVSepQueueRunner(provider=auto_provider)
            dest_auto = tmp_path / "out_auto_fallback"
            auto_res = auto_runner.start_selected_stems(
                api_token="tok_simulated_cloud",
                song_file_path=str(source_file),
                selected_stems=["Vocals"],
                auto_clean=False,
                target_dir=str(dest_auto),
                engine_mode="auto_fallback",
            )
            assert auto_res["status"] == "ok", auto_res
            deadline = time.monotonic() + 10.0
            while auto_runner.get_status()["running"] and time.monotonic() < deadline:
                time.sleep(0.05)
            auto_st = auto_runner.get_status()
            assert not auto_st["running"] and not auto_st["error"], auto_st
            assert len(list_destination_wavs(dest_auto)) == 1

            # Phase 5A: Colab Drive Bridge config, atomic staging, manifest validation, and local handoff
            colab_cfg_file = tmp_path / "colab_cfg.json"
            atomic_write_bytes(colab_cfg_file, json.dumps({"mvsep_api_token": "keep_me"}).encode("utf-8"))
            drive_root = tmp_path / "Simulated_Drive_HMS_Audio"
            saved_cfg = save_colab_bridge_config(
                bridge_root=str(drive_root),
                notebook_url=COLAB_NOTEBOOK_DEFAULT_URL,
                split_mode=COLAB_SPLIT_MODES[1],
                sample_rate=48000,
                open_notebook_on_split=False,
                config_path=colab_cfg_file,
                log_callback=lambda _: None,
            )
            assert saved_cfg["status"] == "ok", saved_cfg
            raw_cfg = json.loads(colab_cfg_file.read_text(encoding="utf-8"))
            assert raw_cfg["mvsep_api_token"] == "keep_me"
            loaded_cfg = load_colab_bridge_config(config_path=colab_cfg_file)
            assert loaded_cfg["split_mode"] == COLAB_SPLIT_MODES[1] and loaded_cfg["sample_rate"] == 48000

            staged_job = stage_colab_bridge_job(
                source_audio_path=source_file,
                bridge_root=drive_root,
                split_mode=COLAB_DEFAULT_SPLIT_MODE,
                sample_rate=44100,
                log_callback=lambda _: None,
            )
            assert staged_job["status"] == "ok", staged_job
            assert Path(staged_job["staged_audio_path"]).is_file()
            assert Path(staged_job["job_request_path"]).is_file()
            assert not list((drive_root / "Inbox").glob("*.tmp"))

            # Reject missing/zero-byte stems, then pass with valid non-zero WAVs
            stems_out_dir = Path(staged_job["expected_stems_dir"])
            stems_out_dir.mkdir(parents=True, exist_ok=True)
            manifest_file = Path(staged_job["expected_manifest_path"])
            manifest_payload = {
                "schema": COLAB_MANIFEST_SCHEMA,
                "song_name": staged_job["song_name"],
                "stems": ["song_vocals.wav", "song_drums.wav"],
            }
            atomic_write_bytes(manifest_file, json.dumps(manifest_payload).encode("utf-8"))
            assert not validate_colab_split_manifest(manifest_file)["ok"]
            (stems_out_dir / "song_vocals.wav").write_bytes(b"RIFFvoxdata")
            (stems_out_dir / "song_drums.wav").write_bytes(b"")
            assert not validate_colab_split_manifest(manifest_file)["ok"]
            atomic_write_bytes(stems_out_dir / "song_drums.wav", b"RIFFdrumdata")
            assert validate_colab_split_manifest(manifest_file)["ok"]

            # Block handoff inside bridge_root; succeed to isolated local folder
            assert handoff_colab_stems_to_local(
                stems_out_dir, manifest_file, drive_root / "bad_local", bridge_root=drive_root, log_callback=lambda _: None
            )["status"] == "error"
            local_out = tmp_path / "local_c_stems"
            straight_d, raw_d = resolve_raw_stems_subdir(local_out, source_file)
            assert straight_d == (local_out / "song").resolve() and raw_d == (local_out / "song" / "song_stems").resolve()
            # Prevent double-nesting if dest is already the song folder or ends with _stems
            s2, r2 = resolve_raw_stems_subdir(straight_d, source_file)
            assert s2 == straight_d and r2 == raw_d
            s3, r3 = resolve_raw_stems_subdir(raw_d, source_file)
            assert s3 == straight_d and r3 == raw_d

            handoff_res = handoff_colab_stems_to_local(
                stems_out_dir, manifest_file, raw_d, bridge_root=drive_root, source_audio_path=source_file, log_callback=lambda _: None
            )
            assert handoff_res["status"] == "ok" and handoff_res["stem_count"] == 2, handoff_res
            assert (raw_d / manifest_file.name).is_file()
            assert (stems_out_dir / "song_vocals.wav").is_file()

            # Simulate Colab moving original WAV to Done/ -> HMS moves it to straight dest folder
            done_wav = drive_root / "Done" / staged_job["source_file"]
            atomic_write_bytes(done_wav, b"RIFForiginal_mix_audio_payload")
            move_res = move_colab_done_audio_to_dest(
                bridge_root=drive_root,
                staged_filename=staged_job["source_file"],
                straight_dest_dir=straight_d,
                song_name=staged_job["song_name"],
                wait_seconds=0.0,
                log_callback=lambda _: None,
            )
            assert move_res["status"] == "ok" and move_res["moved"] is True, move_res
            assert Path(move_res["dest_path"]).parent.resolve() == straight_d
            assert Path(move_res["dest_path"]).is_file()
            assert not done_wav.exists()
            assert (stems_out_dir / "song_vocals.wav").is_file()

        print("[SUCCESS] hms_stem_engine self-test PASSED 100%.")
        return True
    except Exception:
        logger.exception("hms_stem_engine self-test failed")
        return False


def run_self_test() -> bool:
    """Backwards-compatible alias for ``run_selftest()``."""
    return run_selftest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Unified HMS stem separation engine")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    parser.add_argument("--self-test", action="store_true", help="Alias for --selftest")
    parser.add_argument("--recover-hash", default="", help="Recover files for an existing MVSep job hash")
    parser.add_argument("--out", default="", help="Destination folder for hash recovery")
    parser.add_argument("--stems", default="", help="Comma-separated stems to keep")
    args = parser.parse_args()
    if args.recover_hash:
        output = os.path.abspath(args.out or os.path.join(os.getcwd(), f"Recovered_{args.recover_hash}_Stems"))
        result = download_mvsep_job_stems(
            args.recover_hash,
            output,
            f"{output}_Unused_Passes",
            pass_id="recovered",
            keep_stems=normalize_selected_stems(args.stems.split(",") if args.stems else None),
        )
        if result.get("ok"):
            write_stem_metadata(None, output)
        sys.exit(0 if result["ok"] else 1)
    if args.selftest or args.self_test:
        sys.exit(0 if run_selftest() else 1)
    parser.print_help()
