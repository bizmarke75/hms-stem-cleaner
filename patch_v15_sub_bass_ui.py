# Save as: C:\github\projects\hms-stem-cleaner\patch_v15_sub_bass_ui.py
# Self-Test : python.exe -u C:\github\projects\hms-stem-cleaner\patch_v15_sub_bass_ui.py --self-test
# Apply     : python.exe -u C:\github\projects\hms-stem-cleaner\patch_v15_sub_bass_ui.py --apply

import os
import re
import shutil
import sys
import tempfile
import traceback
from datetime import datetime
from pathlib import Path
from typing import Tuple

REPO_DIR = Path(r"C:\github\projects\hms-stem-cleaner")
TARGET_HTML = REPO_DIR / "337_west_hms_unified_studio_web_daw_v1.4.html"
BACKUP_ROOT = Path(r"C:\github\projects\_HMS_Offline_Backups")
UI_MARKER = "HMS_V15_SUB_BASS_UI_MARKER"


# ==============================================================================
# FUNCTION 1: ARCHIVE PRE-PATCH BACKUP OUTSIDE GIT REPOSITORY
# ==============================================================================
def archive_ui_backup(html_path: Path, backup_root: Path = BACKUP_ROOT) -> Path:
    """
    Creates a timestamped backup copy of `html_path` under `backup_root`
    so the working tree can be restored cleanly if needed.
    """
    print(f"[RUN] Function 1 (archive_ui_backup): backing up {html_path.name} -> {backup_root}")
    try:
        if not html_path.is_file():
            raise FileNotFoundError(f"Target HTML file not found: {html_path}")

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest_dir = backup_root / f"v15_sub_bass_ui_backup_{stamp}"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_file = dest_dir / html_path.name
        shutil.copy2(html_path, dest_file)

        print(f"[SUCCESS] Archived UI backup -> {dest_file}")
        return dest_file
    except Exception:
        print("[ERROR] Function 1 (archive_ui_backup) failed:")
        print(traceback.format_exc())
        raise


# ==============================================================================
# FUNCTION 2: INJECT SUB CROSSOVER & SUB WEIGHT CONTROLS INTO WEB-DAW HTML/JS
# ==============================================================================
def inject_sub_bass_controls_into_html(html_text: str) -> Tuple[str, bool]:
    """
    Adds Sub Crossover (Hz) [default 145.0] and Sub Weight (dB) [default +1.1]
    controls to the Web-DAW UI and wires `v15_sub_xover_hz` and `v15_sub_weight_db`
    into `vst_overrides` and preset state helpers.

    Returns:
        (updated_html_text, changed_bool)
    """
    print("[RUN] Function 2 (inject_sub_bass_controls_into_html): checking UI & vst_overrides hooks...")
    try:
        if not isinstance(html_text, str) or not html_text.strip():
            raise ValueError("html_text must be a non-empty string.")

        # Idempotency check: avoid inserting duplicate DOM IDs or helper blocks
        if UI_MARKER in html_text:
            print(f"[INFO] {UI_MARKER} already present — skipping duplicate injection.")
            return html_text, False

        controls_html = f"""
<!-- {UI_MARKER}_CONTROLS_START -->
<div class="hms-v15-sub-bass-panel" data-hms-v15-sub-controls="true" style="display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin:10px 0;padding:8px 10px;border:1px solid #2b2f36;border-radius:6px;background:#121417;">
  <label for="v15-sub-xover-hz" style="display:flex;align-items:center;gap:6px;font-size:12px;color:#d6d0c5;">
    <span>Sub Crossover (Hz)</span>
    <input id="v15-sub-xover-hz" name="v15_sub_xover_hz" type="number" step="5.0" min="60.0" max="250.0" value="145.0" style="width:74px;padding:3px 6px;background:#0b0c0e;color:#f5f5f5;border:1px solid #3a3f47;border-radius:4px;" />
  </label>
  <label for="v15-sub-weight-db" style="display:flex;align-items:center;gap:6px;font-size:12px;color:#d6d0c5;">
    <span>Sub Weight (dB)</span>
    <input id="v15-sub-weight-db" name="v15_sub_weight_db" type="number" step="0.1" min="-3.0" max="3.0" value="1.1" style="width:74px;padding:3px 6px;background:#0b0c0e;color:#f5f5f5;border:1px solid #3a3f47;border-radius:4px;" />
  </label>
</div>
<!-- {UI_MARKER}_CONTROLS_END -->
"""

        helper_js = f"""
/* {UI_MARKER}_JS_START */
(function() {{
  function hmsReadNum(elId, fallbackVal, minVal, maxVal) {{
    var el = document.getElementById(elId);
    var parsed = el ? parseFloat(el.value) : NaN;
    var val = Number.isFinite(parsed) ? parsed : fallbackVal;
    if (typeof minVal === "number" && val < minVal) val = minVal;
    if (typeof maxVal === "number" && val > maxVal) val = maxVal;
    return Number(val.toFixed(2));
  }}

  function hmsWriteNum(elId, val, fallbackVal, minVal, maxVal) {{
    if (typeof val !== "number" || !Number.isFinite(val)) return;
    var clamped = val;
    if (typeof minVal === "number" && clamped < minVal) clamped = minVal;
    if (typeof maxVal === "number" && clamped > maxVal) clamped = maxVal;
    var el = document.getElementById(elId);
    if (el) el.value = clamped.toFixed(1);
  }}

  // Reads current Sub Crossover (Hz) and Sub Weight (dB) values from the DOM controls
  window.hmsGetV15SubBassOverrides = function() {{
    return {{
      v15_sub_xover_hz: hmsReadNum("v15-sub-xover-hz", 145.0, 60.0, 250.0),
      v15_sub_weight_db: hmsReadNum("v15-sub-weight-db", 1.1, -3.0, 3.0)
    }};
  }};

  // Merges v15_sub_xover_hz and v15_sub_weight_db into any target vst_overrides object
  window.hmsAttachV15SubBassOverrides = function(overridesObj) {{
    var target = (overridesObj && typeof overridesObj === "object") ? overridesObj : {{}};
    var subCfg = window.hmsGetV15SubBassOverrides();
    if (typeof target.v15_sub_xover_hz !== "number") {{
      target.v15_sub_xover_hz = subCfg.v15_sub_xover_hz;
    }}
    if (typeof target.v15_sub_weight_db !== "number") {{
      target.v15_sub_weight_db = subCfg.v15_sub_weight_db;
    }}
    return target;
  }};

  // Hydrates Sub Crossover & Sub Weight inputs when presets/settings load into the UI
  window.hmsApplyV15SubBassPreset = function(presetOrOverrides) {{
    var src = (presetOrOverrides && typeof presetOrOverrides === "object")
      ? (presetOrOverrides.vst_overrides || presetOrOverrides)
      : {{}};
    hmsWriteNum("v15-sub-xover-hz", src.v15_sub_xover_hz, 145.0, 60.0, 250.0);
    hmsWriteNum("v15-sub-weight-db", src.v15_sub_weight_db, 1.1, -3.0, 3.0);
  }};
}})();
/* {UI_MARKER}_JS_END */
"""

        updated = html_text
        placed_ui = False

        # Place controls near master_ceiling_db input if present, otherwise before closing </body>
        ceiling_match = re.search(
            r'(<input[^>]*(?:id|name)=["\'][^"\']*master[-_]?ceiling[^"\']*["\'][^>]*>)',
            updated,
            flags=re.IGNORECASE,
        )
        if ceiling_match:
            # Advance past the enclosing label/div if one immediately wraps the ceiling input
            end_pos = ceiling_match.end()
            after_slice = updated[end_pos : end_pos + 240]
            wrap_close = re.search(r"</(?:label|div)>", after_slice, flags=re.IGNORECASE)
            if wrap_close:
                end_pos += wrap_close.end()
            updated = updated[:end_pos] + controls_html + updated[end_pos:]
            placed_ui = True
            print("[INFO] Inserted Sub Crossover & Sub Weight controls right after Master Ceiling control.")
        elif "</body>" in updated.lower():
            idx = updated.lower().rfind("</body>")
            updated = updated[:idx] + controls_html + updated[idx:]
            placed_ui = True
            print("[INFO] Inserted Sub Crossover & Sub Weight controls before </body>.")
        else:
            updated = updated + controls_html
            placed_ui = True
            print("[INFO] Appended Sub Crossover & Sub Weight controls to end of document.")

        # Wire vst_overrides object literals where master_ceiling_db is assembled
        if "master_ceiling_db" in updated:
            updated, n_subs = re.subn(
                r'(master_ceiling_db\s*:\s*[^,\n}]+)',
                r'\1, v15_sub_xover_hz: hmsReadNum("v15-sub-xover-hz", 145.0, 60.0, 250.0), v15_sub_weight_db: hmsReadNum("v15-sub-weight-db", 1.1, -3.0, 3.0)',
                updated,
            )
            print(f"[INFO] Wired v15_sub_xover_hz & v15_sub_weight_db into {n_subs} master_ceiling_db override literal(s).")

        # Attach helper JS right before </script> or </body>
        if "</script>" in updated.lower():
            s_idx = updated.lower().rfind("</script>")
            updated = updated[:s_idx] + helper_js + updated[s_idx:]
        elif "</body>" in updated.lower():
            b_idx = updated.lower().rfind("</body>")
            updated = updated[:b_idx] + f"<script>{helper_js}</script>" + updated[b_idx:]
        else:
            updated = updated + f"<script>{helper_js}</script>"

        if not placed_ui or "v15-sub-xover-hz" not in updated or "v15-sub-weight-db" not in updated:
            raise RuntimeError("Injection verification failed: missing expected Sub-Bass control IDs.")

        print("[SUCCESS] Function 2 injected Sub Crossover (Hz) & Sub Weight (dB) controls and helpers.")
        return updated, True
    except Exception:
        print("[ERROR] Function 2 (inject_sub_bass_controls_into_html) failed:")
        print(traceback.format_exc())
        raise
# ==============================================================================
# FUNCTION 3: ATOMICALLY APPLY SUB-BASS UI PATCH TO TARGET HTML FILE
# ==============================================================================
def apply_sub_bass_ui_patch(html_path: Path, create_backup: bool = True) -> bool:
    """
    Applies Sub Crossover (Hz) and Sub Weight (dB) controls to `html_path`
    atomically, optionally archiving a rollback copy under `_HMS_Offline_Backups`.

    Returns:
        bool: True if patched cleanly (or already patched), False on failure.
    """
    print("=" * 75)
    print(f"[RUN] Function 3 (apply_sub_bass_ui_patch): target -> {html_path}")
    print("=" * 75)
    try:
        if not html_path.is_file():
            raise FileNotFoundError(f"Target Web-DAW HTML file not found: {html_path}")

        src_text = html_path.read_text(encoding="utf-8")
        updated_text, changed = inject_sub_bass_controls_into_html(src_text)

        if not changed:
            print("[INFO] No changes needed — Web-DAW already includes Sub-Bass UI controls.")
            return True

        # Archive pre-patch snapshot before modifying the live UI file
        if create_backup:
            archive_ui_backup(html_path)

        # Write to a sibling temp file first, then swap atomically with os.replace
        tmp_path = html_path.with_suffix(".html.tmp")
        tmp_path.write_text(updated_text, encoding="utf-8", newline="\n")
        os.replace(tmp_path, html_path)

        print(f"[SUCCESS] Atomically updated {html_path.name} with Sub Crossover & Sub Weight controls.")
        return True
    except Exception:
        print("[ERROR] Function 3 (apply_sub_bass_ui_patch) failed:")
        print(traceback.format_exc())
        return False


# ==============================================================================
# FUNCTION 4: ISOLATED SELF-TEST DRIVER (ZERO LIVE REPO MUTATION)
# ==============================================================================
def run_isolated_self_test() -> bool:
    """
    Exercises backup archiving, UI/override injection, idempotency, and
    atomic file replacement inside a temporary directory.
    """
    print("[RUN] Running Function 4 (run_isolated_self_test) for patch_v15_sub_bass_ui.py...")
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bkp_root = tmp / "backups"

            # Fixture A: HTML containing a master-ceiling control and vst_overrides object literal
            html_a = tmp / "daw_fixture_a.html"
            html_a.write_text(
                "<!DOCTYPE html><html><body>"
                '<div class="controls"><input id="master-ceiling" type="number" value="-0.5"/></div>'
                "<script>function buildOverrides(){ return { master_ceiling_db: -0.5 }; }</script>"
                "</body></html>",
                encoding="utf-8",
            )

            # Test backup helper directly against temporary backup_root
            bkp_file = archive_ui_backup(html_a, backup_root=bkp_root)
            assert bkp_file.is_file() and bkp_file.read_text(encoding="utf-8") == html_a.read_text(encoding="utf-8")

            # Test Function 3 atomic patch on fixture A (skip global backup_root during temp test)
            ok_a = apply_sub_bass_ui_patch(html_a, create_backup=False)
            assert ok_a, "Fixture A patch failed."

            patched_a = html_a.read_text(encoding="utf-8")
            assert 'id="v15-sub-xover-hz"' in patched_a and 'value="145.0"' in patched_a
            assert 'id="v15-sub-weight-db"' in patched_a and 'value="1.1"' in patched_a
            assert "v15_sub_xover_hz" in patched_a and "v15_sub_weight_db" in patched_a
            assert "hmsGetV15SubBassOverrides" in patched_a and "hmsAttachV15SubBassOverrides" in patched_a

            # Verify idempotent re-run leaves file unchanged
            snapshot_after_first = patched_a
            ok_a2 = apply_sub_bass_ui_patch(html_a, create_backup=False)
            assert ok_a2 and html_a.read_text(encoding="utf-8") == snapshot_after_first, "Idempotency check failed."

            # Fixture B: Minimal HTML without master-ceiling input or <script> block
            html_b = tmp / "daw_fixture_b.html"
            html_b.write_text("<html><body><main>DAW</main></body></html>", encoding="utf-8")
            ok_b = apply_sub_bass_ui_patch(html_b, create_backup=False)
            assert ok_b, "Fixture B fallback patch failed."
            patched_b = html_b.read_text(encoding="utf-8")
            assert 'id="v15-sub-xover-hz"' in patched_b and 'id="v15-sub-weight-db"' in patched_b

        print("[SUCCESS] Function 4 (run_isolated_self_test) PASSED 100%.")
        return True
    except Exception:
        print("[ERROR] Function 4 (run_isolated_self_test) FAILED:")
        print(traceback.format_exc())
        return False


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(0 if run_isolated_self_test() else 1)
    if "--apply" in sys.argv:
        sys.exit(0 if apply_sub_bass_ui_patch(TARGET_HTML, create_backup=True) else 1)
    print("[INFO] Usage: python.exe -u patch_v15_sub_bass_ui.py --self-test | --apply")