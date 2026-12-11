"""Track 4 Phase 4A unit and integration tests for stem consolidation."""

from __future__ import annotations

import argparse
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from typing import Any, Dict

import numpy as np
import requests

import hms_ai_api_bridge as api_bridge
import hms_batch_master as batch_master
import hms_mvsep_multipass as multipass_shim
import hms_runtime_paths as runtime_paths
import hms_stem_engine as stem_engine
import hms_stem_picker_engine as picker_shim
import hms_wav_telemetry as wav_telemetry
import hms_web_daw_launcher as launcher
from unittest import mock


class _MockMVSepHTTPHandler(http.server.BaseHTTPRequestHandler):
    """Local mock HTTP server serving a completed MVSep job JSON and ZIP archive."""

    zip_bytes: bytes = b""

    def log_message(self, format_str: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        if self.path.startswith("/api/separation/get"):
            port = self.server.server_address[1]
            payload = {
                "success": True,
                "status": "done",
                "data": {
                    "link": f"http://127.0.0.1:{port}/download/test_stems.zip",
                },
            }
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if self.path == "/download/test_stems.zip":
            body = type(self).zip_bytes
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(404)
        self.end_headers()


class StemEngineConsolidationTests(unittest.TestCase):
    def test_deprecated_shims_reexport_canonical_symbols(self) -> None:
        self.assertIs(multipass_shim.SequentialMVSepQueueRunner, stem_engine.SequentialMVSepQueueRunner)
        self.assertIs(picker_shim.download_mvsep_job_stems, stem_engine.download_mvsep_job_stems)
        self.assertIs(multipass_shim.SHARED_MULTIPASS_RUNNER, stem_engine.SHARED_MULTIPASS_RUNNER)

    def test_atomic_write_and_audio_validation_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hms_t4_io_") as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                stem_engine.atomic_write_bytes(root / "empty.json", b"")
            self.assertFalse((root / "empty.json").exists())

            empty_wav = root / "zero.wav"
            empty_wav.write_bytes(b"")
            self.assertFalse(stem_engine.validate_audio_file(empty_wav)[0])
            self.assertFalse(stem_engine.validate_audio_file(root / "missing.wav")[0])

            good_wav = root / "good.wav"
            stem_engine.atomic_write_bytes(good_wav, b"RIFF1234WAVE")
            ok, resolved = stem_engine.validate_audio_file(good_wav)
            self.assertTrue(ok)
            self.assertEqual(Path(resolved), good_wav.resolve())

    def test_download_mvsep_job_stems_atomic_zip_and_duplicate_quarantine(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hms_t4_dl_") as tmp:
            root = Path(tmp)
            zpath = root / "bundle.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("song_vocals.wav", b"RIFFvocals1")
                zf.writestr("song_vocals_alt.wav", b"RIFFvocals2")
                zf.writestr("song_no_vocals.wav", b"RIFFinstrum")
                zf.writestr("song_guitar.wav", b"RIFFguitar")

            _MockMVSepHTTPHandler.zip_bytes = zpath.read_bytes()
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockMVSepHTTPHandler)
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                port = srv.server_address[1]
                ws_dir = root / "Song_Stems"
                unused_dir = root / "Song_Stems_Unused_Passes"
                res = stem_engine.download_mvsep_job_stems(
                    job_hash="hash_unit_01",
                    song_workspace_dir=str(ws_dir),
                    unused_root_dir=str(unused_dir),
                    pass_id="pass_6stem_sw",
                    keep_stems=["vocals", "guitar"],
                    api_get_url=f"http://127.0.0.1:{port}/api/separation/get",
                    log_callback=lambda _: None,
                )
                self.assertTrue(res["ok"], res)
                self.assertEqual(len(res["kept"]), 2)
                self.assertEqual(len(res["archived"]), 2)
                self.assertFalse(list(ws_dir.glob("*.part")))
            finally:
                srv.shutdown()
                srv.server_close()

    def test_runner_enforces_single_concurrency_lock(self) -> None:
        gate = threading.Event()

        class BlockingProvider(stem_engine.SeparationProvider):
            provider_id = "blocking_test"

            def is_available(self):
                return True, "Blocking test provider ready."

            def execute_pass(self, **kwargs: Any) -> Dict[str, Any]:
                gate.wait(timeout=5.0)
                return {"ok": True, "status": "done", "kept": [], "archived": [], "isolated_drums": None}

        runner = stem_engine.SequentialMVSepQueueRunner(provider=BlockingProvider())
        with tempfile.TemporaryDirectory(prefix="hms_t4_lock_") as tmp:
            src = Path(tmp) / "track.wav"
            stem_engine.atomic_write_bytes(src, b"RIFFmockaudio")
            first = runner.start_selected_stems(
                api_token="tok_123456789012",
                song_file_path=str(src),
                selected_stems=["Vocals"],
                auto_clean=False,
                target_dir=str(Path(tmp) / "out1"),
            )
            self.assertEqual(first["status"], "ok")
            second = runner.start_selected_stems(
                api_token="tok_123456789012",
                song_file_path=str(src),
                selected_stems=["Vocals"],
                auto_clean=False,
                target_dir=str(Path(tmp) / "out2"),
            )
            self.assertEqual(second["status"], "error")
            self.assertIn("Concurrency Lock", second["message"])
            gate.set()
            deadline = time.monotonic() + 5.0
            while runner.get_status()["running"] and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(runner.get_status()["running"])


class SharedBridgeAndRestSyncTests(unittest.TestCase):
    def test_rest_and_launcher_share_singleton_bridge_and_active_song_dir(self) -> None:
        srv, _ = api_bridge.start_local_hms_api_server(host="127.0.0.1", port=0, log_callback=lambda _: None)
        self.assertIsNotNone(srv)
        assert srv is not None
        try:
            self.assertIs(api_bridge._get_shared_web_daw_bridge(), launcher.get_shared_bridge())
            port = srv.server_address[1]
            base = f"http://127.0.0.1:{port}"
            with tempfile.TemporaryDirectory(prefix="hms_t4_sync_") as tmp:
                song_dir = Path(tmp) / "Demo_Stems"
                song_dir.mkdir()
                wav_path = song_dir / "demo_guitar.wav"
                stem_engine.atomic_write_bytes(wav_path, b"RIFFguitar")

                post_res = requests.post(f"{base}/api/active-song-dir", json={"path": str(song_dir)}, timeout=5)
                self.assertEqual(post_res.status_code, 200)
                expected = os.path.normpath(str(song_dir))
                self.assertEqual(post_res.json()["active_song_dir"], expected)
                self.assertEqual(launcher.get_shared_bridge().get_status()["active_song_dir"], expected)
                self.assertEqual(requests.get(f"{base}/api/stem/status", timeout=5).json()["active_song_dir"], expected)

                plan_res = requests.post(
                    f"{base}/api/stem/plan",
                    json={"selected_stems": ["Lead/Backing Split"], "free_tier_safe": True, "output_format": 1},
                    timeout=5,
                )
                self.assertEqual(plan_res.status_code, 200)
                self.assertFalse(plan_res.json()["ok"])

                read_res = requests.post(f"{base}/api/stem/read-audio", json={"file_path": str(wav_path)}, timeout=5)
                self.assertEqual(read_res.status_code, 200)
                self.assertEqual(read_res.json()["status"], "ok")
        finally:
            launcher.get_shared_bridge().set_active_song_dir("")
            srv.shutdown()
            srv.server_close()


class WebDawUnifiedStemConsoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html_path = Path(__file__).with_name("337_west_hms_unified_studio_web_daw_v1.4.html")
        cls.html = cls.html_path.read_text(encoding="utf-8")

    def test_required_html_guards_and_controls_preserved(self) -> None:
        for marker in (
            "HMS_DOM_ORDER_GUARD_V1_4_2",
            "HMS_EXCLUDE_TELEMETRY_CANVAS_GUARD",
            "HMS_CLEAN_TELEMETRY_GRAPH_RENDERER_V1_4_1",
            "HMS_NATIVE_JSON_PICKER_PATCH",
            "HMS_UNIFIED_STEM_CONSOLE_V1_START",
            "hms-stem-plan-preview",
            "hmsSyncActiveSongDirFromConsole",
            "HMS_EP_BATCH_PANEL_V1_START",
            "hms-ep-batch-panel",
            "hmsAddEpBatchPaths",
            "hms-stem-engine-mode",
            "hms-stem-provider-badge",
        ):
            self.assertIn(marker, self.html)
        self.assertNotIn("host.prepend(card);", self.html)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for JS syntax and VM verification")
    def test_all_inline_script_blocks_pass_node_check(self) -> None:
        blocks = re.findall(r"<script(?:\s+[^>]*)?>(.*?)</script>", self.html, flags=re.DOTALL | re.IGNORECASE)
        self.assertGreater(len(blocks), 0)
        for idx, block in enumerate(blocks):
            if not block.strip():
                continue
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
                tf.write(block)
                tmp_js = tf.name
            try:
                proc = subprocess.run(["node", "--check", tmp_js], capture_output=True, text=True, timeout=15)
                self.assertEqual(proc.returncode, 0, f"Script block #{idx} failed node --check: {proc.stderr}")
            finally:
                Path(tmp_js).unlink(missing_ok=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for JS VM sync regression")
    def test_unified_console_bidirectional_sync_and_rest_fallback(self) -> None:
        section = self.html.split("<!-- HMS_UNIFIED_STEM_CONSOLE_V1_START -->", 1)[1].split(
            "<!-- HMS_UNIFIED_STEM_CONSOLE_V1_END -->", 1
        )[0]
        script = re.search(r"<script>(.*?)</script>", section, flags=re.DOTALL).group(1)

        node_harness = f"""
        const vm = require('vm');
        const elements = {{}};
        function makeEl(id, tag='div') {{
          const listeners = {{}};
          const el = {{
            id, tagName: tag.toUpperCase(), value: '', checked: true, textContent: '', className: '',
            style: {{}}, dataset: {{}}, children: [],
            addEventListener(ev, fn) {{ (listeners[ev] = listeners[ev] || []).push(fn); }},
            dispatch(ev) {{ (listeners[ev] || []).forEach(fn => fn({{ target: el }})); }},
            appendChild(c) {{ this.children.push(c); return c; }},
            insertBefore(c) {{ this.children.unshift(c); return c; }},
            replaceChildren() {{ this.children = []; }},
            querySelector(sel) {{
              if (sel === 'span') return {{ textContent: '' }};
              if (sel.startsWith('#')) return elements[sel.slice(1)] || (elements[sel.slice(1)] = makeEl(sel.slice(1)));
              return makeEl('anon');
            }},
            querySelectorAll() {{ return []; }}
          }};
          if (id) elements[id] = el;
          return el;
        }}
        ['tab-panel-mvsep', 'input-source-dir', 'hms-stem-destination', 'hms-stem-source',
         'hms-stem-sync-badge', 'hms-stem-status', 'hms-stem-wav-list', 'hms-stem-matrix',
         'hms-stem-plan-preview', 'hms-stem-safe', 'hms-stem-format', 'hms-stem-quality',
         'hms-stem-post-action', 'hms-stem-hash', 'hms-stem-progress',
         'hms-stem-browse-audio', 'hms-stem-browse-destination', 'hms-stem-open',
         'hms-stem-refresh', 'hms-stem-start', 'hms-stem-cancel', 'hms-stem-resume'
        ].forEach(id => makeEl(id));
        elements['hms-stem-format'].value = '1';
        elements['hms-stem-quality'].value = 'fast';

        const fetchCalls = [];
        let domReadyCb = null;
        const context = {{
          console,
          setTimeout(fn) {{ fn(); }},
          clearInterval() {{}},
          setInterval() {{ return 1; }},
          encodeURIComponent,
          fetch: async (url, opts) => {{
            fetchCalls.push({{ url, method: opts && opts.method, body: opts && opts.body }});
            if (url.includes('/api/stem/wavs')) return {{ ok: true, json: async () => ({{ status: 'ok', files: [] }}) }};
            if (url.includes('/api/active-song-dir')) return {{ ok: true, json: async () => ({{ status: 'ok', active_song_dir: '' }}) }};
            return {{ ok: true, json: async () => ({{ ok: true, status: 'ok', passes: [{{}}] }}) }};
          }},
          document: {{
            getElementById(id) {{ return elements[id] || null; }},
            createElement(tag) {{ return makeEl('', tag); }}
          }},
          window: {{
            location: {{ origin: 'file://' }},
            addEventListener(ev, fn) {{ if (ev === 'DOMContentLoaded') domReadyCb = fn; }},
            refreshStemConsole: async () => {{}}
          }}
        }};
        context.globalThis = context;
        vm.createContext(context);
        vm.runInContext({json.dumps(script)}, context);
        domReadyCb();
        context.window.hmsSyncActiveSongDirFromConsole('C:\\\\Songs\\\\AlbumTrack_Stems');
        Promise.resolve().then(() => {{
          console.log(JSON.stringify({{
            activeDir: context.window.__HMS_ACTIVE_SONG_DIR__,
            tab1Val: elements['input-source-dir'].value,
            tab2Val: elements['hms-stem-destination'].value,
            fetchUrls: fetchCalls.map(c => c.url)
          }}));
        }});
        """
        proc = subprocess.run(["node", "-e", node_harness], capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout.splitlines()[-1])
        self.assertEqual(out["activeDir"], r"C:\Songs\AlbumTrack_Stems")
        self.assertEqual(out["tab1Val"], r"C:\Songs\AlbumTrack_Stems")
        self.assertEqual(out["tab2Val"], r"C:\Songs\AlbumTrack_Stems")
        self.assertTrue(any("/api/active-song-dir" in u for u in out["fetchUrls"]), out["fetchUrls"])


class EpBatchMasteringTests(unittest.TestCase):
    def test_ep_batch_rest_end_to_end_lufs_matching_and_exports(self) -> None:
        srv, _ = api_bridge.start_local_hms_api_server(host="127.0.0.1", port=0, log_callback=lambda _: None)
        self.assertIsNotNone(srv)
        assert srv is not None
        try:
            port = srv.server_address[1]
            base = f"http://127.0.0.1:{port}"
            sr = 44100
            t = np.linspace(0.0, 1.5, int(sr * 1.5), endpoint=False, dtype=np.float64)
            quiet = np.vstack([0.08 * np.sin(2.0 * np.pi * 440.0 * t)] * 2).astype(np.float32)
            loud = np.vstack([0.42 * np.sin(2.0 * np.pi * 330.0 * t)] * 2).astype(np.float32)

            with tempfile.TemporaryDirectory(prefix="hms_t4b_rest_") as tmp:
                root = Path(tmp)
                in_dir = root / "ep_in"
                out_dir = root / "ep_out"
                t1 = batch_master.export_audio_atomic(in_dir / "Track01.wav", quiet, sr, fmt="wav")
                t2 = batch_master.export_audio_atomic(in_dir / "Track02.wav", loud, sr, fmt="wav")

                scan = requests.post(f"{base}/api/batch/scan", json={"folder_path": str(in_dir)}, timeout=5)
                self.assertEqual(scan.status_code, 200)
                self.assertEqual(len(scan.json()["tracks"]), 2)

                started = requests.post(
                    f"{base}/api/batch/start",
                    json={
                        "items": [str(t1), str(t2)],
                        "output_root": str(out_dir),
                        "target_lufs": -14.0,
                        "ceiling_dbtp": -1.0,
                        "export_formats": ["wav", "flac", "mp3"],
                        "mode": "master_match",
                    },
                    timeout=5,
                )
                self.assertEqual(started.status_code, 200)
                self.assertEqual(started.json()["status"], "ok")

                deadline = time.monotonic() + 30.0
                st = {}
                while time.monotonic() < deadline:
                    st = requests.get(f"{base}/api/batch/status", timeout=5).json()
                    if not st.get("running"):
                        break
                    time.sleep(0.1)

                self.assertFalse(st.get("running"))
                self.assertEqual(st["summary"]["completed_tracks"], 2)
                self.assertLessEqual(st["summary"]["lufs_spread_lu"], 0.6)
                self.assertTrue(Path(st["manifest_path"]).is_file())
                for tr in st["results"]:
                    self.assertEqual(tr["status"], "ok")
                    for fmt in ("wav", "flac", "mp3"):
                        self.assertTrue(Path(tr["exports"][fmt]).is_file())
        finally:
            srv.shutdown()
            srv.server_close()


class OfflineFallbackProviderTests(unittest.TestCase):
    def test_local_offline_provider_and_auto_fallback_via_rest_status(self) -> None:
        srv, _ = api_bridge.start_local_hms_api_server(host="127.0.0.1", port=0, log_callback=lambda _: None)
        self.assertIsNotNone(srv)
        assert srv is not None
        try:
            port = srv.server_address[1]
            prov_res = requests.get(f"http://127.0.0.1:{port}/api/stem/providers", timeout=5)
            self.assertEqual(prov_res.status_code, 200)
            providers = prov_res.json()["providers"]
            self.assertIn("mvsep_cloud", providers)
            self.assertIn("local_offline", providers)
            self.assertIn("auto_fallback", providers)
        finally:
            srv.shutdown()
            srv.server_close()

        class _MockLocalSep:
            def __init__(self, output_dir: str, output_format: str, model_file_dir: str) -> None:
                self.output_dir = Path(output_dir)

            def load_model(self, model_filename: str) -> None:
                self.model = model_filename

            def separate(self, audio_path: str):
                p1 = self.output_dir / "track_(Vocals).wav"
                p2 = self.output_dir / "track_(Drums).wav"
                stem_engine.atomic_write_bytes(p1, b"RIFFvox")
                stem_engine.atomic_write_bytes(p2, b"RIFFdrums")
                return [str(p1), str(p2)]

        with tempfile.TemporaryDirectory(prefix="hms_t4c_local_") as tmp:
            root = Path(tmp)
            src = root / "mix.wav"
            stem_engine.atomic_write_bytes(src, b"RIFFmix")

            local = stem_engine.LocalAudioSeparatorProvider(
                model_dir=root / "models",
                separator_factory=lambda **kw: _MockLocalSep(**kw),
            )
            runner = stem_engine.SequentialMVSepQueueRunner(provider=local)
            out_dir = root / "mix_Stems"
            start = runner.start_selected_stems(
                api_token="",
                song_file_path=str(src),
                selected_stems=["Vocals"],
                auto_clean=False,
                target_dir=str(out_dir),
                engine_mode="local_offline",
            )
            self.assertEqual(start["status"], "ok")
            deadline = time.monotonic() + 10.0
            while runner.get_status()["running"] and time.monotonic() < deadline:
                time.sleep(0.05)
            st = runner.get_status()
            self.assertFalse(st["running"])
            self.assertEqual(st["error"], "")
            wavs = stem_engine.list_destination_wavs(out_dir)
            self.assertEqual([w["role"] for w in wavs], ["vocals"])


class CanonicalServerAndPackagingTests(unittest.TestCase):
    def test_canonical_server_serves_ui_and_byte_range_wav_streaming(self) -> None:
        srv, _ = api_bridge.start_local_hms_api_server(host="127.0.0.1", port=0, log_callback=lambda _: None)
        self.assertIsNotNone(srv)
        assert srv is not None
        try:
            port = srv.server_address[1]
            base = f"http://127.0.0.1:{port}"
            ui = requests.get(f"{base}/", timeout=5)
            self.assertEqual(ui.status_code, 200)
            self.assertIn("HMS_UNIFIED_STEM_CONSOLE_V1_START", ui.text)
            self.assertIn("HMS_EP_BATCH_PANEL_V1_START", ui.text)

            with tempfile.TemporaryDirectory(prefix="hms_t4d_stream_") as tmp:
                wav = Path(tmp) / "Song_EP_MASTER.wav"
                stem_engine.atomic_write_bytes(wav, b"RIFF0123456789WAVE")

                listed = requests.get(f"{base}/api/list_song_wavs", params={"song_dir": tmp}, timeout=5)
                self.assertEqual(listed.status_code, 200)
                self.assertEqual(listed.json()["count"], 1)
                self.assertEqual(listed.json()["tracks"][0]["category"], "1_MASTER")

                partial = requests.get(
                    f"{base}/api/stream_wav",
                    params={"path": str(wav)},
                    headers={"Range": "bytes=4-9"},
                    timeout=5,
                )
                self.assertEqual(partial.status_code, 206)
                self.assertEqual(partial.content, b"012345")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_packaging_scripts_include_track4_modules_and_markers(self) -> None:
        root = Path(__file__).resolve().parent
        rebuild_text = (root / "fix_v1_4_html_and_rebuild.py").read_text(encoding="utf-8")
        installer_text = (root / "build_v1_4_windows_installer.py").read_text(encoding="utf-8")
        targets = [rebuild_text, installer_text]
        spec_path = root / "HMS_Studio_Suite.spec"
        if spec_path.is_file():
            targets.append(spec_path.read_text(encoding="utf-8"))
        for text in targets:
            self.assertIn("hms_batch_master.py", text)
            self.assertIn("hms_stem_engine.py", text)
        for text in (rebuild_text, installer_text):
            self.assertIn("HMS_UNIFIED_STEM_CONSOLE_V1_START", text)
            self.assertIn("HMS_EP_BATCH_PANEL_V1_START", text)


class TelemetryRuntimeHtmlPathRegressionTests(unittest.TestCase):
    """Regression tests for BUG-v160-001 (Program Files read-only telemetry HTML write)."""

    def test_telemetry_wrapper_writes_to_writable_runtime_ui_never_readonly_install_dir(self) -> None:
        canonical_html = Path(__file__).resolve().parent / "337_west_hms_unified_studio_web_daw_v1.4.html"
        self.assertTrue(canonical_html.is_file(), f"Missing canonical HTML: {canonical_html}")

        with tempfile.TemporaryDirectory(prefix="hms_bug_v160_001_") as tmp:
            root = Path(tmp)
            readonly_install_dir = root / "ProgramFiles_Internal"
            readonly_install_dir.mkdir(parents=True, exist_ok=True)
            installed_html = readonly_install_dir / canonical_html.name
            shutil.copy2(canonical_html, installed_html)

            writable_appdata = root / "LocalAppData"
            writable_appdata.mkdir(parents=True, exist_ok=True)

            class _MockBridge:
                pass

            mock_ns: Dict[str, Any] = {
                "HMSWebDawBridge": _MockBridge,
                "HMS_REPO_DIR": str(readonly_install_dir),
                "resolve_v1_4_ui_html": lambda override_path=None: str(installed_html),
            }
            self.assertTrue(wav_telemetry.attach_telemetry_to_launcher(mock_ns))

            readonly_prefix = str(readonly_install_dir.resolve()).lower()
            real_open = open
            real_path_open = Path.open

            def _is_under_readonly(path_obj: Any) -> bool:
                try:
                    resolved = str(Path(os.fspath(path_obj)).resolve()).lower()
                    return resolved == readonly_prefix or resolved.startswith(readonly_prefix + os.sep)
                except Exception:
                    return False

            def _guarded_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any):
                if any(flag in str(mode) for flag in ("w", "a", "x", "+")) and _is_under_readonly(file):
                    raise PermissionError(13, "Permission denied", str(file))
                return real_open(file, mode, *args, **kwargs)

            def _guarded_path_open(self_path: Path, mode: str = "r", *args: Any, **kwargs: Any):
                if any(flag in str(mode) for flag in ("w", "a", "x", "+")) and _is_under_readonly(self_path):
                    raise PermissionError(13, "Permission denied", str(self_path))
                return real_path_open(self_path, mode, *args, **kwargs)

            with (
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(writable_appdata)}, clear=False),
                mock.patch("builtins.open", side_effect=_guarded_open),
                mock.patch.object(Path, "open", new=_guarded_path_open),
            ):
                resolved_path = Path(mock_ns["resolve_v1_4_ui_html"]())

            expected_runtime_dir = (writable_appdata / "HMS Studio Suite" / "runtime_ui").resolve()
            self.assertEqual(resolved_path.parent.resolve(), expected_runtime_dir)
            self.assertEqual(resolved_path.name, wav_telemetry.TELEMETRY_RUNTIME_HTML_NAME)
            self.assertNotEqual(resolved_path.resolve(), installed_html.resolve())
            self.assertTrue(resolved_path.is_file())
            self.assertGreater(resolved_path.stat().st_size, 0)
            self.assertFalse((readonly_install_dir / wav_telemetry.TELEMETRY_RUNTIME_HTML_NAME).exists())
            self.assertEqual(list(expected_runtime_dir.glob("*.tmp")), [])

            rendered = resolved_path.read_text(encoding="utf-8")
            self.assertIn("HMS_MODULAR_TELEMETRY_TAB_V1_4", rendered)
            for guard in (
                "HMS_DOM_ORDER_GUARD_V1_4_2",
                "HMS_EXCLUDE_TELEMETRY_CANVAS_GUARD",
                "HMS_CLEAN_TELEMETRY_GRAPH_RENDERER_V1_4_1",
                "HMS_NATIVE_JSON_PICKER_PATCH",
            ):
                self.assertIn(guard, rendered, f"Missing protected HTML guard: {guard}")

    def test_telemetry_wrapper_falls_back_to_tempdir_when_localappdata_unwritable(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hms_bug_v160_001_fallback_") as tmp:
            root = Path(tmp)
            source_dir = root / "readonly_install"
            source_dir.mkdir(parents=True, exist_ok=True)
            source_html = source_dir / "337_west_hms_unified_studio_web_daw_v1.4.html"
            source_html.write_text("<html><body><div>HMS UI</div></body></html>", encoding="utf-8")

            # A regular file as LOCALAPPDATA forces mkdir() to fail and trigger tempdir fallback
            unwritable_localappdata = root / "blocked_localappdata_file"
            unwritable_localappdata.write_text("not-a-directory", encoding="utf-8")

            class _MockBridge:
                pass

            mock_ns: Dict[str, Any] = {
                "HMSWebDawBridge": _MockBridge,
                "HMS_REPO_DIR": str(source_dir),
                "resolve_v1_4_ui_html": lambda override_path=None: str(source_html),
            }
            self.assertTrue(wav_telemetry.attach_telemetry_to_launcher(mock_ns))

            with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(unwritable_localappdata)}, clear=False):
                resolved_path = Path(mock_ns["resolve_v1_4_ui_html"]())

            expected_temp_dir = (Path(tempfile.gettempdir()) / "HMS Studio Suite" / "runtime_ui").resolve()
            self.assertEqual(resolved_path.parent.resolve(), expected_temp_dir)
            self.assertEqual(resolved_path.name, wav_telemetry.TELEMETRY_RUNTIME_HTML_NAME)
            self.assertTrue(resolved_path.is_file() and resolved_path.stat().st_size > 0)
            self.assertIn("HMS_MODULAR_TELEMETRY_TAB_V1_4", resolved_path.read_text(encoding="utf-8"))
            self.assertFalse((source_dir / wav_telemetry.TELEMETRY_RUNTIME_HTML_NAME).exists())

    def test_runtime_paths_exposes_writable_runtime_ui_dir(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hms_runtime_ui_dir_") as tmp:
            paths = runtime_paths.resolve_hms_runtime_paths(
                app_name="HMS Studio Suite Test",
                local_appdata_override=tmp,
            )
            self.assertIsNotNone(paths)
            assert paths is not None
            self.assertIn("runtime_ui_dir", paths)
            self.assertTrue(os.path.isdir(paths["runtime_ui_dir"]))
            expected = Path(tmp) / "HMS Studio Suite Test" / "runtime_ui"
            self.assertEqual(Path(paths["runtime_ui_dir"]).resolve(), expected.resolve())


def run_selftest() -> bool:
    """Run all Track 4 Phase 4A unit tests via unittest runner."""
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return result.wasSuccessful()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Track 4 Phase 4A consolidation test suite")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    args, unknown = parser.parse_known_args()
    if args.selftest:
        sys.exit(0 if run_selftest() else 1)
    unittest.main(argv=[sys.argv[0], *unknown])
