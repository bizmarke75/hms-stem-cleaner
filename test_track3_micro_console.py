import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

import hms_mix_json_manager as mix_manager
import hms_stem_cleaner_app as hms


class StemOverrideTests(unittest.TestCase):
    def test_normalizes_and_clamps_stem_settings(self):
        result = mix_manager.normalize_stem_overrides({
            "Other Synths": {"gain_db": 20, "pan": -2, "width_pct": 0, "mute": True}
        })
        self.assertEqual(result["other_synths"]["gain_db"], 6.0)
        self.assertEqual(result["other_synths"]["pan"], -1.0)
        self.assertEqual(result["other_synths"]["width_pct"], 0.0)
        self.assertTrue(result["other_synths"]["mute"])

    def test_neutral_defaults_width_pan_and_gain(self):
        stereo = np.array([[0.5, 0.25], [-0.5, -0.25]], dtype=np.float32)
        mono = hms._apply_stem_console(stereo, 44100, {"width_pct": 0})
        np.testing.assert_allclose(mono[0], mono[1], atol=1e-6)

        left = hms._apply_stem_console(stereo, 44100, {"pan": -1})
        right = hms._apply_stem_console(stereo, 44100, {"pan": 1})
        self.assertTrue(np.allclose(left[1], 0))
        self.assertTrue(np.allclose(right[0], 0))

        centered = hms._apply_stem_console(stereo, 44100, {"pan": 0})
        np.testing.assert_allclose(centered, stereo, atol=1e-6)
        boosted = hms._apply_stem_console(stereo, 44100, {"gain_db": 6})
        np.testing.assert_allclose(boosted, stereo * (10 ** (6 / 20)), atol=1e-6)

    def test_hpf_and_lpf_attenuate_out_of_band_tones(self):
        sample_rate = 44100
        time_axis = np.arange(sample_rate, dtype=np.float32) / sample_rate
        low_tone = np.vstack([np.sin(2 * np.pi * 100 * time_axis)] * 2)
        high_tone = np.vstack([np.sin(2 * np.pi * 10000 * time_axis)] * 2)
        high_passed = hms._apply_stem_console(low_tone, sample_rate, {"hpf_hz": 500})
        low_passed = hms._apply_stem_console(high_tone, sample_rate, {"lpf_hz": 2000})
        self.assertLess(np.sqrt(np.mean(high_passed**2)), 0.1)
        self.assertLess(np.sqrt(np.mean(low_passed**2)), 0.1)

    def test_legacy_mix_json_loads_without_stem_settings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "legacy.json"
            path.write_text('{"song_name":"legacy"}', encoding="utf-8")
            loaded = mix_manager.load_song_mix_json(str(path), log_callback=lambda _: None)
            self.assertEqual(loaded["stem_overrides"], {})


class NullDiffTests(unittest.TestCase):
    def test_writes_length_aligned_raw_minus_clean(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw_path = root / "raw.wav"
            clean_path = root / "clean.wav"
            out_path = root / "null.wav"
            raw = np.full((2, 1000), 0.5, dtype=np.float32)
            clean = np.full((2, 700), 0.25, dtype=np.float32)
            self.assertTrue(hms.write_wav_atomic(str(raw_path), raw, 44100, bit_depth=24))
            self.assertTrue(hms.write_wav_atomic(str(clean_path), clean, 44100, bit_depth=24))

            result = hms.render_null_diff_wav(str(raw_path), str(clean_path), str(out_path))
            self.assertEqual(result["frames"], 700)
            with hms.AudioFile(str(out_path)) as rendered:
                diff = rendered.read(rendered.frames)
            self.assertEqual(diff.shape, (2, 700))
            np.testing.assert_allclose(diff, 0.25, atol=1e-5)


class GlueOnlyStemConsoleTests(unittest.TestCase):
    def test_glue_only_uniform_gain_changes_bus_and_master_level(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            song_dir = Path(temp_dir) / "GainSong"
            music_dir = song_dir / "Music"
            music_dir.mkdir(parents=True)
            count = 44100
            time_axis = np.arange(count, dtype=np.float32) / 44100.0
            guitar = (np.vstack([np.sin(2 * np.pi * 440 * time_axis)] * 2).astype(np.float32) * 0.1)
            hms.write_wav_atomic(str(music_dir / "GainSong_Guitar_CLEAN.wav"), guitar, 44100, bit_depth=24)

            baseline = hms.resum_clean_stems_with_overrides(str(song_dir), {}, "GainSong")
            boosted = hms.resum_clean_stems_with_overrides(
                str(song_dir),
                {"guitars": {"gain_db": 3.0}},
                "GainSong",
            )
            baseline_rms = float(np.sqrt(np.mean(baseline["bus_buffers"]["Music"] ** 2)))
            boosted_rms = float(np.sqrt(np.mean(boosted["bus_buffers"]["Music"] ** 2)))
            gain_db = 20.0 * np.log10((boosted_rms + 1e-12) / (baseline_rms + 1e-12))
            self.assertGreater(gain_db, 2.8)
            self.assertLess(gain_db, 3.2)

    def test_glue_only_mute_and_width(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            song_dir = Path(temp_dir) / "StemSong"
            vocals_dir = song_dir / "Vocals"
            music_dir = song_dir / "Music"
            vocals_dir.mkdir(parents=True)
            music_dir.mkdir(parents=True)
            count = 44100
            time_axis = np.arange(count, dtype=np.float32) / 44100.0
            vocals = (np.vstack([np.sin(2 * np.pi * 1000 * time_axis)] * 2).astype(np.float32) * 0.2)
            guitar = np.vstack([
                np.sin(2 * np.pi * 440 * time_axis),
                0.5 * np.sin(2 * np.pi * 440 * time_axis),
            ]).astype(np.float32) * 0.2
            hms.write_wav_atomic(str(vocals_dir / "StemSong_Vocals_CLEAN.wav"), vocals, 44100, bit_depth=24)
            hms.write_wav_atomic(str(music_dir / "StemSong_Guitars_CLEAN.wav"), guitar, 44100, bit_depth=24)

            muted = hms.resum_clean_stems_with_overrides(
                str(song_dir),
                {"vocals": {"mute": True}},
                "StemSong",
            )
            self.assertNotIn("Vocals", muted["bus_buffers"])

            narrow = hms.resum_clean_stems_with_overrides(
                str(song_dir),
                {"guitars": {"width_pct": 100.0}},
                "StemSong",
            )
            wide = hms.resum_clean_stems_with_overrides(
                str(song_dir),
                {"guitars": {"width_pct": 130.0}},
                "StemSong",
            )
            narrow_side = float(np.sqrt(np.mean((narrow["bus_buffers"]["Music"][0] - narrow["bus_buffers"]["Music"][1]) ** 2)))
            wide_side = float(np.sqrt(np.mean((wide["bus_buffers"]["Music"][0] - wide["bus_buffers"]["Music"][1]) ** 2)))
            self.assertGreater(wide_side, narrow_side)

    def test_glue_only_bridge_round_trip_preserves_stem_overrides(self):
        import hms_web_daw_launcher as launcher

        bridge = launcher.HMSWebDawBridge()
        captured = {}

        class FakeApp:
            def render_master_mixdown(self, **kwargs):
                captured.update(kwargs)
                return {"master_wav_path": None, "glued_bus_paths": [], "peak_db": -12.0}

            def execute_stem_cleanup(self, **kwargs):
                captured.update(kwargs)
                return {"dest_song_dir": kwargs.get("source_dir")}

        bridge.hms_app = FakeApp()
        with tempfile.TemporaryDirectory() as temp_dir:
            result = bridge.run_clean({
                "mode": "glue_only",
                "song_dir": temp_dir,
                "bus_weights": {"Vocals": 1.0, "Rhythm": 1.0, "Music": 1.0},
                "stem_overrides": {
                    "Guitars": {"gain_db": 3.0, "width_pct": 130.0},
                    "Vocals": {"mute": True},
                },
            })
        self.assertEqual(result["status"], "ok")
        overrides = captured["stem_overrides"]
        guitar_override = next(
            values for values in overrides.values()
            if values.get("gain_db") == 3.0
        )
        vocal_override = next(
            values for values in overrides.values()
            if values.get("mute") is True
        )
        self.assertEqual(guitar_override["width_pct"], 130.0)
        self.assertTrue(vocal_override["mute"])

    def test_solo_excludes_other_stems_without_stem_cleaning(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            song_dir = Path(temp_dir) / "TestSong"
            vocal_dir = song_dir / "Vocals"
            music_dir = song_dir / "Music"
            vocal_dir.mkdir(parents=True)
            music_dir.mkdir(parents=True)
            count = 4410
            time_axis = np.arange(count, dtype=np.float32) / 44100.0
            vocals = np.vstack([np.sin(2 * np.pi * 440 * time_axis)] * 2).astype(np.float32) * 0.2
            music = np.vstack([np.sin(2 * np.pi * 220 * time_axis)] * 2).astype(np.float32) * 0.2
            hms.write_wav_atomic(str(vocal_dir / "TestSong_Vocals_CLEAN.wav"), vocals, 44100, bit_depth=24)
            hms.write_wav_atomic(str(music_dir / "TestSong_Guitar_CLEAN.wav"), music, 44100, bit_depth=24)

            original_loader = hms.load_vst3_safe
            hms.load_vst3_safe = lambda *_args, **_kwargs: None
            self.addCleanup(setattr, hms, "load_vst3_safe", original_loader)
            result = hms.render_master_mixdown(
                str(song_dir),
                stem_overrides={"vocals": {"solo": True}},
            )
            self.assertTrue(result["master_wav_path"])
            self.assertEqual(
                [Path(path).name for path in result["glued_bus_paths"]],
                ["TestSong_Vocals_GLUED.wav"],
            )
            self.assertTrue(os.path.isfile(result["master_wav_path"]))
            muted_solo = hms.render_master_mixdown(
                str(song_dir),
                stem_overrides={"vocals": {"solo": True, "mute": True}},
            )
            self.assertIsNone(muted_solo["master_wav_path"])


if __name__ == "__main__":
    unittest.main()
