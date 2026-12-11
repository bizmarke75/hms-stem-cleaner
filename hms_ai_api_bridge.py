"""Local HMS REST API (:8765) and AI Mix Advisor bridge.

Provides a single unified HTTP request handler wired to the shared
``HMSWebDawBridge`` singleton so desktop PyWebView and browser REST clients
share identical ``active_song_dir`` and separation queue state.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import requests

logger = logging.getLogger(__name__)

CONFIG_FILE_PATH = Path.home() / ".mvsep_hms_config.json"
# HMS_BRIDGE_FROZEN_SAFE
HMS_REPO_DIR = (
    getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)

GEMINI_MODEL_CANDIDATES = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]

_CONFIG_LOCK = threading.Lock()
_DSP_RENDER_LOCK = threading.Lock()
_SHARED_WEB_DAW_BRIDGE = None

if HMS_REPO_DIR not in sys.path and os.path.isdir(HMS_REPO_DIR):
    sys.path.insert(0, HMS_REPO_DIR)


def _atomic_write_json(target_path: Path, payload: Dict[str, Any]) -> None:
    """Atomically write a JSON dictionary with flush, fsync, non-zero check, and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, indent=2).encode("utf-8")
    if not raw:
        raise ValueError(f"Refusing to write 0 bytes to {target_path}")
    tmp_path = target_path.with_name(f"{target_path.name}.{os.getpid()}.tmp")
    try:
        with tmp_path.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise IOError(f"Atomic JSON write failed (0 bytes): {tmp_path}")
        os.replace(tmp_path, target_path)
    except Exception:
        logger.exception("Failed atomic JSON write to %s", target_path)
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def load_ai_credentials(
    config_path: Path | str = CONFIG_FILE_PATH,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, str]:
    """Load saved MVSep, Gemini, and OpenAI credentials with environment fallbacks."""
    cfg_file = Path(config_path)
    creds = {
        "mvsep_api_token": os.environ.get("MVSEP_API_TOKEN", "").strip(),
        "gemini_api_key": os.environ.get("GEMINI_API_KEY", "").strip(),
        "openai_api_key": os.environ.get("OPENAI_API_KEY", "").strip(),
        "mix_mode_label": "Auto-Detect (Acoustic / Dynamic Rock vs. Heavy Metal)",
    }
    try:
        with _CONFIG_LOCK:
            if cfg_file.is_file() and cfg_file.stat().st_size > 0:
                with cfg_file.open("r", encoding="utf-8") as f:
                    stored = json.load(f)
                if isinstance(stored, dict):
                    for key in creds:
                        val = str(stored.get(key, "")).strip()
                        if val:
                            creds[key] = val
                    if not creds["mvsep_api_token"]:
                        alt_tok = str(stored.get("mvsep_token", "")).strip()
                        if alt_tok:
                            creds["mvsep_api_token"] = alt_tok
                    log_callback(f"[INFO] Loaded AI credentials from: {cfg_file}")
    except Exception as exc:
        logger.exception("Failed reading AI credentials config at %s", cfg_file)
        log_callback(f"[ERROR] Failed reading AI credentials config: {exc}")
    return creds


def save_ai_credentials(
    updates_dict: Dict[str, Any],
    config_path: Path | str = CONFIG_FILE_PATH,
    log_callback: Callable[[str], None] = print,
) -> bool:
    """Atomically merge and persist API credentials to ``config_path``."""
    cfg_file = Path(config_path)
    log_callback("[RUN] Saving AI API credentials to disk...")
    try:
        with _CONFIG_LOCK:
            existing: Dict[str, Any] = {}
            if cfg_file.is_file() and cfg_file.stat().st_size > 0:
                with cfg_file.open("r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    existing = loaded

            for k, v in (updates_dict or {}).items():
                if v is not None and str(v).strip():
                    existing[k] = str(v).strip()

            _atomic_write_json(cfg_file, existing)

        log_callback(f"[SUCCESS] AI API credentials saved -> {cfg_file}")
        return True
    except Exception as exc:
        logger.exception("Failed saving AI credentials to %s", cfg_file)
        log_callback(f"[ERROR] Failed saving AI API credentials: {exc}")
        return False


def _query_gemini_with_model_fallback(
    prompt_text: str,
    api_key: str,
    log_callback: Callable[[str], None] = print,
) -> Tuple[str, str]:
    """Query Google AI Studio Gemini models sequentially with automatic model fallback."""
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }
    body = {
        "contents": [{"parts": [{"text": prompt_text}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    last_error = "No Gemini model candidates succeeded."
    for model_name in GEMINI_MODEL_CANDIDATES:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        try:
            resp = requests.post(url, headers=headers, json=body, timeout=30)
            if resp.status_code in (403, 404):
                last_error = f"{model_name} HTTP {resp.status_code}"
                continue
            resp.raise_for_status()
            raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            return raw_text, model_name
        except requests.RequestException as ex:
            last_error = f"{model_name} error: {ex}"
    raise RuntimeError(last_error)


def generate_ai_mix_and_suno_report(
    song_name: str,
    telemetry: Dict[str, Any],
    mix_style: str = "auto",
    api_key: str = "",
    provider: str = "gemini",
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Generate AI mix review notes and Suno v6 tags from DSP telemetry."""
    log_callback("=" * 65)
    log_callback(f"[RUN] Requesting AI Mix & Suno Advisor ({provider.upper()}) for '{song_name}'...")
    clean_key = (api_key or "").strip()
    if not clean_key:
        creds = load_ai_credentials(log_callback=lambda _: None)
        clean_key = creds.get("gemini_api_key" if provider.lower() == "gemini" else "openai_api_key", "")
    if not clean_key:
        log_callback("[INFO] no LLM API key configured; skipping cloud AI mix report.")
        return {"status": "skipped", "model_used": "none", "mix_notes": "", "suno_tags": ""}

    prompt_text = (
        f"You are a mastering engineer and Suno AI v6 prompt architect.\n"
        f"Track Title: {song_name}\n"
        f"Detected/Selected Mix Style: {mix_style}\n"
        f"HMS DSP Telemetry JSON: {json.dumps(telemetry, default=str)}\n\n"
        'Return strictly valid JSON with two keys: "mix_notes" (3 concise bullet points) '
        'and "suno_tags" (comma-separated Suno v6 tags under 250 chars).'
    )
    try:
        if provider.lower() == "gemini":
            raw_text, used_model = _query_gemini_with_model_fallback(prompt_text, clean_key, log_callback)
        else:
            used_model = "gpt-4o-mini"
            resp = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {clean_key}", "Content-Type": "application/json"},
                json={
                    "model": used_model,
                    "response_format": {"type": "json_object"},
                    "messages": [{"role": "user", "content": prompt_text}],
                },
                timeout=30,
            )
            resp.raise_for_status()
            raw_text = resp.json()["choices"][0]["message"]["content"].strip()

        parsed = json.loads(raw_text)
        result = {
            "status": "ok",
            "model_used": used_model,
            "mix_notes": parsed.get("mix_notes", ""),
            "suno_tags": parsed.get("suno_tags", ""),
        }
        log_callback(f"[SUCCESS] AI Mix & Suno Report generated via '{used_model}'")
        return result
    except Exception as ex:
        logger.exception("AI Mix Advisor request failed")
        log_callback(f"[ERROR] AI Mix Advisor request failed (non-fatal): {ex}")
        return {"status": "error", "model_used": "none", "mix_notes": str(ex), "suno_tags": ""}


def verify_live_api_connections(
    mvsep_token: Optional[str] = None,
    gemini_key: Optional[str] = None,
    log_callback: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Verify MVSep token format and perform a live Gemini API handshake."""
    log_callback("[RUN] Verifying live MVSep & Gemini API connections from DAW backend...")
    try:
        creds = load_ai_credentials(log_callback=lambda _: None)
        mv_val = str(
            mvsep_token if mvsep_token is not None else (creds.get("mvsep_api_token") or creds.get("mvsep_token") or "")
        ).strip()
        gm_val = str(gemini_key if gemini_key is not None else creds.get("gemini_api_key", "")).strip()

        mv_ok = len(mv_val) >= 12 and "PASTE" not in mv_val.upper()
        mv_detail = (
            f"Loaded ({mv_val[:4]}...{mv_val[-4:]}, {len(mv_val)} chars)"
            if mv_ok
            else ("Missing MVSep token" if not mv_val else f"Suspicious token length ({len(mv_val)} chars)")
        )

        gm_ok = False
        gm_model = ""
        gm_detail = ""
        if not gm_val or "YourActualKey" in gm_val or "PASTE_" in gm_val:
            gm_detail = "Missing or placeholder Gemini key in ~/.mvsep_hms_config.json"
        else:
            payload = {"contents": [{"parts": [{"text": "Reply OK"}]}]}
            headers = {"x-goog-api-key": gm_val, "Content-Type": "application/json"}
            last_err = "No model responded"
            for model in GEMINI_MODEL_CANDIDATES:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                try:
                    resp = requests.post(url, headers=headers, json=payload, timeout=15)
                    if resp.status_code == 200:
                        gm_ok = True
                        gm_model = model
                        reply_txt = (
                            resp.json()
                            .get("candidates", [{}])[0]
                            .get("content", {})
                            .get("parts", [{}])[0]
                            .get("text", "OK")
                            .strip()
                        )
                        gm_detail = f"Connected ({model}: {reply_txt[:30]})"
                        break
                    try:
                        err_json = resp.json().get("error", {})
                        msg = err_json.get("message", resp.text[:160])
                        reason = ""
                        for d in err_json.get("details", []):
                            if isinstance(d, dict) and d.get("reason"):
                                reason = f" [{d['reason']}]"
                                break
                        last_err = f"HTTP {resp.status_code}{reason}: {msg}"
                    except Exception:
                        last_err = f"HTTP {resp.status_code}: {resp.text[:160]}"
                    if resp.status_code == 401:
                        break
                except Exception as req_ex:
                    last_err = str(req_ex)

            if not gm_ok:
                gm_detail = last_err

        status = "ok" if (gm_ok and mv_ok) else ("partial" if (gm_ok or mv_ok) else "error")
        result = {
            "status": status,
            "gemini_ok": gm_ok,
            "gemini_model": gm_model,
            "gemini_detail": gm_detail,
            "mvsep_ok": mv_ok,
            "mvsep_detail": mv_detail,
        }
        log_callback(f"[{'SUCCESS' if gm_ok else 'ERROR'}] Gemini Live Check -> {gm_detail}")
        log_callback(f"[{'SUCCESS' if mv_ok else 'INFO'}] MVSep Token Check -> {mv_detail}")
        return result
    except Exception as ex:
        logger.exception("verify_live_api_connections failed")
        return {
            "status": "error",
            "gemini_ok": False,
            "gemini_model": "",
            "gemini_detail": str(ex),
            "mvsep_ok": False,
            "mvsep_detail": str(ex),
        }


def _get_shared_web_daw_bridge():
    """Return the single canonical ``HMSWebDawBridge`` instance shared with PyWebView."""
    global _SHARED_WEB_DAW_BRIDGE
    import hms_web_daw_launcher as launcher
    if hasattr(launcher, "get_shared_bridge"):
        _SHARED_WEB_DAW_BRIDGE = launcher.get_shared_bridge()
    elif _SHARED_WEB_DAW_BRIDGE is None:
        _SHARED_WEB_DAW_BRIDGE = launcher.HMSWebDawBridge()
    return _SHARED_WEB_DAW_BRIDGE


class _HMSRequestHandler(BaseHTTPRequestHandler):
    """Unified local REST API handler for HMS Studio Suite (:8765)."""

    log_callback: Callable[[str], None] = print

    def _send_json(self, status_code: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, indent=2, default=str).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> Dict[str, Any]:
        try:
            content_len = int(self.headers.get("Content-Length", 0))
            if content_len <= 0:
                return {}
            raw = self.rfile.read(content_len).decode("utf-8")
            parsed = json.loads(raw) if raw else {}
            return parsed if isinstance(parsed, dict) else {}
        except Exception as exc:
            logger.warning("Malformed JSON request body on %s: %s", self.path, exc)
            return {}

    def log_message(self, format_str: str, *args: Any) -> None:
        cb = type(self).log_callback
        cb(f"[HMS-API] {self.address_string()} - {format_str % args}")

    def do_OPTIONS(self) -> None:
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        clean_path = parsed.path
        query = parse_qs(parsed.query)

        if clean_path == "/health":
            self._send_json(200, {
                "status": "online",
                "service": "HMS Stem Cleaner API",
                "dsp_busy": _DSP_RENDER_LOCK.locked(),
            })
            return

        if clean_path == "/api/credentials":
            creds = load_ai_credentials(log_callback=lambda _: None)
            self._send_json(200, {
                "status": "ok",
                "mvsep_api_token": creds.get("mvsep_api_token", ""),
                "gemini_api_key": creds.get("gemini_api_key", ""),
                "openai_api_key": creds.get("openai_api_key", ""),
            })
            return

        if clean_path == "/api/verify_keys":
            self._send_json(200, verify_live_api_connections())
            return

        b = _get_shared_web_daw_bridge()

        if clean_path == "/api/status":
            self._send_json(200, b.get_status())
            return
        if clean_path == "/api/active-song-dir":
            self._send_json(200, b.get_active_song_dir())
            return
        if clean_path == "/api/stem/status":
            self._send_json(200, b.get_unified_stem_status())
            return
        if clean_path == "/api/stem/providers":
            self._send_json(200, b.get_stem_providers())
            return
        if clean_path == "/api/stem/wavs":
            folder = (query.get("folder") or [""])[0]
            self._send_json(200, b.list_destination_wavs(folder))
            return
        if clean_path == "/api/batch/status":
            self._send_json(200, b.get_ep_batch_status())
            return
        if clean_path == "/api/mvsep/status":
            self._send_json(200, b.get_mvsep_job_status())
            return
        if clean_path == "/api/mvsep/multipass/status":
            self._send_json(200, b.get_mvsep_multipass_status())
            return
        if clean_path == "/api/mvsep/multipass/recipe":
            self._send_json(200, b.get_mvsep_multipass_recipe())
            return

        self._send_json(404, {"status": "error", "error": f"Unknown GET route: {clean_path}"})

    def do_POST(self) -> None:
        clean_path = urlparse(self.path).path
        low_path = clean_path.lower()
        req = self._read_json_body()

        if clean_path == "/api/credentials":
            try:
                updates: Dict[str, str] = {}
                mv_val = req.get("mvsep_api_token") or req.get("mvsep_token") or req.get("mvsepKey")
                gm_val = req.get("gemini_api_key") or req.get("gemini_key") or req.get("geminiKey")
                if mv_val is not None and str(mv_val).strip():
                    updates["mvsep_api_token"] = str(mv_val).strip()
                if gm_val is not None and str(gm_val).strip():
                    updates["gemini_api_key"] = str(gm_val).strip()
                ok = save_ai_credentials(updates)
                creds = load_ai_credentials(log_callback=lambda _: None)
                self._send_json(200 if ok else 500, {
                    "status": "ok" if ok else "error",
                    "mvsep_api_token": creds.get("mvsep_api_token", ""),
                    "gemini_api_key": creds.get("gemini_api_key", ""),
                })
            except Exception as ex:
                self._send_json(500, {"status": "error", "message": str(ex)})
            return

        if clean_path == "/api/verify_keys":
            self._send_json(200, verify_live_api_connections(
                mvsep_token=req.get("mvsep_api_token"),
                gemini_key=req.get("gemini_api_key"),
            ))
            return

        b = _get_shared_web_daw_bridge()

        # Shared active_song_dir synchronization
        if clean_path == "/api/active-song-dir":
            self._send_json(200, b.set_active_song_dir(req))
            return

        # Native thread-safe file/folder pickers (reusing canonical shared bridge)
        if any(k in low_path for k in ("/api/browse_song", "/api/browse_file", "/api/pick_file", "/api/mvsep/browse")):
            self._send_json(200, b.browse_song_file())
            return
        if any(k in low_path for k in ("/api/browse_folder", "/api/pick_folder")):
            self._send_json(200, b.browse_folder(req.get("title", "Select Folder")))
            return
        if clean_path == "/api/browse_json":
            self._send_json(200, b.browse_json_file(req.get("title", "Select JSON File")))
            return

        # Unified Stem Separation Console routes
        if clean_path == "/api/stem/plan":
            self._send_json(200, b.plan_free_tier_stems(req))
            return
        if clean_path == "/api/stem/split":
            self._send_json(200, b.run_unified_stem_split(req))
            return
        if clean_path == "/api/stem/cancel":
            self._send_json(200, b.cancel_stem_split())
            return
        if clean_path == "/api/stem/recover":
            self._send_json(200, b.recover_stem_hash(req))
            return
        if clean_path == "/api/stem/browse-audio":
            self._send_json(200, b.browse_audio_file())
            return
        if clean_path == "/api/stem/browse-destination":
            self._send_json(200, b.browse_destination_dir(req.get("initial_dir")))
            return
        if clean_path == "/api/stem/open-destination":
            self._send_json(200, b.open_destination_dir(req.get("folder_path")))
            return
        if clean_path == "/api/stem/read-audio":
            self._send_json(200, b.read_audio_file_data(req.get("file_path") or req.get("path") or ""))
            return
        if clean_path == "/api/stem/list-song-stems":
            self._send_json(200, b.list_song_stems(req.get("folder_path") or req.get("song_dir") or ""))
            return

        # Phase 4B: Multi-Song EP Batch Mastering routes
        if clean_path == "/api/batch/scan":
            self._send_json(200, b.scan_batch_folder(req))
            return
        if clean_path == "/api/batch/browse-files":
            self._send_json(200, b.browse_batch_files(req.get("title", "Select Audio Tracks for EP Batch")))
            return
        if clean_path == "/api/batch/start":
            self._send_json(200, b.start_ep_batch(req))
            return
        if clean_path == "/api/batch/cancel":
            self._send_json(200, b.cancel_ep_batch())
            return

        # Multi-pass & legacy MVSep routes
        if clean_path == "/api/mvsep/multipass/start":
            self._send_json(200, b.start_mvsep_multipass(req))
            return
        if clean_path == "/api/mvsep/multipass/cancel":
            self._send_json(200, b.cancel_mvsep_multipass())
            return
        if clean_path == "/api/mvsep/start":
            self._send_json(200, b.start_mvsep_separation(req))
            return
        if clean_path == "/api/mvsep/cancel":
            self._send_json(200, b.cancel_mvsep_separation())
            return
        if clean_path == "/api/mvsep/classic":
            self._send_json(200, b.launch_classic_mvsep_gui())
            return

        # DSP cleanup & actions
        if clean_path in ("/api/run_action", "/api/clean"):
            with _DSP_RENDER_LOCK:
                self._send_json(200, b.run_clean(req))
            return

        self._send_json(404, {"status": "error", "error": f"Unknown POST route: {clean_path}"})


def start_local_hms_api_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    log_callback: Callable[[str], None] = print,
) -> Tuple[Optional[ThreadingHTTPServer], Optional[threading.Thread]]:
    """Start the local threaded HMS REST API server on ``host:port``."""
    log_callback(f"[RUN] Starting Local HMS REST API Server on http://{host}:{port} ...")
    try:
        _HMSRequestHandler.log_callback = staticmethod(log_callback)
        server = ThreadingHTTPServer((host, port), _HMSRequestHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        actual_port = server.server_address[1]
        log_callback(f"[SUCCESS] HMS REST API listening at http://{host}:{actual_port}/api/clean")
        return server, thread
    except Exception:
        logger.exception("Failed starting Local HMS REST API Server on %s:%s", host, port)
        log_callback("[ERROR] Failed starting Local HMS REST API Server:")
        log_callback(traceback.format_exc())
        return None, None


def run_selftest() -> bool:
    """Run isolated self-tests for credentials I/O, shared bridge sync, and REST endpoints."""
    print("[RUN] hms_ai_api_bridge self-test")
    srv: Optional[ThreadingHTTPServer] = None
    try:
        import hms_web_daw_launcher as launcher

        with tempfile.TemporaryDirectory(prefix="hms_api_bridge_test_") as tmp:
            tmp_path = Path(tmp)
            cfg = tmp_path / "creds.json"
            assert save_ai_credentials({"mvsep_api_token": "tok_abc123456789", "gemini_api_key": "gem_xyz"}, config_path=cfg, log_callback=lambda _: None)
            loaded = load_ai_credentials(config_path=cfg, log_callback=lambda _: None)
            assert loaded["mvsep_api_token"] == "tok_abc123456789"
            assert loaded["gemini_api_key"] == "gem_xyz"
            assert not list(tmp_path.glob("*.tmp"))

            # Verify singleton bridge sharing
            assert _get_shared_web_daw_bridge() is launcher.get_shared_bridge()

            # Ephemeral-port HTTP verification
            srv, _ = start_local_hms_api_server(host="127.0.0.1", port=0, log_callback=lambda _: None)
            assert srv is not None, "Failed starting ephemeral test server"
            port = srv.server_address[1]
            base = f"http://127.0.0.1:{port}"

            r_health = requests.get(f"{base}/health", timeout=5)
            assert r_health.status_code == 200 and r_health.json().get("status") == "online"

            # Sync active_song_dir via REST and confirm launcher bridge sees it immediately
            stem_dir = tmp_path / "Track_Stems"
            stem_dir.mkdir()
            wav_file = stem_dir / "track_vocals.wav"
            wav_file.write_bytes(b"RIFFmockwav")

            r_set = requests.post(f"{base}/api/active-song-dir", json={"path": str(stem_dir)}, timeout=5)
            assert r_set.status_code == 200 and r_set.json().get("active_song_dir") == os.path.normpath(str(stem_dir))
            assert launcher.get_shared_bridge().get_active_song_dir()["active_song_dir"] == os.path.normpath(str(stem_dir))

            r_get = requests.get(f"{base}/api/active-song-dir", timeout=5)
            assert r_get.status_code == 200 and r_get.json().get("active_song_dir") == os.path.normpath(str(stem_dir))

            r_wavs = requests.get(f"{base}/api/stem/wavs", params={"folder": str(stem_dir)}, timeout=5)
            assert r_wavs.status_code == 200 and len(r_wavs.json().get("files", [])) == 1

            r_plan = requests.post(
                f"{base}/api/stem/plan",
                json={"selected_stems": ["Vocals", "Drums", "Bass"], "quality_mode": "fast", "output_format": 1},
                timeout=5,
            )
            assert r_plan.status_code == 200 and r_plan.json().get("ok") is True

            r_read = requests.post(f"{base}/api/stem/read-audio", json={"file_path": str(wav_file)}, timeout=5)
            assert r_read.status_code == 200 and r_read.json().get("status") == "ok" and r_read.json().get("data")

            r_batch_st = requests.get(f"{base}/api/batch/status", timeout=5)
            assert r_batch_st.status_code == 200 and r_batch_st.json().get("status") == "ok"

            r_batch_scan = requests.post(f"{base}/api/batch/scan", json={"folder_path": str(stem_dir)}, timeout=5)
            assert r_batch_scan.status_code == 200 and len(r_batch_scan.json().get("tracks", [])) == 1

            r_prov = requests.get(f"{base}/api/stem/providers", timeout=5)
            assert r_prov.status_code == 200 and "local_offline" in r_prov.json().get("providers", {})

            r_404 = requests.get(f"{base}/api/does-not-exist", timeout=5)
            assert r_404.status_code == 404

            launcher.get_shared_bridge().set_active_song_dir("")

        print("[SUCCESS] hms_ai_api_bridge self-test PASSED 100%.")
        return True
    except Exception:
        logger.exception("hms_ai_api_bridge self-test failed")
        return False
    finally:
        if srv is not None:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HMS Local REST API & AI Bridge")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    args = parser.parse_args()
    if args.selftest:
        sys.exit(0 if run_selftest() else 1)

    print("=== Running Isolated Verification for hms_ai_api_bridge.py ===")
    sys.exit(0 if run_selftest() else 1)
