"""Track 5 (Phase 5A + Phase 5B) unit and integration test suite.

Covers:
  - Phase 5A: HMS_Audio Colab Drive Bridge (atomic Inbox staging, manifest
    polling + missing/0-byte WAV rejection, read-only Drive -> local atomic
    handoff, temp config persistence, REST API + active_song_dir sync).
  - Phase 5B: In-Memory Auto-Target LUFS (BS.1770-4 pre-limiter makeup accuracy,
    4x True-Peak ceiling compliance, near-silent guard, disabled legacy bypass,
    glue/master render path, JSON preset persistence, and Web-DAW UI controls).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

import numpy as np
import requests
import soundfile as sf

import hms_ai_api_bridge as api_bridge
import hms_dsp_v15_core as dsp_core
import hms_mix_json_manager as mix_json_mgr
import hms_stem_cleaner_app as cleaner_app
import hms_stem_engine as stem_engine
import hms_wav_telemetry as wav_telemetry
import hms_web_daw_launcher as launcher


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _make_calibrated_stereo_signal(target_lufs: float, sr: int = 44100, duration_sec: float = 4.0) -> np.ndarray:
    """Create a deterministic stereo (N, 2) float32 fixture calibrated to ``target_lufs``."""
    t = np.linspace(0.0, duration_sec, int(sr * duration_sec), endpoint=False, dtype=np.float64)
    left = (
        0.50 * np.sin(2.0 * np.pi * 220.0 * t)
        + 0.35 * np.sin(2.0 * np.pi * 660.0 * t)
        + 0.15 * np.sin(2.0 * np.pi * 1760.0 * t)
    )
    right = (
        0.48 * np.sin(2.0 * np.pi * 220.0 * t + 0.1)
        + 0.36 * np.sin(2.0 * np.pi * 660.0 * t - 0.1)
        + 0.16 * np.sin(2.0 * np.pi * 1760.0 * t + 0.2)
    )
    base = np.column_stack((left, right)).astype(np.float32)
    cur_lufs = float(wav_telemetry.compute_k_weighted_lufs_stereo(base[:, 0], base[:, 1], sr))
    gain = float(10.0 ** ((float(target_lufs) - cur_lufs) / 20.0))
    return np.ascontiguousarray(base * gain, dtype=np.float32)


class Phase5AColabDriveBridgeTests(unittest.TestCase):
    """Phase 5A: HMS_Audio Colab Drive Bridge backend, REST, and safety guardrails."""

    def test_5a_1_atomic_staging_of_audio_and_job_request_into_inbox(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hms_t5a_stage_") as tmp:
            root = Path(tmp)
            local_src_dir = root / "local_input"
            local_src_dir.mkdir()
            source_wav = local_src_dir / "Signal With No Return.wav"
            wav_payload = b"RIFF" + b"\x24\x00\x00\x00" + b"WAVEfmt " + (b"\x01\x02\x03\x04" * 64)
            stem_engine.atomic_write_bytes(source_wav, wav_payload)

            drive_root = root / "Simulated_Drive" / "HMS_Audio"
            mode = stem_engine.COLAB_SPLIT_MODES[0]
            staged = stem_engine.stage_colab_bridge_job(
                source_audio_path=source_wav,
                bridge_root=drive_root,
                split_mode=mode,
                sample_rate=48000,
                bit_depth=32,
                log_callback=lambda _: None,
            )

            self.assertEqual(staged["status"], "ok", staged)
            self.assertTrue((drive_root / "Inbox").is_dir())
            self.assertTrue((drive_root / "Stems").is_dir())
            self.assertTrue((drive_root / "Done").is_dir())

            staged_audio = Path(staged["staged_audio_path"])
            req_json_path = Path(staged["job_request_path"])
            self.assertTrue(staged_audio.is_file())
            self.assertTrue(req_json_path.is_file())
            self.assertEqual(_sha256_file(staged_audio), _sha256_file(source_wav))
            self.assertEqual(list((drive_root / "Inbox").glob("*.tmp")), [])

            req_data = json.loads(req_json_path.read_text(encoding="utf-8"))
            self.assertEqual(req_data["song_name"], staged["song_name"])
            self.assertEqual(req_data["source_file"], staged_audio.name)
            self.assertEqual(req_data["split_mode"], mode)
            self.assertEqual(req_data["sample_rate"], 48000)
            self.assertEqual(req_data["bit_depth"], 32)
            self.assertTrue(str(req_data["created_utc"]).endswith("Z"))

            self.assertEqual(
                stem_engine.stage_colab_bridge_job(root / "missing.wav", drive_root, log_callback=lambda _: None)["status"],
                "error",
            )
            empty_wav = local_src_dir / "zero.wav"
            empty_wav.write_bytes(b"")
            self.assertEqual(
                stem_engine.stage_colab_bridge_job(empty_wav, drive_root, log_callback=lambda _: None)["status"],
                "error",
            )
            bad_ext = local_src_dir / "notes.txt"
            bad_ext.write_text("not audio", encoding="utf-8")
            self.assertEqual(
                stem_engine.stage_colab_bridge_job(bad_ext, drive_root, log_callback=lambda _: None)["status"],
                "error",
            )

    def test_5a_2_manifest_polling_and_rejection_of_missing_or_zero_byte_stems(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hms_t5a_poll_") as tmp:
            root = Path(tmp)
            stems_dir = root / "Stems" / "Demo_Song_Stems"
            stems_dir.mkdir(parents=True)
            manifest_path = stems_dir / "Demo_Song_COLAB_SPLIT_MANIFEST.json"

            stem_engine.atomic_write_bytes(
                manifest_path,
                json.dumps({"schema": "wrong_schema_v0", "stems": ["Demo_Song_vocals.wav"]}).encode("utf-8"),
            )
            self.assertFalse(stem_engine.validate_colab_split_manifest(manifest_path)["ok"])

            valid_manifest = {
                "schema": stem_engine.COLAB_MANIFEST_SCHEMA,
                "song_name": "Demo_Song",
                "split_mode": stem_engine.COLAB_DEFAULT_SPLIT_MODE,
                "stems": ["Demo_Song_vocals.wav", "Demo_Song_drums.wav", "Demo_Song_bass.wav"],
            }
            stem_engine.atomic_write_bytes(manifest_path, json.dumps(valid_manifest, indent=2).encode("utf-8"))
            missing_res = stem_engine.poll_colab_split_manifest(
                stems_dir,
                "Demo_Song",
                poll_interval_seconds=0.05,
                timeout_seconds=0.0,
                log_callback=lambda _: None,
            )
            self.assertFalse(missing_res["ok"])
            self.assertEqual(missing_res["status"], "invalid_manifest")
            self.assertIn("Demo_Song_vocals.wav", missing_res["missing"])

            stem_engine.atomic_write_bytes(stems_dir / "Demo_Song_vocals.wav", b"RIFFvox")
            stem_engine.atomic_write_bytes(stems_dir / "Demo_Song_drums.wav", b"RIFFdrums")
            (stems_dir / "Demo_Song_bass.wav").write_bytes(b"")
            zero_res = stem_engine.validate_colab_split_manifest(manifest_path)
            self.assertFalse(zero_res["ok"])
            self.assertIn("Demo_Song_bass.wav", zero_res["zero_byte"])

            def _delayed_complete() -> None:
                time.sleep(0.15)
                stem_engine.atomic_write_bytes(stems_dir / "Demo_Song_bass.wav", b"RIFFbass_valid_audio")

            writer = threading.Thread(target=_delayed_complete, daemon=True)
            writer.start()
            ok_res = stem_engine.poll_colab_split_manifest(
                stems_dir,
                "Demo_Song",
                poll_interval_seconds=0.05,
                timeout_seconds=5.0,
                log_callback=lambda _: None,
            )
            writer.join(timeout=2.0)
            self.assertTrue(ok_res["ok"], ok_res)
            self.assertEqual(len(ok_res["stem_files"]), 3)

    def test_5a_3_atomic_copy_to_local_dest_without_mutating_drive_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hms_t5a_handoff_") as tmp:
            root = Path(tmp)
            drive_root = root / "Drive_HMS_Audio"
            stems_dir = drive_root / "Stems" / "Night_Drive_Stems"
            stems_dir.mkdir(parents=True)

            stem_payloads = {
                "Night_Drive_vocals.wav": b"RIFF" + b"VOCALS_DATA" * 100,
                "Night_Drive_drums.wav": b"RIFF" + b"DRUMS_DATA" * 100,
                "Night_Drive_bass.wav": b"RIFF" + b"BASS_DATA" * 100,
            }
            for fname, data in stem_payloads.items():
                stem_engine.atomic_write_bytes(stems_dir / fname, data)

            manifest_path = stems_dir / "Night_Drive_COLAB_SPLIT_MANIFEST.json"
            manifest_data = {
                "schema": stem_engine.COLAB_MANIFEST_SCHEMA,
                "song_name": "Night_Drive",
                "stems": [{"role": k, "filename": k} for k in stem_payloads],
            }
            stem_engine.atomic_write_bytes(manifest_path, json.dumps(manifest_data, indent=2).encode("utf-8"))

            before_drive_snapshot = {
                p.name: (_sha256_file(p), p.stat().st_size)
                for p in sorted(stems_dir.iterdir())
                if p.is_file()
            }

            blocked = stem_engine.handoff_colab_stems_to_local(
                drive_stems_dir=stems_dir,
                manifest_path=manifest_path,
                local_dest_dir=drive_root / "Stems" / "Unsafe_Local_Target",
                bridge_root=drive_root,
                log_callback=lambda _: None,
            )
            self.assertEqual(blocked["status"], "error")

            local_dest = root / "Local_C_Work" / "Night_Drive_Stems"
            res = stem_engine.handoff_colab_stems_to_local(
                drive_stems_dir=stems_dir,
                manifest_path=manifest_path,
                local_dest_dir=local_dest,
                bridge_root=drive_root,
                log_callback=lambda _: None,
            )
            self.assertEqual(res["status"], "ok", res)
            self.assertEqual(res["stem_count"], 3)
            self.assertEqual(list(local_dest.glob("*.tmp")), [])
            self.assertTrue((local_dest / manifest_path.name).is_file())
            for fname in stem_payloads:
                local_file = local_dest / fname
                self.assertTrue(local_file.is_file())
                self.assertEqual(_sha256_file(local_file), _sha256_file(stems_dir / fname))

            after_drive_snapshot = {
                p.name: (_sha256_file(p), p.stat().st_size)
                for p in sorted(stems_dir.iterdir())
                if p.is_file()
            }
            self.assertEqual(before_drive_snapshot, after_drive_snapshot)

    def test_5a_4_config_persistence_preserves_existing_keys(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hms_t5a_cfg_") as tmp:
            cfg_path = Path(tmp) / ".mvsep_hms_config.json"
            stem_engine.atomic_write_bytes(
                cfg_path,
                json.dumps({
                    "mvsep_api_token": "tok_preserve_123",
                    "gemini_api_key": "gem_preserve_456",
                }).encode("utf-8"),
            )

            bridge_dir = Path(tmp) / "Custom_HMS_Audio"
            bridge_dir.mkdir()
            saved = stem_engine.save_colab_bridge_config(
                bridge_root=str(bridge_dir),
                notebook_url="https://colab.research.google.com/drive/TEST_NOTEBOOK_ID",
                split_mode=stem_engine.COLAB_SPLIT_MODES[2],
                sample_rate=48000,
                open_notebook_on_split=False,
                config_path=cfg_path,
                log_callback=lambda _: None,
            )
            self.assertEqual(saved["status"], "ok", saved)
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

            loaded = stem_engine.load_colab_bridge_config(config_path=cfg_path)
            self.assertEqual(Path(loaded["bridge_root"]).resolve(), bridge_dir.resolve())
            self.assertTrue(loaded["bridge_root_exists"])
            self.assertEqual(loaded["notebook_url"], "https://colab.research.google.com/drive/TEST_NOTEBOOK_ID")
            self.assertEqual(loaded["split_mode"], stem_engine.COLAB_SPLIT_MODES[2])
            self.assertEqual(loaded["sample_rate"], 48000)
            self.assertFalse(loaded["open_notebook_on_split"])

            raw_json = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(raw_json["mvsep_api_token"], "tok_preserve_123")
            self.assertEqual(raw_json["gemini_api_key"], "gem_preserve_456")

    def test_5a_5_end_to_end_runner_and_rest_api_sync_active_song_dir(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hms_t5a_rest_") as tmp:
            root = Path(tmp)
            drive_root = root / "Drive_HMS_Audio"
            local_dest = root / "Local_C_Stems"
            cfg_path = root / ".mvsep_hms_config.json"
            source_wav = root / "Anthem_Mix.wav"
            stem_engine.atomic_write_bytes(source_wav, b"RIFF" + b"ANTHEM_PCM" * 64)

            launcher.get_shared_bridge()
            srv, _ = api_bridge.start_local_hms_api_server(
                host="127.0.0.1", port=0, log_callback=lambda _: None
            )
            self.assertIsNotNone(srv)
            assert srv is not None
            port = srv.server_address[1]
            base = f"http://127.0.0.1:{port}"
            opened_urls: List[str] = []

            try:
                r_get_cfg = requests.get(f"{base}/api/stem/colab/config", timeout=15)
                self.assertEqual(r_get_cfg.status_code, 200)
                self.assertEqual(r_get_cfg.json()["status"], "ok")

                r_save = requests.post(
                    f"{base}/api/stem/colab/config",
                    json={
                        "bridge_root": str(drive_root),
                        "notebook_url": stem_engine.COLAB_NOTEBOOK_DEFAULT_URL,
                        "split_mode": stem_engine.COLAB_SPLIT_MODES[0],
                        "sample_rate": 44100,
                        "open_notebook_on_split": True,
                        "config_path": str(cfg_path),
                    },
                    timeout=15,
                )
                self.assertEqual(r_save.status_code, 200)
                self.assertEqual(r_save.json()["status"], "ok")

                def _simulate_colab_gpu() -> None:
                    req_file = drive_root / "Inbox" / "Anthem_Mix_job_request.json"
                    deadline = time.monotonic() + 8.0
                    while not req_file.is_file() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    if not req_file.is_file():
                        return
                    stems_out = drive_root / "Stems" / "Anthem_Mix_Stems"
                    stems_out.mkdir(parents=True, exist_ok=True)
                    stem_engine.atomic_write_bytes(stems_out / "Anthem_Mix_vocals.wav", b"RIFFvox_colab")
                    stem_engine.atomic_write_bytes(stems_out / "Anthem_Mix_drums.wav", b"RIFFdrums_colab")
                    done_dir = drive_root / "Done"
                    done_dir.mkdir(parents=True, exist_ok=True)
                    inbox_wav = drive_root / "Inbox" / "Anthem_Mix.wav"
                    if inbox_wav.is_file():
                        inbox_wav.replace(done_dir / "Anthem_Mix.wav")
                    else:
                        stem_engine.atomic_write_bytes(done_dir / "Anthem_Mix.wav", b"RIFF" + b"ANTHEM_PCM" * 64)
                    manifest = {
                        "schema": stem_engine.COLAB_MANIFEST_SCHEMA,
                        "song_name": "Anthem_Mix",
                        "stems": ["Anthem_Mix_vocals.wav", "Anthem_Mix_drums.wav"],
                    }
                    stem_engine.atomic_write_bytes(
                        stems_out / "Anthem_Mix_COLAB_SPLIT_MANIFEST.json",
                        json.dumps(manifest).encode("utf-8"),
                    )

                sim_thread = threading.Thread(target=_simulate_colab_gpu, daemon=True)
                sim_thread.start()

                with mock.patch.object(stem_engine.webbrowser, "open", side_effect=lambda u: opened_urls.append(u)):
                    r_split = requests.post(
                        f"{base}/api/stem/colab/split",
                        json={
                            "source_file": str(source_wav),
                            "dest_dir": str(local_dest),
                            "bridge_root": str(drive_root),
                            "notebook_url": stem_engine.COLAB_NOTEBOOK_DEFAULT_URL,
                            "split_mode": stem_engine.COLAB_SPLIT_MODES[0],
                            "sample_rate": 44100,
                            "open_notebook": True,
                            "post_action": "split_only",
                            "config_path": str(cfg_path),
                            "poll_interval_seconds": 0.05,
                            "timeout_seconds": 10.0,
                        },
                        timeout=15,
                    )
                    self.assertEqual(r_split.status_code, 200)
                    self.assertEqual(r_split.json()["status"], "ok", r_split.json())

                    deadline = time.monotonic() + 10.0
                    final_status: Dict[str, Any] = {}
                    while time.monotonic() < deadline:
                        final_status = requests.get(f"{base}/api/stem/status", timeout=15).json()
                        if not final_status.get("running"):
                            break
                        time.sleep(0.1)

                sim_thread.join(timeout=2.0)
                expected_song_dir = local_dest / "Anthem_Mix"
                expected_raw_dir = expected_song_dir / "Anthem_Mix_stems"
                self.assertFalse(final_status.get("running"), final_status)
                self.assertEqual(final_status.get("error", ""), "", final_status)
                self.assertEqual(final_status.get("provider"), "colab_drive_bridge")
                self.assertEqual(Path(final_status["song_workspace_dir"]).resolve(), expected_raw_dir.resolve())
                self.assertEqual(opened_urls, [stem_engine.COLAB_NOTEBOOK_DEFAULT_URL])
                self.assertTrue((expected_raw_dir / "Anthem_Mix_vocals.wav").is_file())
                self.assertTrue((expected_raw_dir / "Anthem_Mix_drums.wav").is_file())
                self.assertTrue((expected_raw_dir / "Anthem_Mix_COLAB_SPLIT_MANIFEST.json").is_file())
                self.assertTrue((expected_song_dir / "Anthem_Mix.wav").is_file())
                self.assertFalse((drive_root / "Done" / "Anthem_Mix.wav").exists())

                active_res = requests.get(f"{base}/api/active-song-dir", timeout=15).json()
                self.assertEqual(Path(active_res["active_song_dir"]).resolve(), expected_raw_dir.resolve())
            finally:
                srv.shutdown()
                srv.server_close()


class Phase5BAutoTargetLufsTests(unittest.TestCase):
    """Phase 5B: In-Memory Auto-Target LUFS DSP, master glue path, and preset persistence."""

    def test_5b_1_auto_target_lufs_accuracy_ceiling_silence_and_disabled_bypass(self) -> None:
        sr = 44100
        quiet_stereo = _make_calibrated_stereo_signal(target_lufs=-22.0, sr=sr, duration_sec=4.0)
        measured_in = float(wav_telemetry.compute_k_weighted_lufs_stereo(quiet_stereo[:, 0], quiet_stereo[:, 1], sr))
        self.assertAlmostEqual(measured_in, -22.0, delta=0.2)

        # 1. Enabled: -22.0 -> -16.0 LUFS with -0.5 dBTP ceiling
        driven, lufs_stats = dsp_core.apply_auto_target_lufs(
            stereo_audio=quiet_stereo,
            sample_rate=sr,
            target_lufs=-16.0,
            enabled=True,
        )
        limited, lim_stats = dsp_core.apply_true_peak_limiter(
            stereo_audio=driven,
            sample_rate=sr,
            ceiling_dbtp=-0.5,
            oversample=4,
        )
        final_lufs = float(wav_telemetry.compute_k_weighted_lufs_stereo(limited[:, 0], limited[:, 1], sr))
        self.assertTrue(lufs_stats["applied"], lufs_stats)
        self.assertLessEqual(abs(final_lufs - (-16.0)), 0.6, f"Expected within ±0.6 LUFS of -16.0, got {final_lufs:.2f}")
        self.assertLessEqual(float(lim_stats["output_true_peak_dbtp"]), -0.49, lim_stats)

        # 2. Near-silent buffer (< -60.0 LUFS) skips makeup gain safely
        near_silent = np.full_like(quiet_stereo, 1e-5, dtype=np.float32)
        silent_out, silent_stats = dsp_core.apply_auto_target_lufs(
            stereo_audio=near_silent,
            sample_rate=sr,
            target_lufs=-16.0,
            enabled=True,
        )
        self.assertFalse(silent_stats["applied"])
        self.assertEqual(silent_stats["skipped_reason"], "near_silent")
        self.assertEqual(float(silent_stats["makeup_db"]), 0.0)
        self.assertEqual(float(np.max(np.abs(silent_out - near_silent))), 0.0)

        # 3. Disabled flag preserves exact legacy output
        legacy_out, legacy_stats = dsp_core.apply_auto_target_lufs(
            stereo_audio=quiet_stereo,
            sample_rate=sr,
            target_lufs=-16.0,
            enabled=False,
        )
        self.assertFalse(legacy_stats["applied"])
        self.assertEqual(legacy_stats["skipped_reason"], "disabled")
        self.assertEqual(float(np.max(np.abs(legacy_out - quiet_stereo))), 0.0)

    def test_5b_2_glue_master_pipeline_honors_auto_lufs_and_persists_schema_150(self) -> None:
        sr = 44100
        with tempfile.TemporaryDirectory(prefix="hms_t5b_master_") as tmp:
            song_dir = Path(tmp) / "AutoLufs_Song"
            rhythm_dir = song_dir / "Rhythm"
            music_dir = song_dir / "Music"
            rhythm_dir.mkdir(parents=True)
            music_dir.mkdir(parents=True)

            stem_sig = _make_calibrated_stereo_signal(target_lufs=-24.0, sr=sr, duration_sec=4.0)
            sf.write(str(rhythm_dir / "AutoLufs_Song_drums_CLEAN.wav"), stem_sig, sr, subtype="PCM_24")
            sf.write(str(music_dir / "AutoLufs_Song_guitar_CLEAN.wav"), stem_sig * 0.6, sr, subtype="PCM_24")

            # Run master glue with Auto-Target LUFS disabled (legacy baseline)
            disabled_res = cleaner_app.render_master_mixdown(
                dest_song_dir=str(song_dir),
                song_name="AutoLufs_Song",
                vst3_status={},
                bus_weights={"Vocals": 1.0, "Rhythm": 1.0, "Music": 1.0},
                vst_overrides={
                    "master_ceiling_db": -0.5,
                    "v15_auto_lufs_enable": False,
                    "v15_target_lufs": -16.0,
                },
            )
            self.assertIsNotNone(disabled_res.get("master_wav_path"), disabled_res)
            self.assertNotIn("v15_auto_lufs_stats", disabled_res)
            off_audio, off_sr = sf.read(disabled_res["master_wav_path"], dtype="float32", always_2d=True)
            off_lufs = float(wav_telemetry.compute_k_weighted_lufs_stereo(off_audio[:, 0], off_audio[:, 1], off_sr))

            # Run master glue with Auto-Target LUFS enabled targeting -16.0 LUFS @ -0.5 dBTP
            enabled_res = cleaner_app.render_master_mixdown(
                dest_song_dir=str(song_dir),
                song_name="AutoLufs_Song",
                vst3_status={},
                bus_weights={"Vocals": 1.0, "Rhythm": 1.0, "Music": 1.0},
                vst_overrides={
                    "master_ceiling_db": -0.5,
                    "v15_auto_lufs_enable": True,
                    "v15_target_lufs": -16.0,
                },
            )
            self.assertIsNotNone(enabled_res.get("master_wav_path"), enabled_res)
            self.assertTrue(enabled_res.get("v15_auto_lufs_stats", {}).get("applied"), enabled_res)
            on_audio, on_sr = sf.read(enabled_res["master_wav_path"], dtype="float32", always_2d=True)
            on_lufs = float(wav_telemetry.compute_k_weighted_lufs_stereo(on_audio[:, 0], on_audio[:, 1], on_sr))

            self.assertLess(off_lufs, -18.0, f"Expected quiet baseline off_lufs < -18, got {off_lufs:.2f}")
            self.assertLessEqual(abs(on_lufs - (-16.0)), 0.6, f"Auto-LUFS master missed target: {on_lufs:.2f}")
            self.assertLessEqual(float(enabled_res["true_peak_dbtp"]), -0.49, enabled_res)

            # Verify MIX_SETTINGS JSON preserves schema_version 1.5.0 and boolean v15_auto_lufs_enable
            loaded_mix = mix_json_mgr.load_song_mix_json(str(song_dir), log_callback=lambda _: None)
            self.assertIsNotNone(loaded_mix)
            assert loaded_mix is not None
            self.assertEqual(loaded_mix["schema_version"], "1.5.0")
            self.assertIs(loaded_mix["vst_overrides"]["v15_auto_lufs_enable"], True)
            self.assertEqual(loaded_mix["vst_overrides"]["v15_target_lufs"], -16.0)

    def test_5b_3_web_daw_html_has_phase5a_5b_controls_guards_and_valid_js(self) -> None:
        html_path = Path(__file__).resolve().parent / "337_west_hms_unified_studio_web_daw_v1.4.html"
        html_text = html_path.read_text(encoding="utf-8")

        for guard in (
            "HMS_DOM_ORDER_GUARD_V1_4_2",
            "HMS_EXCLUDE_TELEMETRY_CANVAS_GUARD",
            "HMS_CLEAN_TELEMETRY_GRAPH_RENDERER_V1_4_1",
            "HMS_NATIVE_JSON_PICKER_PATCH",
        ):
            self.assertIn(guard, html_text, f"Protected HTML guard missing: {guard}")

        for marker in (
            # Phase 5A UI markers
            'value="colab_drive_bridge"',
            "Colab Drive Bridge (T4 GPU)",
            "hms-colab-bridge-panel",
            'id="hms-colab-bridge-root"',
            'id="hms-colab-browse-root"',
            'id="hms-colab-split-mode"',
            'id="hms-colab-open-on-split"',
            'id="hms-colab-open-notebook-btn"',
            'id="hms-colab-split-btn"',
            "Single-Pass BS-Roformer-SW (6 Stems - Recommended)",
            "2-Pass Pro (BS-Roformer Vocals + htdemucs_ft 4-Stem + Residual Fold-Back)",
            "2-Pass Pro (BS-Roformer Vocals + htdemucs_6s 6-Stem + Residual Fold-Back)",
            "/api/stem/colab/split",
            # Phase 5B UI markers
            'id="chk-v15_auto_lufs_enable"',
            'id="slider-v15_target_lufs"',
            'id="val-v15_target_lufs"',
            'id="btn-match-slot-a-lufs"',
            "Match Slot A LUFS",
            "function matchTargetLufsToSlotA()",
            "v15_auto_lufs_enable",
            "v15_target_lufs",
        ):
            self.assertIn(marker, html_text, f"Missing Track 5 UI marker: {marker}")

        script_blocks = [
            m.group(1)
            for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html_text, re.S | re.I)
        ]
        self.assertGreaterEqual(len(script_blocks), 10)
        with tempfile.TemporaryDirectory(prefix="hms_t5_node_check_") as td:
            for idx, js_src in enumerate(script_blocks, 1):
                js_file = Path(td) / f"inline_{idx}.js"
                js_file.write_text(js_src, encoding="utf-8")
                proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, f"node --check failed on block {idx}: {proc.stderr}")


def run_selftest() -> bool:
    """Run all Track 5 (Phase 5A + 5B) unit and integration tests."""
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return result.wasSuccessful()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Track 5 Phase 5A + 5B test suite")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    args, unknown = parser.parse_known_args()
    if args.selftest:
        sys.exit(0 if run_selftest() else 1)
    unittest.main(argv=[sys.argv[0], *unknown])
