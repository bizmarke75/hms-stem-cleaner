"""HMS Studio v2 UI & Fast Re-Master RAM Cache Integration Tests."""

from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np
import requests

import hms_ai_api_bridge as api_bridge
import hms_gemini_tuner as gemini_tuner
import hms_stem_cleaner_app as hms_app
import hms_web_daw_launcher as launcher


def _write_stereo_wav(path: Path, stereo_nx2: np.ndarray, sr: int = 44100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm16 = (np.clip(stereo_nx2, -1.0, 1.0) * 32767.0).astype(np.int16).ravel()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


class TestV2StudioUIAndFastRemaster(unittest.TestCase):
    """Verify Fast Re-Master RAM caching, v2 HTML integrity, and v2/Classic routing."""

    def test_01_fast_remaster_cache_hit_and_invalidation(self) -> None:
        hms_app.clear_master_render_cache()
        sr, dur = 44100, 2.0
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)
        vox = 0.22 * np.sin(2.0 * np.pi * 440.0 * t)
        rhy = 0.25 * np.sin(2.0 * np.pi * 70.0 * t)
        mus = 0.20 * np.sin(2.0 * np.pi * 280.0 * t) + 0.12 * np.sin(2.0 * np.pi * 11000.0 * t)

        with tempfile.TemporaryDirectory(prefix="hms_v2_fast_cache_") as tmp:
            song_dir = Path(tmp) / "Cache_Song"
            _write_stereo_wav(song_dir / "Vocals" / "Cache_Song_vocals_CLEAN.wav", np.column_stack((vox, vox)), sr)
            _write_stereo_wav(song_dir / "Rhythm" / "Cache_Song_drums_CLEAN.wav", np.column_stack((rhy, rhy)), sr)
            _write_stereo_wav(song_dir / "Music" / "Cache_Song_guitar_CLEAN.wav", np.column_stack((mus, mus)), sr)

            # Pass 1: Cold cache -> full glue, warms RAM cache
            r1 = hms_app.render_master_mixdown(
                dest_song_dir=str(song_dir),
                song_name="Cache_Song",
                vst3_status={},
                vst_overrides={
                    "v15_auto_lufs_enable": True,
                    "v15_target_lufs": -14.5,
                    "v19_master_eq_enable": False,
                },
            )
            self.assertFalse(r1.get("fast_remaster_cache_hit"))
            self.assertTrue(r1.get("master_wav_path") and Path(r1["master_wav_path"]).stat().st_size > 0)
            self.assertEqual(Path(r1["master_wav_path"]).name, "Cache_Song_MASTER_MIX.wav")

            # Pass 2: Change ONLY Master EQ + Target LUFS -> MUST hit Fast Re-Master RAM cache AND version output!
            r2 = hms_app.render_master_mixdown(
                dest_song_dir=str(song_dir),
                song_name="Cache_Song",
                vst3_status={},
                vst_overrides={
                    "v15_auto_lufs_enable": True,
                    "v15_target_lufs": -13.0,
                    "v19_master_eq_enable": True,
                    "v19_master_eq_preset": "industrial_metal",
                    "v19_eq_low_db": 1.5,
                    "v19_eq_mud_db": -2.2,
                },
            )
            self.assertTrue(r2.get("fast_remaster_cache_hit"), r2)
            self.assertTrue(r2.get("v19_master_eq_stats", {}).get("applied"))
            self.assertEqual(Path(r2["master_wav_path"]).name, "Cache_Song_v2_MASTER_MIX.wav")
            self.assertTrue(Path(r1["master_wav_path"]).is_file(), "Prior master must not be overwritten")

            # Pass 3: Change Bus Weights with write_glued_buses=False (reglue) -> cache invalidates,
            # writes v3 master without rewriting *_GLUED.wav bus files!
            glued_v_mtime = (song_dir / "Cache_Song_Vocals_GLUED.wav").stat().st_mtime_ns
            r3 = hms_app.render_master_mixdown(
                dest_song_dir=str(song_dir),
                song_name="Cache_Song",
                vst3_status={},
                bus_weights={"Vocals": 1.25, "Rhythm": 0.92, "Music": 0.76},
                vst_overrides={"v15_auto_lufs_enable": True, "v15_target_lufs": -14.5},
                write_glued_buses=False,
            )
            self.assertFalse(r3.get("fast_remaster_cache_hit"), r3)
            self.assertEqual(Path(r3["master_wav_path"]).name, "Cache_Song_v3_MASTER_MIX.wav")
            self.assertEqual((song_dir / "Cache_Song_Vocals_GLUED.wav").stat().st_mtime_ns, glued_v_mtime)
            self.assertTrue(Path(r1["master_wav_path"]).is_file())
            self.assertTrue(Path(r2["master_wav_path"]).is_file())
            self.assertTrue(Path(r3["master_wav_path"]).is_file())

    def test_02_v2_html_markers_and_valid_js(self) -> None:
        v2_path = Path(__file__).resolve().parent / "hms_studio_v2.html"
        self.assertTrue(v2_path.is_file() and v2_path.stat().st_size > 10_000)
        html = v2_path.read_text(encoding="utf-8")
        for marker in (
            "HMS_STUDIO_V2_UI_START",
            "HMS_STUDIO_V2_UI_END",
            "HMS_UNIFIED_STEM_CONSOLE_V1_START",
            "HMS_EP_BATCH_PANEL_V1_START",
            "select-sound-profile",
            "btn-match-reference",
            "btn-live-eq-preview",
            "btn-switch-classic",
            "pro-mixer-drawer",
            "v15_target_lufs: -14.5",
            "inline-qc-panel",
            "formatQcMarkup",
            "average_score_5",
            "primary_fix_bus",
            "normalizeTelemetryPayload",
            "colab-split-mode",
            "colab-sample-rate",
            "colab-bit-depth",
        ):
            self.assertIn(marker, html, f"Missing v2 UI marker: {marker}")

        blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
        self.assertGreaterEqual(len(blocks), 1)
        for idx, blk in enumerate(blocks, 1):
            proc = subprocess.run(["node", "--check"], input=blk.encode("utf-8"), capture_output=True)
            self.assertEqual(proc.returncode, 0, f"JS syntax error in v2 block {idx}: {proc.stderr.decode('utf-8', 'ignore')}")

    def test_03_launcher_and_rest_v2_classic_routing_and_song_inspect(self) -> None:
        v2_resolved = Path(launcher.resolve_ui_html("v2"))
        classic_resolved = Path(launcher.resolve_ui_html("classic"))
        self.assertEqual(v2_resolved.name, "hms_studio_v2.html")
        self.assertIn(
            classic_resolved.name,
            ("337_west_hms_unified_studio_web_daw_v1.4.html", "_hms_web_daw_telemetry_runtime.html"),
        )

        srv, _ = api_bridge.start_local_hms_api_server(host="127.0.0.1", port=0, log_callback=lambda _: None)
        self.assertIsNotNone(srv)
        try:
            port = srv.server_address[1]
            base = f"http://127.0.0.1:{port}"
            r_root = requests.get(f"{base}/", timeout=5)
            self.assertEqual(r_root.status_code, 200)
            self.assertIn("HMS_STUDIO_V2_UI_START", r_root.text)

            r_classic = requests.get(f"{base}/classic", timeout=5)
            self.assertEqual(r_classic.status_code, 200)
            self.assertIn("HMS_V19_MASTER_EQ_UI_START", r_classic.text)

            with tempfile.TemporaryDirectory(prefix="hms_v2_inspect_") as tmp:
                song_dir = Path(tmp) / "Inspect_Song"
                sr = 16000
                tone = np.column_stack((0.2 * np.sin(np.linspace(0, 80, sr)), 0.2 * np.sin(np.linspace(0, 80, sr))))
                _write_stereo_wav(song_dir / "Vocals" / "Inspect_Song_vocals_CLEAN.wav", tone, sr)
                _write_stereo_wav(song_dir / "Inspect_Song_MASTER_MIX.wav", tone, sr)

                r_insp = requests.post(f"{base}/api/song/inspect", json={"song_dir": str(song_dir)}, timeout=5)
                self.assertEqual(r_insp.status_code, 200)
                j_insp = r_insp.json()
                self.assertEqual(j_insp["status"], "ok")
                self.assertTrue(j_insp["has_clean_stems"])
                self.assertTrue(j_insp["latest_master_wav"].endswith("Inspect_Song_MASTER_MIX.wav"))

                r_tel = requests.post(f"{base}/api/telemetry/analyze", json={"wav_path": j_insp["latest_master_wav"]}, timeout=5)
                self.assertEqual(r_tel.status_code, 200)
                j_tel = r_tel.json()
                self.assertEqual(j_tel.get("status"), "ok")
                for key in (
                    "lufs_integrated",
                    "peak_dbfs",
                    "bpm",
                    "spectral_centroid_hz",
                    "stereo_width_pct",
                    "phase_correlation",
                    "metrics",
                ):
                    self.assertIn(key, j_tel, f"Missing flattened telemetry key: {key}")
                    self.assertIsNotNone(j_tel[key], f"Telemetry key {key} was None")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_04_tuner_per_bus_scan_prefers_clean_and_includes_vocals(self) -> None:
        sr = 16000
        t = np.linspace(0.0, 1.0, sr, endpoint=False, dtype=np.float64)
        raw_loud = np.column_stack((0.45 * np.sin(2.0 * np.pi * 220.0 * t), 0.45 * np.sin(2.0 * np.pi * 220.0 * t)))
        clean_sig = np.column_stack((0.25 * np.sin(2.0 * np.pi * 330.0 * t), 0.25 * np.sin(2.0 * np.pi * 330.0 * t)))
        vox_sig = np.column_stack((0.22 * np.sin(2.0 * np.pi * 550.0 * t), 0.22 * np.sin(2.0 * np.pi * 550.0 * t)))

        with tempfile.TemporaryDirectory(prefix="hms_v2_bus_scan_") as tmp:
            song_dir = Path(tmp) / "Busy_Song_Stems_Cleaned"
            # Populate Music/ and Rhythm/ with >18 WAVs total (raw + _CLEAN duplicates)
            for idx in range(6):
                _write_stereo_wav(song_dir / "Music" / f"synth_{idx}.wav", raw_loud, sr)
                _write_stereo_wav(song_dir / "Music" / f"synth_{idx}_CLEAN.wav", clean_sig, sr)
                _write_stereo_wav(song_dir / "Rhythm" / f"drums_{idx}.wav", raw_loud, sr)
                _write_stereo_wav(song_dir / "Rhythm" / f"drums_{idx}_CLEAN.wav", clean_sig, sr)
            _write_stereo_wav(song_dir / "Vocals" / "lead_vocal.wav", raw_loud, sr)
            _write_stereo_wav(song_dir / "Vocals" / "lead_vocal_CLEAN.wav", vox_sig, sr)

            tel = gemini_tuner.extract_audio_snippet_and_telemetry(
                str(song_dir), clip_duration_sec=1.0, log_callback=lambda _: None
            )
            buses = tel.get("buses", {})
            self.assertEqual(set(buses.keys()), {"Music", "Rhythm", "Vocals"}, buses)
            for bus_name in ("Music", "Rhythm", "Vocals"):
                self.assertTrue(
                    buses[bus_name]["primary_file"].endswith("_CLEAN.wav"),
                    f"{bus_name} should prefer *_CLEAN.wav over raw duplicate: {buses[bus_name]}",
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
