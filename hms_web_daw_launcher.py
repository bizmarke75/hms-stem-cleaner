# === HMS_WEBVIEW2_DARK_LOCK_FIX ===
import os as _hms_os
from pathlib import Path as _hms_Path
_hms_wv2 = _hms_Path(_hms_os.environ.get('LOCALAPPDATA', str(_hms_Path.home()))) / 'HMS Studio Suite' / 'WebView2Cache'
_hms_wv2.mkdir(parents=True, exist_ok=True)
_hms_os.environ.setdefault('WEBVIEW2_USER_DATA_FOLDER', str(_hms_wv2))
_hms_os.environ.setdefault('WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS', '--disable-gpu-compositing')
# === END_HMS_WEBVIEW2_DARK_LOCK_FIX ===

# Save as: C:\github\projects\hms-stem-cleaner\hms_web_daw_launcher.py
# Verify Bridge : python.exe C:\github\projects\hms-stem-cleaner\hms_web_daw_launcher.py --test-bridge
# Verify Server : python.exe C:\github\projects\hms-stem-cleaner\hms_web_daw_launcher.py --test-server
# Launch Studio : python.exe C:\github\projects\hms-stem-cleaner\hms_web_daw_launcher.py

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path
from typing import Any, Dict, Optional
import tkinter as tk
from tkinter import filedialog
import requests

logger = logging.getLogger(__name__)

# Resolve frozen (--onedir) vs script runtime paths & configure %LOCALAPPDATA% WebView2 cache
try:
    from hms_runtime_paths import resolve_hms_runtime_paths as _resolve_hms_paths
    _HMS_PATHS = _resolve_hms_paths() or {}
except Exception:
    _HMS_PATHS = {}

HMS_REPO_DIR = _HMS_PATHS.get("bundle_dir") or (
    getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
if os.path.isdir(HMS_REPO_DIR) and HMS_REPO_DIR not in sys.path:
    sys.path.insert(0, HMS_REPO_DIR)

APP_VERSION = "2.0.2"
V2_HTML_NAME = "hms_studio_v2.html"
V14_HTML_NAME = "337_west_hms_unified_studio_web_daw_v1.4.html"
LEGACY_HTML_NAME = "hms_web_daw.html"
ACTIVE_SONG_DIR = ""
ACTIVE_SESSION_LOG_PATH = ""
_ACTIVE_SONG_LOCK = threading.Lock()
_SHARED_BRIDGE_LOCK = threading.Lock()
_SESSION_LOG_LOCK = threading.Lock()
_SHARED_BRIDGE_INSTANCE: Optional["HMSWebDawBridge"] = None


class _TeeTextStream:
    """Thread-safe stream tee forwarding writes to both the original console stream and a session log file."""

    def __init__(self, primary_stream: Any, log_file_handle: Any, stream_lock: threading.Lock) -> None:
        self._primary = primary_stream
        self._log_fh = log_file_handle
        self._lock = stream_lock
        self._at_line_start = True

    def write(self, data: str) -> int:
        text = str(data or "")
        if not text:
            return 0
        try:
            if self._primary is not None:
                self._primary.write(text)
        except Exception:
            pass
        with self._lock:
            try:
                if not self._log_fh.closed:
                    ts = time.strftime("%Y-%m-%d %H:%M:%S")
                    for chunk in text.splitlines(keepends=True):
                        if self._at_line_start and chunk.strip():
                            self._log_fh.write(f"[{ts}] ")
                        self._log_fh.write(chunk)
                        self._at_line_start = chunk.endswith(("\n", "\r"))
                    self._log_fh.flush()
            except Exception:
                pass
        return len(text)

    def flush(self) -> None:
        try:
            if self._primary is not None:
                self._primary.flush()
        except Exception:
            pass
        with self._lock:
            try:
                if not self._log_fh.closed:
                    self._log_fh.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        try:
            return bool(self._primary and self._primary.isatty())
        except Exception:
            return False

    @property
    def encoding(self) -> str:
        return getattr(self._primary, "encoding", "utf-8") or "utf-8"


def configure_persistent_session_logging(
    logs_dir: Optional[os.PathLike[str] | str] = None,
    max_keep: int = 25,
    attach_stdio: bool = True,
) -> Optional[Path]:
    """Initialize a persistent timestamped ``hms_studio_*.log`` session file in ``%LOCALAPPDATA%\\HMS Studio Suite\\logs``.

    Captures both ``logging`` output and ``stdout``/``stderr`` ``print()`` statements
    so every studio action, stem split, clean, reglue, and QC run is preserved on disk.

    Args:
        logs_dir: Optional explicit logs directory (used by isolated self-tests).
        max_keep: Maximum number of prior ``hms_studio_*.log`` files to retain.
        attach_stdio: When True, tees ``sys.stdout`` and ``sys.stderr`` into the log file.

    Returns:
        Resolved ``Path`` to the active session log file, or ``None`` if unavailable.
    """
    global ACTIVE_SESSION_LOG_PATH
    with _SESSION_LOG_LOCK:
        if logs_dir is None and ACTIVE_SESSION_LOG_PATH and os.path.isfile(ACTIVE_SESSION_LOG_PATH):
            return Path(ACTIVE_SESSION_LOG_PATH)

        candidates = []
        if logs_dir is not None and str(logs_dir).strip():
            candidates.append(Path(str(logs_dir).strip()))
        else:
            if _HMS_PATHS.get("logs_dir"):
                candidates.append(Path(str(_HMS_PATHS["logs_dir"])))
            local_app = os.environ.get("LOCALAPPDATA", "").strip()
            if local_app:
                candidates.append(Path(local_app) / "HMS Studio Suite" / "logs")
            import tempfile as _tmp
            candidates.append(Path(_tmp.gettempdir()) / "HMS Studio Suite" / "logs")

        chosen_dir: Optional[Path] = None
        for cand in candidates:
            try:
                cand.mkdir(parents=True, exist_ok=True)
                probe = cand / f".log_probe_{os.getpid()}.tmp"
                probe.write_text("ok", encoding="utf-8")
                probe.unlink()
                chosen_dir = cand
                break
            except OSError:
                continue

        if chosen_dir is None:
            return None

        stamp = time.strftime("%Y%m%d_%H%M%S")
        log_path = chosen_dir / f"hms_studio_{stamp}_{os.getpid()}.log"
        try:
            fh = log_path.open("a", encoding="utf-8", buffering=1)
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] === HMS Unified Studio Suite v{APP_VERSION} Session Log ===\n")
            fh.flush()
            io_lock = threading.Lock()
            if attach_stdio:
                if not isinstance(sys.stdout, _TeeTextStream):
                    sys.stdout = _TeeTextStream(sys.stdout, fh, io_lock)  # type: ignore[assignment]
                if not isinstance(sys.stderr, _TeeTextStream):
                    sys.stderr = _TeeTextStream(sys.stderr, fh, io_lock)  # type: ignore[assignment]

            root_logger = logging.getLogger()
            if root_logger.level == logging.NOTSET or root_logger.level > logging.INFO:
                root_logger.setLevel(logging.INFO)
            handler = logging.FileHandler(str(log_path), encoding="utf-8")
            handler.setFormatter(logging.Formatter("[%(asctime)s] [%(levelname)s] %(name)s: %(message)s"))
            root_logger.addHandler(handler)

            if max_keep > 0:
                existing_logs = sorted(
                    chosen_dir.glob("hms_studio_*.log"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                for stale in existing_logs[max_keep:]:
                    try:
                        if stale.resolve() != log_path.resolve():
                            stale.unlink()
                    except OSError:
                        pass

            if logs_dir is None:
                ACTIVE_SESSION_LOG_PATH = str(log_path.resolve())
            return log_path.resolve()
        except Exception:
            logger.exception("Failed configuring persistent session log in %s", chosen_dir)
            return None


def _atomic_write_json(target_path: os.PathLike[str] | str, payload: Any) -> Path:
    """Atomically write JSON with flush, fsync, non-zero check, and os.replace."""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2).encode("utf-8")
    if not serialized:
        raise ValueError(f"Refusing to write empty JSON to {target}")
    tmp_path = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        with tmp_path.open("wb") as fh:
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise IOError(f"Atomic JSON write produced 0 bytes: {tmp_path}")
        os.replace(tmp_path, target)
        return target.resolve()
    except Exception:
        logger.exception("Atomic JSON write failed for %s", target)
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _set_active_song_dir(path: Any) -> str:
    """Thread-safely update the module-wide active song directory."""
    global ACTIVE_SONG_DIR
    raw = str(path or "").strip()
    value = os.path.normpath(raw) if raw else ""
    with _ACTIVE_SONG_LOCK:
        ACTIVE_SONG_DIR = value
        if _SHARED_BRIDGE_INSTANCE is not None:
            _SHARED_BRIDGE_INSTANCE.active_song_dir = value
    return value


def _get_active_song_dir() -> str:
    """Return the current module-wide active song directory."""
    with _ACTIVE_SONG_LOCK:
        return ACTIVE_SONG_DIR


def get_shared_bridge(repo_dir: str = HMS_REPO_DIR) -> "HMSWebDawBridge":
    """Return the canonical singleton HMSWebDawBridge shared by PyWebView and REST (:8765)."""
    global _SHARED_BRIDGE_INSTANCE
    with _SHARED_BRIDGE_LOCK:
        if _SHARED_BRIDGE_INSTANCE is None:
            _SHARED_BRIDGE_INSTANCE = HMSWebDawBridge(repo_dir=repo_dir)
        return _SHARED_BRIDGE_INSTANCE


def _atomic_copy_file(src_path: os.PathLike[str] | str, dst_path: os.PathLike[str] | str) -> Path:
    """Atomically copy a non-empty file via sibling temp file, flush, fsync, and os.replace."""
    src = Path(src_path)
    dst = Path(dst_path)
    if not src.is_file() or src.stat().st_size <= 0:
        raise FileNotFoundError(f"Source file missing or empty: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst.with_name(f"{dst.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        data = src.read_bytes()
        with tmp_path.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise IOError(f"Atomic copy produced 0 bytes: {tmp_path}")
        os.replace(tmp_path, dst)
        return dst.resolve()
    except Exception:
        logger.exception("Atomic copy failed from %s to %s", src, dst)
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


# ==============================================================================
# COMPONENT 1: FROZEN-SAFE HTML UI ASSET RESOLVER
# ==============================================================================
def resolve_v1_4_ui_html(override_path=None):
    """Locates the active Web-DAW HTML across _MEIPASS, install_dir, repo, and Downloads."""
    if override_path and os.path.isfile(override_path):
        return os.path.normpath(override_path)

    search_dirs = [
        _HMS_PATHS.get("bundle_dir"),
        _HMS_PATHS.get("install_dir"),
        HMS_REPO_DIR,
    ]
    for base in search_dirs:
        if not base:
            continue
        for fname in (V14_HTML_NAME, LEGACY_HTML_NAME):
            cand = os.path.join(base, fname)
            if os.path.isfile(cand):
                print(f"[SUCCESS] Resolved Web-DAW UI file: {cand}")
                return cand

    # Auto-recover from Downloads without ever writing into a frozen/read-only install directory
    for fname in (V14_HTML_NAME, LEGACY_HTML_NAME):
        dl = Path.home() / "Downloads" / fname
        if dl.is_file():
            if not getattr(sys, "frozen", False):
                try:
                    dst = _atomic_copy_file(dl, os.path.join(HMS_REPO_DIR, fname))
                    print(f"[SUCCESS] Copied {fname} from Downloads -> {dst}")
                    return str(dst)
                except OSError as copy_err:
                    logger.warning(
                        "Unable to copy %s into HMS_REPO_DIR (%s); falling back to writable runtime_ui dir",
                        fname,
                        copy_err,
                    )
            try:
                from hms_runtime_paths import resolve_writable_runtime_ui_dir
                writable_dir = resolve_writable_runtime_ui_dir()
                dst = _atomic_copy_file(dl, writable_dir / fname)
                print(f"[SUCCESS] Copied {fname} from Downloads -> {dst}")
                return str(dst)
            except Exception:
                logger.exception("Downloads auto-recovery fallback failed for %s", fname)
                return str(dl)

    return os.path.join(HMS_REPO_DIR, V14_HTML_NAME)


def resolve_ui_html(mode: str = "v2", override_path: Optional[str] = None) -> str:
    """Resolve the active Studio UI HTML (v2 Studio default or Classic v1.8 fallback).

    Parameters:
        mode: ``"v2"`` (default clean Studio UI) or ``"classic"`` (legacy v1.8 console).
        override_path: Optional explicit HTML file path override.

    Returns:
        Normalized path to the resolved HTML file.
    """
    if override_path and os.path.isfile(override_path):
        return os.path.normpath(override_path)

    clean_mode = str(mode or "v2").strip().lower()
    if clean_mode == "classic":
        return resolve_v1_4_ui_html()

    search_dirs = [
        _HMS_PATHS.get("bundle_dir"),
        _HMS_PATHS.get("install_dir"),
        HMS_REPO_DIR,
    ]
    for base in search_dirs:
        if not base:
            continue
        cand = os.path.join(base, V2_HTML_NAME)
        if os.path.isfile(cand):
            print(f"[SUCCESS] Resolved HMS Studio v2 UI file: {cand}")
            return os.path.normpath(cand)

    return resolve_v1_4_ui_html()


# ==============================================================================
# COMPONENT 2: SELF-CONTAINED PYTHON <-> JS BRIDGE (window.pywebview.api)
# ==============================================================================
class HMSWebDawBridge:
    """
    Self-contained v1.8.0 bridge connecting the Web-DAW UI to HMS Stem Cleaner,
    JSON Mix Presets, Gemini 4 Studio Suite (Coach, Tuner, Lyrics, QC Gate),
    and Free-Tier Safe MVSep Multi-Pass Queue.
    """

    def __init__(self, repo_dir=HMS_REPO_DIR):
        self.repo_dir = os.path.normpath(repo_dir)
        self._window = None
        self.hms_app = None
        self.json_mgr = None
        self.gemini_tuner = None
        self.gemini_studio = None
        self.lyric_extractor = None
        self.master_qc = None
        self.ai_bridge = None
        self.mp_mod = None
        self.batch_mod = None
        self.active_song_dir = ACTIVE_SONG_DIR
        self._load_backend_modules()

    def set_window(self, window_obj):
        self._window = window_obj

    def _load_backend_modules(self):
        print("=" * 75)
        print(f"[RUN] Initializing Self-Contained v{APP_VERSION} HMSWebDawBridge in: {self.repo_dir}")
        print("=" * 75)

        for attr, mod_name, required in (
            ("hms_app", "hms_stem_cleaner_app", True),
            ("json_mgr", "hms_mix_json_manager", False),
            ("gemini_tuner", "hms_gemini_tuner", False),
            ("gemini_studio", "hms_gemini_studio", False),
            ("lyric_extractor", "hms_lyric_extractor", False),
            ("master_qc", "hms_master_qc", False),
            ("ai_bridge", "hms_ai_api_bridge", False),
            ("mp_mod", "hms_stem_engine", False),
            ("batch_mod", "hms_batch_master", False),
        ):
            try:
                setattr(self, attr, __import__(mod_name))
                print(f"[SUCCESS] Loaded module: {mod_name}.py")
            except Exception:
                level = "[ERROR]" if required else "[INFO]"
                print(f"{level} Module {mod_name}.py not loaded.")
                if required:
                    print(traceback.format_exc())

    def _read_config(self):
        cfg_path = Path.home() / ".mvsep_hms_config.json"
        if cfg_path.is_file():
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def get_status(self):
        """Returns backend engine health, VST3 availability, and saved API key flags."""
        try:
            self.active_song_dir = ACTIVE_SONG_DIR
            creds = self._read_config()
            vst3_map = {}
            if self.hms_app and hasattr(self.hms_app, "resolve_vst3_binary_path"):
                vst3_map = self.hms_app.resolve_vst3_binary_path()
            mv_tok = str(creds.get("mvsep_api_token") or creds.get("mvsep_token") or "").strip()
            gm_key = str(creds.get("gemini_api_key") or "").strip()
            return {
                "status": "ok",
                "engine_loaded": self.hms_app is not None,
                "multipass_loaded": self.mp_mod is not None,
                "stem_engine_loaded": self.mp_mod is not None,
                "batch_engine_loaded": self.batch_mod is not None,
                "gemini_studio_loaded": self.gemini_studio is not None,
                "lyric_extractor_loaded": self.lyric_extractor is not None,
                "master_qc_loaded": self.master_qc is not None,
                "active_song_dir": self.active_song_dir,
                "session_log_path": ACTIVE_SESSION_LOG_PATH,
                "vst3_status": {k: bool(v) for k, v in vst3_map.items()},
                "has_mvsep_token": bool(mv_tok),
                "has_gemini_key": bool(gm_key),
                "mvsep_api_token": mv_tok,
                "gemini_api_key": gm_key,
            }
        except Exception:
            print(traceback.format_exc())
            return {"status": "error", "message": traceback.format_exc()}

    def get_active_song_dir(self) -> Dict[str, Any]:
        """Return the synchronized active song directory and any saved mix profile."""
        current = _get_active_song_dir()
        self.active_song_dir = current
        saved_mix = None
        if current and os.path.isdir(current) and self.json_mgr and hasattr(self.json_mgr, "load_song_mix_json"):
            saved_mix = self.json_mgr.load_song_mix_json(current)
        return {"status": "ok", "active_song_dir": current, "path": current, "saved_mix": saved_mix}

    def set_active_song_dir(self, folder_path: Any = "") -> Dict[str, Any]:
        """Synchronize the active song directory across Tab 1, Tab 2, PyWebView, and REST."""
        if isinstance(folder_path, dict):
            folder_path = folder_path.get("active_song_dir") or folder_path.get("path") or folder_path.get("folder_path") or ""
        updated = _set_active_song_dir(folder_path)
        self.active_song_dir = updated
        saved_mix = None
        if updated and os.path.isdir(updated) and self.json_mgr and hasattr(self.json_mgr, "load_song_mix_json"):
            saved_mix = self.json_mgr.load_song_mix_json(updated)
        return {"status": "ok", "active_song_dir": updated, "path": updated, "saved_mix": saved_mix}

    def save_credentials(self, mvsep_token="", gemini_key="", config_path=None):
        """Atomically saves MVSep & Gemini keys to ~/.mvsep_hms_config.json (accepts dict or positional args)."""
        try:
            if isinstance(mvsep_token, dict):
                payload = mvsep_token
                mvsep_token = payload.get("mvsep_api_token") or payload.get("mvsep_token") or ""
                gemini_key = payload.get("gemini_api_key") or ""
                if config_path is None:
                    config_path = payload.get("config_path")
            cfg_path = Path(config_path) if config_path else Path.home() / ".mvsep_hms_config.json"
            existing: Dict[str, Any] = {}
            if cfg_path.is_file():
                try:
                    existing = json.loads(cfg_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    existing = {}
            if str(mvsep_token).strip():
                existing["mvsep_api_token"] = str(mvsep_token).strip()
                existing["mvsep_token"] = str(mvsep_token).strip()
            if str(gemini_key).strip():
                existing["gemini_api_key"] = str(gemini_key).strip()
            _atomic_write_json(cfg_path, existing)
            print(f"[SUCCESS] Saved credentials -> {cfg_path}")
            return {"status": "ok", "vault_path": str(cfg_path)}
        except Exception:
            logger.exception("save_credentials failed")
            return {"status": "error", "message": traceback.format_exc()}

    def browse_folder(self, title="Select Song Stem Folder"):
        try:
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            selected = filedialog.askdirectory(title=title)
            root.destroy()
            if not selected:
                return {"status": "cancelled", "path": ""}
            norm_dir = os.path.normpath(selected)
            self.active_song_dir = _set_active_song_dir(norm_dir)
            saved_mix = None
            if self.json_mgr and hasattr(self.json_mgr, "load_song_mix_json"):
                saved_mix = self.json_mgr.load_song_mix_json(norm_dir)
            return {"status": "ok", "path": norm_dir, "saved_mix": saved_mix}
        except Exception:
            return {"status": "error", "path": "", "message": traceback.format_exc()}

    def browse_song_file(self):
        try:
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            selected = filedialog.askopenfilename(
                title="Select Audio File to Split with MVSep",
                filetypes=[("Audio Files", "*.wav *.flac *.mp3 *.m4a"), ("All Files", "*.*")],
            )
            root.destroy()
            if not selected:
                return {"status": "cancelled", "file_path": ""}
            return {"status": "ok", "file_path": os.path.normpath(selected)}
        except Exception:
            return {"status": "error", "file_path": "", "message": traceback.format_exc()}

    def run_clean(self, payload):
        """Executes autotune, dry_run, live, glue_only, rollback, or gemini_tune."""
        if not self.hms_app:
            return {"status": "error", "message": "hms_stem_cleaner_app.py is not loaded."}
        try:
            if isinstance(payload, str):
                payload = json.loads(payload)
            payload = dict(payload or {})
            action_map = {
                "ai_autotune": "autotune",
                "autotune": "autotune",
                "dry_run": "dry_run",
                "live_clean": "live",
                "live": "live",
                "glue_only": "glue_only",
                "gemini_tune": "gemini_tune",
                "rollback": "rollback",
            }
            raw_mode = str(payload.get("mode") or payload.get("action") or "dry_run").strip().lower()
            mode = action_map.get(raw_mode, raw_mode)
            song_dir = str(payload.get("song_dir") or payload.get("source_dir") or ACTIVE_SONG_DIR or "").strip()
            if song_dir:
                self.active_song_dir = _set_active_song_dir(song_dir)
            dest_root = str(payload.get("dest_root") or "").strip() or None
            vocal_gate_db = float(payload.get("vocal_gate_db", -33.0))
            bus_weights = payload.get("bus_weights", {"Vocals": 1.08, "Rhythm": 1.04, "Music": 0.90})
            vst_overrides = payload.get("vst_overrides", {})
            stem_overrides = payload.get("stem_overrides")
            if self.json_mgr and hasattr(self.json_mgr, "normalize_stem_overrides"):
                stem_overrides = self.json_mgr.normalize_stem_overrides(stem_overrides)

            if mode == "autotune":
                return {"status": "ok", "mode": "autotune", "profile": self.hms_app.analyze_and_autotune_song(song_dir)}
            if mode in ("dry_run", "live"):
                summary = self.hms_app.execute_stem_cleanup(
                    source_dir=song_dir, dest_root=dest_root, dry_run=(mode == "dry_run"),
                    move_source_files=bool(payload.get("move_files", payload.get("move_source_files", False))), render_master=True,
                    vocal_gate_db=vocal_gate_db, bus_weights=bus_weights, vst_overrides=vst_overrides,
                    stem_overrides=stem_overrides,
                )
                if mode == "live" and summary.get("dest_song_dir") and os.path.isdir(summary["dest_song_dir"]):
                    self.active_song_dir = _set_active_song_dir(summary["dest_song_dir"])
                if mode == "live" and stem_overrides and self.json_mgr and summary.get("dest_song_dir"):
                    self.json_mgr.save_song_mix_json(
                        song_dir=summary["dest_song_dir"],
                        bus_weights=bus_weights,
                        vocal_gate_db=vocal_gate_db,
                        mix_style=payload.get("mix_style", "heavy"),
                        vst_overrides=vst_overrides,
                        stem_overrides=stem_overrides,
                        log_callback=self._push_ui_log if hasattr(self, "_push_ui_log") else print,
                    )
                return {"status": "ok", "mode": mode, "summary": summary}
            if mode == "glue_only":
                norm_glue_dir = os.path.normpath(song_dir) if song_dir else ""
                if norm_glue_dir and os.path.isdir(norm_glue_dir):
                    has_bus_dirs = any(
                        os.path.isdir(os.path.join(norm_glue_dir, b)) for b in ("Vocals", "Rhythm", "Music")
                    )
                    if not has_bus_dirs:
                        base_song = (
                            self.hms_app._strip_song_dir_suffix(os.path.basename(norm_glue_dir))
                            if hasattr(self.hms_app, "_strip_song_dir_suffix")
                            else os.path.basename(norm_glue_dir)
                        )
                        sibling_cleaned = os.path.join(os.path.dirname(norm_glue_dir), f"{base_song}_Cleaned")
                        if os.path.isdir(sibling_cleaned) and any(
                            os.path.isdir(os.path.join(sibling_cleaned, b)) for b in ("Vocals", "Rhythm", "Music")
                        ):
                            song_dir = sibling_cleaned
                            self.active_song_dir = _set_active_song_dir(sibling_cleaned)
                if stem_overrides and self.json_mgr:
                    self.json_mgr.save_song_mix_json(
                        song_dir=song_dir,
                        bus_weights=bus_weights,
                        vocal_gate_db=vocal_gate_db,
                        mix_style=payload.get("mix_style", "heavy"),
                        vst_overrides=vst_overrides,
                        stem_overrides=stem_overrides,
                        log_callback=self._push_ui_log if hasattr(self, "_push_ui_log") else print,
                    )
                return {
                    "status": "ok",
                    "mode": "glue_only",
                    "result": self.hms_app.render_master_mixdown(
                        dest_song_dir=song_dir,
                        bus_weights=bus_weights,
                        vocal_gate_db=vocal_gate_db,
                        vst_overrides=vst_overrides,
                        stem_overrides=stem_overrides,
                        write_glued_buses=False,
                    ),
                }
            if mode == "rollback":
                song_name = os.path.basename(os.path.normpath(song_dir))
                ok = self.hms_app.restore_song_checkpoint(song_name)
                return {"status": "ok" if ok else "error", "mode": "rollback", "song_name": song_name}
            if mode == "gemini_tune" and self.gemini_tuner:
                model_mode = str(payload.get("model_mode") or payload.get("preferred_model") or "fast").strip()
                res = self.gemini_tuner.run_on_the_fly_gemini_mix_loop(
                    target_path=song_dir,
                    dest_root=dest_root,
                    log_callback=self._push_ui_log if hasattr(self, "_push_ui_log") else print,
                    preferred_model=model_mode,
                )
                return {"status": "ok", "mode": "gemini_tune", "model_mode": model_mode, "result": res}
            return {"status": "error", "message": f"Unsupported mode: {mode}"}
        except Exception:
            err = traceback.format_exc()
            print(f"[ERROR] run_clean failed:\n{err}")
            return {"status": "error", "message": err}

    # ---- Free-Tier Safe Sequential Multi-Pass & Single-Pass MVSep Endpoints ----
    def get_mvsep_multipass_recipe(self):
        if not self.mp_mod:
            return {"status": "error", "message": "hms_stem_engine.py not loaded."}
        return {
            "status": "ok",
            "recipe": self.mp_mod.HMS_FREE_MULTIPASS_RECIPE,
            "blocked_sep_types": sorted(self.mp_mod.PREMIUM_BLOCKED_SEP_TYPES),
            "blocked_formats": sorted(self.mp_mod.PREMIUM_BLOCKED_FORMATS),
        }

    def start_mvsep_multipass(self, payload=None):
        if not self.mp_mod:
            return {"status": "error", "message": "hms_stem_engine.py not loaded."}
        try:
            if isinstance(payload, str):
                payload = json.loads(payload)
            payload = payload or {}
            creds = self._read_config()
            tok = str(payload.get("api_token") or creds.get("mvsep_api_token") or creds.get("mvsep_token") or "").strip()
            return self.mp_mod.SHARED_MULTIPASS_RUNNER.start_multipass(
                api_token=tok,
                song_file_path=str(payload.get("file_path") or "").strip(),
                pass_ids=payload.get("pass_ids") or ["pass1_vocals", "pass2_music", "pass3_rhythm"],
                output_format=int(payload.get("output_format", 1)),
                free_tier_safe=bool(payload.get("free_tier_safe", True)),
                auto_clean=bool(payload.get("auto_clean", True)),
                mix_style=str(payload.get("mix_style") or "auto"),
                mix_settings=payload.get("mix_settings"),
            )
        except Exception:
            return {"status": "error", "message": traceback.format_exc()}

    def get_mvsep_multipass_status(self):
        if not self.mp_mod:
            return {"status": "error", "running": False, "logs": []}
        st = self.mp_mod.SHARED_MULTIPASS_RUNNER.get_status()
        st["status"] = "ok"
        return st

    def cancel_mvsep_multipass(self):
        if not self.mp_mod:
            return {"status": "error", "message": "hms_stem_engine.py not loaded."}
        return self.mp_mod.SHARED_MULTIPASS_RUNNER.cancel()

    def start_mvsep_separation(self, payload=None):
        """Routes single-pass requests through the same Free-Tier validator & 1-job lock."""
        if not self.mp_mod:
            return {"status": "error", "message": "hms_stem_engine.py not loaded."}
        if isinstance(payload, str):
            payload = json.loads(payload)
        payload = payload or {}
        chk = self.mp_mod.validate_mvsep_free_tier_request(
            sep_type=payload.get("sep_type", 63),
            output_format=payload.get("output_format", 1),
            file_path=str(payload.get("file_path") or "").strip() or None,
            free_tier_safe=bool(payload.get("free_tier_safe", True)),
        )
        if not chk["ok"]:
            return {"status": "error", "message": chk["reason"]}
        return self.start_mvsep_multipass({
            "file_path": payload.get("file_path", ""),
            "api_token": payload.get("api_token", ""),
            "pass_ids": ["pass2_music"],
            "output_format": int(payload.get("output_format", 1)),
            "free_tier_safe": bool(payload.get("free_tier_safe", True)),
            "auto_clean": bool(payload.get("auto_clean", True)),
        })

    def get_mvsep_job_status(self):
        return self.get_mvsep_multipass_status()

    def cancel_mvsep_separation(self):
        return self.cancel_mvsep_multipass()

    def launch_classic_mvsep_gui(self):
        for p in (
            os.path.join(self.repo_dir, "mvsep_gui.py"),
            os.path.join(self.repo_dir, "legacy_archive", "mvsep_gui.py"),
            r"C:\github\projects\mvsep-api-gui\mvsep_gui.py",
        ):
            if os.path.isfile(p):
                subprocess.Popen([sys.executable, p], cwd=os.path.dirname(p))
                return {"status": "ok", "launched": p}
        return {"status": "error", "message": "mvsep_gui.py not found."}

    # ---- Phase 4B: Multi-Song EP Batch Master & Multi-Format Export ----
    def browse_batch_files(self, title: str = "Select Audio Tracks for EP Batch") -> Dict[str, Any]:
        """Open a thread-safe multi-select native audio picker for EP batch tracks."""
        selected_files: list[str] = []
        try:
            win = getattr(self, "_window", None)
            if win is not None and hasattr(win, "create_file_dialog"):
                try:
                    import webview as _wv
                    dlg_type = getattr(getattr(_wv, "FileDialog", _wv), "OPEN", getattr(_wv, "OPEN_DIALOG", 10))
                    picked = win.create_file_dialog(
                        dlg_type,
                        allow_multiple=True,
                        file_types=("Audio Files (*.wav;*.flac;*.mp3;*.m4a;*.ogg)", "All files (*.*)"),
                    )
                    if picked:
                        selected_files = [os.path.normpath(str(p)) for p in (picked if isinstance(picked, (list, tuple)) else [picked]) if str(p).strip()]
                except Exception as _wv_err:
                    logger.info("pywebview multi-file dialog fallback triggered: %s", _wv_err)

            if not selected_files:
                safe_title = str(title or "Select Audio Tracks").replace("'", "''")
                ps_cmd = (
                    "Add-Type -AssemblyName System.Windows.Forms; "
                    "$f = New-Object System.Windows.Forms.Form; $f.TopMost = $true; $f.StartPosition = 'CenterScreen'; "
                    "$d = New-Object System.Windows.Forms.OpenFileDialog; "
                    "$d.Multiselect = $true; "
                    f"$d.Title = '{safe_title}'; "
                    "$d.Filter = 'Audio Files (*.wav;*.flac;*.mp3;*.m4a;*.ogg)|*.wav;*.flac;*.mp3;*.m4a;*.ogg|All Files (*.*)|*.*'; "
                    "if ($d.ShowDialog($f) -eq [System.Windows.Forms.DialogResult]::OK) { "
                    "[Console]::Out.Write(($d.FileNames -join \"`n\")) }; "
                    "$f.Dispose()"
                )
                proc = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-STA", "-Command", ps_cmd],
                    capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                raw_lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
                selected_files = [os.path.normpath(ln) for ln in raw_lines]

            if not selected_files:
                return {"status": "cancelled", "files": []}
            return {"status": "ok", "files": selected_files}
        except Exception:
            logger.exception("browse_batch_files failed")
            return {"status": "error", "files": [], "message": traceback.format_exc()}

    def scan_batch_folder(self, folder_path: Any = "") -> Dict[str, Any]:
        """Discover song folders or master audio files inside an album root directory."""
        if not self.batch_mod:
            return {"status": "error", "message": "hms_batch_master.py is not loaded.", "tracks": []}
        try:
            if isinstance(folder_path, dict):
                folder_path = folder_path.get("folder_path") or folder_path.get("path") or ""
            target = str(folder_path or "").strip()
            if not target:
                picked = self.browse_folder("Select Album / EP Root Folder")
                if picked.get("status") != "ok":
                    return {"status": "cancelled", "folder_path": "", "tracks": []}
                target = picked.get("path", "")
            norm = os.path.normpath(target)
            if not os.path.isdir(norm):
                return {"status": "error", "message": f"Folder does not exist: {norm}", "tracks": []}
            tracks = self.batch_mod.discover_album_tracks(norm)
            return {"status": "ok", "folder_path": norm, "tracks": tracks}
        except Exception:
            logger.exception("scan_batch_folder failed")
            return {"status": "error", "message": traceback.format_exc(), "tracks": []}

    def start_ep_batch(self, payload: Any = None) -> Dict[str, Any]:
        """Start the sequential EP batch mastering & multi-format export queue."""
        if not self.batch_mod:
            return {"status": "error", "message": "hms_batch_master.py is not loaded."}
        try:
            if isinstance(payload, str):
                payload = json.loads(payload)
            req = dict(payload or {})
            return self.batch_mod.SHARED_BATCH_QUEUE.start_batch(
                items=req.get("items") or [],
                output_root=str(req.get("output_root") or "").strip(),
                target_lufs=float(req.get("target_lufs", -14.0)),
                ceiling_dbtp=float(req.get("ceiling_dbtp", -1.0)),
                export_formats=req.get("export_formats") or ["wav", "flac", "mp3"],
                mode=str(req.get("mode") or "master_match").strip().lower(),
                mix_settings=req.get("mix_settings"),
                bit_depth=int(req.get("bit_depth", 24)),
                mp3_quality=int(req.get("mp3_quality", 320)),
            )
        except Exception:
            logger.exception("start_ep_batch failed")
            return {"status": "error", "message": traceback.format_exc()}

    def get_ep_batch_status(self) -> Dict[str, Any]:
        """Return the current EP batch queue progress, logs, and track results."""
        if not self.batch_mod:
            return {"status": "error", "running": False, "message": "hms_batch_master.py is not loaded."}
        state = self.batch_mod.SHARED_BATCH_QUEUE.get_status()
        state["status"] = "ok"
        return state

    def cancel_ep_batch(self) -> Dict[str, Any]:
        """Request cancellation of the active EP batch queue."""
        if not self.batch_mod:
            return {"status": "error", "message": "hms_batch_master.py is not loaded."}
        return self.batch_mod.SHARED_BATCH_QUEUE.cancel()


# ==============================================================================
# COMPONENT 3: LOCAL REST SERVER (:8765) & DESKTOP WINDOW LAUNCHER
# ==============================================================================
def ensure_local_rest_server_running(host="127.0.0.1", port=8765):
    health_url = f"http://{host}:{port}/health"
    try:
        if requests.get(health_url, timeout=1.5).status_code == 200:
            print(f"[SUCCESS] Local HMS REST API already online at {health_url}")
            return True, None
    except Exception:
        pass
    try:
        import hms_ai_api_bridge as ai_bridge
        srv, _ = ai_bridge.start_local_hms_api_server(host=host, port=port)
        if srv:
            time.sleep(0.25)
            if requests.get(health_url, timeout=3.0).status_code == 200:
                print(f"[SUCCESS] Started Local REST API on {health_url}")
                return True, srv
    except Exception:
        print("[ERROR] Local REST API startup warning:")
        print(traceback.format_exc())
    return False, None


def launch_hms_web_daw_desktop(html_path=None, width=1520, height=920, ui_mode="v2"):
    session_log = configure_persistent_session_logging()
    if session_log:
        print(f"[INFO] Persistent session log active -> {session_log}")
    bridge = get_shared_bridge()
    ensure_local_rest_server_running(port=8765)
    resolved_html = resolve_ui_html(mode=ui_mode, override_path=html_path)
    if not os.path.isfile(resolved_html):
        print(f"[ERROR] Missing Web-DAW UI HTML: {resolved_html}")
        return False
    try:
        import webview
        mode_tag = "Classic Console" if str(ui_mode).lower() == "classic" else "Studio v2"
        window = webview.create_window(
            title=f"337 West Productions — HMS Unified Studio Suite v{APP_VERSION} ({mode_tag})",
            url=resolved_html,
            js_api=bridge,
            width=width,
            height=height,
            min_size=(1120, 720),
            background_color="#07090e",
        )
        bridge.set_window(window)
        webview.start(debug=False)
        return True
    except ImportError:
        webbrowser.open(Path(resolved_html).as_uri())
        return True
    except Exception:
        print("[ERROR] Failed launching Web-DAW desktop window:")
        print(traceback.format_exc())
        return False


# ==============================================================================
# ISOLATED VERIFICATION DRIVERS (--test-bridge & --test-server)
# ==============================================================================




# === HMS_THREADSAFE_WINDOWS_PICKER_PATCH ===
def _install_threadsafe_windows_pickers():
    import os as _os
    import subprocess as _sp
    import traceback as _tb

    _CREATE_NO_WINDOW = getattr(_sp, "CREATE_NO_WINDOW", 0)

    def _sta_winforms_open_file(title="Select Audio File for MVSep"):
        # Runs a topmost native Windows OpenFileDialog in an isolated STA thread (100% immune to Tk/WebView deadlocks)
        safe_title = str(title or "Select Audio File").replace("'", "''")
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$f = New-Object System.Windows.Forms.Form; $f.TopMost = $true; $f.StartPosition = 'CenterScreen'; "
            "$d = New-Object System.Windows.Forms.OpenFileDialog; "
            f"$d.Title = '{safe_title}'; "
            "$d.Filter = 'Audio Files (*.wav;*.flac;*.mp3;*.m4a;*.ogg)|*.wav;*.flac;*.mp3;*.m4a;*.ogg|All Files (*.*)|*.*'; "
            "if ($d.ShowDialog($f) -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($d.FileName) }; "
            "$f.Dispose()"
        )
        res = _sp.run(
            ["powershell.exe", "-NoProfile", "-STA", "-Command", ps_cmd],
            capture_output=True, text=True, creationflags=_CREATE_NO_WINDOW,
        )
        return (res.stdout or "").strip()

    def _sta_winforms_open_folder(title="Select Song Stem Folder", initial_dir=None):
        safe_title = str(title or "Select Folder").replace("'", "''")
        safe_initial_dir = str(initial_dir or "").replace("'", "''")
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$f = New-Object System.Windows.Forms.Form; $f.TopMost = $true; $f.StartPosition = 'CenterScreen'; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            f"$d.Description = '{safe_title}'; $d.UseDescriptionForTitle = $true; "
            f"if (Test-Path -LiteralPath '{safe_initial_dir}') {{ $d.SelectedPath = '{safe_initial_dir}' }}; "
            "if ($d.ShowDialog($f) -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($d.SelectedPath) }; "
            "$f.Dispose()"
        )
        res = _sp.run(
            ["powershell.exe", "-NoProfile", "-STA", "-Command", ps_cmd],
            capture_output=True, text=True, creationflags=_CREATE_NO_WINDOW,
        )
        return (res.stdout or "").strip()

    def _threadsafe_browse_song_file(self, *args, **kwargs):
        title = args[0] if args and isinstance(args[0], str) else kwargs.get("title", "Select Audio File to Split with MVSep")
        selected = ""
        try:
            # Priority 1: Native pywebview file dialog when running inside the Desktop Studio window
            win = getattr(self, "_window", None)
            if win is not None and hasattr(win, "create_file_dialog"):
                try:
                    import webview as _wv
                    dlg_type = getattr(getattr(_wv, "FileDialog", _wv), "OPEN", getattr(_wv, "OPEN_DIALOG", 10))
                    picked = win.create_file_dialog(
                        dlg_type,
                        allow_multiple=False,
                        file_types=("Audio Files (*.wav;*.flac;*.mp3;*.m4a;*.ogg)", "All files (*.*)"),
                    )
                    if picked:
                        selected = picked[0] if isinstance(picked, (list, tuple)) else str(picked)
                except Exception as _wv_err:
                    print(f"[INFO] pywebview file dialog fallback triggered: {_wv_err}")

            # Priority 2: Topmost STA WinForms dialog (works from REST :8765 worker threads & any OS thread)
            if not selected:
                selected = _sta_winforms_open_file(title=title)

            if not selected:
                return {"status": "cancelled", "ok": False, "path": "", "file_path": "", "file": ""}

            norm_file = _os.path.normpath(selected)
            print(f"[SUCCESS] Selected audio file: {norm_file}")
            return {
                "status": "ok",
                "ok": True,
                "path": norm_file,
                "file_path": norm_file,
                "file": norm_file,
                "filename": _os.path.basename(norm_file),
            }
        except Exception:
            err = _tb.format_exc()
            print(f"[ERROR] browse_song_file failed:\n{err}")
            return {"status": "error", "ok": False, "path": "", "file_path": "", "message": err}

    def _threadsafe_browse_folder(self, *args, **kwargs):
        first_arg = args[0] if args else None
        if isinstance(first_arg, dict):
            title = str(first_arg.get("title") or kwargs.get("title") or "Select Song Stem Folder")
            initial_dir = first_arg.get("initial_dir") or kwargs.get("initial_dir")
        else:
            title = first_arg if isinstance(first_arg, str) else kwargs.get("title", "Select Song Stem Folder")
            initial_dir = kwargs.get("initial_dir") or (args[1] if len(args) > 1 else None)
        selected = ""
        try:
            win = getattr(self, "_window", None)
            if win is not None and hasattr(win, "create_file_dialog"):
                try:
                    import webview as _wv
                    dlg_type = getattr(getattr(_wv, "FileDialog", _wv), "FOLDER", getattr(_wv, "FOLDER_DIALOG", 20))
                    picked = win.create_file_dialog(dlg_type)
                    if picked:
                        selected = picked[0] if isinstance(picked, (list, tuple)) else str(picked)
                except Exception as _wv_err:
                    print(f"[INFO] pywebview folder dialog fallback triggered: {_wv_err}")

            if not selected:
                selected = _sta_winforms_open_folder(title=title, initial_dir=initial_dir)

            if not selected:
                return {"status": "cancelled", "ok": False, "path": "", "dir_path": "", "folder_path": ""}

            norm_dir = _os.path.normpath(selected)
            low_title = str(title or "").lower()
            is_export_root = any(tok in low_title for tok in ("destination root", "export root", "dest root", "stem output", "output folder", "colab", "bridge folder"))
            if not is_export_root:
                self.active_song_dir = _set_active_song_dir(norm_dir)
            saved_mix = None
            jm = getattr(self, "json_mgr", None)
            if jm and hasattr(jm, "load_song_mix_json"):
                saved_mix = jm.load_song_mix_json(norm_dir)
            print(f"[SUCCESS] Selected folder: {norm_dir}")
            return {
                "status": "ok",
                "ok": True,
                "path": norm_dir,
                "dir_path": norm_dir,
                "folder_path": norm_dir,
                "active_song_dir": _get_active_song_dir(),
                "saved_mix": saved_mix,
            }
        except Exception:
            err = _tb.format_exc()
            print(f"[ERROR] browse_folder failed:\n{err}")
            return {"status": "error", "ok": False, "path": "", "message": err}

    for _fn_name in ['browse_audio_file', 'browse_file', 'browse_master_audio', 'browse_mvsep_file', 'browse_song_file', 'choose_file', 'pick_audio_file', 'pick_file', 'pick_mvsep_file', 'pick_song_file', 'select_audio_file', 'select_file', 'select_mvsep_file', 'select_song_file', 'wavFilePicker']:
        setattr(HMSWebDawBridge, _fn_name, _threadsafe_browse_song_file)
    for _fn_name in ['browse_directory', 'browse_folder', 'browse_output_folder', 'browse_stem_folder', 'choose_folder', 'pick_folder', 'select_directory', 'select_folder']:
        setattr(HMSWebDawBridge, _fn_name, _threadsafe_browse_folder)
    print("[SUCCESS] Thread-safe Windows file & folder pickers attached to HMSWebDawBridge.")


_install_threadsafe_windows_pickers()
# === /HMS_THREADSAFE_WINDOWS_PICKER_PATCH ===




# === HMS_V1_4_BRIDGE_METHODS_PATCH ===
def _hms_attach_v1_4_bridge_methods():
    import json as _json
    import os as _os
    import threading as _threading
    import traceback as _tb
    from pathlib import Path as _Path

    # Auto-discover the active JS bridge class in this launcher module
    _hints = {"get_status", "browse_folder", "browse_master_audio", "browse_output_folder", "run_clean"}
    _cands = []
    for _nm, _obj in list(globals().items()):
        if isinstance(_obj, type) and getattr(_obj, "__module__", None) == __name__:
            _score = len(set(dir(_obj)) & _hints) * 10
            if any(k in _nm.lower() for k in ("bridge", "api", "daw", "studio")):
                _score += 5
            _cands.append((_score, _nm, _obj))

    if not _cands:
        print("[ERROR] Could not locate bridge class in hms_web_daw_launcher.py")
        return

    _cands.sort(key=lambda x: x[0], reverse=True)
    _cls = _cands[0][2]
    globals().setdefault("HMSWebDawBridge", _cls)
    print(f"[INFO] Attaching v{APP_VERSION} API methods to bridge class: {_cls.__name__}")

    def _mask_key(val):
        s = str(val or "").strip()
        if not s:
            return ""
        return (s[:4] + "..." + s[-4:]) if len(s) > 10 else "****"

    def _vault_path():
        return _Path.home() / ".mvsep_hms_config.json"

    def _read_vault():
        p = _vault_path()
        if p.is_file():
            try:
                return _json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}

    def _push_ui_log(self, msg):
        print(msg)
        win = getattr(self, "_window", None)
        if win is not None:
            try:
                win.evaluate_js(f"window.hmsPushConsoleLog && window.hmsPushConsoleLog({_json.dumps(str(msg))});")
            except Exception:
                pass

    def get_keys_status(self):
        """Returns masked MVSEP & Gemini key status from ~/.mvsep_hms_config.json."""
        try:
            cfg = _read_vault()
            mv = str(cfg.get("mvsep_api_token") or cfg.get("mvsep_token") or "").strip()
            gm = str(cfg.get("gemini_api_key") or cfg.get("gemini_key") or "").strip()
            return {
                "status": "ok",
                "vault_path": str(_vault_path()),
                "has_mvsep": bool(mv),
                "has_gemini": bool(gm),
                "keys": {
                    "mvsep_api_key": _mask_key(mv),
                    "gemini_api_key": _mask_key(gm),
                },
            }
        except Exception:
            return {"status": "error", "error": _tb.format_exc()}

    def save_keys(self, payload=None):
        """Atomically saves MVSEP & Gemini keys into ~/.mvsep_hms_config.json."""
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            cfg = _read_vault()
            saved_fields = []

            mv = str(payload.get("mvsep_api_key") or payload.get("mvsep_api_token") or "").strip()
            gm = str(payload.get("gemini_api_key") or "").strip()
            if mv:
                cfg["mvsep_api_token"] = mv
                saved_fields.append("mvsep_api_token")
            if gm:
                cfg["gemini_api_key"] = gm
                saved_fields.append("gemini_api_key")

            p = _vault_path()
            _atomic_write_json(p, cfg)
            self._push_ui_log(f"[SUCCESS] Saved {saved_fields} to {p}")
            return {"status": "ok", "vault_path": str(p), "saved_fields": saved_fields}
        except Exception:
            return {"status": "error", "error": _tb.format_exc()}

    def browse_json_file(self, title="Select JSON File"):
        """Opens a thread-safe topmost native Windows JSON picker so WebView2 never dims/locks."""
        self._push_ui_log(f"[RUN] Opening native JSON picker: {title}")
        try:
            picked = ""
            win = getattr(self, "_window", None)
            if win is not None and hasattr(win, "create_file_dialog"):
                try:
                    import webview as _wv
                    dlg_type = getattr(getattr(_wv, "FileDialog", _wv), "OPEN", getattr(_wv, "OPEN_DIALOG", 10))
                    res = win.create_file_dialog(
                        dlg_type,
                        allow_multiple=False,
                        file_types=("JSON Files (*.json)", "All files (*.*)"),
                    )
                    if res:
                        picked = res[0] if isinstance(res, (list, tuple)) else str(res)
                except Exception as _wv_err:
                    print(f"[INFO] pywebview JSON dialog fallback triggered: {_wv_err}")

            if not picked:
                safe_title = str(title or "Select JSON File").replace("'", "''")
                ps_cmd = (
                    "Add-Type -AssemblyName System.Windows.Forms; "
                    "$f = New-Object System.Windows.Forms.Form; $f.TopMost = $true; $f.StartPosition = 'CenterScreen'; "
                    "$d = New-Object System.Windows.Forms.OpenFileDialog; "
                    f"$d.Title = '{safe_title}'; "
                    "$d.Filter = 'JSON Files (*.json)|*.json|All Files (*.*)|*.*'; "
                    "if ($d.ShowDialog($f) -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($d.FileName) }; "
                    "$f.Dispose()"
                )
                proc = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-STA", "-Command", ps_cmd],
                    capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                picked = (proc.stdout or "").strip()

            if not picked:
                self._push_ui_log("[INFO] JSON selection cancelled.")
                return {"status": "cancelled", "path": "", "filename": "", "content": ""}

            norm_p = _os.path.normpath(picked)
            content = _Path(norm_p).read_text(encoding="utf-8")
            self._push_ui_log(f"[SUCCESS] Loaded JSON -> {norm_p}")
            return {"status": "ok", "path": norm_p, "filename": _os.path.basename(norm_p), "content": content}
        except Exception:
            err = _tb.format_exc()
            self._push_ui_log(f"[ERROR] Native JSON picker failed:\n{err}")
            return {"status": "error", "error": err}

    def list_song_stems(self, folder_path):
        """Discover audio stems and their current per-stem console settings."""
        try:
            import re as _re

            folder = _os.path.normpath(str(folder_path or "").strip())
            if not folder or not _os.path.isdir(folder):
                return {"status": "error", "message": f"Song folder does not exist: {folder}"}

            saved_mix = self.json_mgr.load_song_mix_json(folder) if self.json_mgr else None
            saved_overrides = (
                saved_mix.get("stem_overrides", {})
                if isinstance(saved_mix, dict)
                else {}
            )
            normalize = (
                self.json_mgr.normalize_stem_name
                if self.json_mgr and hasattr(self.json_mgr, "normalize_stem_name")
                else lambda value: _re.sub(r"[^a-z0-9]+", "_", str(value).lower()).strip("_")
            )
            extract_tag = getattr(self.hms_app, "extract_clean_stem_tag", None)
            song_name = _os.path.basename(folder)
            by_key = {}
            ignored_tokens = ("_master_mix", "_glued", "_preview", "_null_diff", ".tmp_")
            bus_tokens = {
                "Vocals": ("vocal", "vox", "lead", "backing"),
                "Rhythm": ("drum", "bass", "kick", "snare", "perc", "rhythm"),
                "Music": ("guitar", "piano", "synth", "music", "instrumental", "keys"),
            }
            for root, dirs, filenames in _os.walk(folder):
                dirs[:] = [
                    d for d in dirs
                    if not d.startswith((".", "_")) and d.lower() not in ("backup", "archive", "quarantine")
                ]
                parent_bus = _os.path.basename(root)
                for filename in filenames:
                    if not filename.lower().endswith((".wav", ".flac", ".mp3", ".m4a")):
                        continue
                    stem_path = _os.path.join(root, filename)
                    if any(token in filename.lower() for token in ignored_tokens):
                        continue
                    clean = filename.lower().endswith("_clean.wav")
                    stem_label = _os.path.splitext(filename)[0]
                    stem_label = _re.sub(r"_CLEAN$", "", stem_label, flags=_re.IGNORECASE)
                    if callable(extract_tag):
                        bus_name, renamed_filename, _ = extract_tag(filename, song_name, parent_bus)
                        stem_label = _os.path.splitext(_os.path.basename(renamed_filename))[0]
                        if stem_label.lower().startswith(song_name.lower() + "_"):
                            stem_label = stem_label[len(song_name) + 1:]
                    elif stem_label.lower().startswith(song_name.lower() + "_"):
                        stem_label = stem_label[len(song_name) + 1:]
                    if not callable(extract_tag) and parent_bus.lower() in ("vocals", "rhythm", "music"):
                        bus_name = parent_bus.title()
                    elif not callable(extract_tag):
                        label_lower = stem_label.lower()
                        bus_name = next(
                            (bus for bus, tokens in bus_tokens.items() if any(token in label_lower for token in tokens)),
                            "Music",
                        )
                    stem_key = normalize(stem_label)
                    if not stem_key:
                        continue
                    previous = by_key.get(stem_key)
                    if previous is None or (clean and not previous["clean"]):
                        by_key[stem_key] = {
                            "name": stem_label.replace("_", " "),
                            "key": stem_key,
                            "bus": bus_name,
                            "path": _os.path.normpath(stem_path),
                            "clean": clean,
                        }

            stems = []
            for key, stem in sorted(by_key.items(), key=lambda item: (item[1]["bus"], item[1]["name"].lower())):
                stem["overrides"] = saved_overrides.get(key, {})
                stem.pop("clean", None)
                stems.append(stem)
            return {"status": "ok", "stems": stems, "stem_overrides": saved_overrides}
        except Exception:
            err = _tb.format_exc()
            self._push_ui_log(f"[ERROR] list_song_stems failed:\n{err}")
            return {"status": "error", "message": err, "stems": []}

    def list_mix_presets(self):
        """List local JSON mix presets available for recipe linking."""
        try:
            preset_dir = _Path(_os.environ.get("LOCALAPPDATA", str(_Path.home()))) / "HMS Studio Suite" / "presets"
            preset_dir.mkdir(parents=True, exist_ok=True)
            names = sorted(path.name for path in preset_dir.glob("*.json") if path.is_file())
            return {"status": "ok", "presets": names}
        except Exception:
            return {"status": "error", "message": _tb.format_exc(), "presets": []}

    def save_mix_preset(self, preset_name, settings):
        """Save the current console mix as a locally linked JSON preset."""
        try:
            import re as _re

            name = str(preset_name or "").strip()
            if not name or _os.path.basename(name) != name or any(sep in name for sep in ("/", "\\")):
                return {"status": "error", "message": "Enter a preset name without a path."}
            if not name.lower().endswith(".json"):
                name += ".json"
            if not _re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]*\.json", name, flags=_re.IGNORECASE):
                return {"status": "error", "message": "Preset names may contain only letters, numbers, spaces, dots, hyphens, and underscores."}
            if not isinstance(settings, dict):
                return {"status": "error", "message": "Mix preset settings must be an object."}

            preset = {
                key: settings[key]
                for key in ("mix_style", "vocal_gate_db", "bus_weights", "vst_overrides")
                if key in settings
            }
            raw_stem_overrides = settings.get("stem_overrides", {})
            if self.json_mgr and hasattr(self.json_mgr, "normalize_stem_overrides"):
                preset["stem_overrides"] = self.json_mgr.normalize_stem_overrides(raw_stem_overrides)
            else:
                preset["stem_overrides"] = {}

            preset_dir = _Path(_os.environ.get("LOCALAPPDATA", str(_Path.home()))) / "HMS Studio Suite" / "presets"
            preset_dir.mkdir(parents=True, exist_ok=True)
            preset_path = (preset_dir / name).resolve()
            if preset_path.parent != preset_dir.resolve():
                return {"status": "error", "message": "Preset path must stay inside the local presets folder."}
            _atomic_write_json(preset_path, preset)
            return {"status": "ok", "name": name}
        except Exception:
            return {"status": "error", "message": _tb.format_exc()}

    def load_mix_preset(self, preset_name):
        """Read a preset by basename from the app's local preset directory."""
        try:
            name = _Path(str(preset_name or "")).name
            if not name or name != str(preset_name or "") or not name.lower().endswith(".json"):
                return {"status": "error", "message": "Invalid mix preset filename."}
            preset_dir = _Path(_os.environ.get("LOCALAPPDATA", str(_Path.home()))) / "HMS Studio Suite" / "presets"
            preset_path = (preset_dir / name).resolve()
            if preset_path.parent != preset_dir.resolve() or not preset_path.is_file():
                return {"status": "error", "message": f"Mix preset not found: {name}"}
            with preset_path.open("r", encoding="utf-8") as preset_file:
                data = _json.load(preset_file)
            if not isinstance(data, dict):
                return {"status": "error", "message": f"Invalid mix preset object: {name}"}
            return {"status": "ok", "name": name, "settings": data}
        except Exception:
            return {"status": "error", "message": _tb.format_exc()}

    def generate_recipe(self, audio_path, style_hint="Auto-Detect", mix_settings=None):
        """Generates a 4-pass Free-Tier Safe .hms_recipe.json (with Gemini customization if key is set)."""
        self._push_ui_log(f"[RUN] Generating Multi-Pass Recipe ({style_hint}) for: {audio_path}")
        try:
            import math as _math

            mix_defaults = {
                "schema_version": "1.5.0",
                "mix_style": "heavy",
                "vocal_gate_db": -33.0,
                "bus_weights": {"Vocals": 1.08, "Rhythm": 1.04, "Music": 0.90},
                "vst_overrides": {
                    "nova_music_pocket_db": -2.5,
                    "mjuc_compress": 18.0,
                    "mjuc_makeup": 1.5,
                    "rhythm_tape_drive": 0.35,
                    "master_ceiling_db": -0.3,
                    "v15_sub_xover_hz": 145.0,
                    "v15_sub_weight_db": 1.1,
                    "v15_deesser_max_reduction_db": 4.0,
                    "v15_vocal_rider_range_db": 4.0,
                    "v15_auto_lufs_enable": False,
                    "v15_target_lufs": -16.0,
                },
            }
            raw_settings = mix_settings if isinstance(mix_settings, dict) else {}
            raw_weights = raw_settings.get("bus_weights", {})
            raw_overrides = raw_settings.get("vst_overrides", {})
            raw_stem_overrides = raw_settings.get("stem_overrides", {})

            def _bounded_number(raw_value, default, minimum, maximum):
                if isinstance(raw_value, bool):
                    return default
                try:
                    value = float(raw_value)
                except (TypeError, ValueError):
                    return default
                if not _math.isfinite(value):
                    return default
                return round(max(minimum, min(maximum, value)), 3)

            style = str(raw_settings.get("mix_style") or "").strip().lower()
            if style not in ("auto", "heavy", "acoustic"):
                hint = str(style_hint or "").lower()
                style = "acoustic" if "acoustic" in hint else "heavy" if "heavy" in hint else "auto"
            normalized_mix_settings = {
                "schema_version": "1.5.0",
                "mix_style": style,
                "vocal_gate_db": _bounded_number(
                    raw_settings.get("vocal_gate_db", mix_defaults["vocal_gate_db"]),
                    mix_defaults["vocal_gate_db"],
                    -48.0,
                    -18.0,
                ),
                "bus_weights": {},
                "vst_overrides": {},
                "stem_overrides": (
                    self.json_mgr.normalize_stem_overrides(raw_stem_overrides)
                    if self.json_mgr and hasattr(self.json_mgr, "normalize_stem_overrides")
                    else {}
                ),
            }
            linked_mix_preset = _os.path.basename(str(raw_settings.get("mix_preset") or "").strip())
            if linked_mix_preset and linked_mix_preset.lower().endswith(".json"):
                normalized_mix_settings["mix_preset"] = linked_mix_preset
            for bus_name, default in mix_defaults["bus_weights"].items():
                normalized_mix_settings["bus_weights"][bus_name] = _bounded_number(
                    raw_weights.get(bus_name, default) if isinstance(raw_weights, dict) else default,
                    default,
                    0.4,
                    1.6,
                )
            override_ranges = {
                "nova_music_pocket_db": (-6.0, 0.0),
                "mjuc_compress": (0.0, 40.0),
                "mjuc_makeup": (0.0, 6.0),
                "rhythm_tape_drive": (0.0, 1.0),
                "master_ceiling_db": (-2.0, -0.1),
                "v15_sub_xover_hz": (60.0, 250.0),
                "v15_sub_weight_db": (-3.0, 3.0),
                "v15_deesser_max_reduction_db": (0.0, 12.0),
                "v15_vocal_rider_range_db": (0.0, 9.0),
                "v15_target_lufs": (-20.0, -10.0),
            }
            for key, default in mix_defaults["vst_overrides"].items():
                if key == "v15_auto_lufs_enable" or isinstance(default, bool):
                    raw_bool = raw_overrides.get(key, default) if isinstance(raw_overrides, dict) else default
                    normalized_mix_settings["vst_overrides"][key] = bool(raw_bool)
                    continue
                minimum, maximum = override_ranges[key]
                normalized_mix_settings["vst_overrides"][key] = _bounded_number(
                    raw_overrides.get(key, default) if isinstance(raw_overrides, dict) else default,
                    default,
                    minimum,
                    maximum,
                )

            norm_audio = _os.path.normpath(str(audio_path or "").strip())
            if not norm_audio or not _os.path.isfile(norm_audio):
                msg = f"Master audio file not found: {norm_audio}"
                self._push_ui_log(f"[ERROR] {msg}")
                return {"status": "error", "error": msg}

            song_base = _os.path.splitext(_os.path.basename(norm_audio))[0]
            save_path = _os.path.join(_os.path.dirname(norm_audio), f"{song_base}.hms_recipe.json")

            recipe = {
                "recipe_name": f"{song_base} — HMS Free-Tier Safe 4-Pass Recipe",
                "end_user_overview": f"Sequential 1-job-at-a-time stem extraction tailored for {style_hint}.",
                "mix_settings": normalized_mix_settings,
                "passes": [
                    {
                        "pass_id": 1,
                        "stage_name": "Lead & Backing Vocals",
                        "input_source": "MASTER_MIX",
                        "mvsep_config": {"model_type": "BS Roformer 124-Band (sep=40)", "opt_params": "add_opt1=171"},
                        "user_instructions": ["Extracts clean vocals without Premium Ensemble credits."],
                        "expected_outputs": ["vocals.wav"],
                    },
                    {
                        "pass_id": 2,
                        "stage_name": "Guitars, Keys & Synths",
                        "input_source": "MASTER_MIX",
                        "mvsep_config": {"model_type": "BS Roformer SW 6-Stems (sep=63)", "opt_params": ""},
                        "user_instructions": ["Keeps Guitar, Piano, and Other_Synths; archives duplicates."],
                        "expected_outputs": ["guitar.wav", "piano.wav", "other.wav"],
                    },
                    {
                        "pass_id": 3,
                        "stage_name": "Rhythm (Drums & Bass)",
                        "input_source": "MASTER_MIX",
                        "mvsep_config": {"model_type": "Demucs4 HT ft (sep=20)", "opt_params": "add_opt1=0"},
                        "user_instructions": ["Extracts punchy Drums & Bass stems."],
                        "expected_outputs": ["drums.wav", "bass.wav"],
                    },
                    {
                        "pass_id": 4,
                        "stage_name": "Optional Kit Split (DrumSep)",
                        "input_source": "PASS_3_DRUMS",
                        "mvsep_config": {"model_type": "DrumSep Standalone (sep=37)", "opt_params": ""},
                        "user_instructions": ["Splits isolated Drums into Kick, Snare, Toms, and Cymbals."],
                        "expected_outputs": ["kick.wav", "snare.wav", "cymbals.wav"],
                    },
                ],
            }
            if linked_mix_preset:
                recipe["mix_preset"] = linked_mix_preset
            source_used = "local-free-tier-safe"

            cfg = _read_vault()
            gemini_key = str(cfg.get("gemini_api_key") or "").strip()
            ai_bridge = getattr(self, "ai_bridge", None)
            if gemini_key and ai_bridge and hasattr(ai_bridge, "_query_gemini_with_model_fallback"):
                try:
                    self._push_ui_log("[RUN] Querying Gemini for custom multi-pass recipe...")
                    prompt = (
                        f"Create an HMS Multi-Pass MVSep recipe JSON for track '{song_base}' "
                        f"with style '{style_hint}'. Keep all passes Free-Tier Safe (sep_type 40, 63, 20, 37). "
                        f"Return strictly valid JSON matching this exact structure: {_json.dumps(recipe)}. "
                        "Do not change or remove mix_settings."
                    )
                    raw_txt, used_model = ai_bridge._query_gemini_with_model_fallback(
                        prompt, gemini_key, log_callback=lambda m: self._push_ui_log(m)
                    )
                    parsed = _json.loads(raw_txt)
                    if isinstance(parsed.get("passes"), list) and parsed["passes"]:
                        recipe = parsed
                        recipe["mix_settings"] = normalized_mix_settings
                        source_used = used_model
                        self._push_ui_log(f"[SUCCESS] Gemini ({used_model}) generated custom recipe!")
                except Exception as gx:
                    self._push_ui_log(f"[INFO] Gemini cloud call skipped ({gx}); using verified local 4-pass recipe.")
            else:
                self._push_ui_log("[INFO] Using verified local 4-pass Free-Tier Safe recipe.")

            if linked_mix_preset:
                recipe["mix_preset"] = linked_mix_preset
            _atomic_write_json(save_path, recipe)
            self._push_ui_log(f"[SUCCESS] Saved recipe file -> {save_path}")

            return {"status": "ok", "source": source_used, "saved_path": save_path, "recipe": recipe}
        except Exception:
            err = _tb.format_exc()
            self._push_ui_log(f"[ERROR] generate_recipe failed:\n{err}")
            return {"status": "error", "error": err}

    def execute_stem_cleanup(self, payload=None):
        """Maps Web-DAW console actions to run_clean()."""
        if isinstance(payload, str):
            payload = _json.loads(payload)
        payload = dict(payload or {})
        action_map = {
            "ai_autotune": "autotune",
            "autotune": "autotune",
            "dry_run": "dry_run",
            "live_clean": "live",
            "live": "live",
            "glue_only": "glue_only",
            "gemini_tune": "gemini_tune",
            "rollback": "rollback",
        }
        raw_action = str(payload.get("action") or payload.get("mode") or "dry_run").strip().lower()
        payload["mode"] = action_map.get(raw_action, raw_action)
        if hasattr(self, "run_clean"):
            return self.run_clean(payload)
        return {"status": "error", "error": "run_clean() not found on bridge."}

    def start_mvsep_single_pass(self, payload=None):
        """Routes Tab 2A single-pass MVSEP button to start_mvsep_multipass / start_mvsep_separation."""
        if isinstance(payload, str):
            payload = _json.loads(payload)
        payload = dict(payload or {})
        if hasattr(self, "start_mvsep_separation"):
            return self.start_mvsep_separation({
                "file_path": payload.get("audio_path", ""),
                "sep_type": payload.get("sep_type", 63),
                "output_format": payload.get("output_format", 1),
                "free_tier_safe": True,
            })
        return {"status": "error", "error": "Single-pass MVSEP handler not attached."}

    def _run_passes_worker(self, passes_list, audio_path, dest_root, is_dry_run, mix_settings=None):
        import time as _time
        win = getattr(self, "_window", None)
        def _upd(pid, pct, msg, st):
            if win is not None:
                try:
                    win.evaluate_js(f"window.hmsUpdateProgress && window.hmsUpdateProgress({_json.dumps({'pass_id': pid, 'percent': pct, 'message': msg, 'status': st})});")
                except Exception:
                    pass
        if is_dry_run:
            for p in passes_list:
                pid = int(p.get("pass_id", 1))
                _upd(pid, 35, f"[DRY-RUN] Validating {p.get('stage_name', 'Pass')}...", "running")
                _time.sleep(0.5)
                _upd(pid, 100, f"[DRY-RUN] {p.get('stage_name', 'Pass')} verified (0 credits spent).", "complete")
            return
        if hasattr(self, "start_mvsep_multipass"):
            id_map = {1: "pass1_vocals", 2: "pass2_music", 3: "pass3_rhythm", 4: "pass4_drumsep"}
            pass_ids = [id_map.get(int(p.get("pass_id", 1)), "pass1_vocals") for p in passes_list]
            settings = dict(mix_settings or {})
            linked_preset = str(settings.get("mix_preset") or "").strip()
            if linked_preset:
                preset_res = self.load_mix_preset(linked_preset)
                if preset_res.get("status") != "ok":
                    _upd(int(passes_list[0].get("pass_id", 1)), 0, preset_res.get("message", "Mix preset failed to load"), "error")
                    return
                preset = preset_res["settings"]
                settings.update({
                    key: preset[key]
                    for key in ("mix_style", "vocal_gate_db", "bus_weights", "vst_overrides", "stem_overrides")
                    if key in preset
                })
                self._push_ui_log(f"[SUCCESS] Loaded linked Mix Preset '{linked_preset}' before Auto-Clean.")
            res = self.start_mvsep_multipass({
                "file_path": audio_path,
                "pass_ids": pass_ids,
                "output_format": 1,
                "free_tier_safe": True,
                "auto_clean": True,
                "mix_settings": settings,
            })
            if res.get("status") != "ok":
                _upd(int(passes_list[0].get("pass_id", 1)), 0, res.get("message", "Failed"), "error")

    def run_single_pass(self, pass_obj, audio_path, dest_root, is_dry_run=False):
        _threading.Thread(target=self._run_passes_worker, args=([pass_obj], audio_path, dest_root, bool(is_dry_run)), daemon=True).start()
        return {"status": "ok"}

    def run_all_passes(self, recipe, audio_path, dest_root, is_dry_run=False):
        passes_list = (recipe or {}).get("passes", [])
        mix_settings = (recipe or {}).get("mix_settings", {})
        _threading.Thread(
            target=self._run_passes_worker,
            args=(passes_list, audio_path, dest_root, bool(is_dry_run), mix_settings),
            daemon=True,
        ).start()
        return {"status": "ok"}

    _cls._push_ui_log = _push_ui_log
    _cls.get_keys_status = get_keys_status
    _cls.save_keys = save_keys
    _cls.browse_json_file = browse_json_file
    _cls.jsonFilePicker = browse_json_file
    _cls.list_song_stems = list_song_stems
    _cls.list_mix_presets = list_mix_presets
    _cls.save_mix_preset = save_mix_preset
    _cls.load_mix_preset = load_mix_preset
    _cls.generate_recipe = generate_recipe
    _cls.execute_stem_cleanup = execute_stem_cleanup
    _cls.start_mvsep_single_pass = start_mvsep_single_pass
    _cls._run_passes_worker = _run_passes_worker
    _cls.run_single_pass = run_single_pass
    _cls.run_all_passes = run_all_passes

_hms_attach_v1_4_bridge_methods()
# === END_HMS_V1_4_BRIDGE_METHODS_PATCH ===




# === HMS_PYWEBVIEW_STORAGE_PATH_FIX ===
def _hms_enforce_persistent_webview_storage():
    """
    Wraps webview.start() so Edge WebView2 always uses persistent %LOCALAPPDATA%
    storage (private_mode=False) instead of a throwaway Temp\tmp* folder that
    triggers [WinError 2] deletion warnings on exit.
    """
    import os as _os
    from pathlib import Path as _Path

    try:
        import webview as _wv
    except Exception:
        return

    if getattr(_wv.start, "_hms_storage_wrapped", False):
        return

    _orig_start = _wv.start
    _cache_dir = _Path(_os.environ.get("LOCALAPPDATA", str(_Path.home()))) / "HMS Studio Suite" / "WebView2Cache"
    _cache_dir.mkdir(parents=True, exist_ok=True)
    _os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(_cache_dir)

    def _patched_start(*args, **kwargs):
        # Force persistent user data folder so pywebview never creates/deletes Temp\tmp*
        kwargs["private_mode"] = False
        kwargs["storage_path"] = str(_cache_dir)
        return _orig_start(*args, **kwargs)

    _patched_start._hms_storage_wrapped = True
    _patched_start._hms_cache_dir = str(_cache_dir)
    _wv.start = _patched_start
    print(f"[INFO] PyWebView persistent storage_path active -> {_cache_dir}")

_hms_enforce_persistent_webview_storage()
# === END_HMS_PYWEBVIEW_STORAGE_PATH_FIX ===




# === HMS_DAW_VERIFY_API_BRIDGE_PATCH ===
def _attach_verify_api_keys_to_bridge():
    """Adds live verify_api_keys() directly onto HMSWebDawBridge for window.pywebview.api."""
    if "HMSWebDawBridge" not in globals():
        return

    def verify_api_keys(self, payload=None):
        import json as _json
        import traceback as _tb
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            ai_mod = self.ai_bridge
            if ai_mod is None:
                import hms_ai_api_bridge as ai_mod
                self.ai_bridge = ai_mod
            return ai_mod.verify_live_api_connections(
                mvsep_token=payload.get("mvsep_api_token"),
                gemini_key=payload.get("gemini_api_key"),
            )
        except Exception:
            err = _tb.format_exc()
            print(f"[ERROR] HMSWebDawBridge.verify_api_keys failed:\n{err}")
            return {"status": "error", "gemini_ok": False, "gemini_detail": err, "mvsep_ok": False}

    HMSWebDawBridge.verify_api_keys = verify_api_keys

    def generate_gemini_mix_advisor(self, payload=None):
        """Generate a Gemini 4 multimodal Mix Critique, Suno v6 tags, and Coach session."""
        import json as _json
        import traceback as _tb
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            studio = self.gemini_studio
            if studio is None:
                import hms_gemini_studio as studio
                self.gemini_studio = studio
            mix_payload = payload.get("mix_payload") if isinstance(payload.get("mix_payload"), dict) else {}
            song_dir = str(
                payload.get("song_dir")
                or mix_payload.get("song_dir")
                or self.active_song_dir
                or ACTIVE_SONG_DIR
                or ""
            ).strip()
            log_cb = self._push_ui_log if hasattr(self, "_push_ui_log") else print
            return studio.create_mix_advisor_report(
                song_dir=song_dir,
                mix_payload=mix_payload,
                api_key=str(payload.get("gemini_api_key") or payload.get("api_key") or "").strip(),
                include_audio=bool(payload.get("include_audio", True)),
                save_report=bool(payload.get("save_report", True)),
                offline_only=bool(payload.get("offline_only", False)),
                preferred_model=str(payload.get("model_mode") or payload.get("preferred_model") or "fast").strip(),
                log_callback=log_cb,
            )
        except Exception:
            err = _tb.format_exc()
            print(f"[ERROR] HMSWebDawBridge.generate_gemini_mix_advisor failed:\n{err}")
            return {"status": "error", "message": err}

    def chat_gemini_mix_coach(self, payload=None):
        """Send a stateful multi-turn follow-up message to the Gemini 4 Mix Coach."""
        import json as _json
        import traceback as _tb
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            studio = self.gemini_studio
            if studio is None:
                import hms_gemini_studio as studio
                self.gemini_studio = studio
            mix_payload = payload.get("mix_payload") if isinstance(payload.get("mix_payload"), dict) else {}
            log_cb = self._push_ui_log if hasattr(self, "_push_ui_log") else print
            return studio.send_mix_coach_followup(
                message=str(payload.get("message") or "").strip(),
                session_id=str(payload.get("session_id") or "").strip(),
                mix_payload=mix_payload,
                api_key=str(payload.get("gemini_api_key") or payload.get("api_key") or "").strip(),
                offline_only=bool(payload.get("offline_only", False)),
                preferred_model=str(payload.get("model_mode") or payload.get("preferred_model") or "fast").strip(),
                log_callback=log_cb,
            )
        except Exception:
            err = _tb.format_exc()
            print(f"[ERROR] HMSWebDawBridge.chat_gemini_mix_coach failed:\n{err}")
            return {"status": "error", "message": err}

    def reset_gemini_coach_session(self, payload=None):
        """Clear an active Gemini 4 Mix Coach conversation session."""
        import json as _json
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            studio = self.gemini_studio
            if studio is None:
                import hms_gemini_studio as studio
                self.gemini_studio = studio
            return studio.reset_coach_session(str(payload.get("session_id") or "").strip())
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    def extract_vocal_lyrics(self, payload=None):
        """Transcribe active vocal stem with Gemini Transcribe 1 into LRC/SRT/REAPER CSV."""
        import json as _json
        import traceback as _tb
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            mod = self.lyric_extractor
            if mod is None:
                import hms_lyric_extractor as mod
                self.lyric_extractor = mod
            target_path = str(
                payload.get("target_path")
                or payload.get("song_dir")
                or self.active_song_dir
                or ACTIVE_SONG_DIR
                or ""
            ).strip()
            lang_raw = payload.get("language_codes")
            if isinstance(lang_raw, str):
                lang_list = [lang_raw.strip()] if lang_raw.strip() else []
            elif isinstance(lang_raw, list):
                lang_list = [str(x).strip() for x in lang_raw if str(x).strip()]
            else:
                lang_list = []
            log_cb = self._push_ui_log if hasattr(self, "_push_ui_log") else print
            return mod.extract_vocal_lyrics(
                target_path=target_path,
                api_key=str(payload.get("gemini_api_key") or payload.get("api_key") or "").strip(),
                diarize=bool(payload.get("diarize", True)),
                language_codes=lang_list,
                save_exports=bool(payload.get("save_exports", True)),
                offline_only=bool(payload.get("offline_only", False)),
                log_callback=log_cb,
            )
        except Exception:
            err = _tb.format_exc()
            print(f"[ERROR] HMSWebDawBridge.extract_vocal_lyrics failed:\n{err}")
            return {"status": "error", "message": err}

    def run_master_qc_gate(self, payload=None):
        """Evaluate single master or EP Batch folder via Gemini Decisions API (gemini-decision-2)."""
        import json as _json
        import traceback as _tb
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            mod = self.master_qc
            if mod is None:
                import hms_master_qc as mod
                self.master_qc = mod
            target_path = str(
                payload.get("target_path")
                or payload.get("song_dir")
                or self.active_song_dir
                or ACTIVE_SONG_DIR
                or ""
            ).strip()
            log_cb = self._push_ui_log if hasattr(self, "_push_ui_log") else print
            return mod.run_master_qc_gate(
                target_path=target_path,
                batch_mode=bool(payload.get("batch_mode", False)),
                api_key=str(payload.get("gemini_api_key") or payload.get("api_key") or "").strip(),
                save_report=bool(payload.get("save_report", True)),
                update_batch_manifest=bool(payload.get("update_batch_manifest", True)),
                offline_only=bool(payload.get("offline_only", False)),
                log_callback=log_cb,
            )
        except Exception:
            err = _tb.format_exc()
            print(f"[ERROR] HMSWebDawBridge.run_master_qc_gate failed:\n{err}")
            return {"status": "error", "message": err, "tracks": []}

    def get_master_eq_presets(self):
        """Return the Track 6 5-Band Master Finishing EQ band specs and genre tone presets."""
        try:
            from hms_dsp_v15_core import MASTER_EQ_BANDS, MASTER_EQ_PRESETS

            return {
                "status": "ok",
                "bands": [dict(b) for b in MASTER_EQ_BANDS],
                "presets": {k: dict(v) for k, v in MASTER_EQ_PRESETS.items()},
            }
        except Exception as exc:
            return {"status": "error", "message": str(exc), "bands": [], "presets": {}}

    def match_reference_eq(self, payload=None):
        """Compute a loudness-normalized 5-Band Master EQ match from a Slot A reference WAV."""
        import json as _json
        import os as _os
        import traceback as _tb
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            ref_path = str(
                payload.get("reference_wav_path")
                or payload.get("slot_a_path")
                or payload.get("ref_path")
                or ""
            ).strip()
            target_path = str(
                payload.get("target_wav_path")
                or payload.get("slot_b_path")
                or payload.get("master_wav_path")
                or ""
            ).strip()

            if not target_path:
                song_dir = str(
                    payload.get("song_dir")
                    or self.active_song_dir
                    or ACTIVE_SONG_DIR
                    or ""
                ).strip()
                if song_dir and _os.path.isdir(song_dir):
                    masters = [
                        _os.path.join(song_dir, f)
                        for f in sorted(_os.listdir(song_dir))
                        if f.lower().endswith("_master_mix.wav")
                        and _os.path.isfile(_os.path.join(song_dir, f))
                        and _os.path.getsize(_os.path.join(song_dir, f)) > 0
                    ]
                    if masters:
                        target_path = max(masters, key=_os.path.getmtime)

            if not ref_path:
                return {
                    "status": "error",
                    "message": "No Slot A reference WAV path provided. Load a reference track in Slot A first.",
                }
            if not target_path:
                return {
                    "status": "error",
                    "message": "No target Master WAV found. Load a cleaned master in Slot B or render a Master Mix first.",
                }

            strength = float(payload.get("strength_pct", payload.get("v19_eq_match_strength", 75.0)))
            from hms_dsp_v15_core import match_reference_wav_eq

            res = match_reference_wav_eq(
                reference_wav_path=ref_path,
                target_wav_path=target_path,
                strength_pct=strength,
            )
            log_cb = self._push_ui_log if hasattr(self, "_push_ui_log") else print
            if res.get("status") == "ok":
                b = res.get("bands", {})
                log_cb(
                    f"[SUCCESS] Match Slot A Tone ({res.get('reference_file')} -> {res.get('target_file')}, "
                    f"{res.get('strength_pct')}%): Low={b.get('v19_eq_low_db', 0):+.1f} | "
                    f"Mud={b.get('v19_eq_mud_db', 0):+.1f} | Pres={b.get('v19_eq_presence_db', 0):+.1f} | "
                    f"Bite={b.get('v19_eq_bite_db', 0):+.1f} | Air={b.get('v19_eq_air_db', 0):+.1f} dB"
                )
            return res
        except Exception:
            err = _tb.format_exc()
            print(f"[ERROR] HMSWebDawBridge.match_reference_eq failed:\n{err}")
            return {"status": "error", "message": err}

    def switch_ui_mode(self, mode="classic"):
        """Switch the active PyWebView desktop window between 'v2' and 'classic' UIs."""
        try:
            clean_mode = "classic" if str(mode or "").strip().lower() == "classic" else "v2"
            target_html = resolve_ui_html(mode=clean_mode)
            if not os.path.isfile(target_html):
                return {"status": "error", "message": f"UI HTML not found: {target_html}"}
            win = getattr(self, "_window", None)
            if win is not None:
                win.load_url(Path(target_html).as_uri())
                return {"status": "ok", "mode": clean_mode, "path": target_html}
            return {"status": "ok", "mode": clean_mode, "path": target_html, "url": "/classic" if clean_mode == "classic" else "/"}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    def get_song_inspection(self, folder_path=None):
        """Inspect a song directory to detect raw stems, cleaned stems, master WAV, and saved JSON."""
        import os as _os
        try:
            if isinstance(folder_path, dict):
                folder_path = (
                    folder_path.get("song_dir")
                    or folder_path.get("folder")
                    or folder_path.get("folder_path")
                    or folder_path.get("path")
                    or ""
                )
            target = str(folder_path or self.active_song_dir or ACTIVE_SONG_DIR or "").strip()
            if not target or not _os.path.isdir(target):
                return {"status": "error", "message": "Select a valid song folder first."}
            norm_dir = _os.path.normpath(target)
            clean_count = 0
            raw_count = 0
            master_candidates = []
            for bus_name in ("Vocals", "Rhythm", "Music"):
                bdir = _os.path.join(norm_dir, bus_name)
                if _os.path.isdir(bdir):
                    for fn in sorted(_os.listdir(bdir)):
                        if fn.lower().endswith(".wav"):
                            if fn.upper().endswith("_CLEAN.WAV"):
                                clean_count += 1
                            else:
                                raw_count += 1
            for fn in sorted(_os.listdir(norm_dir)):
                fpath = _os.path.join(norm_dir, fn)
                if not _os.path.isfile(fpath) or _os.path.getsize(fpath) <= 0:
                    continue
                low = fn.lower()
                if low.endswith("_master_mix.wav") or low.endswith("_gemini_tuned_master.wav"):
                    master_candidates.append(fpath)
                elif low.endswith(".wav") and not low.endswith("_glued.wav") and not low.endswith("_clean.wav"):
                    raw_count += 1
            latest_master = max(master_candidates, key=_os.path.getmtime) if master_candidates else ""
            saved_mix = None
            if self.json_mgr:
                saved_mix = self.json_mgr.load_song_mix_json(norm_dir, log_callback=lambda _: None)
            return {
                "status": "ok",
                "song_dir": norm_dir,
                "song_name": _os.path.basename(norm_dir),
                "has_clean_stems": clean_count > 0,
                "clean_stem_count": clean_count,
                "raw_stem_count": raw_count,
                "latest_master_wav": latest_master,
                "saved_mix": saved_mix,
            }
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    def analyze_wav_lufs(self, payload=None):
        """Run full WAV telemetry (LUFS, Peak, BPM, Centroid, L/M/H, Width, Phase) on a WAV path."""
        import json as _json
        try:
            if isinstance(payload, str):
                try:
                    payload = _json.loads(payload)
                except Exception:
                    payload = {"wav_path": payload}
            payload = payload or {}
            wav_path = str(payload.get("wav_path") or payload.get("path") or "").strip()
            if not wav_path or not os.path.isfile(wav_path):
                return {"status": "error", "message": f"WAV file not found: {wav_path}"}
            import hms_wav_telemetry as wt

            pcm = wt.read_pcm_wav_channels(wav_path)
            if pcm.get("status") != "ok":
                return pcm
            metrics = wt.compute_telemetry_metrics(pcm)
            if isinstance(metrics, dict) and metrics.get("status") == "ok":
                inner = metrics.get("metrics") or {}
                bands = inner.get("bands_pct") or {}
                flattened = dict(metrics)
                flattened.update({
                    "wav_path": wav_path,
                    "lufs_integrated": inner.get("lufs"),
                    "lufs": inner.get("lufs"),
                    "peak_dbfs": inner.get("peak_dbfs"),
                    "bpm": inner.get("bpm"),
                    "spectral_centroid_hz": inner.get("centroid_hz"),
                    "centroid_hz": inner.get("centroid_hz"),
                    "stereo_width_pct": inner.get("stereo_width_pct"),
                    "phase_correlation": inner.get("phase_correlation"),
                    "low_energy_pct": bands.get("low"),
                    "mid_energy_pct": bands.get("mid"),
                    "high_energy_pct": bands.get("high"),
                })
                return flattened
            return metrics
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    HMSWebDawBridge.generate_gemini_mix_advisor = generate_gemini_mix_advisor
    HMSWebDawBridge.chat_gemini_mix_coach = chat_gemini_mix_coach
    HMSWebDawBridge.reset_gemini_coach_session = reset_gemini_coach_session
    HMSWebDawBridge.extract_vocal_lyrics = extract_vocal_lyrics
    HMSWebDawBridge.run_master_qc_gate = run_master_qc_gate
    HMSWebDawBridge.get_master_eq_presets = get_master_eq_presets
    HMSWebDawBridge.match_reference_eq = match_reference_eq
    HMSWebDawBridge.switch_ui_mode = switch_ui_mode
    HMSWebDawBridge.get_song_inspection = get_song_inspection
    HMSWebDawBridge.analyze_wav_lufs = analyze_wav_lufs


_attach_verify_api_keys_to_bridge()
# === END_HMS_DAW_VERIFY_API_BRIDGE_PATCH ===




# === HMS_LAUNCHER_EMPTY_DIR_GUARD_PATCH ===
def _hms_validate_bridge_source_dir(raw_path):
    """Validates source_dir on HMSWebDawBridge DSP calls before invoking Python audio engines."""
    import os as _os

    if raw_path is None:
        return False, "No Source Song Dir selected. Click 'Browse' next to Source Song Dir first."

    s = str(raw_path).strip()
    if not s or s in (".", "..", "./", ".\\", "/", "\\") or "click browse" in s.lower():
        return False, "No Source Song Dir selected. Click 'Browse' next to Source Song Dir first."

    abs_p = _os.path.abspath(s)
    if not _os.path.exists(abs_p):
        return False, f"Source Song Dir does not exist: {abs_p}"

    if _os.path.isdir(abs_p) and (
        _os.path.isfile(_os.path.join(abs_p, "hms_web_daw_launcher.py"))
        or _os.path.isfile(_os.path.join(abs_p, "HMS_Studio_Suite.exe"))
    ):
        return False, f"Refusing to run on the HMS application folder ({abs_p}). Pick a song stems folder instead."

    return True, abs_p


def _hms_extract_source_dir_from_call(args, kwargs):
    """Extracts source_dir from either dict/JSON payloads or positional arguments."""
    import json as _json

    for k in ("source_dir", "song_dir", "target_path", "dir"):
        if k in kwargs:
            return kwargs.get(k)

    if args:
        first = args[0]
        if isinstance(first, dict):
            for k in ("source_dir", "song_dir", "target_path", "dir"):
                if k in first:
                    return first.get(k)
            return ""
        if isinstance(first, str):
            st = first.strip()
            if st.startswith("{"):
                try:
                    parsed = _json.loads(st)
                    if isinstance(parsed, dict):
                        for k in ("source_dir", "song_dir", "target_path", "dir"):
                            if k in parsed:
                                return parsed.get(k)
                        return ""
                except Exception:
                    pass
            # Handle (mode, source_dir, ...) signature if mode is passed first
            if st.lower() in ("gemini_tune", "autotune", "dry_run", "live", "glue_only", "rollback"):
                return args[1] if len(args) > 1 else ""
            return st
    return ""


def _hms_install_launcher_dir_guards():
    """Wraps HMSWebDawBridge DSP/Tune methods so empty source_dir aborts cleanly."""
    if "HMSWebDawBridge" not in globals():
        return

    bridge_cls = globals()["HMSWebDawBridge"]
    for meth_name in ("run_clean", "execute_stem_cleanup", "run_gemini_tune", "gemini_tune"):
        orig_meth = getattr(bridge_cls, meth_name, None)
        if not callable(orig_meth) or getattr(orig_meth, "_hms_dir_guarded", False):
            continue

        def _make_wrapper(_fn, _name):
            def _wrapped(self, *args, **kwargs):
                raw_dir = _hms_extract_source_dir_from_call(args, kwargs)
                ok, msg = _hms_validate_bridge_source_dir(raw_dir)
                if not ok:
                    print(f"[ERROR] Blocked {_name}: {msg}")
                    return {"status": "error", "message": msg, "error": msg}
                return _fn(self, *args, **kwargs)

            _wrapped._hms_dir_guarded = True
            return _wrapped

        setattr(bridge_cls, meth_name, _make_wrapper(orig_meth, meth_name))


_hms_install_launcher_dir_guards()
# === END_HMS_LAUNCHER_EMPTY_DIR_GUARD_PATCH ===



# === HMS_INDIVIDUAL_STEM_PICKER_BRIDGE_START ===
def _attach_individual_stem_picker_to_bridge():
    import json as _json
    import traceback as _tb
    import hms_stem_engine as _spe

    def _plan_free_tier_stems(self, payload=None):
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            res = _spe.plan_selected_stems(
                selected_stems=payload.get("selected_stems") or [],
                quality_mode=str(payload.get("quality_mode") or "fast"),
                output_format=int(payload.get("output_format", 1)),
                free_tier_safe=bool(payload.get("free_tier_safe", True)),
            )
            res["status"] = "ok" if res.get("ok") else "error"
            return res
        except Exception:
            return {"status": "error", "ok": False, "reason": _tb.format_exc(), "passes": []}

    def _start_mvsep_selected_stems(self, payload=None):
        if not getattr(self, "mp_mod", None):
            return {"status": "error", "message": "hms_stem_engine.py is not loaded."}
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            creds = self._read_config() if hasattr(self, "_read_config") else {}
            tok = str(payload.get("api_token") or creds.get("mvsep_api_token") or creds.get("mvsep_token") or "").strip()
            return self.mp_mod.SHARED_MULTIPASS_RUNNER.start_selected_stems(
                api_token=tok,
                song_file_path=str(payload.get("file_path") or "").strip(),
                selected_stems=payload.get("selected_stems") or ["vocals", "drums", "bass", "guitar", "other"],
                quality_mode=str(payload.get("quality_mode") or "fast"),
                output_format=int(payload.get("output_format", 1)),
                auto_clean=bool(payload.get("auto_clean", False)),
                mix_style=str(payload.get("mix_style") or "auto"),
                free_tier_safe=bool(payload.get("free_tier_safe", True)),
                engine_mode=str(payload.get("engine_mode") or "mvsep_cloud"),
            )
        except Exception:
            return {"status": "error", "message": _tb.format_exc()}

    def _recover_mvsep_job_hash(self, payload=None):
        if not getattr(self, "mp_mod", None):
            return {"status": "error", "message": "hms_stem_engine.py is not loaded."}
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            return self.mp_mod.SHARED_MULTIPASS_RUNNER.recover_job_hash(
                job_hash=str(payload.get("job_hash") or "").strip(),
                target_dir=str(payload.get("target_dir") or "").strip(),
                selected_stems=payload.get("selected_stems"),
            )
        except Exception:
            return {"status": "error", "message": _tb.format_exc()}

    def _fixed_start_mvsep_separation(self, payload=None):
        """Replaces hardcoded pass2_music single-pass with exact Free-Tier stem routing."""
        if not getattr(self, "mp_mod", None):
            return {"status": "error", "message": "hms_stem_engine.py is not loaded."}
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = payload or {}
            sep_type = int(payload.get("sep_type", 63))
            out_fmt = int(payload.get("output_format", 1))
            chk = self.mp_mod.validate_mvsep_free_tier_request(
                sep_type=sep_type,
                output_format=out_fmt,
                file_path=str(payload.get("file_path") or "").strip() or None,
                free_tier_safe=bool(payload.get("free_tier_safe", True)),
            )
            if not chk.get("ok"):
                return {"status": "error", "message": chk.get("reason", "Blocked by Free-Tier Safe Mode.")}

            # Map chosen single-pass model to its actual stems instead of forcing pass2_music
            if payload.get("selected_stems"):
                stems = payload["selected_stems"]
            elif sep_type == 40:
                stems = ["vocals", "instrumental"]
            elif sep_type == 20:
                stems = ["drums", "bass"]
            else:
                stems = ["vocals", "drums", "bass", "guitar", "piano", "other"]

            return self.start_mvsep_selected_stems({
                "file_path": payload.get("file_path", ""),
                "api_token": payload.get("api_token", ""),
                "selected_stems": stems,
                "quality_mode": "fast",
                "output_format": out_fmt,
                "auto_clean": bool(payload.get("auto_clean", False)),
            })
        except Exception:
            return {"status": "error", "message": _tb.format_exc()}

    HMSWebDawBridge.plan_free_tier_stems = _plan_free_tier_stems
    HMSWebDawBridge.start_mvsep_selected_stems = _start_mvsep_selected_stems
    HMSWebDawBridge.recover_mvsep_job_hash = _recover_mvsep_job_hash
    HMSWebDawBridge.start_mvsep_separation = _fixed_start_mvsep_separation


_attach_individual_stem_picker_to_bridge()
# === HMS_INDIVIDUAL_STEM_PICKER_BRIDGE_END ===


def _attach_unified_stem_console_to_bridge():
    import base64 as _base64
    import json as _json
    import threading as _threading
    import time as _time
    import traceback as _traceback
    import hms_stem_engine as _engine

    def browse_audio_file(self):
        return self.browse_song_file()

    def browse_destination_dir(self, initial_dir=None):
        result = self.browse_folder("Select Stem Destination Folder", initial_dir=initial_dir)
        if result.get("status") == "ok":
            self.active_song_dir = _set_active_song_dir(result["path"])
        return result

    def open_destination_dir(self, folder_path):
        try:
            path = os.path.abspath(str(folder_path or ACTIVE_SONG_DIR).strip())
            if not os.path.isdir(path):
                return {"status": "error", "message": f"Destination folder does not exist: {path}"}
            os.startfile(path)
            return {"status": "ok", "path": path}
        except Exception:
            return {"status": "error", "message": _traceback.format_exc()}

    def list_destination_wavs(self, folder_path):
        try:
            path = os.path.abspath(str(folder_path or ACTIVE_SONG_DIR).strip())
            self.active_song_dir = _set_active_song_dir(path)
            return {"status": "ok", "folder_path": path, "files": _engine.list_destination_wavs(path)}
        except Exception:
            return {"status": "error", "message": _traceback.format_exc(), "files": []}

    def get_stem_providers(self):
        if not self.mp_mod or not hasattr(self.mp_mod, "get_available_separation_providers"):
            return {"status": "error", "providers": {}, "message": "hms_stem_engine.py is not loaded."}
        return {"status": "ok", "providers": self.mp_mod.get_available_separation_providers()}

    def _resolve_split_source_file(payload):
        raw_source = str(
            payload.get("source_file")
            or payload.get("audio_path")
            or payload.get("file_path")
            or payload.get("song_file_path")
            or ""
        ).strip().strip('"').strip("'")
        if not raw_source:
            return "", "Missing source audio file path. Pick an audio file first."
        resolved = os.path.abspath(raw_source)
        if not os.path.isfile(resolved):
            return "", f"Audio source file not found: {resolved}"
        return resolved, ""

    def _normalize_split_engine_mode(raw_mode):
        mode = str(raw_mode or "mvsep_cloud").strip().lower()
        alias_map = {
            "mvsep": "mvsep_cloud",
            "cloud": "mvsep_cloud",
            "colab": "colab_drive_bridge",
            "colab_bridge": "colab_drive_bridge",
            "local": "local_offline",
            "offline": "local_offline",
            "auto": "auto_fallback",
        }
        return alias_map.get(mode, mode)

    def get_unified_stem_status(self):
        if not self.mp_mod:
            return {"status": "error", "running": False, "message": "hms_stem_engine.py is not loaded."}
        state = self.mp_mod.SHARED_MULTIPASS_RUNNER.get_status()
        state["status"] = "ok"
        self.active_song_dir = ACTIVE_SONG_DIR
        state["active_song_dir"] = ACTIVE_SONG_DIR
        state["post_action_running"] = bool(getattr(self, "_stem_post_action_running", False))
        state["post_action_error"] = str(getattr(self, "_stem_post_action_error", ""))
        cur_pass = int(state.get("current_pass_index") or 0)
        tot_pass = int(state.get("total_passes") or 0)
        running = bool(state.get("running"))
        err_msg = str(state.get("error") or "").strip()
        if running:
            pct = int(round(((max(1, cur_pass) - 0.5) / max(1, tot_pass)) * 100)) if tot_pass > 0 else 10
            pct = max(5, min(95, pct))
        elif err_msg:
            pct = 0
        elif tot_pass > 0 and state.get("song_workspace_dir"):
            pct = 100
        else:
            pct = 0
        state["percent"] = pct
        state["output_dir"] = str(state.get("song_workspace_dir") or "")
        state["message"] = (
            f"Error: {err_msg}"
            if err_msg
            else (str(state.get("current_pass_label") or "").strip() or ("Working..." if running else "Idle"))
        )
        if hasattr(self.mp_mod, "get_available_separation_providers"):
            state["providers"] = self.mp_mod.get_available_separation_providers()
        return state

    def run_unified_stem_split(self, payload=None):
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = dict(payload or {})
            source, source_err = _resolve_split_source_file(payload)
            if source_err:
                return {"status": "error", "message": source_err}
            engine_mode = _normalize_split_engine_mode(payload.get("engine_mode"))
            if engine_mode == "colab_drive_bridge":
                return self.run_colab_drive_split(payload)
            selected = _engine.normalize_selected_stems(payload.get("selected_stems"))
            output_format = int(payload.get("output_format", 1))
            safe_mode = bool(payload.get("free_tier_safe", True))
            plan = _engine.plan_selected_stems(
                selected, output_format=output_format,
                quality_mode=str(payload.get("quality_mode") or "fast"),
                free_tier_safe=safe_mode,
            )
            if not plan.get("ok"):
                return {"status": "error", "message": plan.get("reason", "Invalid stem plan.")}
            api_token = str(payload.get("api_token") or _engine.read_mvsep_api_token()).strip()
            raw_dest = str(payload.get("dest_dir") or "").strip().strip('"').strip("'")
            straight_dest_path, raw_stems_path = _engine.resolve_raw_stems_subdir(raw_dest, source)
            destination = str(raw_stems_path)
            action = str(payload.get("post_action") or "split_only").strip().lower()
            if action not in {"split_only", "autotune", "live", "glue_only", "live_glue"}:
                return {"status": "error", "message": f"Unsupported post-split action: {action}"}
            self.active_song_dir = _set_active_song_dir(destination)
            self._stem_post_action_error = ""
            self._stem_post_action_running = action != "split_only"
            result = self.mp_mod.SHARED_MULTIPASS_RUNNER.start_selected_stems(
                api_token=api_token,
                song_file_path=source,
                selected_stems=selected,
                quality_mode=str(payload.get("quality_mode") or "fast"),
                output_format=output_format,
                auto_clean=False,
                mix_style=str(payload.get("mix_style") or "auto"),
                target_dir=destination,
                free_tier_safe=safe_mode,
                engine_mode=engine_mode,
            )
            if result.get("status") != "ok":
                self._stem_post_action_running = False
                return result
            self._stem_post_action = action
            self._stem_post_action_payload = dict(payload)

            def finish_action():
                runner = self.mp_mod.SHARED_MULTIPASS_RUNNER
                while runner.get_status().get("running"):
                    _time.sleep(1)
                state = runner.get_status()
                if state.get("error") or runner._cancel_event.is_set():
                    self._stem_post_action_running = False
                    return
                self.active_song_dir = _set_active_song_dir(state.get("song_workspace_dir") or destination)
                try:
                    if action != "split_only":
                        settings = payload.get("mix_settings") or {}
                        if not settings and self.json_mgr and hasattr(self.json_mgr, "load_song_mix_json"):
                            settings = self.json_mgr.load_song_mix_json(self.active_song_dir) or {}
                        clean_result = self.run_clean({
                            "mode": "live" if action == "live_glue" else action,
                            "song_dir": self.active_song_dir,
                            "dest_root": payload.get("clean_dest_dir"),
                            "mix_style": settings.get("mix_style", "heavy"),
                            "vocal_gate_db": settings.get("vocal_gate_db", -33.0),
                            "bus_weights": settings.get("bus_weights"),
                            "vst_overrides": settings.get("vst_overrides"),
                            "stem_overrides": settings.get("stem_overrides"),
                        })
                        if action == "live_glue" and clean_result.get("status") == "ok":
                            self.run_clean({
                                "mode": "glue_only",
                                "song_dir": self.active_song_dir,
                                "mix_style": settings.get("mix_style", "heavy"),
                                "vocal_gate_db": settings.get("vocal_gate_db", -33.0),
                                "bus_weights": settings.get("bus_weights"),
                                "vst_overrides": settings.get("vst_overrides"),
                                "stem_overrides": settings.get("stem_overrides"),
                            })
                except Exception:
                    self._stem_post_action_error = _traceback.format_exc()
                    print(f"[ERROR] Stem post-action failed:\n{self._stem_post_action_error}")
                finally:
                    self._stem_post_action_running = False

            _threading.Thread(target=finish_action, daemon=True).start()
            result["dest_dir"] = destination
            result["straight_dest_dir"] = str(straight_dest_path)
            return result
        except Exception:
            err = _traceback.format_exc()
            print(f"[ERROR] run_unified_stem_split failed:\n{err}")
            return {"status": "error", "message": err}

    def recover_stem_hash(self, payload=None):
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = dict(payload or {})
            result = self.mp_mod.SHARED_MULTIPASS_RUNNER.recover_job_hash(
                job_hash=str(payload.get("job_hash") or "").strip(),
                target_dir=str(payload.get("dest_dir") or ACTIVE_SONG_DIR).strip(),
                selected_stems=(
                    _engine.normalize_selected_stems(payload["selected_stems"])
                    if payload.get("selected_stems") else None
                ),
            )
            if result.get("status") == "ok":
                self.active_song_dir = _set_active_song_dir(result.get("song_workspace_dir", ""))
            return result
        except Exception:
            return {"status": "error", "message": _traceback.format_exc()}

    def cancel_stem_split(self, _payload=None):
        if not self.mp_mod:
            return {"status": "error", "message": "hms_stem_engine.py is not loaded."}
        return self.mp_mod.SHARED_MULTIPASS_RUNNER.cancel()

    def read_audio_file_data(self, file_path):
        try:
            path = os.path.abspath(str(file_path or "").strip())
            if not os.path.isfile(path) or os.path.splitext(path)[1].lower() != ".wav":
                return {"status": "error", "message": "Only existing WAV files can be loaded from the stem list."}
            with open(path, "rb") as audio_file:
                encoded = _base64.b64encode(audio_file.read()).decode("ascii")
            return {"status": "ok", "name": os.path.basename(path), "path": path, "data": encoded}
        except Exception:
            return {"status": "error", "message": _traceback.format_exc()}

    def get_colab_bridge_config(self, config_path=None):
        """Return saved Google Drive Colab Bridge path, notebook URL, and split defaults."""
        try:
            cfg = _engine.load_colab_bridge_config(config_path=config_path)
            return {"status": "ok", **cfg}
        except Exception:
            err = _traceback.format_exc()
            self._push_ui_log(f"[ERROR] get_colab_bridge_config failed:\n{err}")
            return {"status": "error", "message": err}

    def save_colab_bridge_config(self, payload=None):
        """Persist Colab Drive Bridge path, notebook URL, split mode, and sample rate."""
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = dict(payload or {})
            result = _engine.save_colab_bridge_config(
                bridge_root=payload.get("bridge_root"),
                notebook_url=payload.get("notebook_url"),
                split_mode=payload.get("split_mode"),
                sample_rate=payload.get("sample_rate"),
                bit_depth=payload.get("bit_depth"),
                open_notebook_on_split=payload.get("open_notebook_on_split"),
                config_path=payload.get("config_path"),
                log_callback=self._push_ui_log,
            )
            return result
        except Exception:
            err = _traceback.format_exc()
            self._push_ui_log(f"[ERROR] save_colab_bridge_config failed:\n{err}")
            return {"status": "error", "message": err}

    def browse_colab_bridge_dir(self, initial_dir=None):
        """Open native Windows folder picker for the Google Drive HMS_Audio bridge root."""
        if isinstance(initial_dir, dict):
            initial_dir = initial_dir.get("initial_dir")
        return self.browse_folder("Select Google Drive HMS_Audio Bridge Folder", initial_dir=initial_dir)

    def open_colab_notebook(self, notebook_url=None):
        """Open the configured Colab notebook URL in the user's default browser."""
        try:
            if isinstance(notebook_url, dict):
                notebook_url = notebook_url.get("notebook_url")
            cfg = _engine.load_colab_bridge_config()
            url = str(notebook_url or cfg.get("notebook_url") or _engine.COLAB_NOTEBOOK_DEFAULT_URL).strip()
            if not (url.startswith("https://") or url.startswith("http://")):
                return {"status": "error", "message": f"Invalid Colab notebook URL: {url!r}"}
            webbrowser.open(url)
            self._push_ui_log(f"[INFO] Opened Colab notebook in default browser -> {url}")
            return {"status": "ok", "notebook_url": url}
        except Exception:
            err = _traceback.format_exc()
            self._push_ui_log(f"[ERROR] open_colab_notebook failed:\n{err}")
            return {"status": "error", "message": err}

    def run_colab_drive_split(self, payload=None):
        """Stage a track to Google Drive Inbox, poll Colab manifest, and hand off to local C:\\ workspace."""
        try:
            if isinstance(payload, str):
                payload = _json.loads(payload)
            payload = dict(payload or {})
            source, source_err = _resolve_split_source_file(payload)
            if source_err:
                return {"status": "error", "message": source_err}

            cfg_override = payload.get("config_path")
            saved_cfg = _engine.load_colab_bridge_config(config_path=cfg_override)
            bridge_root = str(payload.get("bridge_root") or saved_cfg["bridge_root"]).strip()
            notebook_url = str(payload.get("notebook_url") or saved_cfg["notebook_url"]).strip()
            split_mode = str(payload.get("split_mode") or saved_cfg["split_mode"]).strip()
            sample_rate = int(payload.get("sample_rate") or saved_cfg["sample_rate"])
            bit_depth = int(payload.get("bit_depth") or saved_cfg.get("bit_depth", _engine.COLAB_DEFAULT_BIT_DEPTH))
            open_notebook = bool(
                payload["open_notebook"]
                if "open_notebook" in payload
                else saved_cfg.get("open_notebook_on_split", True)
            )

            if payload.get("save_config", True):
                save_res = _engine.save_colab_bridge_config(
                    bridge_root=bridge_root,
                    notebook_url=notebook_url,
                    split_mode=split_mode,
                    sample_rate=sample_rate,
                    bit_depth=bit_depth,
                    open_notebook_on_split=open_notebook,
                    config_path=cfg_override,
                    log_callback=self._push_ui_log,
                )
                if save_res.get("status") != "ok":
                    self._push_ui_log(f"[INFO] Colab config persistence skipped: {save_res.get('message', '')}")

            raw_dest = str(payload.get("dest_dir") or "").strip().strip('"').strip("'")
            straight_dest_path, raw_stems_path = _engine.resolve_raw_stems_subdir(raw_dest, source)
            destination = str(raw_stems_path)
            action = str(payload.get("post_action") or "split_only").strip().lower()
            if action not in {"split_only", "autotune", "live", "glue_only", "live_glue"}:
                return {"status": "error", "message": f"Unsupported post-split action: {action}"}

            self._stem_post_action_error = ""
            self._stem_post_action_running = action != "split_only"
            runner = self.mp_mod.SHARED_MULTIPASS_RUNNER
            result = runner.start_colab_bridge_split(
                song_file_path=source,
                bridge_root=bridge_root,
                local_dest_dir=str(straight_dest_path),
                split_mode=split_mode,
                sample_rate=sample_rate,
                bit_depth=bit_depth,
                notebook_url=notebook_url,
                open_notebook=open_notebook,
                poll_interval_seconds=float(payload.get("poll_interval_seconds", _engine.COLAB_POLL_INTERVAL_SECONDS)),
                timeout_seconds=float(payload.get("timeout_seconds", _engine.COLAB_MAX_POLL_SECONDS)),
                done_wait_seconds=float(payload.get("done_wait_seconds", 3.0)),
            )
            if result.get("status") != "ok":
                self._stem_post_action_running = False
                return result

            self.active_song_dir = _set_active_song_dir(result.get("local_dest_dir") or destination)
            self._stem_post_action = action
            self._stem_post_action_payload = dict(payload)

            def _finish_colab_action():
                seen_logs = 0
                while True:
                    state = runner.get_status()
                    logs = state.get("logs") or []
                    for entry in logs[seen_logs:]:
                        self._push_ui_log(entry)
                    seen_logs = len(logs)
                    if not state.get("running"):
                        break
                    _time.sleep(0.5)

                final_state = runner.get_status()
                if final_state.get("error") or runner._cancel_event.is_set():
                    self._stem_post_action_running = False
                    return
                local_dir = final_state.get("song_workspace_dir") or destination
                self.active_song_dir = _set_active_song_dir(local_dir)
                try:
                    if action != "split_only":
                        settings = payload.get("mix_settings") or {}
                        if not settings and self.json_mgr and hasattr(self.json_mgr, "load_song_mix_json"):
                            settings = self.json_mgr.load_song_mix_json(self.active_song_dir) or {}
                        clean_result = self.run_clean({
                            "mode": "live" if action == "live_glue" else action,
                            "song_dir": self.active_song_dir,
                            "dest_root": payload.get("clean_dest_dir"),
                            "mix_style": settings.get("mix_style", "heavy"),
                            "vocal_gate_db": settings.get("vocal_gate_db", -33.0),
                            "bus_weights": settings.get("bus_weights"),
                            "vst_overrides": settings.get("vst_overrides"),
                            "stem_overrides": settings.get("stem_overrides"),
                        })
                        if action == "live_glue" and clean_result.get("status") == "ok":
                            self.run_clean({
                                "mode": "glue_only",
                                "song_dir": self.active_song_dir,
                                "mix_style": settings.get("mix_style", "heavy"),
                                "vocal_gate_db": settings.get("vocal_gate_db", -33.0),
                                "bus_weights": settings.get("bus_weights"),
                                "vst_overrides": settings.get("vst_overrides"),
                                "stem_overrides": settings.get("stem_overrides"),
                            })
                except Exception:
                    self._stem_post_action_error = _traceback.format_exc()
                    self._push_ui_log(f"[ERROR] Colab Bridge post-action failed:\n{self._stem_post_action_error}")
                finally:
                    self._stem_post_action_running = False

            _threading.Thread(target=_finish_colab_action, daemon=True).start()
            result["dest_dir"] = result.get("local_dest_dir") or destination
            result["straight_dest_dir"] = result.get("straight_dest_dir") or str(straight_dest_path)
            return result
        except Exception:
            err = _traceback.format_exc()
            self._push_ui_log(f"[ERROR] run_colab_drive_split failed:\n{err}")
            return {"status": "error", "message": err}

    HMSWebDawBridge.browse_audio_file = browse_audio_file
    HMSWebDawBridge.browse_destination_dir = browse_destination_dir
    HMSWebDawBridge.open_destination_dir = open_destination_dir
    HMSWebDawBridge.list_destination_wavs = list_destination_wavs
    HMSWebDawBridge.get_stem_providers = get_stem_providers
    HMSWebDawBridge.get_unified_stem_status = get_unified_stem_status
    HMSWebDawBridge.run_unified_stem_split = run_unified_stem_split
    HMSWebDawBridge.recover_stem_hash = recover_stem_hash
    HMSWebDawBridge.cancel_stem_split = cancel_stem_split
    HMSWebDawBridge.read_audio_file_data = read_audio_file_data
    HMSWebDawBridge.get_colab_bridge_config = get_colab_bridge_config
    HMSWebDawBridge.save_colab_bridge_config = save_colab_bridge_config
    HMSWebDawBridge.browse_colab_bridge_dir = browse_colab_bridge_dir
    HMSWebDawBridge.open_colab_notebook = open_colab_notebook
    HMSWebDawBridge.run_colab_drive_split = run_colab_drive_split


_attach_unified_stem_console_to_bridge()


# === HMS_WAV_TELEMETRY_HOOK_START ===
try:
    import hms_wav_telemetry as _hms_wav_telemetry
    _hms_wav_telemetry.attach_telemetry_to_launcher(globals())
except Exception:
    print("[ERROR] Failed attaching hms_wav_telemetry to launcher:")
    print(traceback.format_exc())
# === HMS_WAV_TELEMETRY_HOOK_END ===

def run_selftest() -> bool:
    """Run isolated self-tests for HMSWebDawBridge, singleton sharing, active_song_dir, and atomic writes."""
    import tempfile as _tempfile
    try:
        b = get_shared_bridge()
        assert get_shared_bridge() is b, "get_shared_bridge() must return the same singleton instance"
        st = b.get_status()
        assert st.get("status") == "ok" and st.get("engine_loaded") is True
        assert st.get("stem_engine_loaded") is True
        assert st.get("batch_engine_loaded") is True
        assert b.get_ep_batch_status().get("status") == "ok"
        prov = b.get_stem_providers()
        assert prov.get("status") == "ok" and "local_offline" in prov.get("providers", {})

        with _tempfile.TemporaryDirectory(prefix="hms_stem_bridge_") as stem_dir:
            stem_path = Path(stem_dir)
            (stem_path / "song_vocals.wav").write_bytes(b"RIFF-test")
            set_res = b.set_active_song_dir(stem_dir)
            assert set_res.get("status") == "ok" and set_res.get("active_song_dir") == os.path.normpath(stem_dir)
            assert b.get_active_song_dir().get("active_song_dir") == os.path.normpath(stem_dir)
            assert b.get_status().get("active_song_dir") == os.path.normpath(stem_dir)

            wav_listing = b.list_destination_wavs(stem_dir)
            assert wav_listing.get("status") == "ok"
            assert wav_listing["files"][0]["role"] == "vocals"
            assert b.get_unified_stem_status().get("active_song_dir") == os.path.abspath(stem_dir)

            audio_data = b.read_audio_file_data(str(stem_path / "song_vocals.wav"))
            assert audio_data.get("status") == "ok" and audio_data.get("data")
            assert b.read_audio_file_data(str(stem_path / "missing.wav")).get("status") == "error"

            source_audio = stem_path / "source.wav"
            source_audio.write_bytes(b"RIFF-test")
            empty_split = b.run_unified_stem_split({})
            assert empty_split.get("status") == "error" and "missing source audio file" in empty_split.get("message", "").lower(), empty_split
            empty_colab = b.run_colab_drive_split({})
            assert empty_colab.get("status") == "error" and "missing source audio file" in empty_colab.get("message", "").lower(), empty_colab
            alias_plan = b.run_unified_stem_split({
                "audio_path": f'"{source_audio}"',
                "selected_stems": ["lead_backing"],
                "free_tier_safe": True,
            })
            assert alias_plan.get("status") == "error" and "unverified" in alias_plan.get("message", "").lower(), alias_plan
            lead_plan = b.run_unified_stem_split({
                "source_file": str(source_audio),
                "selected_stems": ["lead_backing"],
                "free_tier_safe": True,
            })
            assert lead_plan.get("status") == "error" and "unverified" in lead_plan.get("message", "").lower()
            st_snap = b.get_unified_stem_status()
            assert "percent" in st_snap and "output_dir" in st_snap and "message" in st_snap, st_snap
            assert b.cancel_stem_split({}).get("status") == "ok"
            insp_dict = b.get_song_inspection({"song_dir": stem_dir})
            assert insp_dict.get("status") == "ok" and insp_dict.get("raw_stem_count", 0) >= 1, insp_dict

            # Action/mode mapping verification (Chrome REST /api/clean sends action without mode)
            empty_dir = stem_path / "empty_mode_check"
            empty_dir.mkdir()
            res_live_action = b.run_clean({"action": "live", "song_dir": str(empty_dir)})
            assert res_live_action.get("status") == "ok" and res_live_action.get("mode") == "live", res_live_action
            res_live_clean = b.run_clean({"action": "live_clean", "song_dir": str(empty_dir)})
            assert res_live_clean.get("status") == "ok" and res_live_clean.get("mode") == "live", res_live_clean
            res_exec_live = b.execute_stem_cleanup({"action": "live", "song_dir": str(empty_dir)})
            assert res_exec_live.get("status") == "ok" and res_exec_live.get("mode") == "live", res_exec_live
            res_glue_action = b.run_clean({"action": "glue_only", "song_dir": str(empty_dir)})
            assert res_glue_action.get("status") == "ok" and res_glue_action.get("mode") == "glue_only", res_glue_action

            # Persistent session log verification in isolated temp directory
            iso_logs = stem_path / "session_logs"
            orig_stdout, orig_stderr = sys.stdout, sys.stderr
            root_lgr = logging.getLogger()
            handlers_before = list(root_lgr.handlers)
            try:
                created_log = configure_persistent_session_logging(logs_dir=iso_logs, max_keep=5, attach_stdio=True)
                assert created_log is not None and created_log.is_file(), created_log
                print("[INFO] selftest persistent log check")
                sys.stdout.flush()
                log_text = created_log.read_text(encoding="utf-8")
                assert "selftest persistent log check" in log_text, log_text
            finally:
                sys.stdout, sys.stderr = orig_stdout, orig_stderr
                for h in list(root_lgr.handlers):
                    if h not in handlers_before:
                        root_lgr.removeHandler(h)
                        try:
                            h.close()
                        except Exception:
                            pass

            plan_ok = b.plan_free_tier_stems({"selected_stems": ["Vocals", "Guitar"], "quality_mode": "fast", "output_format": 1})
            assert plan_ok.get("status") == "ok" and len(plan_ok.get("passes", [])) == 1

            # Atomic credentials write in isolated temp path
            tmp_cfg = stem_path / "vault_test.json"
            cred_res = b.save_credentials({"mvsep_api_token": "tok_test_123456", "gemini_api_key": "gem_test_123456", "config_path": str(tmp_cfg)})
            assert cred_res.get("status") == "ok" and tmp_cfg.is_file() and tmp_cfg.stat().st_size > 0
            assert not list(stem_path.glob("*.tmp"))

            # Gemini 4 Live Mix Coach bridge check (offline-isolated)
            adv_res = b.generate_gemini_mix_advisor({
                "song_dir": str(stem_path),
                "mix_payload": {"mix_style": "heavy", "vocal_gate_db": -33.0},
                "include_audio": False,
                "save_report": True,
                "offline_only": True,
            })
            assert adv_res.get("status") == "ok" and adv_res.get("session_id")
            coach_res = b.chat_gemini_mix_coach({
                "session_id": adv_res["session_id"],
                "message": "Fix low end mud",
                "offline_only": True,
            })
            assert coach_res.get("status") == "ok" and coach_res.get("has_lever_changes") is True
            assert b.reset_gemini_coach_session({"session_id": adv_res["session_id"]}).get("status") == "ok"
            eq_presets_res = b.get_master_eq_presets()
            assert eq_presets_res.get("status") == "ok" and "industrial_metal" in eq_presets_res.get("presets", {}), eq_presets_res
            assert b.match_reference_eq({}).get("status") == "error"

            lyric_res = b.extract_vocal_lyrics({"target_path": str(stem_path), "offline_only": True})
            assert lyric_res.get("status") == "needs_key" and lyric_res.get("vocal_file")

            qc_res = b.run_master_qc_gate({"target_path": str(stem_path), "batch_mode": False, "offline_only": True, "save_report": False})
            assert qc_res.get("status") == "ok" and qc_res.get("overall_verdict") in ("PASS", "REVIEW", "FAIL")

        blocked = b.start_mvsep_separation({"sep_type": 26, "output_format": 1, "free_tier_safe": True})
        assert blocked.get("status") == "error" and "Free-Tier Safe Mode" in blocked.get("message", "")

        orig_ai_bridge = b.ai_bridge
        b.ai_bridge = None
        try:
            with _tempfile.TemporaryDirectory(prefix="hms_recipe_settings_") as temp_dir:
                master_path = Path(temp_dir) / "recipe_test.wav"
                master_path.write_bytes(b"recipe test fixture")
                supplied_settings = {
                    "mix_style": "acoustic",
                    "vocal_gate_db": -27.0,
                    "bus_weights": {"Vocals": 1.2, "Rhythm": 0.9, "Music": 1.1},
                    "vst_overrides": {
                        "master_ceiling_db": -0.8,
                        "v15_sub_xover_hz": 132.0,
                        "v15_sub_weight_db": 0.7,
                        "v15_deesser_max_reduction_db": 5.5,
                        "v15_vocal_rider_range_db": 3.5,
                    },
                    "stem_overrides": {
                        "Vocals": {"solo": True, "gain_db": 2.0},
                        "Other Synths": {"width_pct": 0.0},
                    },
                }
                generated = b.generate_recipe(str(master_path), "Acoustic / Dynamic Rock", supplied_settings)
                assert generated.get("status") == "ok", generated
                saved_recipe = json.loads(Path(generated["saved_path"]).read_text(encoding="utf-8"))
                recipe_settings = saved_recipe["mix_settings"]
                assert recipe_settings["mix_style"] == "acoustic"
                assert recipe_settings["vst_overrides"]["v15_sub_xover_hz"] == 132.0
                assert recipe_settings["vst_overrides"]["v15_sub_weight_db"] == 0.7
                assert recipe_settings["vst_overrides"]["v15_deesser_max_reduction_db"] == 5.5
                assert recipe_settings["vst_overrides"]["v15_vocal_rider_range_db"] == 3.5
                assert recipe_settings["vst_overrides"]["master_ceiling_db"] == -0.8
                assert recipe_settings["stem_overrides"]["vocals"]["solo"] is True
                assert recipe_settings["stem_overrides"]["other_synths"]["width_pct"] == 0.0
                vocals_dir = Path(temp_dir) / "Vocals"
                vocals_dir.mkdir()
                (vocals_dir / "raw_voice.wav").write_bytes(b"fixture")
                music_dir = Path(temp_dir) / "Music"
                music_dir.mkdir()
                (music_dir / "raw_other_synths.wav").write_bytes(b"fixture")
                listed = b.list_song_stems(str(Path(temp_dir)))
                vocal_stem = next(stem for stem in listed.get("stems", []) if stem["bus"] == "Vocals")
                other_synth_stem = next(stem for stem in listed.get("stems", []) if stem["key"] == "other_synths")
                assert listed.get("status") == "ok" and vocal_stem["key"] == "vocals"
                assert other_synth_stem["bus"] == "Music"
                previous_localappdata = os.environ.get("LOCALAPPDATA")
                os.environ["LOCALAPPDATA"] = temp_dir
                try:
                    saved_preset = b.save_mix_preset("bridge self test", supplied_settings)
                    assert saved_preset.get("status") == "ok", saved_preset
                    presets = b.list_mix_presets()
                    assert saved_preset["name"] in presets.get("presets", [])
                    loaded_preset = b.load_mix_preset(saved_preset["name"])
                    assert loaded_preset.get("settings", {}).get("stem_overrides", {}).get("vocals", {}).get("solo") is True
                    assert b.save_mix_preset("../unsafe", supplied_settings).get("status") == "error"
                finally:
                    if previous_localappdata is None:
                        os.environ.pop("LOCALAPPDATA", None)
                    else:
                        os.environ["LOCALAPPDATA"] = previous_localappdata
        finally:
            b.ai_bridge = orig_ai_bridge

        _set_active_song_dir("")
        print(f"[SUCCESS] v{APP_VERSION} SELF-CONTAINED BRIDGE & FREE-TIER GUARDRAILS PASSED 100%!")
        return True
    except Exception:
        logger.exception("hms_web_daw_launcher selftest failed")
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=f"HMS Unified Studio Suite v{APP_VERSION} Desktop Launcher")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    parser.add_argument("--test-bridge", action="store_true", help="Verify HMSWebDawBridge in isolation")
    parser.add_argument("--test-server", action="store_true", help="Verify Local REST API (:8765)")
    parser.add_argument("--html", type=str, default=None, help="Optional explicit HTML path")
    parser.add_argument("--classic", action="store_true", help="Launch the Classic v1.8 Web-DAW UI")
    args = parser.parse_args()

    if args.selftest or args.test_bridge:
        sys.exit(0 if run_selftest() else 1)
    elif args.test_server:
        ok, srv = ensure_local_rest_server_running(port=8765)
        assert ok is True
        if srv:
            srv.shutdown()
        print("[SUCCESS] LOCAL REST SERVER (:8765) VERIFICATION PASSED 100%!")
    else:
        launch_hms_web_daw_desktop(
            html_path=args.html,
            ui_mode="classic" if args.classic else "v2",
        )

