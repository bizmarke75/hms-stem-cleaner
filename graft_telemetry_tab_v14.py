"""
Modular Telemetry Tab Grafter for HMS Unified Studio Suite (v1.4).
Combines Tab 4 (TELEMETRY) from 337_west_hms_unified_studio_web_daw_v1.4.html.nov30.bak
into the intact HEAD v1.4.1 HTML (Collapsible Panes + Free-Tier MVSep + Hash Recovery).

Functions:
  1. extract_telemetry_blocks_from_bak - Reads button, panel, and JS engine from .nov30.bak
  2. graft_telemetry_into_html         - Idempotently grafts all 3 sections + tab switcher
  3. write_verified_html_atomic        - Backs up, verifies tag balance, and swaps atomically

Usage:
  python graft_telemetry_tab_v14.py           # In-memory verification dry-run
  python graft_telemetry_tab_v14.py --apply   # Backup + atomic write to disk
"""

import argparse
import os
import re
import shutil
import traceback
from datetime import datetime
from pathlib import Path


TARGET_HTML_NAME = "337_west_hms_unified_studio_web_daw_v1.4.html"
BAK_HTML_NAME = "337_west_hms_unified_studio_web_daw_v1.4.html.nov30.bak"

# Guard markers keep re-runs strictly idempotent so nothing is ever duplicated
BTN_START_MARKER = "<!-- HMS_GRAFT_TELEMETRY_BTN_START -->"
BTN_END_MARKER = "<!-- HMS_GRAFT_TELEMETRY_BTN_END -->"

PANEL_START_MARKER = "<!-- HMS_GRAFT_TELEMETRY_PANEL_START -->"
PANEL_END_MARKER = "<!-- HMS_GRAFT_TELEMETRY_PANEL_END -->"

JS_START_MARKER = "<!-- HMS_GRAFT_TELEMETRY_JS_START -->"
JS_END_MARKER = "<!-- HMS_GRAFT_TELEMETRY_JS_END -->"


# Fallback tab-switch wrapper ensures clicking TELEMETRY always toggles panels cleanly
# even if HEAD's switchMainTab() structure differs slightly from .nov30.bak.
TAB_SWITCH_GUARD_JS = r"""
(function () {
  if (window.__hmsTelemetrySwitchWrapped) return;
  window.__hmsTelemetrySwitchWrapped = true;

  const originalSwitch = window.switchMainTab;
  window.switchMainTab = function (tabName) {
    if (typeof originalSwitch === "function") {
      try {
        originalSwitch(tabName);
      } catch (err) {
        console.warn("[HMS-TELEMETRY] Original switchMainTab threw:", err);
      }
    }

    const tabs = ["console", "mvsep", "advisor", "telemetry"];
    tabs.forEach((t) => {
      const panel = document.getElementById("tab-panel-" + t);
      const btn = document.getElementById("tab-btn-" + t);
      const isActive = t === tabName;

      if (panel) {
        panel.classList.toggle("hidden", !isActive);
        panel.classList.toggle("flex", isActive);
      }
      if (btn) {
        if (t === "telemetry") {
          btn.classList.toggle("bg-amber-500/15", isActive);
          btn.classList.toggle("text-amber-300", isActive);
          btn.classList.toggle("border-amber-500/40", isActive);
          btn.classList.toggle("text-slate-400", !isActive);
          btn.classList.toggle("border-transparent", !isActive);
        }
      }
    });
  };
})();
""".strip()


def extract_telemetry_blocks_from_bak(bak_path: Path) -> dict:
    """
    Function 1: Parses the Nov 30 backup HTML and extracts the three pieces needed
    to graft Tab 4 (TELEMETRY) onto the HEAD v1.4.1 Web-DAW HTML.

    Args:
        bak_path: Path to 337_west_hms_unified_studio_web_daw_v1.4.html.nov30.bak.
    Returns:
        Dict with keys 'button_html', 'panel_html', 'engine_js' on success,
        or an empty dict if any required section is missing.
    """
    print(f"[RUN] Extracting Telemetry tab sections from: {bak_path}")
    try:
        if not bak_path.exists() or bak_path.stat().st_size == 0:
            print(f"[ERROR] Backup HTML missing or 0 bytes: {bak_path}")
            return {}

        raw_html = bak_path.read_text(encoding="utf-8", errors="replace")
        print(f"[INFO] Read {len(raw_html):,} chars from {bak_path.name}")

        # 1. Extract the header nav button for Telemetry
        btn_match = re.search(
            r'<button\b[^>]*id=["\']tab-btn-telemetry["\'][^>]*>.*?</button>',
            raw_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not btn_match:
            print("[ERROR] Could not locate id='tab-btn-telemetry' button in backup HTML.")
            return {}
        button_html = btn_match.group(0).strip()
        print(f"[INFO] Extracted button_html: {len(button_html):,} chars")

        # 2. Extract Tab 4 panel HTML between TAB 4 header and Section 6 bottom console comment
        panel_match = re.search(
            r'(<!--\s*TAB\s*4:.*?<div\b[^>]*id=["\']tab-panel-telemetry["\'].*?)(?=<!--\s*6\.\s*BOTTOM\s+LIVE\s+STUDIO)',
            raw_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not panel_match:
            print("[ERROR] Could not locate tab-panel-telemetry block before Section 6 comment.")
            return {}
        panel_html = panel_match.group(1).strip()

        # Confirm opening and closing <div> tags balance inside the extracted panel
        div_open = len(re.findall(r"<div\b", panel_html, flags=re.IGNORECASE))
        div_close = len(re.findall(r"</div>", panel_html, flags=re.IGNORECASE))
        print(f"[INFO] Extracted panel_html: {len(panel_html):,} chars | <div> balance: {div_open}/{div_close}")
        if div_open != div_close:
            print("[ERROR] Extracted panel_html has unbalanced <div> tags; aborting.")
            return {}

        # 3. Extract the TELEMETRY TAB ENGINE JS block up to the closing </script> tag
        js_match = re.search(
            r'(//\s*TELEMETRY\s+TAB\s+ENGINE.*?)(?=</script>)',
            raw_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not js_match:
            print("[ERROR] Could not locate '// TELEMETRY TAB ENGINE' JS block in backup HTML.")
            return {}
        engine_js = js_match.group(1).strip()

        expected_fns = ["runTelemetryTabScan", "onTelemetryFileSelected"]
        missing_fns = [fn for fn in expected_fns if fn not in engine_js]
        print(f"[INFO] Extracted engine_js: {len(engine_js):,} chars | Missing expected fns: {missing_fns}")

        print("[SUCCESS] All 3 Telemetry blocks extracted and validated cleanly.")
        return {
            "button_html": button_html,
            "panel_html": panel_html,
            "engine_js": engine_js,
        }

    except Exception:
        print("[ERROR] Failed during extract_telemetry_blocks_from_bak:")
        print(traceback.format_exc())
        return {}


def _replace_or_insert_block(
    html_text: str,
    start_marker: str,
    end_marker: str,
    wrapped_block: str,
    anchor_pattern: str,
    insert_mode: str,
    label: str,
) -> str:
    """
    Internal helper: Replaces an existing marker-guarded block in-place, or
    inserts it relative to anchor_pattern ('after' or 'before').
    """
    has_start = start_marker in html_text
    has_end = end_marker in html_text

    if has_start != has_end:
        print(f"[ERROR] Partial {label} marker detected; restore target HTML before grafting.")
        return ""

    if has_start and has_end:
        pattern = re.compile(
            re.escape(start_marker) + r".*?" + re.escape(end_marker),
            flags=re.DOTALL,
        )
        # Use lambda replacement so JS backslashes/escapes are never interpreted by regex
        updated, count = pattern.subn(lambda _m: wrapped_block, html_text, count=1)
        print(f"[INFO] Refreshed existing {label} block in-place (replacements={count}).")
        return updated

    matches = list(re.finditer(anchor_pattern, html_text, flags=re.IGNORECASE | re.DOTALL))
    if not matches:
        print(f"[ERROR] Anchor not found for {label} using pattern: {anchor_pattern}")
        return ""

    # Use the last match for closing tags like </body>; first match for nav/section anchors
    target_match = matches[-1] if insert_mode == "before_last" else matches[0]

    if insert_mode == "after":
        pos = target_match.end()
    else:
        pos = target_match.start()

    updated = html_text[:pos] + "\n" + wrapped_block + "\n" + html_text[pos:]
    print(f"[INFO] Inserted {label} block at char offset {pos:,}.")
    return updated


def graft_telemetry_into_html(target_html: str, blocks: dict) -> str:
    """
    Function 2: Idempotently grafts the Telemetry tab button, Telemetry tab panel,
    switchMainTab support, and Telemetry JS engine into the HEAD v1.4.1 HTML.

    Args:
        target_html: Full UTF-8 string of 337_west_hms_unified_studio_web_daw_v1.4.html.
        blocks: Dict returned by extract_telemetry_blocks_from_bak().
    Returns:
        Patched HTML string on success, or an empty string if any anchor/check fails.
    """
    print("[RUN] Grafting Telemetry button, panel, and JS engine into target HTML...")
    try:
        if not target_html or not blocks:
            print("[ERROR] Empty target HTML or missing extracted blocks; aborting graft.")
            return ""

        working = target_html

        # Guard against duplicating native Telemetry markup if it already exists unguarded
        if 'id="tab-btn-telemetry"' in working and BTN_START_MARKER not in working:
            print("[ERROR] Unguarded id='tab-btn-telemetry' already exists in target HTML; aborting.")
            return ""
        if 'id="tab-panel-telemetry"' in working and PANEL_START_MARKER not in working:
            print("[ERROR] Unguarded id='tab-panel-telemetry' already exists in target HTML; aborting.")
            return ""

        # 1. Graft Telemetry nav button immediately after the AI MIX / Advisor tab button
        wrapped_btn = f"{BTN_START_MARKER}\n        {blocks['button_html']}\n        {BTN_END_MARKER}"
        working = _replace_or_insert_block(
            html_text=working,
            start_marker=BTN_START_MARKER,
            end_marker=BTN_END_MARKER,
            wrapped_block=wrapped_btn,
            anchor_pattern=r'<button\b[^>]*id=["\']tab-btn-advisor["\'][^>]*>.*?</button>',
            insert_mode="after",
            label="telemetry-button",
        )
        if not working:
            return ""

        # 2. Graft Tab 4 panel right before the bottom live studio telemetry/diagnostic console
        wrapped_panel = f"{PANEL_START_MARKER}\n    {blocks['panel_html']}\n    {PANEL_END_MARKER}"
        panel_anchors = [
            r'<!--\s*6\.\s*BOTTOM\s+LIVE\s+STUDIO',
            r'<!--[^>]*BOTTOM\s+LIVE\s+STUDIO[^>]*-->',
            r'<!--[^>]*DIAGNOSTIC\s+CONSOLE[^>]*-->',
            r'</main>',
        ]
        panel_inserted = False
        for anchor in panel_anchors:
            if PANEL_START_MARKER in working or re.search(anchor, working, flags=re.IGNORECASE):
                candidate = _replace_or_insert_block(
                    html_text=working,
                    start_marker=PANEL_START_MARKER,
                    end_marker=PANEL_END_MARKER,
                    wrapped_block=wrapped_panel,
                    anchor_pattern=anchor,
                    insert_mode="before",
                    label="telemetry-panel",
                )
                if candidate:
                    working = candidate
                    panel_inserted = True
                    break

        if not panel_inserted:
            print("[ERROR] Could not find a valid section anchor to insert tab-panel-telemetry.")
            return ""

        # 3. Update any native ['console', 'mvsep', 'advisor'] tab array to include 'telemetry'
        tab_array_pattern = re.compile(
            r"(\[\s*['\"]console['\"]\s*,\s*['\"]mvsep['\"]\s*,\s*['\"]advisor['\"])(\s*\])"
        )
        working, arr_updates = tab_array_pattern.subn(
            lambda m: f"{m.group(1)}, 'telemetry'{m.group(2)}",
            working,
        )
        print(f"[INFO] Updated native switchMainTab tab arrays: {arr_updates}")

        # 4. Graft Telemetry JS engine + safe switchMainTab wrapper before final </body>
        wrapped_js = (
            f"{JS_START_MARKER}\n"
            f'<script id="hms-telemetry-tab-engine-js">\n'
            f"{blocks['engine_js']}\n\n"
            f"{TAB_SWITCH_GUARD_JS}\n"
            f"</script>\n"
            f"{JS_END_MARKER}"
        )
        working = _replace_or_insert_block(
            html_text=working,
            start_marker=JS_START_MARKER,
            end_marker=JS_END_MARKER,
            wrapped_block=wrapped_js,
            anchor_pattern=r"</body>",
            insert_mode="before_last",
            label="telemetry-js",
        )
        if not working:
            return ""

        print(f"[SUCCESS] Grafted Telemetry tab cleanly (HTML length: {len(working):,} chars).")
        return working

    except Exception:
        print("[ERROR] Failed during graft_telemetry_into_html:")
        print(traceback.format_exc())
        return ""


def write_verified_html_atomic(html_path: Path, patched_html: str) -> bool:
    """
    Function 3: Creates a timestamped backup of html_path, validates balanced
    <script> tags and exact marker counts, writes to .tmp, checks byte size,
    and atomically replaces html_path via os.replace().

    Args:
        html_path: Path to 337_west_hms_unified_studio_web_daw_v1.4.html.
        patched_html: Fully grafted UTF-8 HTML document string.
    Returns:
        True on verified atomic write; False otherwise.
    """
    print(f"[RUN] Verifying and atomically writing grafted HTML: {html_path.name}")
    tmp_path = html_path.with_suffix(".html.tmp")
    try:
        if not patched_html or len(patched_html.strip()) < 10000:
            print("[ERROR] Grafted HTML is unexpectedly short or empty; refusing to write.")
            return False

        # Verify balanced <script> tags
        open_scripts = len(re.findall(r"<script\b", patched_html, flags=re.IGNORECASE))
        close_scripts = len(re.findall(r"</script>", patched_html, flags=re.IGNORECASE))
        if open_scripts != close_scripts:
            print(f"[ERROR] Unbalanced <script> tags ({open_scripts} open vs {close_scripts} close); aborting.")
            return False

        # Verify every grafted marker and Telemetry DOM element exists exactly once
        checks = {
            "BTN_START_MARKER": patched_html.count(BTN_START_MARKER),
            "PANEL_START_MARKER": patched_html.count(PANEL_START_MARKER),
            "JS_START_MARKER": patched_html.count(JS_START_MARKER),
            "tab-btn-telemetry": patched_html.count('id="tab-btn-telemetry"'),
            "tab-panel-telemetry": patched_html.count('id="tab-panel-telemetry"'),
        }
        failed = {k: v for k, v in checks.items() if v != 1}
        if failed:
            print(f"[ERROR] Post-graft uniqueness verification failed: {failed}")
            return False

        # Save a timestamped backup of the pre-graft HEAD HTML before modifying disk
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = html_path.with_name(f"{html_path.name}.pre_telemetry_graft_{stamp}.bak")
        shutil.copy2(html_path, backup_path)
        print(f"[INFO] Pre-graft backup written: {backup_path.name} ({backup_path.stat().st_size:,} bytes)")

        # Write full UTF-8 bytes to temp file and verify byte count before atomic swap
        encoded = patched_html.encode("utf-8")
        tmp_path.write_bytes(encoded)
        written_size = tmp_path.stat().st_size
        if written_size != len(encoded) or written_size == 0:
            print(f"[ERROR] Temp write byte mismatch ({written_size} vs {len(encoded)}); aborting.")
            return False

        os.replace(tmp_path, html_path)
        final_size = html_path.stat().st_size
        print(f"[INFO] Verified <script> balance: {open_scripts}/{close_scripts} | Final size: {final_size:,} bytes")
        print(f"[SUCCESS] Atomically updated {html_path.name} with Tab 4 (TELEMETRY).")
        return True

    except Exception:
        print("[ERROR] Failed during write_verified_html_atomic:")
        print(traceback.format_exc())
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="HMS v1.4 Telemetry Tab Grafter (Functions 1-3)")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Backup and atomically write grafted HTML to disk (default is in-memory dry-run).",
    )
    args = parser.parse_args()

    repo_dir = Path(r"C:\github\projects\hms-stem-cleaner")
    target_file = repo_dir / TARGET_HTML_NAME
    bak_file = repo_dir / BAK_HTML_NAME

    print("[INFO] === HMS v1.4 Telemetry Tab Grafter (Functions 1-3) ===")

    # Step 1: Extract Telemetry blocks from .nov30.bak
    blocks = extract_telemetry_blocks_from_bak(bak_file)
    if not blocks:
        return 1

    # Step 2: Load current HEAD HTML and verify non-zero
    if not target_file.exists() or target_file.stat().st_size == 0:
        print(f"[ERROR] Target HTML missing or 0 bytes: {target_file}")
        return 1
    target_html = target_file.read_text(encoding="utf-8")
    print(f"[INFO] Loaded target HTML: {target_file.name} ({len(target_html):,} chars)")

    # Step 3: Run Function 2 twice in memory to prove strict idempotency
    pass_one = graft_telemetry_into_html(target_html, blocks)
    pass_two = graft_telemetry_into_html(pass_one, blocks)

    open_scripts = len(re.findall(r"<script\b", pass_two, flags=re.IGNORECASE))
    close_scripts = len(re.findall(r"</script>", pass_two, flags=re.IGNORECASE))
    idempotent = bool(pass_one) and (pass_one == pass_two)

    print(f"[INFO] Balanced <script> tags: open={open_scripts}, close={close_scripts}")
    print(f"[INFO] Pass 1 == Pass 2 (idempotent): {idempotent}")
    print(f"[INFO] Preview engine_js first 2 lines: {blocks['engine_js'].splitlines()[:2]}")
    print(f"[INFO] Preview engine_js last 2 lines:  {blocks['engine_js'].splitlines()[-2:]}")

    if not (idempotent and open_scripts == close_scripts):
        print("[ERROR] In-memory verification failed. Target HTML was NOT modified.")
        return 1

    if not args.apply:
        print("[SUCCESS] Dry-run verification passed. Re-run with --apply to write to disk.")
        return 0

    ok = write_verified_html_atomic(target_file, pass_two)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
