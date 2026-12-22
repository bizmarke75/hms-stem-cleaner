"""Canonical Chrome / Browser launcher for HMS Unified Studio Suite (:8765).

Delegates all HTTP serving, REST routes, WAV byte-range streaming, and UI
resolution to the single canonical server in ``hms_ai_api_bridge.py`` serving
``337_west_hms_unified_studio_web_daw_v1.4.html``.
"""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import Optional

import requests

logger = logging.getLogger(__name__)

HMS_REPO_DIR = str(Path(__file__).resolve().parent)
if os.path.isdir(HMS_REPO_DIR) and HMS_REPO_DIR not in sys.path:
    sys.path.insert(0, HMS_REPO_DIR)

import hms_ai_api_bridge as api_bridge
import hms_web_daw_launcher as daw_launcher


def find_chrome_exe() -> Optional[str]:
    """Locate Google Chrome on Windows if installed."""
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def resolve_canonical_html_path() -> str:
    """Return the path to the single canonical Web-DAW HTML file."""
    return daw_launcher.resolve_v1_4_ui_html()


def _is_canonical_server_online(host: str, port: int) -> bool:
    try:
        resp = requests.get(f"http://{host}:{port}/health", timeout=1.5)
        return resp.status_code == 200 and bool(resp.json().get("canonical_ui"))
    except Exception:
        return False


def launch_browser_daw(port: int = 8765, open_browser: bool = True) -> bool:
    """Ensure the canonical ``:8765`` server is running and open the Web-DAW in Chrome/browser."""
    session_log = daw_launcher.configure_persistent_session_logging()
    if session_log:
        print(f"[INFO] Persistent session log active -> {session_log}")
    host = "127.0.0.1"
    url = f"http://{host}:{port}/"
    server = None

    if _is_canonical_server_online(host, port):
        print(f"[SUCCESS] Canonical HMS Web-DAW server already online at {url}")
    else:
        server, _ = api_bridge.start_local_hms_api_server(host=host, port=port)
        if server is None:
            print(f"[ERROR] Could not bind canonical HMS server on {host}:{port}.")
            return False
        time.sleep(0.25)

    if open_browser:
        chrome_bin = find_chrome_exe()
        if chrome_bin:
            print(f"[RUN] Opening Google Chrome Studio Window -> {url}")
            subprocess.Popen([chrome_bin, f"--app={url}", "--start-maximized"])
        else:
            webbrowser.open(url)

    if server is not None:
        print("=" * 75)
        print(f"[INFO] HMS Unified Studio Suite is live at {url}")
        print("       Keep this terminal running while using the browser DAW (Ctrl+C to stop).")
        print("=" * 75)
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            server.shutdown()
            server.server_close()
    return True


def run_selftest() -> bool:
    """Verify canonical HTML resolution and ephemeral HTTP serving via ``hms_ai_api_bridge``."""
    print("[RUN] launch_chrome_web_daw self-test")
    srv = None
    try:
        html_path = Path(resolve_canonical_html_path())
        assert html_path.is_file(), html_path
        assert html_path.name in (
            "337_west_hms_unified_studio_web_daw_v1.4.html",
            "_hms_web_daw_telemetry_runtime.html",
        ), html_path

        srv, _ = api_bridge.start_local_hms_api_server(host="127.0.0.1", port=0, log_callback=lambda _: None)
        assert srv is not None, "Failed starting canonical ephemeral server"
        port = srv.server_address[1]
        base = f"http://127.0.0.1:{port}"

        health = requests.get(f"{base}/health", timeout=5)
        assert health.status_code == 200 and health.json().get("canonical_ui") is True

        root_page = requests.get(f"{base}/", timeout=5)
        assert root_page.status_code == 200
        assert "HMS_UNIFIED_STEM_CONSOLE_V1_START" in root_page.text
        assert "HMS_EP_BATCH_PANEL_V1_START" in root_page.text

        print("[SUCCESS] launch_chrome_web_daw self-test PASSED 100%.")
        return True
    except Exception:
        logger.exception("launch_chrome_web_daw self-test failed")
        return False
    finally:
        if srv is not None:
            srv.shutdown()
            srv.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="HMS Unified Studio Suite Browser Launcher (:8765)")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    parser.add_argument("--test", action="store_true", help="Alias for --selftest")
    parser.add_argument("--port", type=int, default=8765, help="Local HTTP server port (default 8765)")
    args = parser.parse_args()

    if args.selftest or args.test:
        sys.exit(0 if run_selftest() else 1)

    ok = launch_browser_daw(port=args.port, open_browser=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
