"""Runtime path resolver decoupling read-only install directories from writable user data.

Ensures HMS Unified Studio Suite works cleanly whether run from a git checkout
or installed in a read-only Windows directory such as ``C:\\Program Files\\HMS Studio Suite``.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

DEFAULT_APP_NAME = "HMS Studio Suite"
RUNTIME_UI_SUBDIR = "runtime_ui"
CANONICAL_UI_HTML_NAME = "337_west_hms_unified_studio_web_daw_v1.4.html"


def _probe_directory_writable(directory: Path) -> bool:
    """Create ``directory`` if needed and verify atomic file creation inside it.

    Args:
        directory: Candidate writable directory path.

    Returns:
        ``True`` if the directory exists and permits creating, flushing, fsyncing,
        and removing a temporary probe file; ``False`` otherwise.
    """
    probe_path = directory / f".write_probe_{os.getpid()}_{time.time_ns()}.tmp"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with probe_path.open("wb") as fh:
            fh.write(b"ok")
            fh.flush()
            os.fsync(fh.fileno())
        if not probe_path.is_file() or probe_path.stat().st_size <= 0:
            return False
        probe_path.unlink()
        return True
    except OSError as exc:
        logger.warning("Directory write probe failed for %s: %s", directory, exc)
        if probe_path.exists():
            try:
                probe_path.unlink()
            except OSError:
                pass
        return False


def resolve_writable_runtime_ui_dir(
    app_name: str = DEFAULT_APP_NAME,
    local_appdata_override: Optional[str] = None,
) -> Path:
    """Resolve and verify a writable directory for runtime-generated Web-DAW HTML.

    Always targets ``%LOCALAPPDATA%\\<app_name>\\runtime_ui`` first and falls back
    to ``<tempdir>\\<app_name>\\runtime_ui`` if ``%LOCALAPPDATA%`` is unavailable
    or read-only. Never returns an install or bundle directory.

    Args:
        app_name: Application folder name under ``%LOCALAPPDATA%`` or tempdir.
        local_appdata_override: Optional root override for isolated tests.

    Returns:
        Verified writable ``Path`` to the ``runtime_ui`` directory.

    Raises:
        PermissionError: If neither ``%LOCALAPPDATA%`` nor ``tempfile.gettempdir()``
            is writable.
    """
    local_appdata = (
        local_appdata_override
        or os.environ.get("LOCALAPPDATA")
        or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    )
    candidates = [
        Path(os.path.normpath(os.path.join(local_appdata, app_name, RUNTIME_UI_SUBDIR))),
        Path(os.path.normpath(os.path.join(tempfile.gettempdir(), app_name, RUNTIME_UI_SUBDIR))),
    ]
    for idx, candidate in enumerate(candidates):
        if _probe_directory_writable(candidate):
            if idx > 0:
                logger.warning(
                    "Primary %%LOCALAPPDATA%% runtime_ui dir unavailable; using temp fallback: %s",
                    candidate,
                )
            return candidate.resolve()
    raise PermissionError(
        f"Unable to locate a writable runtime_ui directory (tried: {[str(c) for c in candidates]})"
    )


def resolve_hms_runtime_paths(
    app_name: str = DEFAULT_APP_NAME,
    local_appdata_override: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Resolve read-only application bundle paths and writable Windows user-data paths.

    Args:
        app_name: Folder name inside ``%LOCALAPPDATA%`` for writable studio data.
        local_appdata_override: Optional writable root override (used by isolated tests).

    Returns:
        Dictionary of verified absolute paths, or ``None`` if write verification fails.
    """
    print("=" * 72)
    print(f"[RUN] Resolving runtime & installer paths for: {app_name}")
    print("=" * 72)

    try:
        if getattr(sys, "frozen", False):
            exe_dir = os.path.dirname(os.path.abspath(sys.executable))
            bundle_dir = getattr(sys, "_MEIPASS", exe_dir)
            install_dir = exe_dir
            print(f"[INFO] Running in FROZEN mode. exe_dir={exe_dir}")
        else:
            install_dir = os.path.dirname(os.path.abspath(__file__))
            bundle_dir = install_dir
            print(f"[INFO] Running in SCRIPT mode. install_dir={install_dir}")

        candidate_html_paths = [
            os.path.join(bundle_dir, CANONICAL_UI_HTML_NAME),
            os.path.join(install_dir, CANONICAL_UI_HTML_NAME),
        ]
        html_path = next((p for p in candidate_html_paths if os.path.isfile(p)), candidate_html_paths[0])
        html_exists = os.path.isfile(html_path)
        print(f"[INFO] Resolved Web-DAW HTML path: {html_path} (exists={html_exists})")

        local_appdata = (
            local_appdata_override
            or os.environ.get("LOCALAPPDATA")
            or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        )
        user_data_dir = os.path.normpath(os.path.join(local_appdata, app_name))
        rollback_vault_dir = os.path.join(user_data_dir, "_HMS_Rollback_Vault")
        logs_dir = os.path.join(user_data_dir, "logs")
        presets_dir = os.path.join(user_data_dir, "presets")
        models_dir = os.path.join(user_data_dir, "audio_separator_models")
        runtime_ui_dir = os.path.join(user_data_dir, RUNTIME_UI_SUBDIR)
        webview_cache_dir = os.path.join(user_data_dir, "WebView2Cache")
        os.makedirs(webview_cache_dir, exist_ok=True)
        os.environ.setdefault("WEBVIEW2_USER_DATA_FOLDER", webview_cache_dir)

        config_path = os.path.normpath(os.path.join(os.path.expanduser("~"), ".mvsep_hms_config.json"))

        for folder in (
            user_data_dir,
            rollback_vault_dir,
            logs_dir,
            presets_dir,
            models_dir,
            runtime_ui_dir,
        ):
            os.makedirs(folder, exist_ok=True)
            print(f"[INFO] Verified writable directory: {folder}")

        if not _probe_directory_writable(Path(logs_dir)):
            raise PermissionError(f"Write-permission probe failed inside {logs_dir}")
        print("[SUCCESS] Write-permission probe passed inside %LOCALAPPDATA%.")

        paths: Dict[str, Any] = {
            "is_frozen": bool(getattr(sys, "frozen", False)),
            "install_dir": install_dir,
            "bundle_dir": bundle_dir,
            "html_path": html_path,
            "html_exists": html_exists,
            "user_data_dir": user_data_dir,
            "rollback_vault_dir": rollback_vault_dir,
            "logs_dir": logs_dir,
            "presets_dir": presets_dir,
            "models_dir": models_dir,
            "runtime_ui_dir": runtime_ui_dir,
            "config_path": config_path,
        }
        print("[SUCCESS] All HMS runtime paths resolved cleanly.")
        return paths
    except Exception:
        logger.exception("Failed while resolving HMS runtime paths")
        print("[ERROR] Failed while resolving HMS runtime paths:")
        print(traceback.format_exc())
        return None


def run_selftest() -> bool:
    """Run isolated runtime path resolution checks inside ``tempfile.TemporaryDirectory()``."""
    print("[RUN] hms_runtime_paths self-test")
    try:
        with tempfile.TemporaryDirectory(prefix="hms_runtime_paths_test_") as tmp:
            resolved = resolve_hms_runtime_paths(
                app_name="HMS Studio Suite SelfTest",
                local_appdata_override=tmp,
            )
            assert resolved is not None, "resolve_hms_runtime_paths returned None"
            assert resolved["html_exists"] is True
            assert Path(resolved["html_path"]).name == CANONICAL_UI_HTML_NAME
            for key in (
                "user_data_dir",
                "rollback_vault_dir",
                "logs_dir",
                "presets_dir",
                "models_dir",
                "runtime_ui_dir",
            ):
                assert os.path.isdir(resolved[key]), f"Missing dir for {key}: {resolved[key]}"
            assert not list(Path(resolved["logs_dir"]).glob(".write_probe*.tmp"))

            # Verify resolve_writable_runtime_ui_dir returns %LOCALAPPDATA% override path
            ui_dir = resolve_writable_runtime_ui_dir(
                app_name="HMS Studio Suite SelfTest",
                local_appdata_override=tmp,
            )
            assert ui_dir == Path(resolved["runtime_ui_dir"]).resolve()

            # Verify fallback to tempfile.gettempdir() when primary root is unwritable (file path)
            blocker_file = Path(tmp) / "not_a_directory"
            blocker_file.write_text("readonly-blocker", encoding="utf-8")
            fallback_app = f"HMS_SelfTest_Fallback_{os.getpid()}"
            fallback_dir = resolve_writable_runtime_ui_dir(
                app_name=fallback_app,
                local_appdata_override=str(blocker_file),
            )
            expected_temp_parent = Path(tempfile.gettempdir()).resolve()
            assert fallback_dir.is_dir()
            assert str(fallback_dir).lower().startswith(str(expected_temp_parent).lower())
            try:
                fallback_dir.rmdir()
                fallback_dir.parent.rmdir()
            except OSError:
                pass
        print("[SUCCESS] hms_runtime_paths self-test PASSED 100%.")
        return True
    except Exception:
        logger.exception("hms_runtime_paths self-test failed")
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HMS Runtime Path Resolver")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    args = parser.parse_args()
    if args.selftest:
        sys.exit(0 if run_selftest() else 1)
    result = resolve_hms_runtime_paths()
    sys.exit(0 if result else 1)
