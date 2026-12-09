import json
import shutil
import subprocess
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


class FrontendMixStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        html_path = Path(__file__).with_name("337_west_hms_unified_studio_web_daw_v1.4.html")
        cls.html = html_path.read_text(encoding="utf-8")

    def test_mix_style_hydrates_before_faders_without_resetting_them(self):
        hydration = self.html.split("function applyMixSettings(", 1)[1].split(
            "function applyRecipeMixSettings(", 1
        )[0]
        style_index = hydration.index("styleSelect.value = settings.mix_style")
        weights_index = hydration.index("applyNumber('vocals_weight'")
        self.assertLess(style_index, weights_index)

        style_handler = self.html.split("function onMixStyleChanged(", 1)[1].split(
            "function buildCurrentMixPayload(", 1
        )[0]
        self.assertNotIn("updateParam(", style_handler)

    def test_import_and_folder_load_hydrate_stems_and_rhythm_drive_aliases(self):
        import_handler = self.html.split("function importMixSettingsJson(", 1)[1].split(
            "// 8. WEB AUDIO API", 1
        )[0]
        self.assertIn("applyMixSettings(data)", import_handler)
        self.assertIn("await refreshStemConsole(sourceDir, data.stem_overrides)", import_handler)

        folder_handler = self.html.split("else if (target === 'source')", 1)[1].split(
            "else if (target === 'dest')", 1
        )[0]
        self.assertIn("pendingImportedMixSettings", folder_handler)
        self.assertLess(
            folder_handler.index("applyMixSettings(settings, { source: 'folder' })"),
            folder_handler.index("await refreshStemConsole"),
        )

        refresh = self.html.split("async function refreshStemConsole(", 1)[1].split(
            "async function refreshMixPresetOptions(", 1
        )[0]
        self.assertIn("pendingStemOverrides", refresh)
        self.assertIn("normalizeStemKey(stem.key)", refresh)
        self.assertIn("stemOverrides[key] || stem.overrides || {}", refresh)

        payload = self.html.split("function buildCurrentMixPayload(", 1)[1].split(
            "function exportMixSettingsJson(", 1
        )[0]
        for key in ("rhythm_tape_drive", "chow_rhythm_drive"):
            self.assertIn(f"{key}: studioState.rhythm_tape_drive", payload)
        for field in ("mute", "solo", "gain_db", "pan", "width_pct", "hpf_hz", "lpf_hz"):
            self.assertIn(f"{field}:", self.html.split("const STEM_CONSOLE_DEFAULTS", 1)[1].split(
                "const STEM_CONSOLE_RANGES", 1
            )[0])


    @unittest.skipUnless(shutil.which("node"), "Node.js is required for the browser-state regression")
    def test_native_json_picker_hydrates_before_and_after_folder_load(self):
        self.assertIn('onchange="importMixSettingsJson(event)"', self.html)
        core_start = self.html.index("    function applyMixSettings(")
        core_end = self.html.index("    async function refreshMixPresetOptions(", core_start)
        folder_picker_start = self.html.index("    async function browseNativeFolder(")
        folder_picker_end = self.html.index("    // Keep Dest Root synced", folder_picker_start)
        picker_start = self.html.index("/* HMS_NATIVE_JSON_PICKER_PATCH */")
        core = self.html[core_start:core_end]
        folder_picker = self.html[folder_picker_start:folder_picker_end]
        native_picker = self.html[picker_start:].split("</script>", 1)[0]
        preset = {
            "song_name": "Signal_With_No_Return_Stems",
            "mix_style": "acoustic",
            "bus_weights": {"Vocals": 1.47, "Rhythm": 1.5, "Music": 1.38},
            "vst_overrides": {"nova_music_pocket_db": -1.8},
            "stem_overrides": {
                "guitars": {"gain_db": 2.5, "width_pct": 115.0},
                "other_synths": {"gain_db": 2.5},
                "synths": {"gain_db": 2.5},
                "bass": {"gain_db": 4.5},
                "drums": {"gain_db": 3.5},
                "vocals": {"gain_db": 2.5},
            },
        }
        stale = {
            key: {"gain_db": 0.0, "width_pct": 100.0}
            for key in preset["stem_overrides"]
        }
        stale_mix = {
            "mix_style": "heavy",
            "bus_weights": {"Vocals": 1.48, "Rhythm": 1.1, "Music": 1.2},
            "vst_overrides": {"nova_music_pocket_db": -1.0},
            "stem_overrides": stale,
        }
        descriptors = [
            {
                "key": key,
                "name": label,
                "bus": bus,
                "overrides": stale[key],
            }
            for key, role, label, bus in (
                ("guitars", "Guitars", "Guitars", "Music"),
                ("other_synths", "Other_Synths", "Other Synths", "Music"),
                ("synths", "Synths", "Synths", "Music"),
                ("bass", "Bass", "Bass", "Rhythm"),
                ("drums", "Drums", "Drums", "Rhythm"),
                ("vocals", "Vocals", "Vocals", "Vocals"),
            )
        ]
        setup = """
          let stemOverrides = {};
          let stemConsoleChannels = [];
          let pendingStemOverrides = null;
          let pendingImportedMixSettings = null;
          const params = {};
          const host = { innerHTML: '', querySelectorAll: () => [] };
          const status = { textContent: '' };
          const styleSelect = { value: 'heavy' };
          const sourceInput = { value: '' };
          const nativeTarget = {
            addEventListener(_event, handler) { globalThis.nativeClick = handler; }
          };
          const nativeInput = {
            id: 'mix-settings-file',
            dataset: {},
            closest: () => nativeTarget
          };
          const document = { getElementById(id) {
            return {
              'stem-console-strips': host,
              'stem-console-status': status,
              'mix-style-select': styleSelect,
              'input-source-dir': sourceInput
            }[id] || null;
          }, readyState: 'complete', querySelectorAll: () => [nativeInput], addEventListener() {}};
          const window = {
            addEventListener() {},
            pywebview: { api: {
              list_song_stems: async () => ({
                status: 'ok', stems: descriptors, stem_overrides: stale
              }),
              browse_json_file: async () => ({
                status: 'ok', filename: 'v4b.json',
                content: JSON.stringify(globalThis.preset)
              }),
              browse_output_folder: async () => ({
                status: 'ok',
                path: 'C:\\\\Songs\\\\Signal_With_No_Return_Stems',
                saved_mix: globalThis.staleMix
              })
            }}
          };
          const escapeHtml = (value) => String(value);
          const logConsole = () => {};
          const hasPythonBridge = () => true;
          let styleResetCount = 0;
          const onMixStyleChanged = (_style, hydrating) => { if (!hydrating) styleResetCount += 1; };
          const updateParam = (key, value) => { params[key] = value; };
          class FileReader {
            readAsText(file) {
              this.done = this.onload({ target: { result: file.content } });
              globalThis.lastReader = this;
            }
          }
        """
        run = """
          (async () => {
            const descriptors = JSON.parse(process.argv[1]);
            const preset = JSON.parse(process.argv[2]);
            const stale = JSON.parse(process.argv[3]);
            const staleMix = JSON.parse(process.argv[4]);
            const mode = process.argv[5];
            window.pywebview.api.list_song_stems = async () => ({
              status: 'ok', stems: descriptors, stem_overrides: stale
            });
            if (mode === 'after') stemConsoleChannels = descriptors;
            sourceInput.value = mode === 'after' ? 'C:\\\\Songs\\\\Signal_With_No_Return_Stems' : '';
            await globalThis.nativeClick({ preventDefault() {}, stopPropagation() {} });
            if (mode === 'before') {
              await browseNativeFolder('source');
            }
            globalThis.testResult = {
              html: host.innerHTML,
              style: styleSelect.value,
              params,
              styleResetCount,
              pendingStemOverrides
            };
            console.log(JSON.stringify(globalThis.testResult));
          })().catch((error) => { console.error(error); process.exitCode = 1; });
        """
        payload = "\n".join((core, folder_picker, native_picker, run))

        for mode in ("before", "after"):
            result = subprocess.run(
                [
                    "node",
                    "-e",
                    f"""
                    const vm = require('vm');
                    const setup = {json.dumps(setup)};
                    const payload = {json.dumps(payload)};
                    const context = {{
                      console, process, globalThis: null,
                      descriptors: JSON.parse(process.argv[1]),
                      preset: JSON.parse(process.argv[2]),
                      stale: JSON.parse(process.argv[3]),
                      staleMix: JSON.parse(process.argv[4])
                    }};
                    context.globalThis = context;
                    vm.createContext(context);
                    vm.runInContext(setup + payload, context);
                    """,
                    json.dumps(descriptors),
                    json.dumps(preset),
                    json.dumps(stale),
                    json.dumps(stale_mix),
                    mode,
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout.splitlines()[-1])
            self.assertEqual(output["style"], "acoustic")
            self.assertEqual(output["styleResetCount"], 0)
            self.assertEqual(output["params"]["vocals_weight"], 1.47)
            self.assertEqual(output["params"]["rhythm_weight"], 1.5)
            self.assertEqual(output["params"]["music_weight"], 1.38)
            self.assertEqual(output["params"]["nova_music_pocket_db"], -1.8)
            self.assertIn('value="2.5"', output["html"])
            self.assertIn('value="3.5"', output["html"])
            self.assertIn('value="4.5"', output["html"])
            self.assertIn('value="115"', output["html"])
            self.assertGreaterEqual(output["html"].count('aria-pressed="false"'), 12)
            self.assertFalse(output["pendingStemOverrides"])

if __name__ == "__main__":
    unittest.main()
