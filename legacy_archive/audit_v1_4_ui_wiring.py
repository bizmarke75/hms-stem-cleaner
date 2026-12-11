"""
Modular UI & Launcher Wiring Audit for HMS Unified Studio Suite (v1.4).
Checks which HTML file hms_web_daw_launcher.py loads, verifies whether
collapsible panes and Free-Tier MVSep UI markers exist inside each HTML file,
and inspects patch_web_daw_free_tier_ui.py.
"""

import py_compile
import re
import traceback
from datetime import datetime
from pathlib import Path


def inspect_launcher_html_target(repo_dir: Path) -> list:
    """
    Scans hms_web_daw_launcher.py for .html file targets and reports on-disk sizes.

    Args:
        repo_dir: Path to C:\\github\\projects\\hms-stem-cleaner.
    Returns:
        List of existing candidate HTML Path objects found in repo_dir.
    """
    print(f"[RUN] Inspecting launcher HTML target selection in: {repo_dir}")
    candidates = [
        repo_dir / "337_west_hms_unified_studio_web_daw_v1.4.html",
        repo_dir / "hms_web_daw.html",
    ]
    existing_htmls = []

    try:
        launcher_path = repo_dir / "hms_web_daw_launcher.py"
        if not launcher_path.exists() or launcher_path.stat().st_size == 0:
            print(f"[ERROR] Launcher missing or 0 bytes: {launcher_path}")
        else:
            lines = launcher_path.read_text(encoding="utf-8", errors="replace").splitlines()
            html_refs = [
                (idx, line.strip())
                for idx, line in enumerate(lines, start=1)
                if ".html" in line.lower()
            ]
            print(f"[INFO] Found {len(html_refs)} '.html' reference(s) in hms_web_daw_launcher.py:")
            for line_num, text in html_refs:
                print(f"       Line {line_num}: {text}")

        # Report size and last-modified timestamp for both main and fallback HTML files
        for html_file in candidates:
            if html_file.exists():
                stat = html_file.stat()
                mtime = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                print(f"[INFO] Found HTML: {html_file.name} | {stat.st_size:,} bytes | modified {mtime}")
                existing_htmls.append(html_file)
            else:
                print(f"[INFO] Missing HTML: {html_file.name}")

        print("[SUCCESS] Launcher HTML target inspection complete.")
        return existing_htmls

    except Exception:
        print("[ERROR] Failed while inspecting launcher HTML target:")
        print(traceback.format_exc())
        return existing_htmls


def audit_html_ui_markers(html_path: Path) -> dict:
    """
    Checks an HTML file for collapsible pane hooks, Free-Tier MVSep UI markers,
    and balanced <script> tags.

    Args:
        html_path: Path to the Web-DAW HTML file to audit.
    Returns:
        Dict with marker hit counts and script tag balance status.
    """
    print(f"[RUN] Auditing UI markers inside: {html_path.name}")
    report = {
        "file": html_path.name,
        "collapsible_hits": 0,
        "free_tier_hits": 0,
        "script_open": 0,
        "script_close": 0,
    }

    try:
        if not html_path.exists() or html_path.stat().st_size == 0:
            print(f"[ERROR] Cannot audit missing or 0-byte HTML: {html_path}")
            return report

        content = html_path.read_text(encoding="utf-8", errors="replace")

        # Regex markers for collapsible pane logic and Free-Tier MVSep UI controls
        collapse_pattern = re.compile(
            r"(collaps|togglePane|togglePanel|panel-collapse|pane-toggle|hms_panel_state)",
            re.IGNORECASE,
        )
        free_tier_pattern = re.compile(
            r"(free[\s_-]?tier|safe[\s_-]?mode|multipass|sep_type|bs\s*roformer|drumsep)",
            re.IGNORECASE,
        )

        collapse_matches = collapse_pattern.findall(content)
        free_tier_matches = free_tier_pattern.findall(content)

        # Count opening vs closing <script> tags to catch truncated/broken inline JS
        script_open = len(re.findall(r"<script\b", content, re.IGNORECASE))
        script_close = len(re.findall(r"</script>", content, re.IGNORECASE))

        report["collapsible_hits"] = len(collapse_matches)
        report["free_tier_hits"] = len(free_tier_matches)
        report["script_open"] = script_open
        report["script_close"] = script_close

        print(f"[INFO] {html_path.name} -> Collapsible markers: {len(collapse_matches)}")
        print(f"[INFO] {html_path.name} -> Free-Tier / MVSep markers: {len(free_tier_matches)}")
        print(f"[INFO] {html_path.name} -> <script> open/close: {script_open} / {script_close}")

        if script_open != script_close:
            print(f"[ERROR] Mismatched <script> tags in {html_path.name}! Inline JS may fail to load.")
        if len(collapse_matches) == 0:
            print(f"[INFO] WARNING: No collapsible-pane code found in {html_path.name}.")
        if len(free_tier_matches) == 0:
            print(f"[INFO] WARNING: No Free-Tier MVSep UI markers found in {html_path.name}.")

        print(f"[SUCCESS] Marker audit complete for {html_path.name}.")
        return report

    except Exception:
        print(f"[ERROR] Failed auditing {html_path}:")
        print(traceback.format_exc())
        return report


def inspect_free_tier_patch_script(repo_dir: Path) -> bool:
    """
    Verifies whether patch_web_daw_free_tier_ui.py is present, compiles cleanly,
    and lists which target files it modifies.

    Args:
        repo_dir: Path to C:\\github\\projects\\hms-stem-cleaner.
    Returns:
        True if the patch script exists and compiles cleanly; False otherwise.
    """
    patch_path = repo_dir / "patch_web_daw_free_tier_ui.py"
    print(f"[RUN] Checking patch script: {patch_path.name}")

    try:
        if not patch_path.exists() or patch_path.stat().st_size == 0:
            print(f"[ERROR] {patch_path.name} is missing or 0 bytes.")
            return False

        # Syntax-check the patch script without executing it
        py_compile.compile(str(patch_path), doraise=True)

        lines = patch_path.read_text(encoding="utf-8", errors="replace").splitlines()
        target_refs = [
            (idx, line.strip())
            for idx, line in enumerate(lines, start=1)
            if any(tok in line.lower() for tok in (".html", "hms_web_daw", "multipass", "collaps"))
        ]

        print(f"[SUCCESS] {patch_path.name} compiled cleanly ({patch_path.stat().st_size:,} bytes).")
        print(f"[INFO] Target references inside {patch_path.name} (first 12):")
        for line_num, text in target_refs[:12]:
            print(f"       Line {line_num}: {text}")
        return True

    except Exception:
        print(f"[ERROR] Patch script check failed for {patch_path.name}:")
        print(traceback.format_exc())
        return False


if __name__ == "__main__":
    REPO_DIR = Path(r"C:\github\projects\hms-stem-cleaner")
    print("[INFO] === HMS v1.4 UI & Free-Tier Wiring Audit ===")
    html_files = inspect_launcher_html_target(REPO_DIR)
    for html_file in html_files:
        audit_html_ui_markers(html_file)
    inspect_free_tier_patch_script(REPO_DIR)
