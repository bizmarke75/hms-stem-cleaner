# Save as: C:\github\projects\hms-stem-cleaner\hms_stem_cleaner_app.py
# Launch GUI   : python.exe C:\github\projects\hms-stem-cleaner\hms_stem_cleaner_app.py
# Self-Test    : python.exe C:\github\projects\hms-stem-cleaner\hms_stem_cleaner_app.py --test-layer2b

import os
import re
import sys
import json
import time
import wave
import shutil
import argparse
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from typing import Any, Dict

# ==============================================================================
# MIX SETTINGS JSON MANAGER HOOK (AUTO-SAVE & LOAD PRESETS)
# ==============================================================================
try:
    from hms_mix_json_manager import (
        save_song_mix_json,
        load_song_mix_json,
        normalize_stem_overrides,
        normalize_stem_name,
        DEFAULT_MIX_PRESET,
    )
except Exception:
    DEFAULT_MIX_PRESET = {
        "mix_style": "heavy",
        "vocal_gate_db": -33.0,
        "bus_weights": {"Vocals": 1.08, "Rhythm": 1.04, "Music": 0.90},
        "vst_overrides": {
            "nova_music_pocket_db": -2.5,
            "mjuc_compress": 18.0,
            "mjuc_makeup": 1.5,
            "chow_rhythm_drive": 0.35,
            "master_ceiling_db": -0.3,
            "v15_deesser_max_reduction_db": 4.0,
            "v15_vocal_rider_range_db": 4.0,
        },
    }
    def save_song_mix_json(*args, **kwargs):
        return None
    def load_song_mix_json(*args, **kwargs):
        return None
    def normalize_stem_overrides(overrides):
        return overrides if isinstance(overrides, dict) else {}
    def normalize_stem_name(name):
        return re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")

from pathlib import Path
from datetime import datetime
import tkinter as tk
from tkinter import filedialog, messagebox
import numpy as np
from pedalboard import (
    Pedalboard,
    HighpassFilter,
    LowpassFilter,
    PeakFilter,
    NoiseGate,
    Compressor,
    Limiter,
    Gain,
    load_plugin
)
from pedalboard.io import AudioFile

DEFAULT_FL_PROJECTS_DIR = Path(r"C:\Users\racer\OneDrive\Documents\Image-Line\FL Studio\Projects")

# JUCE binds its message thread to the first external-plugin load; keep all VST3
# loading, resetting, and rendering on one persistent worker thread.
_VST3_HOST_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="HMS-VST3")
_VST3_HOST_THREAD_ID = None


def _vst3_host_thread(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if threading.get_ident() == _VST3_HOST_THREAD_ID:
            return function(*args, **kwargs)

        def invoke():
            global _VST3_HOST_THREAD_ID
            _VST3_HOST_THREAD_ID = threading.get_ident()
            return function(*args, **kwargs)

        return _VST3_HOST_EXECUTOR.submit(invoke).result()

    return wrapper


# ==============================================================================
# LAYER 1A: PYINSTALLER-SAFE BASE DIRECTORY RESOLVER
# ==============================================================================
def get_app_base_dir():
    """
    Returns the directory containing the running .exe (when frozen by PyInstaller)
    or the directory containing this .py script (when running from Python).
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


# ==============================================================================
# LAYER 1B: ATOMIC TEMP-FILE WAV WRITER (PREVENTS CORRUPTED RENDERS)
# ==============================================================================
def write_wav_atomic(target_wav_path, audio_buffer, samplerate, bit_depth=24):
    """
    Writes a stereo float32 NumPy buffer to a temporary staging file first,
    verifies non-zero byte integrity, and performs an OS-level atomic swap
    (os.replace) over target_wav_path so interrupted renders never corrupt files.
    """
    norm_target = os.path.normpath(target_wav_path)
    target_dir = os.path.dirname(norm_target)
    temp_wav_path = f"{norm_target}.tmp_{os.getpid()}.wav"

    print(f"[RUN] Atomic WAV Write staged -> {os.path.basename(norm_target)}")

    try:
        os.makedirs(target_dir, exist_ok=True)

        if audio_buffer.ndim == 1:
            audio_buffer = np.vstack([audio_buffer, audio_buffer])
        elif audio_buffer.shape[0] == 1:
            audio_buffer = np.vstack([audio_buffer, audio_buffer])
        elif audio_buffer.shape[0] > 2:
            audio_buffer = audio_buffer[:2, :]

        contiguous_buf = np.ascontiguousarray(audio_buffer, dtype=np.float32)

        with AudioFile(
            temp_wav_path,
            "w",
            samplerate=int(samplerate),
            num_channels=int(contiguous_buf.shape[0]),
            bit_depth=int(bit_depth)
        ) as af_temp:
            af_temp.write(contiguous_buf)

        if not os.path.exists(temp_wav_path) or os.path.getsize(temp_wav_path) <= 44:
            print(f"[ERROR] Staging WAV failed integrity check (<= 44 bytes): {temp_wav_path}")
            if os.path.exists(temp_wav_path):
                os.remove(temp_wav_path)
            return False

        os.replace(temp_wav_path, norm_target)
        size_mb = round(os.path.getsize(norm_target) / (1024 * 1024), 2)
        print(f"[SUCCESS] Atomic WAV Committed ({size_mb} MB) -> {norm_target}")
        return True

    except Exception:
        print(f"[ERROR] Atomic WAV write failed for: {norm_target}")
        print(traceback.format_exc())
        if os.path.exists(temp_wav_path):
            try:
                os.remove(temp_wav_path)
            except Exception:
                pass
        return False


# ==============================================================================
# LAYER 1C: PRE-FLIGHT SAFETY CHECKPOINT & ROLLBACK VAULT
# ==============================================================================

# ==============================================================================
# NON-PORTABLE INSTALLER PATH GUARD (%LOCALAPPDATA% WRITABLE VAULT)
# ==============================================================================
try:
    from hms_runtime_paths import resolve_hms_runtime_paths as _hms_resolve_paths
    _HMS_RUNTIME_INFO = _hms_resolve_paths() or {}
    HMS_NON_PORTABLE_VAULT_ROOT = _HMS_RUNTIME_INFO.get(
        "rollback_vault_dir",
        os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "HMS Studio Suite", "_HMS_Rollback_Vault"),
    )
except Exception:
    HMS_NON_PORTABLE_VAULT_ROOT = os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "HMS Studio Suite", "_HMS_Rollback_Vault"
    )


def create_song_checkpoint(song_dir, vault_root=None):
    """
    Creates a timestamped backup snapshot of all raw .wav stems in song_dir
    inside vault_root before any file moves or DSP overwrites happen.
    """
    if vault_root is None:
        vault_root = os.path.join(get_app_base_dir(), "_HMS_Rollback_Vault")

    norm_song_dir = os.path.normpath(song_dir)
    song_name = os.path.basename(norm_song_dir)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    snapshot_dir = os.path.join(os.path.normpath(vault_root), song_name, f"snapshot_{timestamp}")

    result = {
        "success": False,
        "song_name": song_name,
        "snapshot_dir": snapshot_dir,
        "file_count": 0
    }

    print("=" * 75)
    print(f"[RUN] Creating Pre-Flight Rollback Checkpoint for: {song_name}")
    print("=" * 75)

    if not os.path.exists(norm_song_dir):
        print(f"[ERROR] Source song folder does not exist: {norm_song_dir}")
        return result

    try:
        os.makedirs(snapshot_dir, exist_ok=True)
        backed_up_files = []

        for root, _, files in os.walk(norm_song_dir):
            rel_dir = os.path.relpath(root, norm_song_dir)
            target_sub = snapshot_dir if rel_dir == "." else os.path.join(snapshot_dir, rel_dir)

            for fname in sorted(files):
                upper_f = fname.upper()
                if upper_f.endswith(".WAV") and not any(
                    upper_f.endswith(tag) for tag in ["_CLEAN.WAV", "_GLUED.WAV", "_MASTER_MIX.WAV", "_NO_ECHO.WAV"]
                ):
                    os.makedirs(target_sub, exist_ok=True)
                    src_file = os.path.join(root, fname)
                    dst_file = os.path.join(target_sub, fname)
                    shutil.copy2(src_file, dst_file)
                    backed_up_files.append({
                        "relative_path": os.path.relpath(src_file, norm_song_dir),
                        "size_bytes": os.path.getsize(src_file)
                    })
                    print(f"[INFO]   + Vaulted raw stem: {fname}")

        manifest_path = os.path.join(snapshot_dir, "checkpoint_manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as mf:
            json.dump({
                "song_name": song_name,
                "original_song_dir": norm_song_dir,
                "timestamp": timestamp,
                "file_count": len(backed_up_files),
                "files": backed_up_files
            }, mf, indent=2)

        result["success"] = True
        result["file_count"] = len(backed_up_files)
        print(f"[SUCCESS] Checkpoint Locked ({len(backed_up_files)} stem(s)) -> {snapshot_dir}")
        return result

    except Exception:
        print(f"[ERROR] Failed creating safety checkpoint for {norm_song_dir}:")
        print(traceback.format_exc())
        return result


def restore_song_checkpoint(song_name, vault_root=None):
    """
    Restores the most recent safety checkpoint for song_name from vault_root
    back to its original directory byte-for-byte.
    """
    clear_master_render_cache()
    if vault_root is None:
        vault_root = os.path.join(get_app_base_dir(), "_HMS_Rollback_Vault")

    song_vault = os.path.join(os.path.normpath(vault_root), song_name)
    print("=" * 75)
    print(f"[RUN] Restoring Latest Rollback Checkpoint for: {song_name}")
    print("=" * 75)

    if not os.path.exists(song_vault):
        print(f"[ERROR] No rollback checkpoints found for '{song_name}' in: {song_vault}")
        return False

    try:
        snapshots = sorted([
            os.path.join(song_vault, d) for d in os.listdir(song_vault)
            if os.path.isdir(os.path.join(song_vault, d)) and d.startswith("snapshot_")
        ])
        if not snapshots:
            print(f"[ERROR] No snapshot folders inside: {song_vault}")
            return False

        latest_snap = snapshots[-1]
        manifest_path = os.path.join(latest_snap, "checkpoint_manifest.json")
        with open(manifest_path, "r", encoding="utf-8") as mf:
            manifest = json.load(mf)

        orig_dir = manifest["original_song_dir"]
        restored = 0

        for item in manifest.get("files", []):
            rel_p = item["relative_path"]
            vault_src = os.path.join(latest_snap, rel_p)
            orig_dst = os.path.join(orig_dir, rel_p)
            if os.path.exists(vault_src):
                os.makedirs(os.path.dirname(orig_dst), exist_ok=True)
                shutil.copy2(vault_src, orig_dst)
                restored += 1
                print(f"[SUCCESS] Restored stem -> {orig_dst}")

        print(f"[SUCCESS] Rollback Complete! Restored {restored} file(s) from {latest_snap}")
        return True

    except Exception:
        print(f"[ERROR] Rollback recovery failed for '{song_name}':")
        print(traceback.format_exc())
        return False


# ==============================================================================
# LAYER 2A: VST3 BINARY RESOLVER, STEM TAGGER & VERIFIED C++ CONFIGURATORS
# ==============================================================================
def resolve_vst3_binary_path(vst3_root=r"C:\Program Files\Common Files\VST3"):
    """
    Scans the Windows VST3 directory for CHOWTapeModel, TDR Nova, and MJUCjr.
    Automatically unwraps VST3 directory bundles (Contents\\x86_64-win\\*.vst3).
    """
    vst3_status = {
        "CHOWTapeModel.vst3": None,
        "TDR Nova.vst3": None,
        "MJUCjr.vst3": None
    }
    print(f"[RUN] Resolving loadable VST3 binaries in: {vst3_root}")

    if not os.path.exists(vst3_root):
        print(f"[INFO] VST3 root folder not found (will use native Pedalboard DSP): {vst3_root}")
        return vst3_status

    try:
        for root, dirs, files in os.walk(vst3_root):
            if ".vst3" in root.lower():
                continue

            for item in dirs + files:
                for target_name in vst3_status.keys():
                    if item.lower() == target_name.lower() and vst3_status[target_name] is None:
                        candidate_path = os.path.join(root, item)

                        if os.path.isdir(candidate_path):
                            inner_bin = os.path.join(candidate_path, "Contents", "x86_64-win", item)
                            if os.path.exists(inner_bin):
                                vst3_status[target_name] = inner_bin
                                print(f"[SUCCESS] Resolved Bundle Binary: {target_name} -> {inner_bin}")
                            else:
                                print(f"[ERROR] Bundle folder missing x86_64-win binary: {inner_bin}")
                        else:
                            vst3_status[target_name] = candidate_path
                            print(f"[SUCCESS] Resolved Single Binary: {target_name} -> {candidate_path}")

        return vst3_status

    except Exception:
        print("[ERROR] Exception while scanning for VST3 binaries:")
        print(traceback.format_exc())
        return vst3_status


def extract_clean_stem_tag(raw_filename, song_name, parent_folder_name=""):
    """
    Determines the HMS Bus ('Vocals', 'Rhythm', 'Music') from a raw filename
    and builds standardized filenames prefixed with the song directory name.
    """
    name_no_ext = os.path.splitext(raw_filename)[0]
    lower_name = name_no_ext.lower()
    lower_parent = parent_folder_name.lower()

    if any(k in lower_name for k in ["vocal", "vox", "lead", "backing", "choir", "acapella"]) or lower_parent == "vocals":
        bus_category = "Vocals"
        if "back" in lower_name:
            stem_role = "Backing_Vocals"
        elif "lead" in lower_name:
            stem_role = "Lead_Vocals"
        else:
            stem_role = "Vocals"
    elif any(k in lower_name for k in ["drum", "bass", "kick", "snare", "perc", "rhythm", "sub"]) or lower_parent == "rhythm":
        bus_category = "Rhythm"
        if "drum" in lower_name:
            stem_role = "Drums"
        elif "bass" in lower_name:
            stem_role = "Bass"
        else:
            stem_role = "Rhythm"
    else:
        bus_category = "Music"
        if "guitar" in lower_name or "gtr" in lower_name:
            stem_role = "Guitars"
        elif "other" in lower_name:
            stem_role = "Other_Synths"
        elif "synth" in lower_name or "keys" in lower_name or "piano" in lower_name:
            stem_role = "Synths"
        elif "inst" in lower_name or "music" in lower_name:
            stem_role = "Music"
        else:
            cleaned_custom = re.sub(r"[^a-zA-Z0-9]+", "_", name_no_ext).strip("_")
            stem_role = cleaned_custom if cleaned_custom else "Music"

    renamed_filename = f"{song_name}_{stem_role}.wav"
    dsp_cleaned_filename = f"{song_name}_{stem_role}_CLEAN.wav"
    return bus_category, renamed_filename, dsp_cleaned_filename


def load_vst3_safe(plugin_path, preset_path=None):
    """Safely loads a verified 64-bit VST3 binary path into Pedalboard."""
    if not plugin_path or not os.path.exists(plugin_path):
        print(f"[INFO] VST3 binary unavailable (skipping): {plugin_path}")
        return None

    try:
        print(f"[RUN] Loading VST3 binary: {os.path.basename(plugin_path)}...")
        plugin = load_plugin(plugin_path)
        print(f"[SUCCESS] Initialized VST3: {plugin.name}")

        if preset_path and os.path.exists(preset_path):
            with open(preset_path, "rb") as f:
                plugin.preset_data = f.read()
            print(f"[SUCCESS] Applied preset to {plugin.name}")

        return plugin

    except Exception:
        print(f"[ERROR] Failed to load VST3 at: {plugin_path}")
        print(traceback.format_exc())
        return None


def set_lever_exact(plugin, key, value):
    """
    Sets an exact verified C++ parameter key on a VST3 plugin, reads back the
    new state from the C++ host, and logs [SUCCESS] or [ERROR].
    """
    if plugin is None:
        return False
    if key not in plugin.parameters:
        print(f"[ERROR]   [{plugin.name}] Key '{key}' not found in plugin.parameters!")
        return False

    try:
        before = getattr(plugin, key)
        setattr(plugin, key, value)
        after = getattr(plugin, key)
        print(f"[SUCCESS] [{plugin.name:<13}] {key:<26}: {str(before):<10} -> {str(after)}")
        return True
    except Exception as e:
        print(f"[ERROR]   [{plugin.name:<13}] Failed setting '{key}' = {value}: {e}")
        return False


def configure_chow_tape(chow_plugin, drive=0.38, sat=0.45, dry_wet=45.0, bass=0.15, treble=0.10):
    """
    Applies verified C++ parameter keys to CHOWTapeModel.vst3.
    Disables playhead loss comb-filtering and wow/flutter pitch drift to keep buses 100% phase-locked.
    """
    if chow_plugin is None:
        return 0
    applied = 0
    levers = [
        ("wow_flutter_on_off", False),
        ("loss_on_off", False),
        ("flutter_depth", 0.0),
        ("wow_depth", 0.0),
        ("tape_on_off", True),
        ("tape_drive", float(drive)),
        ("tape_saturation", float(sat)),
        ("tone_on_off", True),
        ("tone_bass", float(bass)),
        ("tone_treble", float(treble)),
        ("dry_wet", float(dry_wet))
    ]
    for k, v in levers:
        if set_lever_exact(chow_plugin, k, v):
            applied += 1
    return applied


def configure_mjucjr(mjuc_plugin, compress_db=22.0, makeup_db=2.0, timing_mode="fast"):
    """Applies verified C++ parameter keys to Klanghelm MJUCjr.vst3."""
    if mjuc_plugin is None:
        return 0
    applied = 0
    for k, v in [("compress", float(compress_db)), ("makeup", float(makeup_db)), ("timing", str(timing_mode))]:
        if set_lever_exact(mjuc_plugin, k, v):
            applied += 1
    return applied


def configure_tdr_nova(nova_plugin, role="Vocals", pocket_gain_db=-2.5):
    """
    Applies verified C++ Dynamic EQ & Filter settings to TDR Nova.vst3
    tailored specifically for 'Vocals', 'Music', or 'Master'.
    """
    if nova_plugin is None:
        return 0
    applied = 0

    if role == "Vocals":
        levers = [
            ("hp_active", True), ("hp_frequency_hz", 95.0),
            ("band_1_active", True), ("band_1_frequency_hz", 360.0), ("band_1_q", 1.8),
            ("band_1_gain_db", -2.5), ("band_1_dyn", "On"), ("band_1_threshold_db", -20.0), ("band_1_ratio", 2.5),
            ("band_3_active", True), ("band_3_frequency_hz", 3200.0), ("band_3_q", 2.2),
            ("band_3_gain_db", 0.0), ("band_3_dyn", "On"), ("band_3_threshold_db", -18.0), ("band_3_ratio", 2.5),
            ("band_4_active", True), ("band_4_frequency_hz", 6500.0), ("band_4_q", 1.2),
            ("band_4_gain_db", 0.0), ("band_4_dyn", "On"), ("band_4_threshold_db", -22.0), ("band_4_ratio", 3.0)
        ]
    elif role == "Music":
        levers = [
            ("hp_active", True), ("hp_frequency_hz", 115.0),
            ("band_2_active", True), ("band_2_frequency_hz", 320.0), ("band_2_q", 1.4),
            ("band_2_gain_db", -1.5), ("band_2_dyn", "On"), ("band_2_threshold_db", -18.0), ("band_2_ratio", 2.2),
            ("band_3_active", True), ("band_3_frequency_hz", 2200.0), ("band_3_q", 1.2),
            ("band_3_gain_db", float(pocket_gain_db)), ("band_3_dyn", "On"), ("band_3_threshold_db", -18.0), ("band_3_ratio", 2.0)
        ]
    else:  # Master
        levers = [
            ("hp_active", True), ("hp_frequency_hz", 28.0),
            ("band_2_active", True), ("band_2_frequency_hz", 280.0), ("band_2_q", 1.2),
            ("band_2_gain_db", 0.0), ("band_2_dyn", "On"), ("band_2_threshold_db", -16.0), ("band_2_ratio", 1.6),
            ("wide_band_dyn", True), ("wide_band_threshold_db", -16.0), ("wide_band_ratio", 1.5)
        ]

    for k, v in levers:
        if set_lever_exact(nova_plugin, k, v):
            applied += 1
    return applied


# ==============================================================================
# LAYER 2B: DRY-RUN PLANNER, ANTI-ECHO DSP ENGINE, MASTER MIXER & AI AUTO-TUNER
# ==============================================================================
def _strip_song_dir_suffix(raw_dir_name: str) -> str:
    """Sanitize a song folder basename and strip trailing ``_stems``/``_raw_stems``/``_cleaned`` suffixes."""
    cleaned = re.sub(r"[^a-zA-Z0-9_\-]+", "_", str(raw_dir_name or "")).strip("_")
    stripped = re.sub(r"(?:_raw_stems|_stems|_cleaned)+$", "", cleaned, flags=re.IGNORECASE).strip("_")
    return stripped or cleaned or "HMS_Song"


def scan_and_plan_dry_run(source_dir, dest_root=None, vst3_root=r"C:\Program Files\Common Files\VST3", vocal_gate_db=-36.0):
    """
    Performs a read-only audit of source_dir, extracts the song name from the
    directory name, resolves VST3 binaries, and maps all stem target paths.
    """
    norm_source = os.path.normpath(source_dir)
    raw_dir_name = os.path.basename(norm_source)
    song_name = _strip_song_dir_suffix(raw_dir_name)

    if dest_root is None:
        parent_dir = os.path.dirname(norm_source)
        dest_song_dir = os.path.join(parent_dir, f"{song_name}_Cleaned")
    else:
        norm_dest_root = os.path.normpath(dest_root)
        if os.path.basename(norm_dest_root).lower() == f"{song_name.lower()}_cleaned":
            dest_song_dir = norm_dest_root
        else:
            dest_song_dir = os.path.join(norm_dest_root, f"{song_name}_Cleaned")

    print("=" * 75)
    print(f"[RUN] Starting HMS Dry-Run Audit")
    print(f"[INFO] Source Directory : {norm_source}")
    print(f"[INFO] Detected Song    : {song_name}")
    print(f"[INFO] Dest Song Dir    : {dest_song_dir}")
    print(f"[INFO] Vocal Gate Level : {vocal_gate_db:.1f} dB")
    print("=" * 75)

    manifest = {
        "source_dir_exists": False,
        "song_name": song_name,
        "source_dir": norm_source,
        "dest_song_dir": dest_song_dir,
        "vst3_status": resolve_vst3_binary_path(vst3_root),
        "valid_stems": []
    }

    try:
        if not os.path.exists(norm_source):
            print(f"[ERROR] Source stem directory does not exist: {norm_source}")
            return manifest
        manifest["source_dir_exists"] = True

        bus_blueprints = {
            "Vocals": [
                "HPF(95Hz)",
                f"NoiseGate({vocal_gate_db:.1f}dB)",
                "TDR Nova(DynEQ: 360Hz/3.2kHz/6.5kHz)",
                "MJUCjr(Variable-Mu)",
                "Compressor(2.0:1)",
                "Limiter(-1.0dB)"
            ],
            "Rhythm": [
                "HPF(30Hz)",
                "NoiseGate(-42dB)",
                "CHOWTape(LossOff/FlutterOff)",
                "Compressor(3.5:1)",
                "Limiter(-0.5dB)"
            ],
            "Music": [
                "HPF(115Hz)",
                "TDR Nova(DynEQ: 320Hz Mud + 2.2kHz VocalPocket)",
                "CHOWTape(LossOff/FlutterOff)",
                "Compressor(2.0:1)",
                "Limiter(-1.0dB)"
            ]
        }

        used_filenames = {}

        for root, _, files in os.walk(norm_source):
            parent_folder = os.path.basename(root)
            for fname in sorted(files):
                upper_f = fname.upper()
                if upper_f.endswith(".WAV") and not any(
                    upper_f.endswith(tag) for tag in ["_CLEAN.WAV", "_GLUED.WAV", "_MASTER_MIX.WAV", "_NO_ECHO.WAV"]
                ):
                    in_wav = os.path.join(root, fname)
                    bus_cat, renamed_wav, cleaned_wav = extract_clean_stem_tag(fname, song_name, parent_folder)

                    if renamed_wav in used_filenames:
                        used_filenames[renamed_wav] += 1
                        idx = used_filenames[renamed_wav]
                        base_r, ext_r = os.path.splitext(renamed_wav)
                        renamed_wav = f"{base_r}_{idx}{ext_r}"
                        cleaned_wav = f"{base_r}_{idx}_CLEAN{ext_r}"
                    else:
                        used_filenames[renamed_wav] = 1

                    dest_bus_folder = os.path.join(dest_song_dir, bus_cat)
                    renamed_dest_path = os.path.join(dest_bus_folder, renamed_wav)
                    cleaned_dest_path = os.path.join(dest_bus_folder, cleaned_wav)
                    size_mb = round(os.path.getsize(in_wav) / (1024 * 1024), 2)

                    stem_entry = {
                        "song_name": song_name,
                        "bus": bus_cat,
                        "original_filename": fname,
                        "renamed_filename": renamed_wav,
                        "cleaned_filename": cleaned_wav,
                        "source_path": in_wav,
                        "dest_bus_folder": dest_bus_folder,
                        "renamed_dest_path": renamed_dest_path,
                        "cleaned_dest_path": cleaned_dest_path,
                        "size_mb": size_mb,
                        "planned_chain": bus_blueprints[bus_cat]
                    }
                    manifest["valid_stems"].append(stem_entry)

                    print(f"[DRY-RUN] [{bus_cat}] '{fname}' ({size_mb} MB)")
                    print(f"          Renamed Raw -> {renamed_dest_path}")
                    print(f"          Cleaned DSP -> {cleaned_dest_path}")

        print(f"[SUCCESS] Dry-Run Audit Complete: {len(manifest['valid_stems'])} stem(s) mapped for '{song_name}'.")
        return manifest

    except Exception:
        print(f"[ERROR] Exception during dry-run scan of {norm_source}:")
        print(traceback.format_exc())
        return manifest


VOCAL_GATE_BYPASS_DB = -55.0
VOCAL_GATE_GENTLE_DB = -42.0


def resolve_gate_profile(vocal_gate_db: float) -> Dict[str, Any]:
    """Compute reverb-safe pre-VST3, post-glue, and rhythm noise-gate parameters.

    Args:
        vocal_gate_db: User vocal gate threshold in dBFS (clamped to [-60.0, -18.0]).

    Returns:
        Dict describing whether each gate stage is active and its threshold, ratio,
        attack_ms, and release_ms so baked-in reverb tails are never guillotined by
        a hardcoded post-glue threshold.
    """
    gate = max(-60.0, min(-18.0, float(vocal_gate_db)))
    if gate <= VOCAL_GATE_BYPASS_DB:
        return {
            "mode": "bypass",
            "vocal_gate_db": gate,
            "vocal_pre": None,
            "vocal_post": None,
            "rhythm": None,
        }
    if gate <= VOCAL_GATE_GENTLE_DB:
        return {
            "mode": "gentle",
            "vocal_gate_db": gate,
            "vocal_pre": {
                "threshold_db": gate,
                "ratio": 1.8,
                "attack_ms": 2.0,
                "release_ms": 260.0,
            },
            "vocal_post": None,
            "rhythm": {
                "threshold_db": round(min(-42.0, gate - 4.0), 1),
                "ratio": 1.8,
                "attack_ms": 1.5,
                "release_ms": 180.0,
            },
        }
    return {
        "mode": "standard",
        "vocal_gate_db": gate,
        "vocal_pre": {
            "threshold_db": gate,
            "ratio": 2.5,
            "attack_ms": 2.0,
            "release_ms": 160.0,
        },
        "vocal_post": {
            "threshold_db": round(min(-30.0, gate + 2.0), 1),
            "ratio": 2.2,
            "attack_ms": 1.5,
            "release_ms": 160.0,
        },
        "rhythm": {
            "threshold_db": -42.0,
            "ratio": 2.0,
            "attack_ms": 1.0,
            "release_ms": 120.0,
        },
    }


def build_hms_bus_chain(bus_category, vst3_status, preset_map=None, vocal_gate_db=-36.0, vst_overrides=None):
    """
    Builds the Anti-Echo Dry Studio DSP chain for 'Vocals', 'Rhythm', or 'Music'
    using verified C++ VST3 parameter bindings and optional AI overrides.
    """
    print(f"[RUN] Building Anti-Echo DSP chain for bus: [{bus_category}]")
    board = Pedalboard()
    preset_map = preset_map or {}
    vst_overrides = vst_overrides or {}
    gate_profile = resolve_gate_profile(vocal_gate_db)

    try:
        nova_path = vst3_status.get("TDR Nova.vst3")
        mjuc_path = vst3_status.get("MJUCjr.vst3")
        chow_path = vst3_status.get("CHOWTapeModel.vst3")

        if bus_category == "Vocals":
            board.append(HighpassFilter(cutoff_frequency_hz=95.0))
            v_pre = gate_profile["vocal_pre"]
            if v_pre is not None:
                print(
                    f"[INFO]   Configuring Vocals NoiseGate Threshold = {v_pre['threshold_db']:.1f} dB "
                    f"(ratio={v_pre['ratio']}, release={v_pre['release_ms']:.0f} ms, mode={gate_profile['mode']})"
                )
                board.append(
                    NoiseGate(
                        threshold_db=v_pre["threshold_db"],
                        ratio=v_pre["ratio"],
                        attack_ms=v_pre["attack_ms"],
                        release_ms=v_pre["release_ms"],
                    )
                )
            else:
                print(
                    f"[INFO]   Vocals NoiseGate BYPASSED (Gate={gate_profile['vocal_gate_db']:.1f} dB <= "
                    f"{VOCAL_GATE_BYPASS_DB:.1f} dB — preserving baked-in reverb tails)"
                )

            nova_inst = load_vst3_safe(nova_path, preset_map.get(("Vocals", "TDR Nova.vst3")))
            if nova_inst:
                configure_tdr_nova(nova_inst, role="Vocals")
                board.append(nova_inst)
            else:
                board.append(PeakFilter(cutoff_frequency_hz=360.0, gain_db=-3.0, q=1.8))
                board.append(PeakFilter(cutoff_frequency_hz=4200.0, gain_db=-1.5, q=2.2))

            mjuc_inst = load_vst3_safe(mjuc_path, preset_map.get(("Vocals", "MJUCjr.vst3")))
            if mjuc_inst:
                comp_val = vst_overrides.get("mjuc_compress", 22.0)
                mkup_val = vst_overrides.get("mjuc_makeup", 2.0)
                configure_mjucjr(mjuc_inst, compress_db=comp_val, makeup_db=mkup_val, timing_mode="fast")
                board.append(mjuc_inst)

            board.append(Compressor(threshold_db=-14.0, ratio=2.0, attack_ms=8.0, release_ms=90.0))
            board.append(Limiter(threshold_db=-1.0, release_ms=50.0))

        elif bus_category == "Rhythm":
            board.append(HighpassFilter(cutoff_frequency_hz=30.0))
            r_gate = gate_profile["rhythm"]
            if r_gate is not None:
                print(
                    f"[INFO]   Configuring Rhythm NoiseGate Threshold = {r_gate['threshold_db']:.1f} dB "
                    f"(release={r_gate['release_ms']:.0f} ms)"
                )
                board.append(
                    NoiseGate(
                        threshold_db=r_gate["threshold_db"],
                        ratio=r_gate["ratio"],
                        attack_ms=r_gate["attack_ms"],
                        release_ms=r_gate["release_ms"],
                    )
                )
            else:
                print("[INFO]   Rhythm NoiseGate BYPASSED (preserve-tails mode active)")

            chow_inst = load_vst3_safe(chow_path, preset_map.get(("Rhythm", "CHOWTapeModel.vst3")))
            if chow_inst:
                r_drive = vst_overrides.get("chow_rhythm_drive", 0.38)
                configure_chow_tape(chow_inst, drive=r_drive, sat=0.45, dry_wet=45.0, bass=0.15, treble=0.10)
                board.append(chow_inst)

            board.append(Compressor(threshold_db=-14.0, ratio=3.5, attack_ms=15.0, release_ms=50.0))
            board.append(Limiter(threshold_db=-0.5, release_ms=40.0))

        elif bus_category == "Music":
            board.append(HighpassFilter(cutoff_frequency_hz=115.0))
            pocket_db = vst_overrides.get("nova_music_pocket_db", -2.5)

            nova_inst = load_vst3_safe(nova_path, preset_map.get(("Music", "TDR Nova.vst3")))
            if nova_inst:
                configure_tdr_nova(nova_inst, role="Music", pocket_gain_db=pocket_db)
                board.append(nova_inst)
            else:
                board.append(PeakFilter(cutoff_frequency_hz=2200.0, gain_db=float(pocket_db), q=1.2))

            chow_inst = load_vst3_safe(chow_path, preset_map.get(("Music", "CHOWTapeModel.vst3")))
            if chow_inst:
                configure_chow_tape(chow_inst, drive=0.30, sat=0.35, dry_wet=35.0, bass=0.0, treble=0.08)
                board.append(chow_inst)

            board.append(Compressor(threshold_db=-15.0, ratio=2.0, attack_ms=20.0, release_ms=100.0))
            board.append(Limiter(threshold_db=-1.0, release_ms=50.0))

        print(f"[SUCCESS] [{bus_category}] Anti-Echo Chain ready ({len(board)} processors).")
        return board

    except Exception:
        print(f"[ERROR] Exception while assembling DSP chain for bus: {bus_category}")
        print(traceback.format_exc())
        return board


def filter_valid_bus_stems(bus_name, clean_wav_paths, min_rms_db=-50.0):
    """
    Rejects silent or ghost-echo residue stems (< -50 dB RMS) and drops
    redundant composite stems ('*_Music_CLEAN.wav' or '*_Vocals_CLEAN.wav')
    when specific stems ('Guitars', 'Lead_Vocals') are present.
    """
    valid_stems = []
    print(f"[RUN] Auditing {len(clean_wav_paths)} candidate stem(s) in [{bus_name}] (Min RMS: {min_rms_db} dB)...")

    for path in clean_wav_paths:
        fname = os.path.basename(path)
        try:
            with AudioFile(path) as af:
                buf = af.read(af.frames)
            rms_val = np.sqrt(np.mean(buf.astype(np.float64) ** 2))
            rms_db = round(float(20 * np.log10(rms_val + 1e-9)), 2)

            if rms_db < min_rms_db:
                print(f"[INFO]   - SKIPPING Ghost/Silent Stem '{fname}' (RMS: {rms_db} dB < {min_rms_db} dB)")
                continue

            print(f"[SUCCESS] + KEEPING Active Stem '{fname}' (RMS: {rms_db} dB)")
            valid_stems.append(path)
        except Exception:
            print(f"[ERROR] Failed reading stem '{fname}':")
            print(traceback.format_exc())

    if bus_name == "Music" and len(valid_stems) > 1:
        specific_stems = [
            p for p in valid_stems
            if not re.search(r"_MUSIC(_\d+)?_CLEAN\.WAV$", os.path.basename(p).upper())
        ]
        if specific_stems and len(specific_stems) < len(valid_stems):
            print("[INFO]   - Dropping redundant composite '*_Music_CLEAN.wav' to prevent double-summing echo!")
            valid_stems = specific_stems

    if bus_name == "Vocals" and len(valid_stems) > 1:
        has_lead = any("LEAD_VOCALS" in os.path.basename(p).upper() for p in valid_stems)
        if has_lead:
            filtered_vox = [
                p for p in valid_stems
                if not re.search(r"_VOCALS(_\d+)?_CLEAN\.WAV$", os.path.basename(p).upper())
            ]
            if filtered_vox:
                print("[INFO]   - Dropping redundant composite '*_Vocals_CLEAN.wav' because Lead_Vocals is present!")
                valid_stems = filtered_vox

    return valid_stems


def _stem_console_name(wav_path, song_name, bus_name):
    name = os.path.splitext(os.path.basename(wav_path))[0]
    name = re.sub(r"_CLEAN$", "", name, flags=re.IGNORECASE)
    if song_name and name.lower().startswith(song_name.lower() + "_"):
        name = name[len(song_name) + 1:]
    if name.lower().startswith(bus_name.lower() + "_"):
        name = name[len(bus_name) + 1:]
    return normalize_stem_name(name) or normalize_stem_name(os.path.basename(wav_path))


def _stem_console_settings(stem_overrides, stem_name):
    """Resolve stem settings across singular/plural preset and filename names."""
    stem_overrides = stem_overrides if isinstance(stem_overrides, dict) else {}
    candidates = [stem_name]
    if stem_name.endswith("s"):
        candidates.append(stem_name[:-1])
    else:
        candidates.append(stem_name + "s")
    candidates.extend((
        "guitar" if stem_name in ("guitars", "guitar") else "",
        "guitars" if stem_name in ("guitars", "guitar") else "",
        "vocal" if stem_name in ("vocals", "vocal") else "",
        "vocals" if stem_name in ("vocals", "vocal") else "",
        "drum" if stem_name in ("drums", "drum") else "",
        "drums" if stem_name in ("drums", "drum") else "",
        "synth" if stem_name in ("synths", "synth") else "",
        "synths" if stem_name in ("synths", "synth") else "",
        "other_synth" if stem_name in ("other_synths", "other_synth") else "",
        "other_synths" if stem_name in ("other_synths", "other_synth") else "",
    ))
    for candidate in candidates:
        if candidate and candidate in stem_overrides:
            return stem_overrides[candidate]
    return {}


def _apply_stem_console(audio, sample_rate, settings):
    """Apply one stem's clean, lightweight console processing before bus glue."""
    if not settings:
        return audio
    nyquist = float(sample_rate) / 2.0
    hpf = float(settings.get("hpf_hz", 20.0))
    lpf = float(settings.get("lpf_hz", 20000.0))
    width = float(settings.get("width_pct", 100.0)) / 100.0
    pan = max(-1.0, min(1.0, float(settings.get("pan", 0.0))))
    gain_db = float(settings.get("gain_db", 0.0))
    if hpf <= 20.5 and lpf >= 19950.0 and width == 1.0 and pan == 0.0 and gain_db == 0.0:
        return audio

    output = np.ascontiguousarray(audio, dtype=np.float32)
    if hpf > 20.5 and hpf < nyquist:
        from scipy.signal import butter, sosfilt
        output = sosfilt(butter(2, hpf, btype="highpass", fs=sample_rate, output="sos"), output, axis=-1)
    if lpf < 19950.0 and lpf < nyquist:
        from scipy.signal import butter, sosfilt
        output = sosfilt(butter(2, lpf, btype="lowpass", fs=sample_rate, output="sos"), output, axis=-1)

    if output.shape[0] >= 2:
        mid = 0.5 * (output[0] + output[1])
        side = 0.5 * (output[0] - output[1]) * width
        output[0] = mid + side
        output[1] = mid - side
        output[0] *= 1.0 - max(0.0, pan)
        output[1] *= 1.0 + min(0.0, pan)

    gain = 10.0 ** (gain_db / 20.0)
    output *= gain
    return np.ascontiguousarray(output, dtype=np.float32)


def resum_clean_stems_with_overrides(
    song_dir,
    stem_overrides=None,
    song_name=None,
    log_callback=print,
    write_glued_files=True,
):
    """
    Re-load individual *_CLEAN.wav stems, apply Track 3 console settings, and
    atomically refresh each bus *_GLUED.wav before a glue-only master render.
    """
    norm_song_dir = os.path.normpath(song_dir)
    stem_overrides = normalize_stem_overrides(stem_overrides)
    if not song_name:
        song_name = os.path.basename(norm_song_dir)

    bus_buffers = {}
    bus_file_paths = []
    target_sr = None
    global_max_frames = 0

    active_solo = set()
    if os.path.isdir(norm_song_dir):
        for bus_name in ("Vocals", "Rhythm", "Music"):
            bus_dir = os.path.join(norm_song_dir, bus_name)
            if not os.path.isdir(bus_dir):
                continue
            for fname in sorted(os.listdir(bus_dir)):
                if fname.lower().endswith(".wav") and fname.upper().endswith("_CLEAN.WAV"):
                    stem_name = _stem_console_name(
                        os.path.join(bus_dir, fname),
                        song_name,
                        bus_name,
                    )
                    stem_settings = _stem_console_settings(stem_overrides, stem_name)
                    if stem_settings.get("solo", False):
                        active_solo.add(stem_name)

    try:
        for bus_name in ("Vocals", "Rhythm", "Music"):
            bus_dir = os.path.join(norm_song_dir, bus_name)
            clean_wavs = []
            if os.path.isdir(bus_dir):
                clean_wavs = [
                    os.path.join(bus_dir, fname)
                    for fname in sorted(os.listdir(bus_dir))
                    if fname.lower().endswith(".wav")
                    and fname.upper().endswith("_CLEAN.WAV")
                ]

            if not clean_wavs:
                cached_matches = sorted([
                    os.path.join(norm_song_dir, fname)
                    for fname in os.listdir(norm_song_dir)
                    if fname.lower().endswith("_glued.wav")
                    and f"_{bus_name.lower()}_" in f"_{fname.lower()}_"
                ]) if os.path.isdir(norm_song_dir) else []
                if cached_matches:
                    log_callback(
                        f"[WARNING] No *_CLEAN.wav stems found for [{bus_name}]; "
                        f"falling back to cached {os.path.basename(cached_matches[0])} "
                        "because per-stem overrides cannot be applied."
                    )
                    cached_path = cached_matches[0]
                    with AudioFile(cached_path) as af:
                        buf = af.read(af.frames)
                        cached_sr = int(af.samplerate)
                    if buf.ndim == 1 or buf.shape[0] == 1:
                        buf = np.vstack([buf, buf])
                    elif buf.shape[0] > 2:
                        buf = buf[:2, :]
                    if target_sr is None:
                        target_sr = cached_sr
                    n_frames = buf.shape[1]
                    bus_sum = np.zeros((2, n_frames), dtype=np.float32)
                    bus_sum[:, :buf.shape[1]] = buf[:, :buf.shape[1]]
                    global_max_frames = max(global_max_frames, n_frames)
                    bus_buffers[bus_name] = np.ascontiguousarray(bus_sum, dtype=np.float32)
                    bus_file_paths.append(cached_path)
                    continue
                log_callback(f"[INFO] No *_CLEAN.wav or cached bus WAV found for [{bus_name}].")
                continue

            kept_wavs = filter_valid_bus_stems(bus_name, clean_wavs, min_rms_db=-50.0)
            if not kept_wavs:
                log_callback(f"[WARNING] No valid *_CLEAN.wav stems found for [{bus_name}] after filtering.")
                continue

            discovered = [
                (wav_path, _stem_console_name(wav_path, song_name, bus_name))
                for wav_path in kept_wavs
            ]
            active_wavs = []
            for wav_path, stem_name in discovered:
                settings = _stem_console_settings(stem_overrides, stem_name)
                if settings.get("mute", False):
                    log_callback(f"[INFO] Skipping {stem_name} ({bus_name}) due to per-stem mute.")
                    continue
                stem_is_solo = any(
                    stem_name == solo_name
                    or (stem_name.endswith("s") and stem_name[:-1] == solo_name)
                    or (solo_name.endswith("s") and solo_name[:-1] == stem_name)
                    for solo_name in active_solo
                )
                if active_solo and not stem_is_solo:
                    log_callback(f"[INFO] Skipping {stem_name} ({bus_name}) due to per-stem solo.")
                    continue
                active_wavs.append((wav_path, stem_name))

            if not active_wavs:
                log_callback(f"[ERROR] All stems are muted or excluded by solo in [{bus_name}].")
                continue

            for wav_path, _stem_name in active_wavs:
                with AudioFile(wav_path) as af:
                    if target_sr is None:
                        target_sr = int(af.samplerate)
                    global_max_frames = max(global_max_frames, int(af.frames))

            bus_sum = np.zeros((2, global_max_frames), dtype=np.float32)
            for wav_path, stem_name in active_wavs:
                with AudioFile(wav_path) as af:
                    buf = af.read(af.frames)
                    stem_sr = int(af.samplerate)
                if buf.ndim == 1 or buf.shape[0] == 1:
                    buf = np.vstack([buf, buf])
                elif buf.shape[0] > 2:
                    buf = buf[:2, :]
                buf = _apply_stem_console(
                    buf,
                    stem_sr,
                    _stem_console_settings(stem_overrides, stem_name),
                )
                n_frames = min(buf.shape[1], global_max_frames)
                bus_sum[:, :n_frames] += buf[:, :n_frames].astype(np.float32)

            if len(active_wavs) > 1:
                bus_sum *= 0.75

            bus_buffers[bus_name] = np.ascontiguousarray(bus_sum, dtype=np.float32)
            bus_file_path = os.path.join(norm_song_dir, f"{song_name}_{bus_name}_GLUED.wav")
            if write_glued_files:
                if write_wav_atomic(bus_file_path, bus_buffers[bus_name], target_sr, bit_depth=24):
                    bus_file_paths.append(bus_file_path)
                else:
                    log_callback(f"[ERROR] Failed atomically refreshing [{bus_name}] glued bus.")
            else:
                bus_file_paths.append(bus_file_path)

        return {
            "bus_buffers": bus_buffers,
            "glued_bus_paths": bus_file_paths,
            "target_sr": target_sr,
            "global_max_frames": global_max_frames,
        }
    except Exception:
        log_callback("[ERROR] Failed resumming clean stems with per-stem overrides:")
        log_callback(traceback.format_exc())
        return {
            "bus_buffers": {},
            "glued_bus_paths": [],
            "target_sr": target_sr,
            "global_max_frames": global_max_frames,
        }


def render_null_diff_wav(raw_path, clean_path, out_path):
    """Write a 24-bit, length-aligned RAW minus CLEAN audition file."""
    with AudioFile(raw_path) as raw_file:
        raw = raw_file.read(raw_file.frames)
        raw_sr = int(raw_file.samplerate)
    with AudioFile(clean_path) as clean_file:
        clean = clean_file.read(clean_file.frames)
        clean_sr = int(clean_file.samplerate)
    if raw_sr != clean_sr:
        raise ValueError(f"Null-diff sample rates differ: RAW={raw_sr}, CLEAN={clean_sr}.")

    def stereo(buffer):
        if buffer.ndim == 1 or buffer.shape[0] == 1:
            return np.vstack((buffer.reshape(-1), buffer.reshape(-1)))
        return buffer[:2]

    raw = stereo(raw)
    clean = stereo(clean)
    frames = min(raw.shape[1], clean.shape[1])
    difference = np.ascontiguousarray(raw[:, :frames] - clean[:, :frames], dtype=np.float32)
    if not write_wav_atomic(out_path, difference, samplerate=raw_sr, bit_depth=24):
        raise OSError(f"Could not write null-diff WAV: {out_path}")
    return {
        "output_path": os.path.normpath(out_path),
        "sample_rate": raw_sr,
        "frames": frames,
    }



# ==============================================================================
# MIX STYLE MODE SWITCH (AUTO / ACOUSTIC DYNAMIC ROCK / HEAVY METAL)
# ==============================================================================
HMS_MIX_STYLE_ACTIVE = "auto"
HMS_MIX_MODES = {
    "Auto-Detect (Smart Telemetry)": "auto",
    "Acoustic / Dynamic Rock (Preserve Center Guitars)": "acoustic",
    "Heavy Metal / Industrial (Nu-Metal Wall & Mid/Side Pocket)": "heavy",
}


def resolve_hms_mix_style(song_dir, requested_mode=None):
    """
    Resolves 'auto' mode into either 'acoustic' or 'heavy' by checking the song
    folder name and measuring Mid vs. Side energy on Guitar/Music stems.
    """
    mode = (requested_mode or HMS_MIX_STYLE_ACTIVE or "auto").lower()
    if mode in ("acoustic", "heavy"):
        return mode

    if song_dir and os.path.isdir(song_dir):
        lower_dir = os.path.basename(os.path.normpath(song_dir)).lower()
        if any(k in lower_dir for k in ("acoustic", "unplugged", "solo", "ballad", "folk")):
            print("[INFO] [MODE AUTO-DETECT] Filename keyword matched -> ACOUSTIC / DYNAMIC ROCK mode.")
            return "acoustic"

        try:
            for r, _, files in os.walk(song_dir):
                for fn in files:
                    if fn.lower().endswith(".wav") and any(
                        g in fn.lower() for g in ("guitar", "other", "music", "acoustic")
                    ):
                        with AudioFile(os.path.join(r, fn)) as af:
                            buf = af.read(min(af.frames, int(af.samplerate * 60)))
                        if buf.shape[0] >= 2:
                            mid_rms = np.sqrt(np.mean((0.5 * (buf[0] + buf[1])) ** 2) + 1e-12)
                            side_rms = np.sqrt(np.mean((0.5 * (buf[0] - buf[1])) ** 2) + 1e-12)
                            if float(20.0 * np.log10(mid_rms / side_rms)) > 3.5:
                                print("[INFO] [MODE AUTO-DETECT] Center-dominant Guitar stem -> ACOUSTIC / DYNAMIC ROCK mode.")
                                return "acoustic"
        except Exception:
            pass

    print("[INFO] [MODE AUTO-DETECT] Wide stereo Guitar/Music wall -> HEAVY METAL / INDUSTRIAL mode.")
    return "heavy"


def suppress_vocal_bleed_in_music(music_buf, vocals_buf, sr, max_duck_db=-3.2):
    # HMS_V15_TRACK1_INTEGRATED_MARKER
    """
    v1.5.0 Track 1: Voice-Activated Dynamic Music Ducking (Solo-Safe Carving).
    Replaces static full-song Mid cutting with a smoothed sidechain envelope driven
    by the isolated Vocals stem so instrumental drops keep 100% full guitar weight.
    Expects and returns Pedalboard stereo arrays of shape (2, N).
    """
    if HMS_MIX_STYLE_ACTIVE == 'acoustic':
        print('[INFO] [ACOUSTIC MODE] Bypassing Mid-channel guitar carve to preserve centered guitars & solos.')
        return music_buf

    print("[RUN] [v1.5.0 Track 1] Applying Voice-Activated Dynamic Music Ducking to [Music] bus...")
    try:
        from hms_dsp_v15_core import apply_voice_activated_music_ducking

        # Transpose Pedalboard (2, N) -> Core DSP (N, 2)
        music_nx2 = np.ascontiguousarray(music_buf[:2, :].T, dtype=np.float32)
        vocals_nx2 = np.ascontiguousarray(vocals_buf[:2, :].T, dtype=np.float32)

        duck_depth = -abs(float(max_duck_db))
        ducked_nx2, _ = apply_voice_activated_music_ducking(
            music_stereo=music_nx2,
            vocals_stereo=vocals_nx2,
            sample_rate=int(sr),
            threshold_db=-34.0,
            knee_range_db=18.0,
            max_duck_db=duck_depth,
            attack_ms=15.0,
            release_ms=140.0,
            band_low_hz=350.0,
            band_high_hz=3600.0,
            side_duck_ratio=0.30,
        )
        result = np.ascontiguousarray(ducked_nx2.T, dtype=np.float32)
        print("[SUCCESS] [v1.5.0 Track 1] Voice-Activated Dynamic Ducking applied to [Music] bus.")
        return result
    except Exception:
        print("[ERROR] [v1.5.0 Track 1] Dynamic Ducking failed — falling back to original [Music] buffer:")
        print(traceback.format_exc())
        return music_buf


def _v15_validate_audio(audio: np.ndarray, sample_rate: int) -> np.ndarray:
    signal = np.asarray(audio, dtype=np.float32)
    if signal.ndim != 2 or signal.shape[0] == 0:
        raise ValueError("Audio must be a non-empty channels-by-frames array.")
    if sample_rate <= 0:
        raise ValueError("Sample rate must be greater than zero.")
    return signal


def _v15_frame_rms(audio: np.ndarray, sample_rate: int, frame_ms: float = 10.0) -> tuple[np.ndarray, int]:
    hop = max(1, int(round(sample_rate * frame_ms / 1000.0)))
    frame_count = (audio.shape[1] + hop - 1) // hop
    padded_frames = frame_count * hop
    padded = np.pad(audio, ((0, 0), (0, padded_frames - audio.shape[1])))
    frames = padded.reshape(audio.shape[0], frame_count, hop)
    rms = np.sqrt(np.mean(np.square(frames, dtype=np.float64), axis=(0, 2)))
    return rms.astype(np.float32), hop


def _v15_smooth_frames(
    values: np.ndarray,
    sample_rate: int,
    hop: int,
    attack_ms: float,
    release_ms: float,
    start_at_first: bool = False,
) -> np.ndarray:
    if values.size == 0:
        return values.astype(np.float32, copy=True)

    attack_coeff = np.exp(-hop / (sample_rate * max(attack_ms, 0.1) / 1000.0))
    release_coeff = np.exp(-hop / (sample_rate * max(release_ms, 0.1) / 1000.0))
    smoothed = np.empty(values.shape, dtype=np.float32)
    current = float(values[0]) if start_at_first else 0.0
    for index, value in enumerate(values):
        target = float(value)
        coeff = attack_coeff if target > current else release_coeff
        current = coeff * current + (1.0 - coeff) * target
        smoothed[index] = current
    return smoothed


def _v15_apply_frame_gain(
    audio: np.ndarray,
    gain_db: np.ndarray,
    hop: int,
    attenuated_component: np.ndarray | None = None,
) -> np.ndarray:
    output = np.empty_like(audio, dtype=np.float32)
    for index, frame_gain_db in enumerate(gain_db):
        start = index * hop
        end = min(start + hop, audio.shape[1])
        next_gain_db = float(gain_db[min(index + 1, len(gain_db) - 1)])
        ramp_db = np.linspace(float(frame_gain_db), next_gain_db, end - start, endpoint=False, dtype=np.float32)
        gain = np.power(10.0, ramp_db / 20.0).astype(np.float32)
        if attenuated_component is None:
            output[:, start:end] = audio[:, start:end] * gain
        else:
            output[:, start:end] = audio[:, start:end] - attenuated_component[:, start:end] * (1.0 - gain)
    return output


def _v15_control_value(vst_overrides: dict, key: str, default: float, maximum: float) -> float:
    try:
        value = float(vst_overrides.get(key, default))
    except (TypeError, ValueError) as ex:
        raise ValueError(f"{key} must be a finite number.") from ex
    if not np.isfinite(value):
        raise ValueError(f"{key} must be a finite number.")
    return float(np.clip(value, 0.0, maximum))


def apply_v15_vocal_rider(
    audio: np.ndarray,
    sample_rate: int,
    max_adjustment_db: float = 4.0,
) -> np.ndarray:
    signal = _v15_validate_audio(audio, sample_rate)
    try:
        max_adjustment_db = float(max_adjustment_db)
    except (TypeError, ValueError) as ex:
        raise ValueError("Vocal rider range must be a finite number.") from ex
    if not np.isfinite(max_adjustment_db):
        raise ValueError("Vocal rider range must be a finite number.")
    max_adjustment_db = float(np.clip(max_adjustment_db, 0.0, 9.0))
    if max_adjustment_db == 0.0 or signal.shape[1] == 0:
        return signal.copy()

    rms, hop = _v15_frame_rms(signal, sample_rate)
    envelope = _v15_smooth_frames(rms, sample_rate, hop, attack_ms=35.0, release_ms=220.0, start_at_first=True)
    envelope_db = 20.0 * np.log10(envelope + 1e-8)
    active = envelope_db > -58.0
    if np.count_nonzero(active) < 2:
        return signal.copy()

    target_db = float(np.median(envelope_db[active]))
    desired_gain_db = np.clip(target_db - envelope_db, -max_adjustment_db, max_adjustment_db)
    desired_gain_db[~active] = 0.0
    smoothed_gain_db = _v15_smooth_frames(
        desired_gain_db,
        sample_rate,
        hop,
        attack_ms=90.0,
        release_ms=320.0,
        start_at_first=True,
    )
    return _v15_apply_frame_gain(signal, smoothed_gain_db, hop)


def apply_v15_vocal_deesser(
    audio: np.ndarray,
    sample_rate: int,
    max_reduction_db: float = 4.0,
) -> np.ndarray:
    signal = _v15_validate_audio(audio, sample_rate)
    try:
        max_reduction_db = float(max_reduction_db)
    except (TypeError, ValueError) as ex:
        raise ValueError("De-esser reduction must be a finite number.") from ex
    if not np.isfinite(max_reduction_db):
        raise ValueError("De-esser reduction must be a finite number.")
    max_reduction_db = float(np.clip(max_reduction_db, 0.0, 12.0))
    if max_reduction_db == 0.0 or signal.shape[1] == 0:
        return signal.copy()
    if sample_rate <= 17_000:
        print(f"[INFO] Skipping 5.5–8.5 kHz vocal de-esser at unsupported sample rate: {sample_rate} Hz.")
        return signal.copy()

    band = Pedalboard([
        HighpassFilter(cutoff_frequency_hz=5500.0),
        LowpassFilter(cutoff_frequency_hz=8500.0),
    ])(signal, sample_rate)
    band = np.ascontiguousarray(band, dtype=np.float32)
    band_rms, hop = _v15_frame_rms(band, sample_rate)
    band_envelope = _v15_smooth_frames(
        band_rms,
        sample_rate,
        hop,
        attack_ms=4.0,
        release_ms=85.0,
    )
    band_db = 20.0 * np.log10(band_envelope + 1e-8)
    reduction_db = np.minimum(max_reduction_db, np.maximum(0.0, (band_db + 26.0) * (2.0 / 3.0)))
    reduction_db = _v15_smooth_frames(
        reduction_db,
        sample_rate,
        hop,
        attack_ms=3.0,
        release_ms=90.0,
    )
    return _v15_apply_frame_gain(signal, -reduction_db, hop, attenuated_component=band)


_PRE_EQ_MASTER_CACHE_LOCK = threading.Lock()
_PRE_EQ_MASTER_CACHE = {
    "key": None,
    "buffer": None,
    "sr": None,
    "glued_bus_paths": [],
    "sub_mono_stats": None,
}

_FAST_REMASTER_ONLY_KEYS = {
    "master_ceiling_db",
    "v15_auto_lufs_enable",
    "v15_target_lufs",
    "v19_master_eq_enable",
    "v19_master_eq_preset",
    "v19_eq_low_db",
    "v19_eq_mud_db",
    "v19_eq_presence_db",
    "v19_eq_bite_db",
    "v19_eq_air_db",
    "v19_eq_tilt_db",
    "v19_eq_match_strength",
}


def clear_master_render_cache() -> None:
    """Invalidate the in-memory Pre-EQ Fast Re-Master buffer cache."""
    with _PRE_EQ_MASTER_CACHE_LOCK:
        _PRE_EQ_MASTER_CACHE["key"] = None
        _PRE_EQ_MASTER_CACHE["buffer"] = None
        _PRE_EQ_MASTER_CACHE["sr"] = None
        _PRE_EQ_MASTER_CACHE["glued_bus_paths"] = []
        _PRE_EQ_MASTER_CACHE["sub_mono_stats"] = None


def _compute_master_cache_key(
    norm_dest: str,
    bus_weights: dict,
    vocal_gate_db: float,
    stem_overrides: dict,
    vst_overrides: dict,
    vst3_status: dict,
) -> str:
    """Build a deterministic fingerprint covering all upstream inputs before Master EQ/LUFS/Limiter."""
    stem_fp = []
    for bus_name in ("Vocals", "Rhythm", "Music"):
        bus_dir = os.path.join(norm_dest, bus_name)
        if os.path.isdir(bus_dir):
            for fname in sorted(os.listdir(bus_dir)):
                if fname.upper().endswith("_CLEAN.WAV"):
                    fpath = os.path.join(bus_dir, fname)
                    try:
                        st = os.stat(fpath)
                        stem_fp.append((bus_name, fname, st.st_size, st.st_mtime_ns))
                    except OSError:
                        pass
    if not stem_fp and os.path.isdir(norm_dest):
        for fname in sorted(os.listdir(norm_dest)):
            if fname.lower().endswith("_glued.wav"):
                fpath = os.path.join(norm_dest, fname)
                try:
                    st = os.stat(fpath)
                    stem_fp.append(("GLUED", fname, st.st_size, st.st_mtime_ns))
                except OSError:
                    pass

    upstream_vst = {
        k: v for k, v in sorted((vst_overrides or {}).items())
        if k not in _FAST_REMASTER_ONLY_KEYS
    }
    vst_bins = {
        k: str(v or "") for k, v in sorted((vst3_status or {}).items())
        if k in ("TDR Nova.vst3", "CHOWTapeModel.vst3")
    }
    payload = {
        "dest": os.path.abspath(norm_dest).lower(),
        "weights": {k: round(float(bus_weights.get(k, 1.0)), 4) for k in ("Vocals", "Rhythm", "Music")},
        "vocal_gate_db": round(float(vocal_gate_db), 2),
        "stem_overrides": stem_overrides,
        "upstream_vst": upstream_vst,
        "vst_bins": vst_bins,
        "stems": stem_fp,
    }
    return json.dumps(payload, sort_keys=True, default=str)


def resolve_versioned_master_path(dest_dir: str, song_name: str) -> str:
    """Return a non-overwriting glued master WAV path inside ``dest_dir``.

    The first render writes ``<song_name>_MASTER_MIX.wav``. Any subsequent clean
    or re-glue render increments to ``<song_name>_v2_MASTER_MIX.wav``,
    ``<song_name>_v3_MASTER_MIX.wav``, and so on, preserving previous masters
    while retaining the ``_MASTER_MIX.wav`` suffix expected by Studio/QC tools.

    Args:
        dest_dir: Output song directory for the master mixdown.
        song_name: Sanitized song prefix.

    Returns:
        Normalized destination file path that does not collide with an existing WAV.
    """
    norm_dest = os.path.normpath(str(dest_dir))
    base_path = os.path.join(norm_dest, f"{song_name}_MASTER_MIX.wav")
    if not os.path.exists(base_path):
        return base_path
    version = 2
    while True:
        candidate = os.path.join(norm_dest, f"{song_name}_v{version}_MASTER_MIX.wav")
        if not os.path.exists(candidate):
            return candidate
        version += 1


@_vst3_host_thread
def render_master_mixdown(
    dest_song_dir,
    song_name=None,
    vst3_status=None,
    bus_weights=None,
    vocal_gate_db=-33.0,
    vst_overrides=None,
    stem_overrides=None,
    write_glued_buses=True,
):
    """
    Filters out sub-50dB ghost stems, applies Mid/Side vocal-bleed suppression,
    optionally writes 24-bit *_GLUED.wav bus stems, and renders the sequentially
    named <Song_Name>_MASTER_MIX.wav (or _v2/_v3_MASTER_MIX.wav on reglue).
    """
    t0 = time.time()
    norm_dest = os.path.normpath(dest_song_dir)
    if not song_name:
        song_name = _strip_song_dir_suffix(os.path.basename(norm_dest))

    if vst3_status is None:
        vst3_status = resolve_vst3_binary_path()

    if bus_weights is None:
        bus_weights = {
            "Vocals": 1.18,
            "Rhythm": 0.92,
            "Music":  0.76
        }
    vst_overrides = vst_overrides or {}
    if stem_overrides is None:
        has_saved_mix = any(name.lower().endswith("_mix_settings.json") for name in os.listdir(norm_dest)) \
            if os.path.isdir(norm_dest) else False
        if has_saved_mix:
            saved_mix = load_song_mix_json(norm_dest)
            stem_overrides = saved_mix.get("stem_overrides", {}) if isinstance(saved_mix, dict) else {}
    stem_overrides = normalize_stem_overrides(stem_overrides)

    print("=" * 75)
    print(f"[RUN] Starting Headless Bus Glue & Master Mixdown for: {song_name}")
    print(f"[INFO] Target Song Dir : {norm_dest}")
    print(f"[INFO] Mix Weights     : Vocals={bus_weights.get('Vocals', 1.18):.2f} | "
          f"Rhythm={bus_weights.get('Rhythm', 0.92):.2f} | Music={bus_weights.get('Music', 0.76):.2f}")
    print("=" * 75)

    result = {
        "master_wav_path": None,
        "glued_bus_paths": [],
        "peak_db": None,
        "fast_remaster_cache_hit": False,
    }

    try:
        if not os.path.exists(norm_dest):
            print(f"[ERROR] Destination song directory does not exist: {norm_dest}")
            return result

        _v15_ovr = vst_overrides if isinstance(vst_overrides, dict) else {}
        _ceiling_dbtp = min(-0.1, float(_v15_ovr.get("master_ceiling_db", -0.5)))
        _sub_xover_hz = float(_v15_ovr.get("v15_sub_xover_hz", 145.0))
        _sub_weight_db = float(_v15_ovr.get("v15_sub_weight_db", 0.6))
        _auto_lufs_enable = bool(_v15_ovr.get("v15_auto_lufs_enable", False))
        try:
            _raw_target_lufs = float(_v15_ovr.get("v15_target_lufs", -16.0))
        except (TypeError, ValueError):
            _raw_target_lufs = -16.0
        _target_lufs = max(-20.0, min(-10.0, _raw_target_lufs))
        _master_eq_enable = bool(_v15_ovr.get("v19_master_eq_enable", False))

        _v15_track1_active = False
        try:
            from hms_dsp_v15_core import (
                apply_auto_target_lufs,
                apply_master_finishing_eq,
                apply_sub_bass_mono_and_weight,
                apply_true_peak_limiter,
            )
            _v15_track1_active = True
        except Exception:
            print("[ERROR] Failed importing hms_dsp_v15_core — falling back to legacy Pedalboard chain:")
            print(traceback.format_exc())

        cache_key = _compute_master_cache_key(
            norm_dest, bus_weights, vocal_gate_db, stem_overrides, _v15_ovr, vst3_status
        )
        cached_buf = None
        cached_sr = None
        cached_glued = []
        cached_sub_stats = None
        with _PRE_EQ_MASTER_CACHE_LOCK:
            if _PRE_EQ_MASTER_CACHE["key"] == cache_key and _PRE_EQ_MASTER_CACHE["buffer"] is not None:
                cached_buf = _PRE_EQ_MASTER_CACHE["buffer"].copy()
                cached_sr = _PRE_EQ_MASTER_CACHE["sr"]
                cached_glued = list(_PRE_EQ_MASTER_CACHE["glued_bus_paths"])
                cached_sub_stats = _PRE_EQ_MASTER_CACHE["sub_mono_stats"]

        if cached_buf is not None and cached_sr is not None and _v15_track1_active:
            print("[FAST RE-MASTER] Cache hit — reusing summed pre-EQ master bus (skipping stem I/O & VST3 glue)!")
            master_finished = np.ascontiguousarray(cached_buf, dtype=np.float32)
            target_sr = int(cached_sr)
            result["glued_bus_paths"] = cached_glued
            if cached_sub_stats is not None:
                result["v15_sub_mono_stats"] = cached_sub_stats
            result["fast_remaster_cache_hit"] = True
        else:
            resum_result = resum_clean_stems_with_overrides(
                norm_dest,
                stem_overrides=stem_overrides,
                song_name=song_name,
                log_callback=print,
                write_glued_files=False,
            )
            bus_buffers = resum_result["bus_buffers"]
            target_sr = resum_result["target_sr"]
            global_max_frames = resum_result["global_max_frames"]

            if not bus_buffers or global_max_frames == 0 or target_sr is None:
                print(f"[ERROR] No valid WAV stems found inside {norm_dest}\\Vocals, Rhythm, or Music!")
                return result

            if "Music" in bus_buffers and "Vocals" in bus_buffers:
                _duck_db = float(_v15_ovr.get("v15_duck_max_db", _v15_ovr.get("nova_music_pocket_db", -3.2)))
                bus_buffers["Music"] = suppress_vocal_bleed_in_music(
                    bus_buffers["Music"], bus_buffers["Vocals"], target_sr, max_duck_db=_duck_db
                )

            if "Vocals" in bus_buffers:
                _gate_prof = resolve_gate_profile(vocal_gate_db)
                _v_post = _gate_prof["vocal_post"]
                if _v_post is not None:
                    print(
                        f"[RUN] Applying post-glue tail gate ({_v_post['threshold_db']:.1f} dB, "
                        f"release={_v_post['release_ms']:.0f} ms) to [Vocals] bus..."
                    )
                    vox_tightener = Pedalboard([
                        NoiseGate(
                            threshold_db=_v_post["threshold_db"],
                            ratio=_v_post["ratio"],
                            attack_ms=_v_post["attack_ms"],
                            release_ms=_v_post["release_ms"],
                        )
                    ])
                    bus_buffers["Vocals"] = np.ascontiguousarray(
                        vox_tightener(bus_buffers["Vocals"], target_sr), dtype=np.float32
                    )
                else:
                    print(
                        f"[INFO] Bypassing post-glue tail gate on [Vocals] bus "
                        f"(Vocal Gate={_gate_prof['vocal_gate_db']:.1f} dB, mode={_gate_prof['mode']} — preserving reverb tails)."
                    )
                rider_range_db = _v15_control_value(vst_overrides, "v15_vocal_rider_range_db", 4.0, 9.0)
                print(f"[RUN] Applying pre-master vocal rider (±{rider_range_db:.1f} dB) to [Vocals] bus...")
                bus_buffers["Vocals"] = apply_v15_vocal_rider(
                    bus_buffers["Vocals"], target_sr, max_adjustment_db=rider_range_db
                )
                deesser_reduction_db = _v15_control_value(
                    vst_overrides, "v15_deesser_max_reduction_db", 4.0, 12.0
                )
                print(
                    f"[RUN] Applying 5.5–8.5 kHz vocal de-esser "
                    f"(max {deesser_reduction_db:.1f} dB) to [Vocals] bus..."
                )
                bus_buffers["Vocals"] = apply_v15_vocal_deesser(
                    bus_buffers["Vocals"], target_sr, max_reduction_db=deesser_reduction_db
                )

            if write_glued_buses:
                for bus_name, b_buf in bus_buffers.items():
                    glued_path = os.path.join(norm_dest, f"{song_name}_{bus_name}_GLUED.wav")
                    if write_wav_atomic(glued_path, b_buf, samplerate=target_sr, bit_depth=24):
                        result["glued_bus_paths"].append(glued_path)
            else:
                for bus_name in bus_buffers:
                    existing_glued = os.path.join(norm_dest, f"{song_name}_{bus_name}_GLUED.wav")
                    if os.path.isfile(existing_glued):
                        result["glued_bus_paths"].append(existing_glued)

            print(f"[RUN] Summing {len(bus_buffers)} buses into Master Stereo Mix ({global_max_frames} frames)...")
            master_raw = np.zeros((2, global_max_frames), dtype=np.float32)
            for bus_name, b_buf in bus_buffers.items():
                weight = float(bus_weights.get(bus_name, 1.0))
                master_raw += (b_buf * weight * 0.707)

            master_raw = np.ascontiguousarray(master_raw, dtype=np.float32)

            # [v1.5.0 Track 1] Function 2: Pre-Glue Sub-145 Hz Bass Mono & Low-End Weight Recovery
            if _v15_track1_active:
                try:
                    _master_nx2, _mono_stats = apply_sub_bass_mono_and_weight(
                        stereo_audio=np.ascontiguousarray(master_raw[:2, :].T, dtype=np.float32),
                        sample_rate=int(target_sr),
                        crossover_hz=_sub_xover_hz,
                        mono_blend=1.0,
                        sub_weight_db=_sub_weight_db,
                        sub_rumble_hpf_hz=25.0,
                    )
                    master_raw = np.ascontiguousarray(_master_nx2.T, dtype=np.float32)
                    result["v15_sub_mono_stats"] = _mono_stats
                except Exception:
                    print("[ERROR] [v1.5.0 Track 1] Sub-Bass Mono failed — continuing with raw stereo bus:")
                    print(traceback.format_exc())

            print("[RUN] Building Master Bus Finishing Chain...")
            master_chain = Pedalboard([HighpassFilter(cutoff_frequency_hz=28.0)])

            nova_master = load_vst3_safe(vst3_status.get("TDR Nova.vst3"))
            if nova_master:
                configure_tdr_nova(nova_master, role="Master")
                master_chain.append(nova_master)

            chow_master = load_vst3_safe(vst3_status.get("CHOWTapeModel.vst3"))
            if chow_master:
                configure_chow_tape(chow_master, drive=0.25, sat=0.30, dry_wet=25.0, bass=0.05, treble=0.05)
                master_chain.append(chow_master)

            master_chain.append(Compressor(threshold_db=-12.0, ratio=2.0, attack_ms=25.0, release_ms=120.0))
            master_chain.append(Gain(gain_db=1.0))

            # Only append 1x Pedalboard Limiter as fallback when v1.5.0 4x True-Peak Limiter is unavailable
            if not _v15_track1_active:
                master_chain.append(Limiter(threshold_db=_ceiling_dbtp, release_ms=40.0))

            print("[RUN] Rendering Master Stereo Buffer through Master Bus Chain...")
            master_finished = np.ascontiguousarray(master_chain(master_raw, target_sr), dtype=np.float32)

            if _v15_track1_active:
                # Store fresh post-glue, pre-EQ master buffer in RAM for instant EQ/LUFS Re-Masters
                refreshed_key = _compute_master_cache_key(
                    norm_dest, bus_weights, vocal_gate_db, stem_overrides, _v15_ovr, vst3_status
                )
                with _PRE_EQ_MASTER_CACHE_LOCK:
                    _PRE_EQ_MASTER_CACHE["key"] = refreshed_key
                    _PRE_EQ_MASTER_CACHE["buffer"] = master_finished.copy()
                    _PRE_EQ_MASTER_CACHE["sr"] = int(target_sr)
                    _PRE_EQ_MASTER_CACHE["glued_bus_paths"] = list(result["glued_bus_paths"])
                    _PRE_EQ_MASTER_CACHE["sub_mono_stats"] = result.get("v15_sub_mono_stats")

        # [v1.9.0 Track 6A] Optional 5-Band Master Finishing EQ + Tone Tilt (pre-LUFS, pre-Limiter)
        if _v15_track1_active and _master_eq_enable:
            try:
                _eq_nx2, _eq_stats = apply_master_finishing_eq(
                    stereo_audio=np.ascontiguousarray(master_finished[:2, :].T, dtype=np.float32),
                    sample_rate=int(target_sr),
                    eq_params=_v15_ovr,
                    enabled=True,
                )
                master_finished = np.ascontiguousarray(_eq_nx2.T, dtype=np.float32)
                result["v19_master_eq_stats"] = _eq_stats
            except Exception:
                print("[ERROR] [Track 6A] Master Finishing EQ failed — continuing to LUFS/limiter:")
                print(traceback.format_exc())

        # [v1.7.0 Track 5B] Optional In-Memory Auto-Target LUFS directly before 4x True-Peak Limiter
        if _v15_track1_active and _auto_lufs_enable:
            try:
                _lufs_nx2, _lufs_stats = apply_auto_target_lufs(
                    stereo_audio=np.ascontiguousarray(master_finished[:2, :].T, dtype=np.float32),
                    sample_rate=int(target_sr),
                    target_lufs=_target_lufs,
                    enabled=True,
                )
                master_finished = np.ascontiguousarray(_lufs_nx2.T, dtype=np.float32)
                result["v15_auto_lufs_stats"] = _lufs_stats
            except Exception:
                print("[ERROR] [Track 5B] In-memory Auto-Target LUFS failed — continuing to limiter:")
                print(traceback.format_exc())

        # [v1.5.0 Track 1] Function 3: 4x Oversampled True-Peak Lookahead Limiter
        if _v15_track1_active:
            try:
                _limited_nx2, _lim_stats = apply_true_peak_limiter(
                    stereo_audio=np.ascontiguousarray(master_finished[:2, :].T, dtype=np.float32),
                    sample_rate=int(target_sr),
                    ceiling_dbtp=_ceiling_dbtp,
                    input_drive_db=0.0,
                    lookahead_ms=3.0,
                    release_ms=65.0,
                    oversample=4,
                )
                master_finished = np.ascontiguousarray(_limited_nx2.T, dtype=np.float32)
                result["true_peak_dbtp"] = _lim_stats.get("output_true_peak_dbtp")
                result["v15_limiter_stats"] = _lim_stats
            except Exception:
                print("[ERROR] [v1.5.0 Track 1] 4x True-Peak Limiter failed — applying Pedalboard fallback limiter:")
                print(traceback.format_exc())
                _fb_lim = Pedalboard([Limiter(threshold_db=_ceiling_dbtp, release_ms=40.0)])
                master_finished = np.ascontiguousarray(_fb_lim(master_finished, target_sr), dtype=np.float32)

        master_wav_path = resolve_versioned_master_path(norm_dest, song_name)
        if write_wav_atomic(master_wav_path, master_finished, samplerate=target_sr, bit_depth=24):
            result["master_wav_path"] = master_wav_path

        peak_db = round(float(20 * np.log10(np.max(np.abs(master_finished)) + 1e-9)), 2)
        elapsed = round(time.time() - t0, 2)
        result["peak_db"] = peak_db

        mix_style = "heavy"
        try:
            saved_mix_for_persist = load_song_mix_json(norm_dest, log_callback=lambda _message: None)
            if isinstance(saved_mix_for_persist, dict):
                mix_style = str(saved_mix_for_persist.get("mix_style") or "heavy")
        except Exception:
            mix_style = "heavy"

        save_song_mix_json(
            song_dir=norm_dest,
            bus_weights=bus_weights,
            vocal_gate_db=vocal_gate_db,
            mix_style=mix_style,
            vst_overrides=vst_overrides,
            stem_overrides=stem_overrides,
            log_callback=print,
        )

        tp_str = f" | True Peak: {result.get('true_peak_dbtp')} dBTP" if result.get("true_peak_dbtp") is not None else ""
        print("=" * 75)
        print(f"[SUCCESS] MASTER MIX RENDERED in {elapsed}s! (Peak: {peak_db} dBFS{tp_str})")
        print(f"          Master File : {master_wav_path}")
        print("=" * 75)
        return result

    except Exception:
        print(f"[ERROR] Failed rendering Master Mixdown in {norm_dest}:")
        print(traceback.format_exc())
        return result


def analyze_and_autotune_song(source_dir):
    """
    Scans raw .wav stems in source_dir, measures 25th-percentile vocal decay floor
    and guitar-to-vocal RMS differential, and returns auto-tuned GUI slider weights
    and VST3 parameter overrides.
    """
    norm_source = os.path.normpath(source_dir)
    song_name = os.path.basename(norm_source)
    print("=" * 75)
    print(f"[RUN] Running AI / Acoustic Telemetry Auto-Tuner on: {song_name}")
    print("=" * 75)

    profile = {
        "bus_weights": {"Vocals": 1.18, "Rhythm": 0.92, "Music": 0.76},
        "vocal_gate_db": -36.0,
        "vst_overrides": {
            "mjuc_compress": 22.0,
            "mjuc_makeup": 2.0,
            "chow_rhythm_drive": 0.38,
            "nova_music_pocket_db": -2.5
        },
        "ai_notes": []
    }

    if not os.path.exists(norm_source):
        print(f"[ERROR] Source folder not found for auto-tune: {norm_source}")
        return profile

    try:
        buses = {}
        for root, _, files in os.walk(norm_source):
            parent_folder = os.path.basename(root)
            for fname in sorted(files):
                upper_f = fname.upper()
                if upper_f.endswith(".WAV") and not any(
                    upper_f.endswith(t) for t in ["_CLEAN.WAV", "_GLUED.WAV", "_MASTER_MIX.WAV", "_NO_ECHO.WAV"]
                ):
                    wav_path = os.path.join(root, fname)
                    bus_cat, _, _ = extract_clean_stem_tag(fname, song_name, parent_folder)

                    with AudioFile(wav_path) as af:
                        sr = int(af.samplerate)
                        buf = af.read(af.frames)

                    if buf.ndim == 1 or buf.shape[0] == 1:
                        buf = np.vstack([buf, buf])
                    elif buf.shape[0] > 2:
                        buf = buf[:2, :]

                    rms_db = round(float(20 * np.log10(np.sqrt(np.mean(buf.astype(np.float64) ** 2)) + 1e-9)), 2)
                    if rms_db < -50.0:
                        continue

                    win_size = max(1, int(sr * 0.05))
                    mono = 0.5 * (buf[0] + buf[1])
                    n_wins = len(mono) // win_size
                    p25_tail_db, p85_body_db, spread_db = -48.0, rms_db, 15.0
                    if n_wins > 10:
                        framed = mono[:n_wins * win_size].reshape(n_wins, win_size)
                        win_rms_db = 20 * np.log10(np.sqrt(np.mean(framed ** 2, axis=1)) + 1e-9)
                        active = win_rms_db[win_rms_db > -55.0]
                        if len(active) > 5:
                            p25_tail_db = round(float(np.percentile(active, 25)), 2)
                            p85_body_db = round(float(np.percentile(active, 85)), 2)
                            spread_db = round(p85_body_db - p25_tail_db, 2)

                    prev = buses.get(bus_cat)
                    if prev is None or rms_db > prev["rms_db"]:
                        buses[bus_cat] = {
                            "rms_db": rms_db,
                            "p25_tail_db": p25_tail_db,
                            "spread_db": spread_db
                        }

        vox = buses.get("Vocals")
        mus = buses.get("Music")

        if vox:
            tail_db = vox["p25_tail_db"]
            if tail_db > -34.0 or vox["spread_db"] < 11.5:
                smart_gate = round(max(-32.0, min(-22.0, tail_db + 2.5)), 1)
                profile["vocal_gate_db"] = smart_gate
                profile["vst_overrides"]["mjuc_compress"] = 11.0
                profile["vst_overrides"]["mjuc_makeup"] = 1.0
                msg = f"High vocal echo tail ({tail_db} dB) -> Set Gate={smart_gate} dB, MJUCjr=11.0 dB"
            else:
                smart_gate = round(max(-40.0, min(-30.0, tail_db + 1.5)), 1)
                profile["vocal_gate_db"] = smart_gate
                profile["vst_overrides"]["mjuc_compress"] = 22.0
                msg = f"Clean vocal tail ({tail_db} dB) -> Set Gate={smart_gate} dB, MJUCjr=22.0 dB"
            profile["ai_notes"].append(msg)
            print(f"[SUCCESS] [AUTO-TUNE] {msg}")

        if vox and mus:
            diff = mus["rms_db"] - vox["rms_db"]
            if diff > 2.0:
                profile["bus_weights"] = {"Vocals": 1.22, "Rhythm": 0.92, "Music": 0.74}
                profile["vst_overrides"]["nova_music_pocket_db"] = -3.8
            elif diff < -2.0:
                profile["bus_weights"] = {"Vocals": 1.10, "Rhythm": 0.92, "Music": 0.82}
                profile["vst_overrides"]["nova_music_pocket_db"] = -2.2
            else:
                profile["bus_weights"] = {"Vocals": 1.18, "Rhythm": 0.92, "Music": 0.76}
                profile["vst_overrides"]["nova_music_pocket_db"] = -3.0
            print(f"[SUCCESS] [AUTO-TUNE] Bus Weights -> {profile['bus_weights']}")

        return profile

    except Exception:
        print("[ERROR] Auto-tune analysis failed:")
        print(traceback.format_exc())
        return profile


@_vst3_host_thread
def execute_stem_cleanup(
    source_dir,
    dest_root=None,
    dry_run=True,
    move_source_files=False,
    render_master=True,
    preset_map=None,
    vst3_root=r"C:\Program Files\Common Files\VST3",
    vocal_gate_db=-36.0,
    bus_weights=None,
    vst_overrides=None,
    stem_overrides=None,
):
    """
    Executes the complete HMS stem cleanup workflow:
    1. Runs Dry-Run audit.
    2. Creates a pre-flight safety checkpoint in _HMS_Rollback_Vault.
    3. Processes stems through verified VST3 chains and commits via write_wav_atomic().
    4. Glues buses and renders the 24-bit Master Mix.
    """
    start_time = time.time()
    if not dry_run:
        clear_master_render_cache()
    manifest = scan_and_plan_dry_run(source_dir, dest_root, vst3_root, vocal_gate_db=vocal_gate_db)

    summary = {
        "dry_run": dry_run,
        "song_name": manifest["song_name"],
        "dest_song_dir": manifest["dest_song_dir"],
        "queued_count": len(manifest["valid_stems"]),
        "processed_count": 0,
        "failed_count": 0,
        "rendered_files": [],
        "glued_bus_files": [],
        "master_wav_path": None
    }

    if dry_run:
        print(f"[INFO] Dry-Run mode active (dry_run=True). No files moved or rendered.")
        return summary

    if not manifest["valid_stems"]:
        print(f"[ERROR] No valid .wav stems found to process in: {source_dir}")
        return summary

    create_song_checkpoint(source_dir)

    print("=" * 75)
    print(f"[RUN] Starting LIVE Headless DSP Cleanup for Song: {manifest['song_name']}")
    print("=" * 75)

    bus_chains = {}

    for item in manifest["valid_stems"]:
        bus = item["bus"]
        src_path = item["source_path"]
        dest_bus_dir = item["dest_bus_folder"]
        renamed_path = item["renamed_dest_path"]
        cleaned_path = item["cleaned_dest_path"]

        try:
            os.makedirs(dest_bus_dir, exist_ok=True)

            if os.path.abspath(src_path) != os.path.abspath(renamed_path):
                if move_source_files:
                    print(f"[RUN] Moving raw stem -> {renamed_path}")
                    shutil.move(src_path, renamed_path)
                else:
                    print(f"[RUN] Copying raw stem -> {renamed_path}")
                    shutil.copy2(src_path, renamed_path)

            if bus not in bus_chains:
                bus_chains[bus] = build_hms_bus_chain(
                    bus,
                    manifest["vst3_status"],
                    preset_map=preset_map,
                    vocal_gate_db=vocal_gate_db,
                    vst_overrides=vst_overrides
                )
            chain = bus_chains[bus]

            t0 = time.time()
            with AudioFile(renamed_path) as af_in:
                audio_data = af_in.read(af_in.frames)
                sr = int(af_in.samplerate)
                num_channels = af_in.num_channels

            if audio_data.ndim == 1 or audio_data.shape[0] == 1:
                audio_data = np.vstack([audio_data, audio_data])
            elif audio_data.shape[0] > 2:
                audio_data = audio_data[:2, :]
            audio_data = np.ascontiguousarray(audio_data, dtype=np.float32)

            chain.reset()
            print(f"[RUN] Processing [{bus}] '{item['renamed_filename']}' ({sr} Hz, {num_channels} ch)...")
            effected_audio = np.ascontiguousarray(chain(audio_data, sr), dtype=np.float32)

            if write_wav_atomic(cleaned_path, effected_audio, samplerate=sr, bit_depth=24):
                elapsed = round(time.time() - t0, 2)
                peak_db = 20 * np.log10(np.max(np.abs(effected_audio)) + 1e-9)
                print(f"[SUCCESS] Wrote 24-bit CLEAN stem in {elapsed}s (Peak: {peak_db:.2f} dBFS) -> {cleaned_path}")
                summary["processed_count"] += 1
                summary["rendered_files"].append(cleaned_path)
            else:
                summary["failed_count"] += 1

        except Exception:
            summary["failed_count"] += 1
            print(f"[ERROR] Failed processing stem: {src_path}")
            print(traceback.format_exc())

    if render_master and summary["processed_count"] > 0:
        master_res = render_master_mixdown(
            dest_song_dir=manifest["dest_song_dir"],
            song_name=manifest["song_name"],
            vst3_status=manifest["vst3_status"],
            bus_weights=bus_weights,
            vst_overrides=vst_overrides,
            stem_overrides=stem_overrides,
        )
        summary["glued_bus_files"] = master_res.get("glued_bus_paths", [])
        summary["master_wav_path"] = master_res.get("master_wav_path")

    total_elapsed = round(time.time() - start_time, 2)
    print("=" * 75)
    print(f"[SUCCESS] HMS Live Cleanup & Master Render Finished in {total_elapsed}s!")
    print(f"          Cleaned Stems : {summary['processed_count']} | Failed: {summary['failed_count']}")
    print(f"          Glued Buses   : {len(summary['glued_bus_files'])}")
    print(f"          Master Mix    : {summary['master_wav_path']}")
    print("=" * 75)
    return summary


# ==============================================================================
# LAYER 3: UNIFIED TKINTER GUI WITH AI AUTO-TUNE & ROLLBACK BUTTONS
# ==============================================================================
class StatusBoxRedirector:
    """Streams print() logs into the Tkinter console while preserving stdout."""
    def __init__(self, text_widget, orig_stdout):
        self.text_widget = text_widget
        self.orig_stdout = orig_stdout

    def write(self, message):
        if self.orig_stdout:
            self.orig_stdout.write(message)
            self.orig_stdout.flush()
        if self.text_widget and message:
            self.text_widget.after(0, self._append, message)

    def _append(self, message):
        try:
            tag = "INFO"
            if "[ERROR]" in message:
                tag = "ERROR"
            elif "[SUCCESS]" in message:
                tag = "SUCCESS"
            elif "[DRY-RUN]" in message:
                tag = "DRYRUN"
            elif "[RUN]" in message:
                tag = "RUN"

            self.text_widget.insert(tk.END, message, tag)
            self.text_widget.see(tk.END)
        except Exception:
            pass

    def flush(self):
        if self.orig_stdout:
            self.orig_stdout.flush()


class HMSStudioSingleFileGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("337 West Productions - HMS Stem Cleaner & Headless VST3 Master Engine (v1.0)")
        self.root.geometry("920x780")
        self.root.configure(bg="#1e1e1e")

        default_out = str(DEFAULT_FL_PROJECTS_DIR) if DEFAULT_FL_PROJECTS_DIR.exists() else os.path.join(get_app_base_dir(), "HMS_Cleaned_Output")

        self.active_source_var = tk.StringVar(value="")
        self.dest_root_var = tk.StringVar(value=default_out)
        self.move_files_var = tk.BooleanVar(value=False)

        # Mix Balance & Gate Sliders
        self.vocals_weight_var = tk.DoubleVar(value=1.18)
        self.rhythm_weight_var = tk.DoubleVar(value=0.92)
        self.music_weight_var = tk.DoubleVar(value=0.76)
        self.vocal_gate_db_var = tk.DoubleVar(value=-36.0)
        self.vst_overrides = {}

        title_label = tk.Label(
            root,
            text="337 West - HMS Stem Sorter, Anti-Echo Cleaner & Headless VST3 Master Engine",
            fg="#00ff00",
            bg="#1e1e1e",
            font=("Arial", 13, "bold")
        )
        title_label.pack(pady=(10, 2))

        desc_label = tk.Label(
            root,
            text="Provided 'AS-IS' | Routes stems to <Dest>\\<Song_Name>\\<Vocals|Rhythm|Music>, cleans via C++ VST3s, and renders 24-bit Master.",
            fg="#cccccc",
            bg="#1e1e1e",
            font=("Arial", 9)
        )
        desc_label.pack(pady=(0, 6))

        # --- SECTION 1: DIRECTORY PATHS ---
        path_frame = tk.LabelFrame(
            root,
            text=" Active Directories ",
            bg="#1e1e1e",
            fg="#00ff88",
            font=("Consolas", 9, "bold"),
            padx=10,
            pady=6
        )
        path_frame.pack(fill="x", padx=14, pady=4)

        tk.Label(path_frame, text="Source Song Dir:", bg="#1e1e1e", fg="#ffffff", font=("Consolas", 9)).grid(row=0, column=0, sticky="w")
        tk.Entry(path_frame, textvariable=self.active_source_var, width=78, bg="#111111", fg="#00ff00", insertbackground="#ffffff", font=("Consolas", 9)).grid(row=0, column=1, padx=6, pady=3)
        tk.Button(path_frame, text="Browse", command=self.browse_source_only, bg="#333333", fg="#ffffff", font=("Arial", 8)).grid(row=0, column=2)

        tk.Label(path_frame, text="Dest Root Dir  :", bg="#1e1e1e", fg="#ffffff", font=("Consolas", 9)).grid(row=1, column=0, sticky="w")
        tk.Entry(path_frame, textvariable=self.dest_root_var, width=78, bg="#111111", fg="#00ff00", insertbackground="#ffffff", font=("Consolas", 9)).grid(row=1, column=1, padx=6, pady=3)
        tk.Button(path_frame, text="Browse", command=self.browse_dest_only, bg="#333333", fg="#ffffff", font=("Arial", 8)).grid(row=1, column=2)

        # --- SECTION 2: QUICK FILE / FOLDER SORTER (NO DSP) ---
        sort_frame = tk.LabelFrame(
            root,
            text=" Quick File Rename & Subfolder Sort Only (No VST3 Render) ",
            bg="#1e1e1e",
            fg="#aaaaaa",
            font=("Consolas", 9, "bold"),
            padx=10,
            pady=6
        )
        sort_frame.pack(fill="x", padx=14, pady=4)

        tk.Button(
            sort_frame,
            text="Select Multiple WAV Files (Quick Sort)",
            command=self.select_files,
            bg="#333333",
            fg="#ffffff",
            font=("Arial", 9),
            width=42
        ).pack(side="left", padx=8, pady=4)

        tk.Button(
            sort_frame,
            text="Select Entire Folder (Quick Sort)",
            command=self.select_folder,
            bg="#333333",
            fg="#ffffff",
            font=("Arial", 9),
            width=42
        ).pack(side="left", padx=8, pady=4)

        # --- SECTION 3: LIVE MIX BALANCE & VOCAL GATE SLIDERS ---
        slider_frame = tk.LabelFrame(
            root,
            text=" Live Mix Balance & Anti-Echo Gate Levers (Manual or AI Auto-Tuned) ",
            bg="#1e1e1e",
            fg="#00d4ff",
            font=("Consolas", 9, "bold"),
            padx=10,
            pady=6
        )
        slider_frame.pack(fill="x", padx=14, pady=4)

        tk.Label(slider_frame, text="Vocals Level (Green):", bg="#1e1e1e", fg="#00ff66", font=("Consolas", 9, "bold")).grid(row=0, column=0, sticky="w", padx=(2, 6))
        tk.Scale(
            slider_frame, variable=self.vocals_weight_var, from_=0.50, to=1.60, resolution=0.02,
            orient="horizontal", length=210, bg="#1e1e1e", fg="#00ff66", highlightthickness=0, troughcolor="#111111"
        ).grid(row=0, column=1, padx=4, pady=2)

        tk.Label(slider_frame, text="Rhythm Level (Red):", bg="#1e1e1e", fg="#ff5555", font=("Consolas", 9, "bold")).grid(row=0, column=2, sticky="w", padx=(14, 6))
        tk.Scale(
            slider_frame, variable=self.rhythm_weight_var, from_=0.50, to=1.50, resolution=0.02,
            orient="horizontal", length=210, bg="#1e1e1e", fg="#ff5555", highlightthickness=0, troughcolor="#111111"
        ).grid(row=0, column=3, padx=4, pady=2)

        tk.Label(slider_frame, text="Music Level (Blue)  :", bg="#1e1e1e", fg="#5bc0de", font=("Consolas", 9, "bold")).grid(row=1, column=0, sticky="w", padx=(2, 6))
        tk.Scale(
            slider_frame, variable=self.music_weight_var, from_=0.40, to=1.40, resolution=0.02,
            orient="horizontal", length=210, bg="#1e1e1e", fg="#5bc0de", highlightthickness=0, troughcolor="#111111"
        ).grid(row=1, column=1, padx=4, pady=2)

        tk.Label(slider_frame, text="Vocal Gate (dB)   :", bg="#1e1e1e", fg="#f0ad4e", font=("Consolas", 9, "bold")).grid(row=1, column=2, sticky="w", padx=(14, 6))
        tk.Scale(
            slider_frame, variable=self.vocal_gate_db_var, from_=-60.0, to=-18.0, resolution=1.0,
            orient="horizontal", length=210, bg="#1e1e1e", fg="#f0ad4e", highlightthickness=0, troughcolor="#111111"
        ).grid(row=1, column=3, padx=4, pady=2)

        side_btn_col = tk.Frame(slider_frame, bg="#1e1e1e")
        side_btn_col.grid(row=0, column=4, rowspan=2, padx=(12, 2))

        self.btn_autotune = tk.Button(
            side_btn_col,
            text="0. AI AUTO-TUNE",
            command=self.run_ai_autotune,
            bg="#6f42c1",
            fg="#ffffff",
            activebackground="#8558d6",
            font=("Consolas", 8, "bold"),
            width=16,
            pady=3
        )
        self.btn_autotune.pack(pady=(0, 4))

        tk.Button(
            side_btn_col,
            text="Reset Defaults",
            command=self.reset_slider_defaults,
            bg="#333333",
            fg="#ffffff",
            font=("Consolas", 8),
            width=16,
            pady=2
        ).pack()

        # --- SECTION 4: HEADLESS VST3 CLEANUP, MASTERING & ROLLBACK ---
        dsp_frame = tk.LabelFrame(
            root,
            text=" Headless VST3 Cleanup, Atomic Master Mixdown & Rollback Vault ",
            bg="#1e1e1e",
            fg="#00ff00",
            font=("Consolas", 9, "bold"),
            padx=10,
            pady=8
        )
        dsp_frame.pack(fill="x", padx=14, pady=4)

        top_ctrl = tk.Frame(dsp_frame, bg="#1e1e1e")
        top_ctrl.pack(fill="x", pady=(0, 6))

        tk.Checkbutton(
            top_ctrl,
            text="Move Raw Stems (instead of Copy — Auto-Backed Up in Rollback Vault)",
            variable=self.move_files_var,
            bg="#1e1e1e",
            fg="#dddddd",
            selectcolor="#111111",
            activebackground="#1e1e1e",
            activeforeground="#ffffff",
            font=("Consolas", 9)
        ).pack(side="left", padx=4)

        btn_row = tk.Frame(dsp_frame, bg="#1e1e1e")
        btn_row.pack(fill="x")

        self.btn_dry_run = tk.Button(
            btn_row,
            text="1. DRY-RUN AUDIT",
            command=lambda: self.run_headless_dsp(dry_run=True),
            bg="#2d5a88",
            fg="#ffffff",
            activebackground="#3d7ab8",
            font=("Consolas", 9, "bold"),
            padx=8,
            pady=5
        )
        self.btn_dry_run.pack(side="left", padx=4)

        self.btn_live_clean = tk.Button(
            btn_row,
            text="2. FULL LIVE CLEAN + MASTER (24-BIT)",
            command=lambda: self.run_headless_dsp(dry_run=False),
            bg="#1f7a3f",
            fg="#ffffff",
            activebackground="#2ca356",
            font=("Consolas", 9, "bold"),
            padx=8,
            pady=5
        )
        self.btn_live_clean.pack(side="left", padx=4)

        self.btn_master_only = tk.Button(
            btn_row,
            text="3. GLUE BUSES & MASTER ONLY",
            command=self.run_master_only,
            bg="#8a4b0f",
            fg="#ffffff",
            activebackground="#b86514",
            font=("Consolas", 9, "bold"),
            padx=8,
            pady=5
        )
        self.btn_master_only.pack(side="left", padx=4)

        self.btn_rollback = tk.Button(
            btn_row,
            text="4. ROLLBACK CHECKPOINT",
            command=self.run_rollback_recovery,
            bg="#8b1e1e",
            fg="#ffffff",
            activebackground="#b32626",
            font=("Consolas", 9, "bold"),
            padx=8,
            pady=5
        )
        self.btn_rollback.pack(side="left", padx=4)

        # --- SECTION 5: STATUS DISPLAY BOX ---
        self.status_box = tk.Text(
            root,
            height=15,
            width=106,
            bg="#111111",
            fg="#00ff00",
            font=("Consolas", 9)
        )
        self.status_box.pack(fill="both", expand=True, padx=14, pady=(4, 12))

        self.status_box.tag_config("INFO", foreground="#cccccc")
        self.status_box.tag_config("RUN", foreground="#5bc0de")
        self.status_box.tag_config("DRYRUN", foreground="#f0ad4e")
        self.status_box.tag_config("SUCCESS", foreground="#00ff00")
        self.status_box.tag_config("ERROR", foreground="#ff5555")

        sys.stdout = StatusBoxRedirector(self.status_box, sys.__stdout__)

        self.log_status(
            f"[INFO] HMS Single-File Engine Ready! Base Dir: {get_app_base_dir()}\n"
            "[INFO] Sliders pre-tuned to Vocals=1.18, Rhythm=0.92, Music=0.76, Gate=-36.0 dB.\n"
        )

    def _set_buttons_state(self, state: str):
        for btn in (self.btn_autotune, self.btn_dry_run, self.btn_live_clean, self.btn_master_only, self.btn_rollback):
            btn.configure(state=state)

    def on_mix_style_changed(self, selected_label):
        """Updates HMS_MIX_STYLE_ACTIVE and pre-sets sliders for Acoustic vs. Heavy mode."""
        global HMS_MIX_STYLE_ACTIVE
        mode_key = HMS_MIX_MODES.get(selected_label, "auto")
        HMS_MIX_STYLE_ACTIVE = mode_key
        if mode_key == "acoustic":
            self.vocals_weight_var.set(0.90)
            self.rhythm_weight_var.set(1.02)
            self.music_weight_var.set(0.98)
            self.vocal_gate_db_var.set(-38.0)
            self.vst_overrides = {"mjuc_compress": 14.0, "mjuc_makeup": 0.5, "nova_music_pocket_db": -1.0}
            self.log_status("[INFO] Switched to ACOUSTIC / DYNAMIC ROCK: Vocals=0.90, Rhythm=1.02, Music=0.98, Gate=-38dB (Center Guitars Preserved)\n")
        elif mode_key == "heavy":
            self.vocals_weight_var.set(1.05)
            self.rhythm_weight_var.set(1.00)
            self.music_weight_var.set(0.92)
            self.vocal_gate_db_var.set(-36.0)
            self.vst_overrides = {"mjuc_compress": 18.0, "mjuc_makeup": 1.0, "nova_music_pocket_db": -3.2}
            self.log_status("[INFO] Switched to HEAVY METAL / INDUSTRIAL: Vocals=1.05, Rhythm=1.00, Music=0.92, Gate=-36dB (Mid/Side Pocket Active)\n")
        else:
            self.log_status("[INFO] Switched to AUTO-DETECT mode (evaluates song folder & stem telemetry on run).\n")

    def reset_slider_defaults(self):
        self.vocals_weight_var.set(1.18)
        self.rhythm_weight_var.set(0.92)
        self.music_weight_var.set(0.76)
        self.vocal_gate_db_var.set(-36.0)
        self.vst_overrides = {}
        self.log_status("[INFO] Reset sliders to defaults: Vocals=1.18, Rhythm=0.92, Music=0.76, Gate=-36.0 dB\n")

    def get_current_bus_weights(self) -> dict:
        return {
            "Vocals": round(float(self.vocals_weight_var.get()), 2),
            "Rhythm": round(float(self.rhythm_weight_var.get()), 2),
            "Music":  round(float(self.music_weight_var.get()), 2)
        }

    def browse_source_only(self):
        folder = filedialog.askdirectory(title="Select Source Song Stem Folder")
        if folder:
            self.active_source_var.set(folder)
            self.log_status(f"[INFO] Active Source Song Folder set to: {folder}\n")

    def browse_dest_only(self):
        folder = filedialog.askdirectory(title="Select Destination Root Folder")
        if folder:
            self.dest_root_var.set(folder)
            self.log_status(f"[INFO] Destination Root Folder set to: {folder}\n")

    def sanitize_song_name(self, raw_folder_name: str) -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9_\-]+", "_", raw_folder_name).strip("_")
        return cleaned if cleaned else "Untitled_Song"

    def clean_filename(self, filename: str, song_name: str = "") -> str:
        name, ext = os.path.splitext(filename)
        name = re.sub(r"\s*\[.*?\]", "", name)
        name = re.sub(r"\s*\(.*?\)", lambda m: "_" + m.group(0).strip(" ()"), name)
        name = re.sub(r"^[0-9]+_[a-fA-F0-9]+_", "", name)
        name = re.sub(r"_[a-fA-F0-9]{8,}", "", name)
        name = re.sub(r"__+", "_", name).strip("_-_ ")
        if song_name and not name.lower().startswith(song_name.lower()):
            name = f"{song_name}_{name}"
        return f"{name}{ext}"

    def determine_subfolder(self, filename: str) -> str:
        lower_name = filename.lower()
        if any(k in lower_name for k in ["vocal", "vocals", "vox", "acapella", "lead", "backing"]):
            return "Vocals"
        elif any(k in lower_name for k in ["drum", "drums", "rhythm", "bass", "percussion", "kick", "snare"]):
            return "Rhythm"
        else:
            return "Music"

    def process_file_path(self, file_path_str):
        file_path = Path(file_path_str)
        if file_path.suffix.lower() == ".wav":
            original_name = file_path.name
            song_name = self.sanitize_song_name(file_path.parent.name)
            cleaned_name = self.clean_filename(original_name, song_name)

            subfolder_name = self.determine_subfolder(original_name)
            dest_root = Path(self.dest_root_var.get().strip() or os.path.join(get_app_base_dir(), "HMS_Cleaned_Output"))
            target_dir = dest_root / song_name / subfolder_name

            target_dir.mkdir(parents=True, exist_ok=True)
            dest_path = target_dir / cleaned_name

            try:
                if self.move_files_var.get():
                    shutil.move(str(file_path), str(dest_path))
                    self.log_status(f"[SUCCESS] [{song_name}/{subfolder_name}] Moved: {cleaned_name}\n")
                else:
                    shutil.copy2(file_path, dest_path)
                    self.log_status(f"[SUCCESS] [{song_name}/{subfolder_name}] Copied: {cleaned_name}\n")
            except Exception as e:
                self.log_status(f"[ERROR] Failed on {original_name}: {e}\n")

    def select_files(self):
        file_paths = filedialog.askopenfilenames(
            title="Select MVSep Stems",
            filetypes=[("WAV Audio Files", "*.wav")]
        )
        if file_paths:
            first_parent = str(Path(file_paths[0]).parent)
            self.active_source_var.set(first_parent)
            create_song_checkpoint(first_parent)
            self.log_status(f"[RUN] --- Quick-Sorting {len(file_paths)} selected files ---\n")
            for fp in file_paths:
                self.process_file_path(fp)
            messagebox.showinfo("Success", "Stems renamed and sorted into <Song_Name>\\<Bus> subfolders!")

    def select_folder(self):
        folder_path = filedialog.askdirectory(title="Select MVSep Export Folder")
        if folder_path:
            self.active_source_var.set(folder_path)
            create_song_checkpoint(folder_path)
            folder = Path(folder_path)
            wav_files = list(folder.glob("*.wav"))
            self.log_status(f"[RUN] --- Quick-Sorting folder: {folder.name} ({len(wav_files)} files) ---\n")
            for fp in wav_files:
                self.process_file_path(str(fp))
            messagebox.showinfo("Success", f"Stems sorted into {folder.name}\\Vocals, Rhythm, and Music subfolders!")

    def run_ai_autotune(self):
        source_dir = self.active_source_var.get().strip()
        if not source_dir:
            picked = filedialog.askdirectory(title="Select Song Folder to AI Auto-Tune")
            if not picked:
                return
            source_dir = picked
            self.active_source_var.set(source_dir)

        self._set_buttons_state("disabled")

        def _worker():
            try:
                profile = analyze_and_autotune_song(source_dir)
                bw = profile["bus_weights"]
                gate = profile["vocal_gate_db"]
                self.vst_overrides = profile.get("vst_overrides", {})

                def _apply_ui():
                    self.vocals_weight_var.set(bw["Vocals"])
                    self.rhythm_weight_var.set(bw["Rhythm"])
                    self.music_weight_var.set(bw["Music"])
                    self.vocal_gate_db_var.set(gate)
                    messagebox.showinfo(
                        "AI Auto-Tune Complete",
                        f"Sliders & VST3 Overrides Updated:\n\n"
                        f"Vocals Weight : {bw['Vocals']}\n"
                        f"Rhythm Weight : {bw['Rhythm']}\n"
                        f"Music Weight  : {bw['Music']}\n"
                        f"Vocal Gate    : {gate} dB\n"
                        f"MJUCjr Comp   : {self.vst_overrides.get('mjuc_compress', 22.0)} dB"
                    )

                self.root.after(0, _apply_ui)
            except Exception:
                print("[ERROR] Unhandled exception in AI Auto-Tuner:")
                print(traceback.format_exc())
            finally:
                self.root.after(0, lambda: self._set_buttons_state("normal"))

        threading.Thread(target=_worker, daemon=True).start()

    def run_headless_dsp(self, dry_run=True):
        source_dir = self.active_source_var.get().strip()
        dest_root = self.dest_root_var.get().strip() or os.path.join(get_app_base_dir(), "HMS_Cleaned_Output")
        move_files = self.move_files_var.get()
        vocal_gate = float(self.vocal_gate_db_var.get())
        weights = self.get_current_bus_weights()

        if not source_dir:
            picked = filedialog.askdirectory(title="Select Song Folder for Headless VST3 Cleanup")
            if not picked:
                return
            source_dir = picked
            self.active_source_var.set(source_dir)

        if not os.path.exists(source_dir):
            messagebox.showerror("Error", f"Source folder does not exist:\n{source_dir}")
            return

        self._set_buttons_state("disabled")

        def _worker():
            try:
                summary = execute_stem_cleanup(
                    source_dir=source_dir,
                    dest_root=dest_root,
                    dry_run=dry_run,
                    move_source_files=move_files,
                    render_master=True,
                    vocal_gate_db=vocal_gate,
                    bus_weights=weights,
                    vst_overrides=self.vst_overrides
                )
                if not dry_run and summary.get("processed_count", 0) > 0:
                    self.root.after(
                        0,
                        lambda: messagebox.showinfo(
                            "HMS VST3 Cleanup & Master Complete",
                            f"Song: {summary['song_name']}\n"
                            f"Cleaned 24-Bit Stems: {summary['processed_count']}\n"
                            f"Mix Weights: V={weights['Vocals']} | R={weights['Rhythm']} | M={weights['Music']}\n"
                            f"Master File:\n{summary.get('master_wav_path')}"
                        )
                    )
            except Exception:
                print("[ERROR] Unhandled exception in Headless VST3 Worker:")
                print(traceback.format_exc())
            finally:
                self.root.after(0, lambda: self._set_buttons_state("normal"))

        threading.Thread(target=_worker, daemon=True).start()

    def run_master_only(self):
        dest_root = self.dest_root_var.get().strip() or os.path.join(get_app_base_dir(), "HMS_Cleaned_Output")
        source_dir = self.active_source_var.get().strip()
        weights = self.get_current_bus_weights()

        candidate_song_dir = None
        if source_dir:
            song_name = self.sanitize_song_name(os.path.basename(os.path.normpath(source_dir)))
            possible_path = os.path.join(dest_root, song_name)
            if os.path.exists(possible_path):
                candidate_song_dir = possible_path

        if not candidate_song_dir:
            init_dir = dest_root if os.path.exists(dest_root) else get_app_base_dir()
            picked = filedialog.askdirectory(
                initialdir=init_dir,
                title="Select Processed Song Folder (Containing Vocals / Rhythm / Music)"
            )
            if not picked:
                return
            candidate_song_dir = picked

        self._set_buttons_state("disabled")

        def _worker():
            try:
                res = render_master_mixdown(
                    dest_song_dir=candidate_song_dir,
                    bus_weights=weights
                )
                if res.get("master_wav_path"):
                    self.root.after(
                        0,
                        lambda: messagebox.showinfo(
                            "Master Mixdown Complete",
                            f"Mix Weights: V={weights['Vocals']} | R={weights['Rhythm']} | M={weights['Music']}\n"
                            f"Peak Level: {res.get('peak_db')} dBFS\n"
                            f"Master File:\n{res.get('master_wav_path')}"
                        )
                    )
            except Exception:
                print("[ERROR] Unhandled exception in Master Mixdown Worker:")
                print(traceback.format_exc())
            finally:
                self.root.after(0, lambda: self._set_buttons_state("normal"))

        threading.Thread(target=_worker, daemon=True).start()

    def run_rollback_recovery(self):
        vault_root = os.path.join(get_app_base_dir(), "_HMS_Rollback_Vault")
        source_dir = self.active_source_var.get().strip()
        song_name = None

        if source_dir:
            song_name = os.path.basename(os.path.normpath(source_dir))
            if not os.path.exists(os.path.join(vault_root, song_name)):
                song_name = None

        if not song_name:
            if not os.path.exists(vault_root):
                messagebox.showinfo("Rollback Vault", f"No checkpoints exist yet in:\n{vault_root}")
                return
            picked = filedialog.askdirectory(
                initialdir=vault_root,
                title="Select Song Folder Inside _HMS_Rollback_Vault to Restore"
            )
            if not picked:
                return
            song_name = os.path.basename(os.path.normpath(picked))

        ok = restore_song_checkpoint(song_name, vault_root=vault_root)
        if ok:
            messagebox.showinfo("Rollback Complete", f"Restored latest checkpoint for '{song_name}'!")
        else:
            messagebox.showerror("Rollback Failed", f"Could not restore checkpoint for '{song_name}'. Check console log.")

    def log_status(self, message):
        self.status_box.insert(tk.END, message)
        self.status_box.see(tk.END)


# ==============================================================================
# ISOLATED VERIFICATION DRIVERS (CLI FLAGS)
# ==============================================================================
def _create_dummy_wav(filepath, freq_hz=220.0, duration_sec=1.2, sr=44100, gain=0.25):
    t = np.linspace(0, duration_sec, int(sr * duration_sec), endpoint=False)
    signal = (gain * np.sin(2 * np.pi * freq_hz * t) * 32767).astype(np.int16)
    stereo_interleaved = np.column_stack((signal, signal)).ravel()
    with wave.open(filepath, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo_interleaved.tobytes())


def _verify_layer2b_full_dsp_pipeline():
    print("=== HMS Single-File App: Full Headless DSP Verification ===")
    base_dir = get_app_base_dir()
    test_raw_dir = os.path.join(base_dir, "_layer2b_raw_in", "Test_Track")
    test_out_root = os.path.join(base_dir, "_layer2b_clean_out")
    os.makedirs(test_raw_dir, exist_ok=True)

    _create_dummy_wav(os.path.join(test_raw_dir, "01_Test_(Vocals).wav"), freq_hz=440.0, gain=0.25)
    _create_dummy_wav(os.path.join(test_raw_dir, "02_Test_(Drums).wav"), freq_hz=90.0, gain=0.25)
    _create_dummy_wav(os.path.join(test_raw_dir, "03_Test_(Guitars).wav"), freq_hz=330.0, gain=0.25)
    _create_dummy_wav(os.path.join(test_raw_dir, "04_Test_(Woodwinds).wav"), freq_hz=600.0, gain=0.000001)

    profile = analyze_and_autotune_song(test_raw_dir)
    res = execute_stem_cleanup(
        source_dir=test_raw_dir,
        dest_root=test_out_root,
        dry_run=False,
        move_source_files=False,
        render_master=True,
        vocal_gate_db=profile["vocal_gate_db"],
        bus_weights=profile["bus_weights"],
        vst_overrides=profile["vst_overrides"]
    )
    assert res["master_wav_path"] and os.path.exists(res["master_wav_path"])

    shutil.rmtree(os.path.join(base_dir, "_layer2b_raw_in"), ignore_errors=True)
    shutil.rmtree(test_out_root, ignore_errors=True)
    shutil.rmtree(os.path.join(base_dir, "_HMS_Rollback_Vault", "Test_Track"), ignore_errors=True)
    print("[SUCCESS] FULL HEADLESS ENGINE VERIFICATION PASSED 100%!")




# ==============================================================================
# GEMINI ON-THE-FLY TUNER & SAVED API KEY EXTENSION FOR HMS STUDIO GUI
# ==============================================================================
def _attach_gemini_controls_to_hms_gui():
    try:
        import hms_gemini_tuner as gt
    except ImportError:
        gt = None

    if "HMSStudioSingleFileGUI" not in globals():
        return

    orig_init = HMSStudioSingleFileGUI.__init__

    def _patched_init(self, root):
        orig_init(self, root)
        if getattr(self, "_gemini_bar_attached", False):
            return
        self._gemini_bar_attached = True

        # Build a dark-mode Gemini API Key & On-the-Fly Master WAV Tuner bar at the top
        gem_frame = tk.LabelFrame(
            self.root,
            text=" Gemini 3.8 Flash On-the-Fly Connector (Saved Key + Live Master WAV Tuner) ",
            bg="#151922",
            fg="#7dcfff",
            font=("Consolas", 10, "bold"),
            padx=10,
            pady=6,
        )
        gem_frame.pack(fill="x", padx=14, pady=(2, 6))

        tk.Label(
            gem_frame, text="Gemini API Key:", bg="#151922", fg="#c0caf5", font=("Consolas", 9)
        ).pack(side="left", padx=(0, 6))

        saved_key = gt.load_or_save_gemini_key(log_callback=lambda _: None) if gt else ""
        self.gemini_key_var = tk.StringVar(value=saved_key)
        self.gemini_entry = tk.Entry(
            gem_frame,
            textvariable=self.gemini_key_var,
            show="*",
            width=34,
            bg="#1f2335",
            fg="#c0caf5",
            insertbackground="#c0caf5",
            font=("Consolas", 9),
        )
        self.gemini_entry.pack(side="left", padx=(0, 6))

        self._show_gem_key = tk.BooleanVar(value=False)

        def _toggle_gem_show():
            self.gemini_entry.config(show="" if self._show_gem_key.get() else "*")

        tk.Checkbutton(
            gem_frame,
            text="Show",
            variable=self._show_gem_key,
            command=_toggle_gem_show,
            bg="#151922",
            fg="#c0caf5",
            selectcolor="#1f2335",
            activebackground="#151922",
            font=("Consolas", 9),
        ).pack(side="left", padx=(0, 6))

        def _save_gem_key():
            key_val = self.gemini_key_var.get().strip()
            if not key_val:
                messagebox.showwarning("Empty Key", "Paste your Gemini API Key first.")
                return
            if gt:
                gt.load_or_save_gemini_key(key_val)
                messagebox.showinfo(
                    "Saved",
                    "Gemini API Key saved to ~/.mvsep_hms_config.json!\n"
                    "It is now shared between HMS Stem Cleaner and MVSep GUI.",
                )

        tk.Button(
            gem_frame,
            text="💾 Save Key",
            command=_save_gem_key,
            bg="#3b4261",
            fg="#ffffff",
            font=("Consolas", 9, "bold"),
            padx=8,
        ).pack(side="left", padx=(0, 8))

        def _tune_master_wav_on_the_fly():
            if not gt:
                messagebox.showerror("Missing Module", "hms_gemini_tuner.py was not found.")
                return
            picked_wav = filedialog.askopenfilename(
                title="Select Master Mix WAV (or Stem Folder) to Tune On the Fly",
                filetypes=[("WAV Audio Files", "*.wav"), ("All Files", "*.*")],
            )
            if not picked_wav:
                return
            key_val = self.gemini_key_var.get().strip()
            if key_val:
                gt.load_or_save_gemini_key(key_val)

            def _apply_sliders(prof):
                bw = prof.get("bus_weights", {})
                if hasattr(self, "vox_weight_var"):
                    self.vox_weight_var.set(bw.get("Vocals", 1.10))
                if hasattr(self, "rhy_weight_var"):
                    self.rhy_weight_var.set(bw.get("Rhythm", 0.92))
                if hasattr(self, "mus_weight_var"):
                    self.mus_weight_var.set(bw.get("Music", 0.80))
                if hasattr(self, "vocal_gate_var"):
                    self.vocal_gate_var.set(prof.get("vocal_gate_db", -36.0))

            def _worker():
                res = gt.run_on_the_fly_gemini_mix_loop(
                    target_path=picked_wav,
                    api_key=key_val,
                    auto_reglue_master=True,
                    gui_slider_callback=lambda p: self.root.after(0, _apply_sliders, p),
                )
                out_wav = res.get("master_wav_path")
                if out_wav:
                    self.root.after(
                        0,
                        lambda: messagebox.showinfo(
                            "Gemini On-the-Fly Master Ready",
                            f"Tuned Master WAV written to:\n{out_wav}",
                        ),
                    )

            threading.Thread(target=_worker, daemon=True).start()

        tk.Button(
            gem_frame,
            text="✨ GEMINI TUNE MASTER MIX WAV",
            command=_tune_master_wav_on_the_fly,
            bg="#7aa2f7",
            fg="#151922",
            font=("Consolas", 9, "bold"),
            padx=10,
        ).pack(side="right", padx=4)

    HMSStudioSingleFileGUI.__init__ = _patched_init


_attach_gemini_controls_to_hms_gui()








# ==============================================================================
# 5 LIVE VST3 SLIDERS + AUTO-SAVE / LOAD MIX JSON EXTENSION FOR HMS STUDIO GUI
# ==============================================================================
def _attach_9_sliders_and_json_to_hms_gui():
    if "HMSStudioSingleFileGUI" not in globals():
        return

    orig_init = HMSStudioSingleFileGUI.__init__

    def _patched_9_slider_init(self, root):
        orig_init(self, root)
        if getattr(self, "_vst_9_sliders_attached", False):
            return
        self._vst_9_sliders_attached = True
        globals()["_ACTIVE_HMS_GUI_INSTANCE"] = self

        # 1. Expand window height so all panels and the log box fit comfortably on screen
        try:
            self.root.geometry("980x840")
            self.root.minsize(920, 760)
        except Exception:
            pass

        # 2. Locate the black log Text widget's top-level container and shrink its default height
        log_pack_target = None
        w = getattr(self, "status_box", None)
        if w is not None:
            try:
                w.configure(height=6)
            except Exception:
                pass
            p = w
            while p is not None and getattr(p, "master", None) != self.root:
                p = getattr(p, "master", None)
            if p is not None:
                log_pack_target = p

        # Also move the Gemini 3.8 Flash bar ABOVE the log box so it isn't clipped at the bottom
        for child in list(self.root.winfo_children()):
            try:
                title_txt = str(child.cget("text")) if "text" in child.keys() else ""
                if "Gemini" in title_txt and log_pack_target is not None and child != log_pack_target:
                    child.pack_forget()
                    child.pack(fill="x", padx=14, pady=(2, 4), before=log_pack_target)
            except Exception:
                pass

        # 3. Initialize the 5 new VST3 & Master Limiter DoubleVars
        self.nova_pocket_db_var = tk.DoubleVar(value=-2.5)
        self.mjuc_compress_var = tk.DoubleVar(value=18.0)
        self.mjuc_makeup_var = tk.DoubleVar(value=1.5)
        self.chow_drive_var = tk.DoubleVar(value=0.35)
        self.master_ceiling_var = tk.DoubleVar(value=-0.3)

        vst_frame = tk.LabelFrame(
            self.root,
            text=" 🎛️ VST3 Bus Levers & Mix Settings JSON (Auto-Saved on Every Render) ",
            bg="#1e1e1e",
            fg="#00ff88",
            font=("Consolas", 10, "bold"),
            padx=10,
            pady=4,
        )
        if log_pack_target is not None:
            vst_frame.pack(fill="x", padx=14, pady=(2, 4), before=log_pack_target)
        else:
            vst_frame.pack(fill="x", padx=14, pady=(2, 4))

        vst_frame.columnconfigure(1, weight=1)
        vst_frame.columnconfigure(3, weight=1)

        # Row 0: Vocal Pocket (dB) & Vocal Comp (MJUCjr)
        tk.Label(vst_frame, text="Vocal Pocket (dB)   :", bg="#1e1e1e", fg="#ff6b6b", font=("Consolas", 9, "bold")).grid(row=0, column=0, sticky="w", padx=(2, 6))
        tk.Scale(vst_frame, variable=self.nova_pocket_db_var, from_=-6.0, to=0.0, resolution=0.1, orient="horizontal", bg="#1e1e1e", fg="#ff6b6b", troughcolor="#111111", highlightthickness=0, length=150).grid(row=0, column=1, sticky="ew", padx=4)

        tk.Label(vst_frame, text="Vocal Comp (MJUCjr) :", bg="#1e1e1e", fg="#ff6b6b", font=("Consolas", 9, "bold")).grid(row=0, column=2, sticky="w", padx=(12, 6))
        tk.Scale(vst_frame, variable=self.mjuc_compress_var, from_=0.0, to=40.0, resolution=0.5, orient="horizontal", bg="#1e1e1e", fg="#ff6b6b", troughcolor="#111111", highlightthickness=0, length=150).grid(row=0, column=3, sticky="ew", padx=4)

        # Row 1: Vocal Makeup (dB) & Rhythm Tape Drive
        tk.Label(vst_frame, text="Vocal Makeup (dB)   :", bg="#1e1e1e", fg="#f39c12", font=("Consolas", 9, "bold")).grid(row=1, column=0, sticky="w", padx=(2, 6))
        tk.Scale(vst_frame, variable=self.mjuc_makeup_var, from_=0.0, to=6.0, resolution=0.1, orient="horizontal", bg="#1e1e1e", fg="#f39c12", troughcolor="#111111", highlightthickness=0, length=150).grid(row=1, column=1, sticky="ew", padx=4)

        tk.Label(vst_frame, text="Rhythm Tape Drive   :", bg="#1e1e1e", fg="#f39c12", font=("Consolas", 9, "bold")).grid(row=1, column=2, sticky="w", padx=(12, 6))
        tk.Scale(vst_frame, variable=self.chow_drive_var, from_=0.0, to=1.0, resolution=0.02, orient="horizontal", bg="#1e1e1e", fg="#f39c12", troughcolor="#111111", highlightthickness=0, length=150).grid(row=1, column=3, sticky="ew", padx=4)

        # Row 2: Master Ceiling (dB) + Save / Load / Reset Buttons
        tk.Label(vst_frame, text="Master Ceiling (dB) :", bg="#1e1e1e", fg="#00ff88", font=("Consolas", 9, "bold")).grid(row=2, column=0, sticky="w", padx=(2, 6))
        tk.Scale(vst_frame, variable=self.master_ceiling_var, from_=-2.0, to=-0.1, resolution=0.1, orient="horizontal", bg="#1e1e1e", fg="#00ff88", troughcolor="#111111", highlightthickness=0, length=150).grid(row=2, column=1, sticky="ew", padx=4)

        btn_row = tk.Frame(vst_frame, bg="#1e1e1e")
        btn_row.grid(row=2, column=2, columnspan=2, sticky="ew", padx=4, pady=(4, 2))

        tk.Button(
            btn_row,
            text="💾 Save Mix JSON",
            command=self.save_mix_json_clicked,
            bg="#1e4620",
            fg="#ffffff",
            font=("Consolas", 8, "bold"),
            padx=6,
            pady=3,
        ).pack(side="left", expand=True, fill="x", padx=(0, 3))

        tk.Button(
            btn_row,
            text="📂 Load Mix JSON",
            command=self.load_mix_json_clicked,
            bg="#1b3a57",
            fg="#ffffff",
            font=("Consolas", 8, "bold"),
            padx=6,
            pady=3,
        ).pack(side="left", expand=True, fill="x", padx=3)

        tk.Button(
            btn_row,
            text="↺ Reset 9 Sliders",
            command=self.reset_all_9_sliders,
            bg="#333333",
            fg="#ffffff",
            font=("Consolas", 8, "bold"),
            padx=6,
            pady=3,
        ).pack(side="left", expand=True, fill="x", padx=(3, 0))

    def _read_4_main_sliders(self):
        v_var = getattr(self, "vocals_weight_var", getattr(self, "vox_weight_var", None))
        r_var = getattr(self, "rhythm_weight_var", getattr(self, "rhy_weight_var", None))
        m_var = getattr(self, "music_weight_var", getattr(self, "mus_weight_var", None))
        g_var = getattr(self, "vocal_gate_db_var", getattr(self, "vocal_gate_var", None))
        weights = {
            "Vocals": round(float(v_var.get()), 3) if v_var else 1.08,
            "Rhythm": round(float(r_var.get()), 3) if r_var else 1.04,
            "Music": round(float(m_var.get()), 3) if m_var else 0.90,
        }
        gate_db = round(float(g_var.get()), 2) if g_var else -33.0
        return weights, gate_db

    def get_current_vst_overrides(self):
        merged = dict(getattr(self, "vst_overrides", {}) or {})
        merged.update({
            "nova_music_pocket_db": round(float(self.nova_pocket_db_var.get()), 2),
            "mjuc_compress": round(float(self.mjuc_compress_var.get()), 2),
            "mjuc_makeup": round(float(self.mjuc_makeup_var.get()), 2),
            "chow_rhythm_drive": round(float(self.chow_drive_var.get()), 3),
            "master_ceiling_db": round(float(self.master_ceiling_var.get()), 2),
        })
        self.vst_overrides = merged
        return merged

    def apply_loaded_preset_to_sliders(self, preset_dict):
        if not isinstance(preset_dict, dict):
            return
        bw = preset_dict.get("bus_weights", {})
        v_var = getattr(self, "vocals_weight_var", getattr(self, "vox_weight_var", None))
        r_var = getattr(self, "rhythm_weight_var", getattr(self, "rhy_weight_var", None))
        m_var = getattr(self, "music_weight_var", getattr(self, "mus_weight_var", None))
        g_var = getattr(self, "vocal_gate_db_var", getattr(self, "vocal_gate_var", None))

        if v_var and "Vocals" in bw:
            v_var.set(round(float(bw["Vocals"]), 2))
        if r_var and "Rhythm" in bw:
            r_var.set(round(float(bw["Rhythm"]), 2))
        if m_var and "Music" in bw:
            m_var.set(round(float(bw["Music"]), 2))
        if g_var and "vocal_gate_db" in preset_dict:
            g_var.set(round(float(preset_dict["vocal_gate_db"]), 1))

        vst = preset_dict.get("vst_overrides", {})
        if "nova_music_pocket_db" in vst:
            self.nova_pocket_db_var.set(round(float(vst["nova_music_pocket_db"]), 2))
        if "mjuc_compress" in vst:
            self.mjuc_compress_var.set(round(float(vst["mjuc_compress"]), 2))
        if "mjuc_makeup" in vst:
            self.mjuc_makeup_var.set(round(float(vst["mjuc_makeup"]), 2))
        if "chow_rhythm_drive" in vst:
            self.chow_drive_var.set(round(float(vst["chow_rhythm_drive"]), 3))
        if "master_ceiling_db" in vst:
            self.master_ceiling_var.set(round(float(vst["master_ceiling_db"]), 2))
        self.vst_overrides = dict(vst)

    def reset_all_9_sliders(self):
        if hasattr(self, "reset_slider_defaults"):
            try:
                self.reset_slider_defaults()
            except Exception:
                pass
        self.nova_pocket_db_var.set(-2.5)
        self.mjuc_compress_var.set(18.0)
        self.mjuc_makeup_var.set(1.5)
        self.chow_drive_var.set(0.35)
        self.master_ceiling_var.set(-0.3)
        self.get_current_vst_overrides()
        print("[INFO] Reset all 9 sliders (4 Mix Balance + 5 VST3/Limiter Levers) to defaults.")

    def _get_active_song_folder(self):
        for attr in ("dest_dir_var", "source_dir_var", "src_var", "dst_var"):
            var_obj = getattr(self, attr, None)
            if var_obj:
                val = var_obj.get().strip()
                if val and os.path.isdir(val):
                    return val
        return ""

    def save_mix_json_clicked(self):
        target_dir = self._get_active_song_folder()
        if not target_dir:
            target_dir = filedialog.askdirectory(title="Select Song Folder to Save Mix Settings JSON")
        if not target_dir:
            return
        weights, gate_db = self._read_4_main_sliders()
        saved_path = save_song_mix_json(
            song_dir=target_dir,
            bus_weights=weights,
            vocal_gate_db=gate_db,
            mix_style=globals().get("HMS_MIX_STYLE_ACTIVE", "heavy"),
            vst_overrides=self.get_current_vst_overrides(),
        )
        if saved_path:
            messagebox.showinfo("Mix JSON Saved", f"Saved all 9 slider settings to:\n{saved_path}")

    def load_mix_json_clicked(self):
        start_dir = self._get_active_song_folder() or os.getcwd()
        json_file = filedialog.askopenfilename(
            title="Select Song Mix Settings JSON",
            initialdir=start_dir if os.path.isdir(start_dir) else os.getcwd(),
            filetypes=[("Mix Settings JSON", "*_MIX_SETTINGS.json *.json"), ("All Files", "*.*")],
        )
        if not json_file:
            return
        loaded = load_song_mix_json(json_file)
        if loaded:
            self.apply_loaded_preset_to_sliders(loaded)
            messagebox.showinfo("Mix JSON Loaded", f"Applied 9-slider preset from:\n{os.path.basename(json_file)}")

    HMSStudioSingleFileGUI.__init__ = _patched_9_slider_init
    HMSStudioSingleFileGUI._read_4_main_sliders = _read_4_main_sliders
    HMSStudioSingleFileGUI.get_current_vst_overrides = get_current_vst_overrides
    HMSStudioSingleFileGUI.apply_loaded_preset_to_sliders = apply_loaded_preset_to_sliders
    HMSStudioSingleFileGUI.reset_all_9_sliders = reset_all_9_sliders
    HMSStudioSingleFileGUI._get_active_song_folder = _get_active_song_folder
    HMSStudioSingleFileGUI.save_mix_json_clicked = save_mix_json_clicked
    HMSStudioSingleFileGUI.load_mix_json_clicked = load_mix_json_clicked

    _orig_render_master = globals().get("render_master_mixdown")
    _orig_exec_cleanup = globals().get("execute_stem_cleanup")

    if callable(_orig_render_master) and not getattr(_orig_render_master, "_is_9slider_wrapped", False):
        def _wrapped_render_master(
            dest_song_dir,
            song_name=None,
            vst3_status=None,
            bus_weights=None,
            vocal_gate_db=-33.0,
            vst_overrides=None,
            stem_overrides=None,
            write_glued_buses=True,
        ):
            gui_inst = globals().get("_ACTIVE_HMS_GUI_INSTANCE")
            if gui_inst is not None:
                try:
                    gui_weights, gui_gate = gui_inst._read_4_main_sliders()
                    if bus_weights is None:
                        bus_weights = gui_weights
                    if vocal_gate_db == -33.0:
                        vocal_gate_db = gui_gate
                    if not vst_overrides:
                        vst_overrides = gui_inst.get_current_vst_overrides()
                except Exception:
                    pass
            return _orig_render_master(
                dest_song_dir=dest_song_dir,
                song_name=song_name,
                vst3_status=vst3_status,
                bus_weights=bus_weights,
                vocal_gate_db=vocal_gate_db,
                vst_overrides=vst_overrides,
                stem_overrides=stem_overrides,
                write_glued_buses=write_glued_buses,
            )
        _wrapped_render_master._is_9slider_wrapped = True
        globals()["render_master_mixdown"] = _wrapped_render_master

    if callable(_orig_exec_cleanup) and not getattr(_orig_exec_cleanup, "_is_9slider_wrapped", False):
        def _wrapped_exec_cleanup(*args, **kwargs):
            gui_inst = globals().get("_ACTIVE_HMS_GUI_INSTANCE")
            if gui_inst is not None:
                try:
                    if not kwargs.get("vst_overrides"):
                        kwargs["vst_overrides"] = gui_inst.get_current_vst_overrides()
                except Exception:
                    pass
            return _orig_exec_cleanup(*args, **kwargs)
        _wrapped_exec_cleanup._is_9slider_wrapped = True
        globals()["execute_stem_cleanup"] = _wrapped_exec_cleanup


_attach_9_sliders_and_json_to_hms_gui()


def _run_v15_track2_self_test() -> None:
    import tempfile

    sample_rate = 48_000
    print("[RUN] Running isolated v1.5 Track 2 DSP self-test...")
    try:
        with tempfile.TemporaryDirectory(prefix="hms_v15_track2_") as temp_dir:
            sample_count = sample_rate * 4
            time_axis = np.arange(sample_count, dtype=np.float64) / sample_rate
            amplitude = np.where(time_axis < 2.0, 0.04, 0.30)
            rider_source = np.vstack((
                amplitude * np.sin(2.0 * np.pi * 220.0 * time_axis),
                amplitude * np.sin(2.0 * np.pi * 220.0 * time_axis),
            )).astype(np.float32)
            rider_path = os.path.join(temp_dir, "vocal_rider_fixture.wav")
            assert write_wav_atomic(rider_path, rider_source, sample_rate), "Could not write rider fixture."
            with AudioFile(rider_path) as audio_file:
                rider_fixture = np.ascontiguousarray(audio_file.read(audio_file.frames), dtype=np.float32)
            rider_fixture_original = rider_fixture.copy()

            rider_result = apply_v15_vocal_rider(rider_fixture, sample_rate, max_adjustment_db=4.0)
            rider_repeat = apply_v15_vocal_rider(rider_fixture, sample_rate, max_adjustment_db=4.0)
            assert np.all(np.isfinite(rider_result)), "Vocal rider produced non-finite audio."
            assert np.allclose(rider_result, rider_repeat), "Vocal rider output is not deterministic."
            quiet_slice = rider_fixture[:, int(0.25 * sample_rate):int(1.75 * sample_rate)]
            loud_slice = rider_fixture[:, int(2.25 * sample_rate):int(3.75 * sample_rate)]
            quiet_after = rider_result[:, int(0.25 * sample_rate):int(1.75 * sample_rate)]
            loud_after = rider_result[:, int(2.25 * sample_rate):int(3.75 * sample_rate)]
            input_gap_db = abs(
                20.0 * np.log10(np.sqrt(np.mean(loud_slice ** 2)) + 1e-8)
                - 20.0 * np.log10(np.sqrt(np.mean(quiet_slice ** 2)) + 1e-8)
            )
            output_gap_db = abs(
                20.0 * np.log10(np.sqrt(np.mean(loud_after ** 2)) + 1e-8)
                - 20.0 * np.log10(np.sqrt(np.mean(quiet_after ** 2)) + 1e-8)
            )
            assert output_gap_db < input_gap_db - 3.0, "Vocal rider did not reduce the quiet/loud level gap."
            assert np.array_equal(rider_fixture, rider_fixture_original), "Vocal rider modified its input fixture."

            deesser_time = np.arange(sample_rate * 2, dtype=np.float64) / sample_rate
            sibilance_gate = ((deesser_time >= 0.5) & (deesser_time < 1.5)).astype(np.float64)
            deesser_mono = (
                0.08 * np.sin(2.0 * np.pi * 220.0 * deesser_time)
                + sibilance_gate * 0.28 * np.sin(2.0 * np.pi * 6800.0 * deesser_time)
            )
            deesser_source = np.vstack((deesser_mono, deesser_mono)).astype(np.float32)
            deesser_path = os.path.join(temp_dir, "deesser_fixture.wav")
            assert write_wav_atomic(deesser_path, deesser_source, sample_rate), "Could not write de-esser fixture."
            with AudioFile(deesser_path) as audio_file:
                deesser_fixture = np.ascontiguousarray(audio_file.read(audio_file.frames), dtype=np.float32)
            deesser_fixture_original = deesser_fixture.copy()

            deesser_result = apply_v15_vocal_deesser(deesser_fixture, sample_rate, max_reduction_db=4.0)
            deesser_repeat = apply_v15_vocal_deesser(deesser_fixture, sample_rate, max_reduction_db=4.0)
            assert np.all(np.isfinite(deesser_result)), "De-esser produced non-finite audio."
            assert np.allclose(deesser_result, deesser_repeat), "De-esser output is not deterministic."

            def projected_tone_rms(signal: np.ndarray, frequency: float) -> float:
                start = int(0.75 * sample_rate)
                end = int(1.25 * sample_rate)
                segment = signal[0, start:end].astype(np.float64)
                phase = 2.0 * np.pi * frequency * np.arange(segment.size) / sample_rate
                cosine = 2.0 * np.mean(segment * np.cos(phase))
                sine = 2.0 * np.mean(segment * np.sin(phase))
                return float(np.sqrt(cosine * cosine + sine * sine) / np.sqrt(2.0))

            high_before = projected_tone_rms(deesser_fixture, 6800.0)
            high_after = projected_tone_rms(deesser_result, 6800.0)
            low_before = projected_tone_rms(deesser_fixture, 220.0)
            low_after = projected_tone_rms(deesser_result, 220.0)
            assert high_after < high_before * 0.85, "De-esser did not reduce the 6.8 kHz sibilance."
            assert abs(20.0 * np.log10((low_after + 1e-8) / (low_before + 1e-8))) < 0.5, (
                "De-esser altered the 220 Hz vocal fundamental."
            )
            assert np.array_equal(deesser_fixture, deesser_fixture_original), "De-esser modified its input fixture."

            assert np.array_equal(
                apply_v15_vocal_rider(rider_fixture, sample_rate, max_adjustment_db=0.0),
                rider_fixture,
            ), "A zero vocal-rider range must leave audio unchanged."
            assert np.array_equal(
                apply_v15_vocal_deesser(deesser_fixture, sample_rate, max_reduction_db=0.0),
                deesser_fixture,
            ), "A zero de-esser range must leave audio unchanged."
            try:
                apply_v15_vocal_rider(rider_fixture, 0, max_adjustment_db=4.0)
            except ValueError:
                pass
            else:
                raise AssertionError("Vocal rider did not reject a zero sample rate.")

            print(
                f"[SUCCESS] Track 2 self-test passed: vocal level gap "
                f"{input_gap_db:.1f} -> {output_gap_db:.1f} dB; "
                f"6.8 kHz attenuation {20.0 * np.log10(high_after / high_before):.1f} dB."
            )
    except Exception:
        print("[ERROR] v1.5 Track 2 DSP self-test failed:")
        print(traceback.format_exc())
        raise


def run_selftest() -> bool:
    """Run localized isolated self-tests for HMS stem cleaner DSP and versioned master naming."""
    import tempfile as _tempfile
    try:
        with _tempfile.TemporaryDirectory(prefix="hms_cleaner_ver_") as temp_dir:
            p1 = resolve_versioned_master_path(temp_dir, "Demo_Song")
            assert os.path.basename(p1) == "Demo_Song_MASTER_MIX.wav", p1
            with open(p1, "wb") as fh:
                fh.write(b"RIFFv1")
            p2 = resolve_versioned_master_path(temp_dir, "Demo_Song")
            assert os.path.basename(p2) == "Demo_Song_v2_MASTER_MIX.wav", p2
            with open(p2, "wb") as fh:
                fh.write(b"RIFFv2")
            p3 = resolve_versioned_master_path(temp_dir, "Demo_Song")
            assert os.path.basename(p3) == "Demo_Song_v3_MASTER_MIX.wav", p3
            assert os.path.isfile(p1) and os.path.isfile(p2)
            assert _strip_song_dir_suffix("Demo_Song_stems") == "Demo_Song"
            assert _strip_song_dir_suffix("Demo_Song_Raw_Stems") == "Demo_Song"
            assert _strip_song_dir_suffix("Demo_Song_Cleaned") == "Demo_Song"
            nested_stems = os.path.join(temp_dir, "Demo_Song", "Demo_Song_stems")
            os.makedirs(nested_stems, exist_ok=True)
            dry_m = scan_and_plan_dry_run(nested_stems, dest_root=None)
            assert dry_m["song_name"] == "Demo_Song", dry_m
            assert os.path.normpath(dry_m["dest_song_dir"]) == os.path.normpath(
                os.path.join(temp_dir, "Demo_Song", "Demo_Song_Cleaned")
            ), dry_m
        # Verify reverb-safe noise-gate profiles (bypass, gentle, standard slider-tracking)
        gp_off = resolve_gate_profile(-60.0)
        assert gp_off["mode"] == "bypass" and gp_off["vocal_pre"] is None and gp_off["vocal_post"] is None and gp_off["rhythm"] is None, gp_off
        gp_gentle = resolve_gate_profile(-48.0)
        assert gp_gentle["mode"] == "gentle" and gp_gentle["vocal_post"] is None and gp_gentle["vocal_pre"]["release_ms"] >= 240.0, gp_gentle
        assert gp_gentle["rhythm"]["threshold_db"] <= -48.0, gp_gentle
        gp_std = resolve_gate_profile(-36.0)
        assert gp_std["mode"] == "standard" and gp_std["vocal_post"]["threshold_db"] == -34.0, gp_std
        gp_hot = resolve_gate_profile(-28.0)
        assert gp_hot["vocal_post"]["threshold_db"] == -30.0, gp_hot

        _run_v15_track2_self_test()
        print("[SUCCESS] hms_stem_cleaner_app --selftest PASSED 100%.")
        return True
    except Exception:
        print("[ERROR] hms_stem_cleaner_app --selftest failed:")
        print(traceback.format_exc())
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HMS Stem Cleaner Single-File Application")
    parser.add_argument("--source", type=str, default=None, help="Run headless CLI cleanup on source folder")
    parser.add_argument("--dest", type=str, default=None, help="Destination root folder for CLI mode")
    parser.add_argument("--live", action="store_true", help="Execute live render in CLI mode")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    parser.add_argument("--test-layer2b", action="store_true", help="Run full headless verification self-test")
    parser.add_argument("--self-test-track2", action="store_true", help="Run isolated v1.5 Track 2 DSP self-test")
    args = parser.parse_args()

    if args.selftest:
        sys.exit(0 if run_selftest() else 1)
    elif args.self_test_track2:
        _run_v15_track2_self_test()
    elif args.test_layer2b:
        _verify_layer2b_full_dsp_pipeline()
    elif args.source:
        execute_stem_cleanup(
            source_dir=args.source,
            dest_root=args.dest,
            dry_run=(not args.live),
            render_master=True
        )
    else:
        root_win = tk.Tk()
        app_gui = HMSStudioSingleFileGUI(root_win)
        root_win.mainloop()