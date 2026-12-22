import json
import math
import os
import re
import time
import traceback

STEM_OVERRIDE_DEFAULTS = {
    "mute": False,
    "solo": False,
    "gain_db": 0.0,
    "pan": 0.0,
    "width_pct": 100.0,
    "hpf_hz": 20.0,
    "lpf_hz": 20000.0,
}

STEM_OVERRIDE_RANGES = {
    "gain_db": (-12.0, 6.0),
    "pan": (-1.0, 1.0),
    "width_pct": (0.0, 150.0),
    "hpf_hz": (20.0, 500.0),
    "lpf_hz": (2000.0, 20000.0),
}


def normalize_stem_name(name):
    """Return a stable key for matching stem names across UI, files, and JSON."""
    return re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")


def normalize_stem_overrides(overrides):
    """Validate optional per-stem console settings, keeping neutral defaults."""
    if not isinstance(overrides, dict):
        return {}

    normalized = {}
    for raw_name, raw_values in overrides.items():
        stem_name = normalize_stem_name(raw_name)
        if not stem_name or not isinstance(raw_values, dict):
            continue
        values = dict(STEM_OVERRIDE_DEFAULTS)
        values["mute"] = raw_values.get("mute") is True
        values["solo"] = raw_values.get("solo") is True
        for key, (minimum, maximum) in STEM_OVERRIDE_RANGES.items():
            raw_value = raw_values.get(key, values[key])
            if isinstance(raw_value, bool):
                continue
            try:
                number = float(raw_value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                values[key] = round(max(minimum, min(maximum, number)), 3)
        normalized[stem_name] = values
    return normalized


# Default mixer controls and VST3 configuration
DEFAULT_MIX_PRESET = {
    "schema_version": "1.5.0",
    "mix_style": "heavy",
    "vocal_gate_db": -33.0,
    "bus_weights": {
        "Vocals": 1.08,
        "Rhythm": 1.04,
        "Music": 0.90,
    },
    "vst_overrides": {
        "nova_music_pocket_db": -2.5,
        "mjuc_compress": 18.0,
        "mjuc_makeup": 1.5,
        "chow_rhythm_drive": 0.35,
        "master_ceiling_db": -0.3,
        "v15_deesser_max_reduction_db": 4.0,
        "v15_vocal_rider_range_db": 4.0,
        "v15_auto_lufs_enable": False,
        "v15_target_lufs": -16.0,
        "v19_master_eq_enable": False,
        "v19_master_eq_preset": "flat",
        "v19_eq_low_db": 0.0,
        "v19_eq_mud_db": 0.0,
        "v19_eq_presence_db": 0.0,
        "v19_eq_bite_db": 0.0,
        "v19_eq_air_db": 0.0,
        "v19_eq_tilt_db": 0.0,
        "v19_eq_match_strength": 75.0,
    },
}

_V19_EQ_BAND_KEYS = (
    "v19_eq_low_db",
    "v19_eq_mud_db",
    "v19_eq_presence_db",
    "v19_eq_bite_db",
    "v19_eq_air_db",
)

_V19_EQ_PRESET_NAMES = {
    "flat",
    "industrial_metal",
    "acoustic_rock",
    "dark_synth_pop",
    "hiphop_sub",
    "warm_vintage",
    "custom",
    "matched_slot_a",
}


def _normalize_vst_overrides(raw_overrides):
    """Merge and type-preserve vst_overrides (booleans, preset strings, and clamped floats)."""
    merged = dict(DEFAULT_MIX_PRESET["vst_overrides"])
    if not isinstance(raw_overrides, dict):
        return merged
    for k, v in raw_overrides.items():
        if v is None:
            continue
        if k in ("v15_auto_lufs_enable", "v19_master_eq_enable") or isinstance(v, bool):
            merged[k] = bool(v)
        elif k == "v19_master_eq_preset":
            preset_val = str(v).strip().lower()
            merged[k] = preset_val if preset_val in _V19_EQ_PRESET_NAMES else "flat"
        elif k == "v15_target_lufs":
            try:
                val = float(v)
                if math.isfinite(val):
                    merged[k] = round(max(-20.0, min(-10.0, val)), 2)
            except (TypeError, ValueError):
                continue
        elif k in _V19_EQ_BAND_KEYS:
            try:
                val = float(v)
                if math.isfinite(val):
                    merged[k] = round(max(-6.0, min(6.0, val)), 2)
            except (TypeError, ValueError):
                continue
        elif k == "v19_eq_tilt_db":
            try:
                val = float(v)
                if math.isfinite(val):
                    merged[k] = round(max(-3.0, min(3.0, val)), 2)
            except (TypeError, ValueError):
                continue
        elif k == "v19_eq_match_strength":
            try:
                val = float(v)
                if math.isfinite(val):
                    merged[k] = round(max(0.0, min(100.0, val)), 1)
            except (TypeError, ValueError):
                continue
        else:
            try:
                val = float(v)
                if math.isfinite(val):
                    merged[k] = round(val, 3)
            except (TypeError, ValueError):
                continue
    return merged


def save_song_mix_json(
    song_dir,
    bus_weights=None,
    vocal_gate_db=-33.0,
    mix_style="heavy",
    vst_overrides=None,
    stem_overrides=None,
    log_callback=print,
):
    """
    Atomically saves all active slider weights, vocal gate threshold, and VST3 lever
    overrides to <Song_Name>_MIX_SETTINGS.json inside song_dir.
    """
    log_callback("=" * 65)
    log_callback(f"[RUN] Saving Mix Settings JSON for folder: {song_dir}")

    if not song_dir or not os.path.isdir(song_dir):
        log_callback(f"[ERROR] Invalid or missing song directory: {song_dir}")
        return None

    try:
        # Derive clean song prefix from the target directory name
        song_name = os.path.basename(os.path.normpath(song_dir))
        json_filename = f"{song_name}_MIX_SETTINGS.json"
        target_json_path = os.path.join(song_dir, json_filename)

        # Merge caller arguments with safe defaults so no key is ever missing
        merged_weights = dict(DEFAULT_MIX_PRESET["bus_weights"])
        if isinstance(bus_weights, dict):
            for k in ("Vocals", "Rhythm", "Music"):
                if k in bus_weights:
                    merged_weights[k] = round(float(bus_weights[k]), 3)

        merged_vst = _normalize_vst_overrides(vst_overrides)

        payload = {
            "schema_version": "1.5.0",
            "song_name": song_name,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mix_style": str(mix_style or "heavy").strip().lower(),
            "vocal_gate_db": round(float(vocal_gate_db), 2),
            "bus_weights": merged_weights,
            "vst_overrides": merged_vst,
            "stem_overrides": normalize_stem_overrides(stem_overrides),
        }

        # Atomic write (sibling temp + flush + os.fsync + non-zero check + os.replace)
        serialized = json.dumps(payload, indent=2).encode("utf-8")
        if not serialized:
            raise ValueError(f"Refusing to write empty JSON to {target_json_path}")
        temp_path = f"{target_json_path}.{os.getpid()}.tmp"
        try:
            with open(temp_path, "wb") as f:
                f.write(serialized)
                f.flush()
                os.fsync(f.fileno())
            if not os.path.isfile(temp_path) or os.path.getsize(temp_path) <= 0:
                raise IOError(f"Atomic JSON write produced 0 bytes: {temp_path}")
            os.replace(temp_path, target_json_path)
        except Exception:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            raise

        log_callback(f"[SUCCESS] Auto-saved Mix Settings JSON -> {target_json_path}")
        return target_json_path

    except Exception:
        log_callback("[ERROR] Failed to save song mix JSON:")
        log_callback(traceback.format_exc())
        return None


def load_song_mix_json(json_or_song_path, log_callback=print):
    """
    Loads a <Song_Name>_MIX_SETTINGS.json preset from either a direct .json file path
    or by scanning a song directory for the most recent *_MIX_SETTINGS.json file.
    """
    log_callback("=" * 65)
    log_callback(f"[RUN] Loading Mix Settings JSON from: {json_or_song_path}")

    if not json_or_song_path or not os.path.exists(json_or_song_path):
        log_callback(f"[ERROR] Path does not exist: {json_or_song_path}")
        return None

    try:
        target_json = None
        if os.path.isfile(json_or_song_path) and json_or_song_path.lower().endswith(".json"):
            target_json = json_or_song_path
        elif os.path.isdir(json_or_song_path):
            # Look for *_MIX_SETTINGS.json inside the song folder
            candidates = [
                os.path.join(json_or_song_path, f)
                for f in os.listdir(json_or_song_path)
                if f.lower().endswith("_mix_settings.json")
            ]
            if candidates:
                target_json = max(candidates, key=os.path.getmtime)

        if not target_json or not os.path.isfile(target_json):
            log_callback("[ERROR] No *_MIX_SETTINGS.json file found at target path.")
            return None

        with open(target_json, "r", encoding="utf-8") as f:
            raw_data = json.load(f)

        # Validate and normalize all loaded fields against DEFAULT_MIX_PRESET
        loaded_weights = dict(DEFAULT_MIX_PRESET["bus_weights"])
        for k in ("Vocals", "Rhythm", "Music"):
            if k in raw_data.get("bus_weights", {}):
                loaded_weights[k] = round(float(raw_data["bus_weights"][k]), 3)

        loaded_vst = _normalize_vst_overrides(raw_data.get("vst_overrides", {}))

        result = {
            "schema_version": str(raw_data.get("schema_version") or "1.5.0"),
            "json_path": target_json,
            "song_name": raw_data.get("song_name", "Unknown"),
            "mix_style": str(raw_data.get("mix_style", "heavy")).strip().lower(),
            "vocal_gate_db": round(
                float(raw_data.get("vocal_gate_db", DEFAULT_MIX_PRESET["vocal_gate_db"])), 2
            ),
            "bus_weights": loaded_weights,
            "vst_overrides": loaded_vst,
            "stem_overrides": normalize_stem_overrides(raw_data.get("stem_overrides", {})),
        }

        log_callback(
            f"[SUCCESS] Loaded Mix JSON ({os.path.basename(target_json)}): "
            f"Weights={result['bus_weights']} | Gate={result['vocal_gate_db']} dB"
        )
        return result

    except Exception:
        log_callback("[ERROR] Failed to load song mix JSON:")
        log_callback(traceback.format_exc())
        return None


def run_selftest() -> bool:
    """Run isolated save/load self-tests for hms_mix_json_manager.py."""
    import tempfile

    print("[INFO] Running isolated verification for hms_mix_json_manager.py...")
    try:
        with tempfile.TemporaryDirectory(prefix="End_of_the_Bloodline_Stems_") as tmp_dir:
            saved_path = save_song_mix_json(
                song_dir=tmp_dir,
                bus_weights={"Vocals": 1.08, "Rhythm": 1.04, "Music": 0.90},
                vocal_gate_db=-33.0,
                mix_style="heavy",
                vst_overrides={
                    "nova_music_pocket_db": -2.8,
                    "chow_rhythm_drive": 0.40,
                    "v15_deesser_max_reduction_db": 5.2,
                    "v15_vocal_rider_range_db": 3.8,
                    "v15_auto_lufs_enable": True,
                    "v15_target_lufs": -14.5,
                    "v19_master_eq_enable": True,
                    "v19_master_eq_preset": "industrial_metal",
                    "v19_eq_low_db": 9.9,
                    "v19_eq_mud_db": -2.2,
                    "v19_eq_tilt_db": -8.0,
                    "v19_eq_match_strength": 150.0,
                },
            )
            loaded_dict = load_song_mix_json(tmp_dir)
            assert loaded_dict is not None, "Failed to load saved JSON!"
            assert loaded_dict["schema_version"] == "1.5.0"
            assert loaded_dict["bus_weights"]["Music"] == 0.90, "Music weight mismatch!"
            assert loaded_dict["vst_overrides"]["v15_deesser_max_reduction_db"] == 5.2, "De-esser setting mismatch!"
            assert loaded_dict["vst_overrides"]["v15_vocal_rider_range_db"] == 3.8, "Vocal rider setting mismatch!"
            assert loaded_dict["vst_overrides"]["v15_auto_lufs_enable"] is True
            assert loaded_dict["vst_overrides"]["v15_target_lufs"] == -14.5
            assert loaded_dict["vst_overrides"]["v19_master_eq_enable"] is True
            assert loaded_dict["vst_overrides"]["v19_master_eq_preset"] == "industrial_metal"
            assert loaded_dict["vst_overrides"]["v19_eq_low_db"] == 6.0
            assert loaded_dict["vst_overrides"]["v19_eq_mud_db"] == -2.2
            assert loaded_dict["vst_overrides"]["v19_eq_tilt_db"] == -3.0
            assert loaded_dict["vst_overrides"]["v19_eq_match_strength"] == 100.0
            assert loaded_dict["stem_overrides"] == {}, "Missing legacy stem settings should be neutral."
            saved_path = save_song_mix_json(
                song_dir=tmp_dir,
                stem_overrides={
                    "Vocals": {"solo": True, "gain_db": 99, "width_pct": 0},
                    "Other Synths": {"pan": -0.5},
                },
            )
            loaded_dict = load_song_mix_json(saved_path)
            assert loaded_dict["stem_overrides"]["vocals"]["gain_db"] == 6.0
            assert loaded_dict["stem_overrides"]["vocals"]["width_pct"] == 0.0
            assert loaded_dict["stem_overrides"]["other_synths"]["pan"] == -0.5
            assert loaded_dict["vst_overrides"]["v15_auto_lufs_enable"] is False
            assert loaded_dict["vst_overrides"]["v15_target_lufs"] == -16.0
            print("[SUCCESS] Isolated JSON Save/Load verification passed 100%!")
        return True
    except Exception:
        print(f"[ERROR] hms_mix_json_manager self-test failed:\n{traceback.format_exc()}")
        return False


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="HMS Mix Settings JSON Manager")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    args = parser.parse_args()
    sys.exit(0 if run_selftest() else 1)