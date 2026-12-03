# Save as: C:\github\projects\hms-stem-cleaner\patch_v15_track1_into_app.py
# Self-Test : python.exe -u C:\github\projects\hms-stem-cleaner\patch_v15_track1_into_app.py --self-test
# Apply     : python.exe -u C:\github\projects\hms-stem-cleaner\patch_v15_track1_into_app.py --apply

import ast
import os
import shutil
import sys
import tempfile
import traceback
from datetime import datetime
from pathlib import Path
from typing import Tuple

REPO_DIR = Path(r"C:\github\projects\hms-stem-cleaner")
TARGET_APP = REPO_DIR / "hms_stem_cleaner_app.py"
BACKUP_ROOT = Path(r"C:\github\projects\_HMS_Offline_Backups")
PATCH_MARKER = "HMS_V15_TRACK1_INTEGRATED_MARKER"


# ==============================================================================
# FUNCTION 1: ARCHIVE SAFE ROLLBACK COPY OUTSIDE GIT REPO
# ==============================================================================
def backup_target_script(target_path: Path, backup_root: Path = BACKUP_ROOT) -> Path:
    """Copies `target_path` into a timestamped folder under _HMS_Offline_Backups."""
    print(f"[RUN] Function 1 (backup_target_script): archiving pre-patch snapshot of {target_path.name}...")
    try:
        if not target_path.is_file():
            raise FileNotFoundError(f"Target script not found: {target_path}")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest_dir = backup_root / f"v15_track1_app_backup_{stamp}"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_file = dest_dir / target_path.name
        shutil.copy2(target_path, dest_file)
        print(f"[SUCCESS] Backup archived -> {dest_file}")
        return dest_file
    except Exception:
        print("[ERROR] Function 1 (backup_target_script) failed:")
        print(traceback.format_exc())
        raise


# ==============================================================================
# FUNCTION 2: BUILD EXACT v1.5.0 TRACK 1 CODE BLOCKS FOR hms_stem_cleaner_app.py
# ==============================================================================
def build_v15_track1_replacement_blocks() -> Tuple[str, str, str]:
    """
    Returns three replacement code blocks preserving Pedalboard's (2, N) buffer layout:
      1. suppress_vocal_bleed_in_music (Voice-Activated Dynamic Music Ducking)
      2. render_master_mixdown call-site passing vst_overrides duck depth
      3. render_master_mixdown Master Bus (Sub-145 Hz Mono + VST3 Glue + 4x True Peak Limiter)
    """
    new_suppress_fn = '''def suppress_vocal_bleed_in_music(music_buf, vocals_buf, sr, max_duck_db=-3.2):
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
'''

    new_suppress_call = '''        if "Music" in bus_buffers and "Vocals" in bus_buffers:
            _v15_ovr = vst_overrides if isinstance(vst_overrides, dict) else {}
            _duck_db = float(_v15_ovr.get("v15_duck_max_db", _v15_ovr.get("nova_music_pocket_db", -3.2)))
            bus_buffers["Music"] = suppress_vocal_bleed_in_music(
                bus_buffers["Music"], bus_buffers["Vocals"], target_sr, max_duck_db=_duck_db
            )'''

    new_master_block = '''        master_raw = np.ascontiguousarray(master_raw, dtype=np.float32)

        _v15_ovr = vst_overrides if isinstance(vst_overrides, dict) else {}
        _ceiling_dbtp = min(-0.1, float(_v15_ovr.get("master_ceiling_db", -0.5)))
        _sub_xover_hz = float(_v15_ovr.get("v15_sub_xover_hz", 145.0))
        _sub_weight_db = float(_v15_ovr.get("v15_sub_weight_db", 0.6))
        _v15_track1_active = False

        # [v1.5.0 Track 1] Function 2: Pre-Glue Sub-145 Hz Bass Mono & Low-End Weight Recovery
        try:
            from hms_dsp_v15_core import apply_sub_bass_mono_and_weight, apply_true_peak_limiter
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
            _v15_track1_active = True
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

        master_wav_path = os.path.join(norm_dest, f"{song_name}_MASTER_MIX.wav")
        if write_wav_atomic(master_wav_path, master_finished, samplerate=target_sr, bit_depth=24):
            result["master_wav_path"] = master_wav_path

        peak_db = round(float(20 * np.log10(np.max(np.abs(master_finished)) + 1e-9)), 2)
        elapsed = round(time.time() - t0, 2)
        result["peak_db"] = peak_db

        tp_str = f" | True Peak: {result.get('true_peak_dbtp')} dBTP" if result.get("true_peak_dbtp") is not None else ""
        print("=" * 75)
        print(f"[SUCCESS] MASTER MIX RENDERED in {elapsed}s! (Peak: {peak_db} dBFS{tp_str})")
        print(f"          Master File : {master_wav_path}")
        print("=" * 75)
        return result'''

    return new_suppress_fn, new_suppress_call, new_master_block


# ==============================================================================
# FUNCTION 3: APPLY SURGICAL PATCH WITH AST SYNTAX GUARD & ATOMIC WRITE
# ==============================================================================
def apply_v15_track1_patch(target_path: Path, create_backup: bool = True) -> bool:
    """Patches `target_path` in-place atomically after AST verification."""
    print("=" * 75)
    print(f"[RUN] Function 3 (apply_v15_track1_patch): target -> {target_path}")
    print("=" * 75)
    try:
        src = target_path.read_text(encoding="utf-8")

        if PATCH_MARKER in src:
            print(f"[INFO] {target_path.name} already contains {PATCH_MARKER} — skipping duplicate patch.")
            return True

        new_suppress_fn, new_suppress_call, new_master_block = build_v15_track1_replacement_blocks()

        # 1. Replace suppress_vocal_bleed_in_music block cleanly up to def render_master_mixdown
        s_start = src.find("def suppress_vocal_bleed_in_music(music_buf, vocals_buf, sr):")
        s_end = src.find("\ndef render_master_mixdown(")
        if s_start == -1 or s_end == -1 or s_end <= s_start:
            raise RuntimeError("Could not locate suppress_vocal_bleed_in_music -> render_master_mixdown anchor.")

        patched = src[:s_start] + new_suppress_fn + "\n" + src[s_end:]

        # 2. Update call-site inside render_master_mixdown to pass vst_overrides duck depth
        old_call = (
            '        if "Music" in bus_buffers and "Vocals" in bus_buffers:\n'
            '            bus_buffers["Music"] = suppress_vocal_bleed_in_music(\n'
            '                bus_buffers["Music"], bus_buffers["Vocals"], target_sr\n'
            '            )'
        )
        if old_call not in patched:
            raise RuntimeError("Could not locate suppress_vocal_bleed_in_music call-site anchor in render_master_mixdown.")
        patched = patched.replace(old_call, new_suppress_call, 1)

        # 3. Replace Master Bus Finishing Chain block inside render_master_mixdown
        m_start_anchor = (
            '        master_raw = np.ascontiguousarray(master_raw, dtype=np.float32)\n\n'
            '        print("[RUN] Building Master Bus Finishing Chain...")'
        )
        m_end_anchor = (
            '        print("=" * 75)\n'
            '        return result'
        )
        m_start = patched.find(m_start_anchor)
        m_end = patched.find(m_end_anchor, m_start) if m_start != -1 else -1
        if m_start == -1 or m_end == -1:
            raise RuntimeError("Could not locate Master Bus Finishing Chain anchor in render_master_mixdown.")
        m_end += len(m_end_anchor)

        patched = patched[:m_start] + new_master_block + patched[m_end:]

        # 4. Validate Python AST before touching disk
        ast.parse(patched, filename=str(target_path))
        print("[INFO] AST syntax validation PASSED on patched source.")

        if create_backup:
            backup_target_script(target_path)

        tmp_path = target_path.with_suffix(".py.tmp")
        tmp_path.write_text(patched, encoding="utf-8", newline="\n")
        os.replace(tmp_path, target_path)

        print(f"[SUCCESS] Patched {target_path.name} with v1.5.0 Track 1 DSP pipeline!")
        return True
    except Exception:
        print("[ERROR] Function 3 (apply_v15_track1_patch) failed:")
        print(traceback.format_exc())
        return False


# ==============================================================================
# FUNCTION 4: ISOLATED SELF-TEST ON TEMPORARY COPY (ZERO REPO MUTATION)
# ==============================================================================
def run_isolated_self_test() -> bool:
    """Copies hms_stem_cleaner_app.py to a temp folder, patches it, validates AST & idempotency."""
    print("[RUN] Running isolated self-test for patch_v15_track1_into_app.py...")
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_app = Path(tmpdir) / "hms_stem_cleaner_app.py"
            shutil.copy2(TARGET_APP, tmp_app)

            ok1 = apply_v15_track1_patch(tmp_app, create_backup=False)
            assert ok1, "Initial patch application failed."

            # Verify idempotent second run
            ok2 = apply_v15_track1_patch(tmp_app, create_backup=False)
            assert ok2, "Idempotency check failed."

            txt = tmp_app.read_text(encoding="utf-8")
            for required in (
                PATCH_MARKER,
                "apply_voice_activated_music_ducking",
                "apply_sub_bass_mono_and_weight",
                "apply_true_peak_limiter",
                "v15_sub_mono_stats",
                "true_peak_dbtp",
            ):
                assert required in txt, f"Missing expected integration token: {required}"

            ast.parse(txt, filename=str(tmp_app))

        print("[SUCCESS] patch_v15_track1_into_app.py isolated self-test PASSED 100%.")
        return True
    except Exception:
        print("[ERROR] Isolated self-test FAILED:")
        print(traceback.format_exc())
        return False


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(0 if run_isolated_self_test() else 1)
    if "--apply" in sys.argv:
        sys.exit(0 if apply_v15_track1_patch(TARGET_APP, create_backup=True) else 1)
    print("[INFO] Usage: --self-test (safe temp test) OR --apply (backup + patch hms_stem_cleaner_app.py)")