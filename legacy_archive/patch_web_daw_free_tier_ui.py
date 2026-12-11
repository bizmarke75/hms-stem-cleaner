"""
Modular idempotent UI patcher for HMS Unified Studio Suite (v1.4).
Functions:
  1. backup_and_read_html      - Validates non-zero HTML & writes timestamped .bak
  2. inject_collapsible_panes  - Idempotently injects collapsible panel CSS/JS
  3. inject_free_tier_mvsep_ui - Idempotently injects Free-Tier Safe Mode MVSep UI
  4. write_and_verify_html     - Verifies tags/markers & atomically writes HTML

Usage:
  python patch_web_daw_free_tier_ui.py           # In-memory verification dry-run
  python patch_web_daw_free_tier_ui.py --apply   # Apply & atomically write to disk
"""

import argparse
import os
import re
import shutil
import traceback
from datetime import datetime
from pathlib import Path


TARGET_HTML_NAME = "337_west_hms_unified_studio_web_daw_v1.4.html"

# Idempotency guard markers for Function 2 (Collapsible Panes)
COLLAPSE_START_MARKER = "<!-- HMS_COLLAPSIBLE_PANES_START -->"
COLLAPSE_END_MARKER = "<!-- HMS_COLLAPSIBLE_PANES_END -->"

# Idempotency guard markers for Function 3 (Free-Tier MVSep Safe Mode)
MVSEP_FT_START_MARKER = "<!-- HMS_FREE_TIER_MVSEP_START -->"
MVSEP_FT_END_MARKER = "<!-- HMS_FREE_TIER_MVSEP_END -->"


COLLAPSIBLE_PANES_BLOCK = r"""<!-- HMS_COLLAPSIBLE_PANES_START -->
<style id="hms-collapsible-panes-css">
  .hms-collapsible-panel {
    position: relative;
    transition: padding 0.15s ease;
  }
  .hms-collapse-header {
    padding-right: 96px !important;
  }
  .hms-collapse-btn {
    position: absolute;
    top: 10px;
    right: 12px;
    z-index: 25;
    background: #1b2332;
    color: #00e5a0;
    border: 1px solid #2e3b52;
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 11px;
    font-family: monospace;
    letter-spacing: 0.4px;
    cursor: pointer;
    user-select: none;
  }
  .hms-collapse-btn:hover {
    background: #243046;
    border-color: #00e5a0;
  }
  .hms-panel-collapsed > :not(.hms-collapse-header):not(.hms-collapse-btn) {
    display: none !important;
  }
</style>
<script id="hms-collapsible-panes-js">
(function () {
  const STORAGE_KEY = "hms_panel_state_v14";
  const TARGET_HEADINGS = [
    "REAL-TIME WAVEFORM",
    "SOURCE SONG DIR",
    "GROUP A",
    "GROUP B",
    "MVSEP",
    "MULTI-PASS",
    "FREE-TIER",
    "TELEMETRY",
    "AI MIX",
    "EXECUTION"
  ];

  function loadPanelState() {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      return raw ? JSON.parse(raw) : {};
    } catch (err) {
      console.warn("[HMS-PANE] localStorage read skipped:", err);
      return {};
    }
  }

  function savePanelState(stateObj) {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(stateObj));
    } catch (err) {
      console.warn("[HMS-PANE] localStorage write skipped:", err);
    }
  }

  function applyCollapseVisual(panelEl, btnEl, isCollapsed) {
    panelEl.classList.toggle("hms-panel-collapsed", isCollapsed);
    btnEl.setAttribute("aria-expanded", String(!isCollapsed));
    btnEl.textContent = isCollapsed ? "+ EXPAND" : "- HIDE";
  }

  function togglePanel(panelEl, panelId, btnEl) {
    const state = loadPanelState();
    const nextCollapsed = !panelEl.classList.contains("hms-panel-collapsed");
    applyCollapseVisual(panelEl, btnEl, nextCollapsed);
    state[panelId] = nextCollapsed;
    savePanelState(state);
  }

  function matchesStudioPanel(el) {
    if (!el || el.tagName === "HEADER" || el.tagName === "NAV") return false;
    if (el.closest("header, nav")) return false;
    if (el.children.length < 2) return false;
    const firstText = (el.firstElementChild ? el.firstElementChild.textContent : "").toUpperCase();
    return TARGET_HEADINGS.some((token) => firstText.includes(token));
  }

  function initCollapsiblePanels() {
    const state = loadPanelState();
    const candidates = Array.from(document.querySelectorAll("section, .panel, .card, .studio-panel, div"));
    let wiredCount = 0;

    candidates.forEach((el, idx) => {
      if (el.dataset.hmsPanelWired === "1") return;
      if (!matchesStudioPanel(el)) return;
      // Avoid double-wiring outer wrappers when an inner studio panel matches
      if (el.querySelector('[data-hms-panel-wired="1"]')) return;

      const headerEl = el.firstElementChild;
      const slug = (headerEl.textContent || ("panel_" + idx))
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "_")
        .slice(0, 36);
      const panelId = "hms_panel_" + slug;

      el.dataset.hmsPanelWired = "1";
      el.dataset.hmsPanelId = panelId;
      el.classList.add("hms-collapsible-panel");
      headerEl.classList.add("hms-collapse-header");

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "hms-collapse-btn";
      btn.addEventListener("click", () => togglePanel(el, panelId, btn));
      el.appendChild(btn);

      applyCollapseVisual(el, btn, Boolean(state[panelId]));
      wiredCount += 1;
    });

    console.log("[HMS-PANE] Collapsible panels initialized:", wiredCount);
  }

  window.hmsTogglePanel = togglePanel;
  window.hmsRefreshCollapsiblePanels = initCollapsiblePanels;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initCollapsiblePanels);
  } else {
    initCollapsiblePanels();
  }
})();
</script>
<!-- HMS_COLLAPSIBLE_PANES_END -->"""


FREE_TIER_MVSEP_BLOCK = r"""<!-- HMS_FREE_TIER_MVSEP_START -->
<style id="hms-free-tier-mvsep-css">
  #hms-free-tier-mvsep-panel {
    margin: 12px 16px;
    padding: 12px 14px;
    background: #141a26;
    border: 1px solid #2b3a55;
    border-left: 4px solid #00e5a0;
    border-radius: 10px;
    color: #e4ebf5;
    font-family: monospace;
  }
  #hms-free-tier-mvsep-panel .hms-ft-header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
    font-size: 12px;
    font-weight: 700;
    color: #00e5a0;
    margin-bottom: 10px;
  }
  #hms-free-tier-mvsep-panel .hms-ft-body {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px;
    font-size: 12px;
  }
  #hms-free-tier-mvsep-panel select,
  #hms-free-tier-mvsep-panel button {
    background: #1b2436;
    color: #e4ebf5;
    border: 1px solid #354766;
    border-radius: 6px;
    padding: 5px 10px;
    font-family: monospace;
    font-size: 12px;
  }
  #hms-free-tier-mvsep-panel button:hover {
    border-color: #00e5a0;
    cursor: pointer;
  }
  #hms-ft-status {
    margin-left: auto;
    font-size: 11px;
    color: #8fa6cb;
  }
  #hms-ft-status.hms-ft-err {
    color: #ff6b6b;
  }
  #hms-ft-status.hms-ft-ok {
    color: #00e5a0;
  }
</style>
<script id="hms-free-tier-mvsep-js">
(function () {
  const FT_STORAGE_KEY = "hms_mvsep_free_tier_safe_v14";
  const ALLOWED_FREE_TIER_MODELS = {
    63: "BS Roformer SW (6 Stems) [sep_type=63]",
    40: "BS Roformer (Vocals/Inst) [sep_type=40]",
    20: "Demucs4 HT (4 Stems) [sep_type=20]",
    37: "DrumSep (Kit Split) [sep_type=37]"
  };

  let activeCloudJobLock = false;

  function isFreeTierSafeEnabled() {
    try {
      const saved = window.localStorage.getItem(FT_STORAGE_KEY);
      return saved === null ? true : saved === "true";
    } catch (_e) {
      return true;
    }
  }

  function setFreeTierSafeEnabled(enabled) {
    try {
      window.localStorage.setItem(FT_STORAGE_KEY, String(Boolean(enabled)));
    } catch (_e) {
      // Ignore storage errors in restricted WebView contexts
    }
  }

  function validateSepType(sepType) {
    const idNum = Number(sepType);
    const safeMode = isFreeTierSafeEnabled();
    if (safeMode && !Object.prototype.hasOwnProperty.call(ALLOWED_FREE_TIER_MODELS, idNum)) {
      const msg =
        "[ERROR] Blocked by Free-Tier Safe Mode: sep_type=" + idNum +
        " is not allowed. Use BS Roformer (40), BS Roformer SW (63), Demucs4 HT (20), or DrumSep (37).";
      console.error(msg);
      return { ok: false, sep_type: idNum, message: msg };
    }
    return {
      ok: true,
      sep_type: idNum,
      message: "[OK] Allowed MVSep model sep_type=" + idNum + (safeMode ? " (Free-Tier Safe)" : " (Unrestricted)")
    };
  }

  function enforceDropdownGuardrails() {
    const safeMode = isFreeTierSafeEnabled();
    // Disable premium sep_type=26 options in any existing MVSep dropdowns while Safe Mode is ON
    document.querySelectorAll("select").forEach((sel) => {
      const idOrName = ((sel.id || "") + " " + (sel.name || "")).toLowerCase();
      if (!idOrName.includes("sep") && !idOrName.includes("mvsep") && !idOrName.includes("model")) {
        return;
      }
      Array.from(sel.options).forEach((opt) => {
        if (String(opt.value).trim() === "26") {
          opt.disabled = safeMode;
          if (safeMode && sel.value === "26") {
            sel.value = "63";
          }
        }
      });
    });
  }

  async function syncSafeModeToBridge(safeMode, sepType) {
    const payload = {
      free_tier_safe_mode: Boolean(safeMode),
      sep_type: Number(sepType),
      max_concurrent_jobs: 1
    };
    try {
      if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.set_mvsep_free_tier_mode === "function") {
        await window.pywebview.api.set_mvsep_free_tier_mode(payload);
        return "Bridge synced (PyWebView)";
      }
      const resp = await fetch("http://127.0.0.1:8765/api/mvsep/free_tier_config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      if (resp.ok) {
        return "Bridge synced (REST 8765)";
      }
      return "UI Guard Active (local)";
    } catch (_err) {
      return "UI Guard Active (local)";
    }
  }

  function mountFreeTierMvsepPanel() {
    if (document.getElementById("hms-free-tier-mvsep-panel")) return;

    const panel = document.createElement("section");
    panel.id = "hms-free-tier-mvsep-panel";

    const safeOn = isFreeTierSafeEnabled();
    panel.innerHTML =
      '<div class="hms-ft-header">' +
        '<span>MVSEP FREE-TIER SAFE MODE // MULTI-PASS GUARDRAIL (1 CONCURRENT JOB)</span>' +
      '</div>' +
      '<div class="hms-ft-body">' +
        '<label style="display:flex;align-items:center;gap:6px;cursor:pointer;">' +
          '<input id="hms-ft-toggle" type="checkbox" ' + (safeOn ? "checked" : "") + ' />' +
          '<span>Free-Tier Safe Mode (Blocks sep_type=26)</span>' +
        '</label>' +
        '<label style="display:flex;align-items:center;gap:6px;">' +
          '<span>Default Model:</span>' +
          '<select id="hms-ft-sep-select">' +
            '<option value="63">BS Roformer SW (6 Stems) [63]</option>' +
            '<option value="40">BS Roformer (Vocals/Inst) [40]</option>' +
            '<option value="20">Demucs4 HT (4 Stems) [20]</option>' +
            '<option value="37">DrumSep (Kit Split) [37]</option>' +
          '</select>' +
        '</label>' +
        '<button id="hms-ft-verify-btn" type="button">Verify Guardrail</button>' +
        '<span id="hms-ft-status" class="hms-ft-ok">Ready: Free-Tier Safe Mode ' + (safeOn ? "ON" : "OFF") + '</span>' +
      '</div>';

    // Prefer placing inside an MVSep tab/container if present, else inside main/body
    const anchor =
      document.querySelector('[id*="mvsep" i], [data-tab*="mvsep" i]') ||
      document.querySelector("main") ||
      document.body;
    anchor.prepend(panel);

    const toggleEl = document.getElementById("hms-ft-toggle");
    const selectEl = document.getElementById("hms-ft-sep-select");
    const verifyBtn = document.getElementById("hms-ft-verify-btn");
    const statusEl = document.getElementById("hms-ft-status");

    async function refreshState() {
      const enabled = toggleEl.checked;
      setFreeTierSafeEnabled(enabled);
      enforceDropdownGuardrails();
      const check = validateSepType(selectEl.value);
      const syncMsg = await syncSafeModeToBridge(enabled, selectEl.value);
      statusEl.className = check.ok ? "hms-ft-ok" : "hms-ft-err";
      statusEl.textContent = check.message + " | " + syncMsg;
    }

    toggleEl.addEventListener("change", refreshState);
    selectEl.addEventListener("change", refreshState);
    verifyBtn.addEventListener("click", () => {
      const blockedTest = validateSepType(26);
      const allowedTest = validateSepType(selectEl.value);
      if (toggleEl.checked && !blockedTest.ok && allowedTest.ok) {
        statusEl.className = "hms-ft-ok";
        statusEl.textContent = "[PASS] sep_type=26 blocked; sep_type=" + selectEl.value + " allowed.";
      } else if (!toggleEl.checked) {
        statusEl.className = "hms-ft-ok";
        statusEl.textContent = "[INFO] Free-Tier Safe Mode is OFF (Premium ensembles permitted).";
      } else {
        statusEl.className = "hms-ft-err";
        statusEl.textContent = blockedTest.message;
      }
    });

    enforceDropdownGuardrails();

    // Wire collapse button onto the newly mounted Free-Tier panel if Function 2 is loaded
    if (typeof window.hmsRefreshCollapsiblePanels === "function") {
      window.hmsRefreshCollapsiblePanels();
    }
  }

  window.hmsValidateMvsepSepType = validateSepType;
  window.hmsAcquireMvsepJobLock = function () {
    if (activeCloudJobLock) {
      console.warn("[HMS-MVSEP] Blocked: 1 concurrent job already active in Free-Tier Safe Mode.");
      return false;
    }
    activeCloudJobLock = true;
    return true;
  };
  window.hmsReleaseMvsepJobLock = function () {
    activeCloudJobLock = false;
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mountFreeTierMvsepPanel);
  } else {
    mountFreeTierMvsepPanel();
  }
})();
</script>
<!-- HMS_FREE_TIER_MVSEP_END -->"""


def backup_and_read_html(html_path: Path) -> str:
    """
    Function 1: Validates that the target Web-DAW HTML file exists and is non-zero,
    creates a timestamped backup copy, and returns the decoded HTML string.

    Args:
        html_path: Full Path to 337_west_hms_unified_studio_web_daw_v1.4.html.
    Returns:
        UTF-8 HTML string on success, or an empty string if validation/IO fails.
    """
    print(f"[RUN] Validating and backing up target HTML: {html_path}")
    try:
        if not html_path.exists():
            print(f"[ERROR] Target HTML file does not exist: {html_path}")
            return ""

        file_size = html_path.stat().st_size
        if file_size == 0:
            print(f"[ERROR] Target HTML file is 0 bytes (corrupted/truncated): {html_path}")
            return ""

        print(f"[INFO] Target HTML verified: {file_size:,} bytes")

        # Write a timestamped backup alongside the HTML before any modification
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = html_path.with_name(f"{html_path.name}.{stamp}.bak")
        shutil.copy2(html_path, backup_path)
        print(f"[INFO] Backup written: {backup_path.name} ({backup_path.stat().st_size:,} bytes)")

        html_text = html_path.read_text(encoding="utf-8")
        if "</body>" not in html_text.lower():
            print("[ERROR] Loaded HTML is missing a closing </body> tag; aborting load.")
            return ""

        print(f"[SUCCESS] Loaded {len(html_text):,} characters from {html_path.name}.")
        return html_text

    except Exception:
        print("[ERROR] Failed during HTML backup/read:")
        print(traceback.format_exc())
        return ""


def _inject_guarded_block(html_text: str, start_marker: str, end_marker: str, block_html: str, label: str) -> str:
    """
    Internal helper: Idempotently replaces a marker-bounded block or inserts it
    directly before the final closing </body> tag.
    """
    has_start = start_marker in html_text
    has_end = end_marker in html_text

    # Guard against mismatched markers from a partial/manual edit
    if has_start != has_end:
        print(f"[ERROR] Partial {label} marker detected; restore HTML from .bak before patching.")
        return ""

    if has_start and has_end:
        pattern = re.compile(
            re.escape(start_marker) + r".*?" + re.escape(end_marker),
            re.DOTALL,
        )
        # Use lambda replacement so regex backslashes in JS are never expanded
        patched_html, count = pattern.subn(lambda _m: block_html, html_text, count=1)
        print(f"[INFO] Existing {label} block refreshed in-place (replacements={count}).")
        return patched_html

    body_matches = list(re.finditer(r"</body>", html_text, flags=re.IGNORECASE))
    if not body_matches:
        print(f"[ERROR] Closing </body> tag not found; aborting {label} injection.")
        return ""

    insert_pos = body_matches[-1].start()
    patched_html = (
        html_text[:insert_pos]
        + "\n"
        + block_html
        + "\n"
        + html_text[insert_pos:]
    )
    print(f"[INFO] Inserted {label} block at byte offset {insert_pos:,}.")
    return patched_html


def inject_collapsible_panes(html_text: str) -> str:
    """
    Function 2: Idempotently injects (or updates) the collapsible-panes CSS/JS block.

    Args:
        html_text: Full UTF-8 HTML document string.
    Returns:
        Updated HTML string on success, or an empty string on failure.
    """
    print("[RUN] Injecting collapsible panes CSS/JS block in memory...")
    try:
        if not html_text or not html_text.strip():
            print("[ERROR] Received empty HTML text; cannot inject collapsible panes.")
            return ""

        patched = _inject_guarded_block(
            html_text=html_text,
            start_marker=COLLAPSE_START_MARKER,
            end_marker=COLLAPSE_END_MARKER,
            block_html=COLLAPSIBLE_PANES_BLOCK,
            label="collapsible-panes",
        )
        if patched:
            print(f"[SUCCESS] Collapsible panes ready (HTML length: {len(patched):,} chars).")
        return patched

    except Exception:
        print("[ERROR] Failed during inject_collapsible_panes:")
        print(traceback.format_exc())
        return ""


def inject_free_tier_mvsep_ui(html_text: str) -> str:
    """
    Function 3: Idempotently injects (or updates) the Free-Tier Safe Mode MVSep
    UI panel and sep_type guardrail block before </body>.

    Args:
        html_text: Full UTF-8 HTML document string (after Function 2).
    Returns:
        Updated HTML string on success, or an empty string on failure.
    """
    print("[RUN] Injecting Free-Tier Safe Mode MVSep UI block in memory...")
    try:
        if not html_text or not html_text.strip():
            print("[ERROR] Received empty HTML text; cannot inject Free-Tier MVSep UI.")
            return ""

        patched = _inject_guarded_block(
            html_text=html_text,
            start_marker=MVSEP_FT_START_MARKER,
            end_marker=MVSEP_FT_END_MARKER,
            block_html=FREE_TIER_MVSEP_BLOCK,
            label="free-tier-mvsep",
        )
        if patched:
            print(f"[SUCCESS] Free-Tier MVSep UI ready (HTML length: {len(patched):,} chars).")
        return patched

    except Exception:
        print("[ERROR] Failed during inject_free_tier_mvsep_ui:")
        print(traceback.format_exc())
        return ""


def write_and_verify_html(html_path: Path, patched_html: str) -> bool:
    """
    Function 4: Verifies marker integrity and balanced <script> tags, writes
    to a temporary file first, confirms non-zero size, and atomically swaps
    the patched HTML into html_path via os.replace().

    Args:
        html_path: Target Web-DAW HTML Path on disk.
        patched_html: Fully patched UTF-8 HTML string.
    Returns:
        True if atomic write and post-write verification succeeded; False otherwise.
    """
    print(f"[RUN] Verifying and atomically writing patched HTML: {html_path.name}")
    tmp_path = html_path.with_suffix(".html.tmp")
    try:
        if not patched_html or len(patched_html.strip()) < 1000:
            print("[ERROR] Patched HTML is unexpectedly short or empty; refusing to write.")
            return False

        # Verify balanced <script> tags before touching disk
        open_scripts = len(re.findall(r"<script\b", patched_html, flags=re.IGNORECASE))
        close_scripts = len(re.findall(r"</script>", patched_html, flags=re.IGNORECASE))
        if open_scripts != close_scripts:
            print(f"[ERROR] Refusing to write: unbalanced <script> tags ({open_scripts} open vs {close_scripts} close).")
            return False

        # Verify both injected blocks exist exactly once
        col_count = patched_html.count(COLLAPSE_START_MARKER)
        ft_count = patched_html.count(MVSEP_FT_START_MARKER)
        if col_count != 1 or ft_count != 1:
            print(f"[ERROR] Marker count check failed (collapse={col_count}, free_tier={ft_count}).")
            return False

        # Write to temporary file first so target HTML is never truncated mid-write
        encoded = patched_html.encode("utf-8")
        tmp_path.write_bytes(encoded)

        written_size = tmp_path.stat().st_size
        if written_size != len(encoded) or written_size == 0:
            print(f"[ERROR] Temp file byte mismatch ({written_size} vs {len(encoded)}); aborting swap.")
            return False

        # Atomic replacement on Windows NTFS
        os.replace(tmp_path, html_path)
        final_size = html_path.stat().st_size
        print(f"[INFO] Verified <script> balance: {open_scripts}/{close_scripts} | Final size: {final_size:,} bytes")
        print(f"[SUCCESS] Atomically updated {html_path.name}.")
        return True

    except Exception:
        print("[ERROR] Failed during write_and_verify_html:")
        print(traceback.format_exc())
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="HMS v1.4 Collapsible Panes + Free-Tier MVSep UI Patcher")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write the verified patched HTML atomically to disk (default is in-memory dry-run).",
    )
    args = parser.parse_args()

    repo_dir = Path(r"C:\github\projects\hms-stem-cleaner")
    target_file = repo_dir / TARGET_HTML_NAME

    print("[INFO] === HMS v1.4 UI Patcher (Functions 1-4) ===")
    original_html = backup_and_read_html(target_file)
    if not original_html:
        return 1

    # Pass 1: Apply Function 2 + Function 3 in memory
    pass_one = inject_free_tier_mvsep_ui(inject_collapsible_panes(original_html))
    # Pass 2: Re-apply both to prove strict idempotency
    pass_two = inject_free_tier_mvsep_ui(inject_collapsible_panes(pass_one))

    open_scripts = len(re.findall(r"<script\b", pass_two, flags=re.IGNORECASE))
    close_scripts = len(re.findall(r"</script>", pass_two, flags=re.IGNORECASE))
    col_count = pass_two.count(COLLAPSE_START_MARKER)
    ft_count = pass_two.count(MVSEP_FT_START_MARKER)

    print(f"[INFO] Balanced <script> tags: open={open_scripts}, close={close_scripts}")
    print(f"[INFO] Marker counts after 2 passes: collapse={col_count}, free_tier={ft_count}")
    print(f"[INFO] Pass 1 == Pass 2 (idempotent): {pass_one == pass_two}")

    if not (pass_one and pass_one == pass_two and open_scripts == close_scripts and col_count == 1 and ft_count == 1):
        print("[ERROR] In-memory verification failed. Target HTML was NOT modified.")
        return 1

    if not args.apply:
        print("[SUCCESS] Dry-run verification passed. Re-run with --apply to write changes to disk.")
        return 0

    ok = write_and_verify_html(target_file, pass_two)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
