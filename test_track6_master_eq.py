"""Track 6 (v1.9.0) Integration & Unit Tests: Master Finishing EQ, Genre Presets,
Reference Track EQ Match ("Match Slot A Tone"), JSON Persistence, Bridge/REST, and UI Markers.
"""

from __future__ import annotations

import json
import math
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

import hms_dsp_v15_core as dsp_core
import hms_gemini_studio as gemini_studio
import hms_mix_json_manager as mix_json
import hms_stem_cleaner_app as hms_app
import hms_web_daw_launcher as launcher


def _write_stereo_wav(path: Path, stereo_nx2: np.ndarray, sr: int = 44100) -> None:
    """Write a 16-bit PCM stereo WAV fixture atomically for test isolation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm16 = (np.clip(stereo_nx2, -1.0, 1.0) * 32767.0).astype(np.int16).ravel()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


def _band_rms_db(sig: np.ndarray, sr: int, freq_hz: float, bw_hz: float = 20.0) -> float:
    spec = np.abs(np.fft.rfft(sig.astype(np.float64) * np.hanning(sig.size)))
    freqs = np.fft.rfftfreq(sig.size, d=1.0 / float(sr))
    mask = (freqs >= max(1.0, freq_hz - bw_hz)) & (freqs <= freq_hz + bw_hz)
    return 20.0 * math.log10(float(np.sqrt(np.mean(spec[mask] ** 2))) + 1e-12)


class TestTrack6MasterEQAndToneShaping(unittest.TestCase):
    """End-to-end verification of Track 6A–6D Master Finishing EQ & Reference Tone Match."""

    def test_01_master_eq_presets_and_bypass_bit_identity(self) -> None:
        sr, dur = 44100, 2.0
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)
        sig = (
            0.22 * np.sin(2.0 * np.pi * 65.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 280.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 2200.0 * t)
            + 0.18 * np.sin(2.0 * np.pi * 11000.0 * t)
        )
        stereo = np.column_stack((sig, sig)).astype(np.float32)

        # Disabled -> exact bit-identical copy
        byp, st = dsp_core.apply_master_finishing_eq(
            stereo, sr, {"v19_master_eq_enable": False, "v19_master_eq_preset": "industrial_metal"}
        )
        self.assertFalse(st["applied"])
        self.assertEqual(float(np.max(np.abs(byp - stereo))), 0.0)

        # Industrial / Alt-Metal preset -> scoops 280 Hz mud and lifts 2.2k/11k
        preset = dict(dsp_core.MASTER_EQ_PRESETS["industrial_metal"])
        preset["v19_master_eq_enable"] = True
        preset["v19_master_eq_preset"] = "industrial_metal"
        proc, pst = dsp_core.apply_master_finishing_eq(stereo, sr, preset)
        self.assertTrue(pst["applied"])
        s, e = int(0.25 * sr), int(1.75 * sr)
        d280 = _band_rms_db(proc[s:e, 0], sr, 280.0, 20.0) - _band_rms_db(stereo[s:e, 0], sr, 280.0, 20.0)
        d2200 = _band_rms_db(proc[s:e, 0], sr, 2200.0, 40.0) - _band_rms_db(stereo[s:e, 0], sr, 2200.0, 40.0)
        self.assertLess(d280, -1.2)
        self.assertGreater(d2200, 0.5)

    def test_02_reference_eq_match_loudness_invariant(self) -> None:
        sr, dur = 44100, 2.0
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)
        # Quiet bright reference (Slot A)
        ref = 0.35 * (
            0.20 * np.sin(2.0 * np.pi * 70.0 * t)
            + 0.14 * np.sin(2.0 * np.pi * 280.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 2200.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 5000.0 * t)
            + 0.30 * np.sin(2.0 * np.pi * 11000.0 * t)
        )
        # Louder muddy/dull mix (Slot B)
        tgt = (
            0.20 * np.sin(2.0 * np.pi * 70.0 * t)
            + 0.45 * np.sin(2.0 * np.pi * 280.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 2200.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 5000.0 * t)
            + 0.08 * np.sin(2.0 * np.pi * 11000.0 * t)
        )
        res = dsp_core.compute_reference_eq_match(
            np.column_stack((ref, ref)).astype(np.float32),
            np.column_stack((tgt, tgt)).astype(np.float32),
            sr,
            sr,
            strength_pct=80.0,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["preset"], "matched_slot_a")
        bands = res["bands"]
        self.assertLess(float(bands["v19_eq_mud_db"]), -1.5)
        self.assertGreater(float(bands["v19_eq_air_db"]), 1.5)

    def test_03_render_master_mixdown_runs_eq_pre_lufs_and_limiter(self) -> None:
        sr, dur = 44100, 2.5
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)
        vox = 0.22 * np.sin(2.0 * np.pi * 440.0 * t) + 0.12 * np.sin(2.0 * np.pi * 2200.0 * t)
        rhy = 0.24 * np.sin(2.0 * np.pi * 70.0 * t)
        mus = 0.20 * np.sin(2.0 * np.pi * 280.0 * t) + 0.10 * np.sin(2.0 * np.pi * 11000.0 * t)

        with tempfile.TemporaryDirectory(prefix="hms_track6_render_") as tmp:
            song_dir = Path(tmp) / "Track6_Test_Song"
            _write_stereo_wav(song_dir / "Vocals" / "Track6_Test_Song_vocals_CLEAN.wav", np.column_stack((vox, vox)), sr)
            _write_stereo_wav(song_dir / "Rhythm" / "Track6_Test_Song_drums_CLEAN.wav", np.column_stack((rhy, rhy)), sr)
            _write_stereo_wav(song_dir / "Music" / "Track6_Test_Song_guitar_CLEAN.wav", np.column_stack((mus, mus)), sr)

            vst_ovr = {
                "master_ceiling_db": -0.5,
                "v15_auto_lufs_enable": True,
                "v15_target_lufs": -15.0,
                "v19_master_eq_enable": True,
                "v19_master_eq_preset": "industrial_metal",
                "v19_eq_low_db": 1.8,
                "v19_eq_mud_db": -2.5,
                "v19_eq_presence_db": 1.2,
                "v19_eq_bite_db": 1.5,
                "v19_eq_air_db": 1.0,
                "v19_eq_tilt_db": 0.4,
            }
            res = hms_app.render_master_mixdown(
                dest_song_dir=str(song_dir),
                song_name="Track6_Test_Song",
                vst3_status={},
                vst_overrides=vst_ovr,
            )
            self.assertTrue(res.get("master_wav_path") and Path(res["master_wav_path"]).stat().st_size > 0)
            self.assertTrue(res.get("v19_master_eq_stats", {}).get("applied"))
            self.assertEqual(res["v19_master_eq_stats"]["preset"], "industrial_metal")
            self.assertLessEqual(float(res.get("true_peak_dbtp", 0.0)), -0.45)

            # Verify MIX_SETTINGS.json persisted the Track 6 EQ settings cleanly
            loaded = mix_json.load_song_mix_json(str(song_dir), log_callback=lambda _: None)
            self.assertIsNotNone(loaded)
            self.assertTrue(loaded["vst_overrides"]["v19_master_eq_enable"])
            self.assertEqual(loaded["vst_overrides"]["v19_master_eq_preset"], "industrial_metal")
            self.assertEqual(loaded["vst_overrides"]["v19_eq_mud_db"], -2.5)

    def test_04_bridge_match_reference_eq_end_to_end(self) -> None:
        sr, dur = 44100, 1.5
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float64)
        ref = 0.20 * np.sin(2.0 * np.pi * 70.0 * t) + 0.25 * np.sin(2.0 * np.pi * 11000.0 * t)
        mix = 0.38 * np.sin(2.0 * np.pi * 280.0 * t) + 0.12 * np.sin(2.0 * np.pi * 11000.0 * t)

        bridge = launcher.HMSWebDawBridge()
        presets_res = bridge.get_master_eq_presets()
        self.assertEqual(presets_res["status"], "ok")
        self.assertIn("warm_vintage", presets_res["presets"])

        with tempfile.TemporaryDirectory(prefix="hms_track6_bridge_") as tmp:
            ref_wav = Path(tmp) / "reference_slot_a.wav"
            song_dir = Path(tmp) / "My_Song"
            master_wav = song_dir / "My_Song_MASTER_MIX.wav"
            _write_stereo_wav(ref_wav, np.column_stack((ref, ref)), sr)
            _write_stereo_wav(master_wav, np.column_stack((mix, mix)), sr)

            res = bridge.match_reference_eq({
                "reference_wav_path": str(ref_wav),
                "song_dir": str(song_dir),
                "strength_pct": 75.0,
            })
            self.assertEqual(res["status"], "ok", res)
            self.assertEqual(res["preset"], "matched_slot_a")
            self.assertEqual(res["reference_file"], "reference_slot_a.wav")
            self.assertEqual(res["target_file"], "My_Song_MASTER_MIX.wav")

    def test_05_gemini_advisor_sanitizes_master_eq_bounds(self) -> None:
        sanitized = gemini_studio.sanitize_suggested_mix_settings({
            "mix_style": "heavy",
            "vst_overrides": {
                "v19_master_eq_enable": True,
                "v19_master_eq_preset": "dark_synth_pop",
                "v19_eq_low_db": 14.0,
                "v19_eq_mud_db": -12.0,
                "v19_eq_air_db": 2.1,
                "v19_eq_tilt_db": 8.0,
            },
        })
        vst = sanitized["vst_overrides"]
        self.assertTrue(vst["v19_master_eq_enable"])
        self.assertEqual(vst["v19_master_eq_preset"], "dark_synth_pop")
        self.assertEqual(vst["v19_eq_low_db"], 4.5)
        self.assertEqual(vst["v19_eq_mud_db"], -4.5)
        self.assertEqual(vst["v19_eq_air_db"], 2.1)
        self.assertEqual(vst["v19_eq_tilt_db"], 2.5)

    def test_06_ui_markers_present_in_canonical_html(self) -> None:
        html_path = Path(__file__).resolve().parent / "337_west_hms_unified_studio_web_daw_v1.4.html"
        html = html_path.read_text(encoding="utf-8")
        for marker in (
            "HMS_V19_MASTER_EQ_UI_START",
            "HMS_V19_MASTER_EQ_UI_END",
            "chk-v19_master_eq_enable",
            "select-v19_master_eq_preset",
            "btn-match-slot-a-eq",
            "canvas-v19-eq-curve",
            "chk-v19-auto-load-slot-b",
            "chk-v19-auto-run-qc",
            "function applyMasterEqPreset",
            "function drawMasterEqCurveCanvas",
            "async function matchMasterEqToSlotA",
            "async function handlePostRenderHandoff",
        ):
            self.assertIn(marker, html, f"Missing Track 6 UI marker: {marker}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
