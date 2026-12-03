# Save as: C:\github\projects\hms-stem-cleaner\log_suite_status.py
# Self-Test   : python.exe C:\github\projects\hms-stem-cleaner\log_suite_status.py --self-test
# Init / Sync : python.exe C:\github\projects\hms-stem-cleaner\log_suite_status.py --init
# Log Entry   : python.exe C:\github\projects\hms-stem-cleaner\log_suite_status.py --log REPAIR hms_ai_api_bridge.py "Restored :8765 callback" --status VERIFIED

import argparse
import ast
import json
import os
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime
from pathlib import Path

DEFAULT_REPO_DIR = Path(r"C:\github\projects\hms-stem-cleaner")
LEDGER_FILENAME = "status_ledger.json"
MARKDOWN_FILENAME = "UPDATE_STATUS_LOG.md"

VALID_CATEGORIES = ("REPAIR", "UPGRADE", "UPDATE")
VALID_STATUSES = ("OPEN", "PATCHED", "VERIFIED", "BUILT", "PUSHED")

# Baseline v1.4.1 items captured from the latest repo & bundle audit
SEED_ENTRIES = [
    {
        "id": "FIX-141-01",
        "category": "REPAIR",
        "modules": ["hms_ai_api_bridge.py"],
        "description": "Restored 23.57 KB bridge module, :8765 health endpoint, and log_callback keyword wiring",
        "status": "VERIFIED",
        "updated_at": "2026-12-02 13:15",
    },
    {
        "id": "UPG-141-02",
        "category": "UPGRADE",
        "modules": ["build_v1_4_windows_installer.py"],
        "description": "Upgraded Inno Setup builder to true Admin elevation (PrivilegesRequired=admin) and pre-build UI check",
        "status": "VERIFIED",
        "updated_at": "2026-12-02 13:15",
    },
    {
        "id": "UPD-141-03",
        "category": "UPDATE",
        "modules": ["hms_gemini_tuner.py"],
        "description": "Updated Gemini model fallback chain to gemini-3.8-flash -> 3.6-flash -> 3.5-flash-lite -> 3.1-flash-lite",
        "status": "VERIFIED",
        "updated_at": "2026-12-02 13:15",
    },
    {
        "id": "UPG-141-04",
        "category": "UPGRADE",
        "modules": ["hms_web_daw_launcher.py", "hms_wav_telemetry.py"],
        "description": "Self-contained WebView2 launcher, persistent WebView2Cache storage, and WAV telemetry engine",
        "status": "VERIFIED",
        "updated_at": "2026-12-02 13:15",
    },
    {
        "id": "FIX-141-05",
        "category": "REPAIR",
        "modules": ["337_west_hms_unified_studio_web_daw_v1.4.html", "patch_web_daw_free_tier_ui.py", "graft_telemetry_tab_v14.py"],
        "description": "Installed HMS_DOM_ORDER_GUARD_V1_4_2, Free-Tier UI layout fixes, and Telemetry tab grafting",
        "status": "PATCHED",
        "updated_at": "2026-12-02 13:15",
    },
    {
        "id": "UPG-141-06",
        "category": "UPGRADE",
        "modules": ["hms_stem_picker_engine.py", "hms_telemetry_bridge.py", "telemetry_ui.py"],
        "description": "Added stem quarantine/keep picker engine and live Web-DAW telemetry bridge",
        "status": "PATCHED",
        "updated_at": "2026-12-02 13:15",
    },
    {
        "id": "FIX-141-07",
        "category": "REPAIR",
        "modules": ["fix_mvsep_wait_timeout.py", "audit_v1_4_ui_wiring.py"],
        "description": "Added MVSep ConnectTimeoutError retry guard and v1.4 UI wiring audit checks",
        "status": "PATCHED",
        "updated_at": "2026-12-02 13:15",
    },
]


# ==============================================================================
# FUNCTION 1: INSPECT LIVE SOURCE, EXE/INSTALLER & GIT SYNC STATES
# ==============================================================================
def inspect_artifact_states(repo_dir: Path, modules: list[str]) -> dict:
    """
    Inspects live Source syntax/size, dist\\_internal + installer_out timestamps,
    and Git tracking/push state for a list of target module filenames.
    """
    try:
        dist_exe = repo_dir / "dist" / "HMS_Studio_Suite" / "HMS_Studio_Suite.exe"
        setup_exes = sorted(
            (repo_dir / "installer_out").glob("HMS_Studio_Suite_*_Setup.exe"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ) if (repo_dir / "installer_out").is_dir() else []

        # Collect Git status and unpushed commit file sets safely
        dirty_files = set()
        unpushed_files = set()
        tracked_files = set()
        if (repo_dir / ".git").exists():
            st_proc = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(repo_dir), capture_output=True, text=True, check=False
            )
            for line in st_proc.stdout.splitlines():
                if len(line) >= 4:
                    dirty_files.add(line[3:].strip().strip('"'))

            ls_proc = subprocess.run(
                ["git", "ls-files"],
                cwd=str(repo_dir), capture_output=True, text=True, check=False
            )
            tracked_files = {ln.strip() for ln in ls_proc.stdout.splitlines() if ln.strip()}

            up_proc = subprocess.run(
                ["git", "diff", "--name-only", "origin/main..HEAD"],
                cwd=str(repo_dir), capture_output=True, text=True, check=False
            )
            unpushed_files = {ln.strip() for ln in up_proc.stdout.splitlines() if ln.strip()}

        src_flags, exe_flags, git_flags = [], [], []
        for mod in modules:
            fpath = repo_dir / mod
            if not fpath.is_file() or fpath.stat().st_size == 0:
                src_flags.append(f"{mod}:MISSING/0B")
                exe_flags.append("N/A")
                git_flags.append("MISSING")
                continue

            # Verify Python syntax in memory without creating __pycache__
            if fpath.suffix.lower() == ".py":
                try:
                    ast.parse(fpath.read_text(encoding="utf-8", errors="ignore"))
                    src_flags.append("OK")
                except SyntaxError:
                    src_flags.append(f"{mod}:SYNTAX_ERR")
            else:
                src_flags.append("OK")

            # Compare file mtime against compiled bundle & latest Setup.exe
            src_mtime = fpath.stat().st_mtime
            if not dist_exe.is_file():
                exe_flags.append("NoDist")
            else:
                # HTML/data files live directly in _internal; .py files compile into PYZ
                internal_copy = repo_dir / "dist" / "HMS_Studio_Suite" / "_internal" / mod
                ref_mtime = internal_copy.stat().st_mtime if internal_copy.is_file() else dist_exe.stat().st_mtime
                if src_mtime > ref_mtime + 2.0:
                    exe_flags.append("Stale")
                elif setup_exes and setup_exes[0].stat().st_mtime >= src_mtime:
                    exe_flags.append(setup_exes[0].name.replace("HMS_Studio_Suite_", "").replace("_Setup.exe", ""))
                else:
                    exe_flags.append("BundledOnly")

            # Determine Git sync status for this file
            if mod in dirty_files:
                git_flags.append("Uncommitted")
            elif mod not in tracked_files:
                git_flags.append("Untracked")
            elif mod in unpushed_files:
                git_flags.append("Unpushed")
            else:
                git_flags.append("Synced")

        def _summarize(flags: list[str], ok_label: str) -> str:
            unique = list(dict.fromkeys(flags))
            return ok_label if unique == [ok_label] else ", ".join(unique)

        return {
            "source": _summarize(src_flags, "OK"),
            "exe": _summarize(exe_flags, "v1.4.1"),
            "git": _summarize(git_flags, "Synced"),
        }
    except Exception:
        print("[ERROR] Failed inspecting artifact states:")
        print(traceback.format_exc())
        return {"source": "Unknown", "exe": "Unknown", "git": "Unknown"}


# ==============================================================================
# FUNCTION 2: LOAD OR INITIALIZE STATUS LEDGER JSON
# ==============================================================================
def load_or_init_ledger(repo_dir: Path = DEFAULT_REPO_DIR) -> dict:
    """
    Loads status_ledger.json from repo_dir or initializes it with baseline entries.
    """
    ledger_path = repo_dir / LEDGER_FILENAME
    try:
        repo_dir.mkdir(parents=True, exist_ok=True)
        if ledger_path.is_file() and ledger_path.stat().st_size > 0:
            data = json.loads(ledger_path.read_text(encoding="utf-8"))
            print(f"[INFO] Loaded existing status ledger ({len(data.get('entries', []))} items) -> {ledger_path}")
            return data

        print(f"[RUN] Initializing new status ledger at -> {ledger_path}")
        data = {
            "project": "HMS Stem Cleaner & HMS Unified Studio Suite",
            "owner": "Charles Pinkerton Sr. / 337 West Productions",
            "version": "v1.4.1",
            "entries": list(SEED_ENTRIES),
        }
        tmp_path = ledger_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp_path, ledger_path)
        print(f"[SUCCESS] Initialized {ledger_path} with {len(data['entries'])} baseline items.")
        return data
    except Exception:
        print("[ERROR] Failed loading or initializing status ledger:")
        print(traceback.format_exc())
        return {"project": "HMS Studio Suite", "owner": "337 West Productions", "version": "v1.4.1", "entries": []}


# ==============================================================================
# FUNCTION 3: RENDER ATOMIC UPDATE_STATUS_LOG.MD
# ==============================================================================
def render_update_status_markdown(repo_dir: Path, ledger: dict) -> Path | None:
    """
    Builds UPDATE_STATUS_LOG.md using a list of single-line strings and writes
    atomically via .tmp + os.replace() so partial writes never corrupt the log.
    """
    md_path = repo_dir / MARKDOWN_FILENAME
    tmp_path = md_path.with_suffix(".tmp")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    try:
        entries = ledger.get("entries", [])
        counts = {s: sum(1 for e in entries if e.get("status") == s) for s in VALID_STATUSES}

        lines = [
            "# HMS Unified Studio Suite — Repair, Upgrade & Update Status Log",
            f"**Owner:** {ledger.get('owner', 'Charles Pinkerton Sr. / 337 West Productions')}",
            f"**Active Release Target:** `{ledger.get('version', 'v1.4.1')}`",
            f"**Last Audited:** {now_str}",
            f"**Lifecycle Summary:** `OPEN`: {counts['OPEN']} | `PATCHED`: {counts['PATCHED']} | `VERIFIED`: {counts['VERIFIED']} | `BUILT`: {counts['BUILT']} | `PUSHED`: {counts['PUSHED']}",
            "",
            "---",
            "",
            "## Status Lifecycle Legend",
            "- **`OPEN`**: Issue or enhancement identified and queued.",
            "- **`PATCHED`**: Code or UI updated in local repository (`C:\\github\\projects\\hms-stem-cleaner`).",
            "- **`VERIFIED`**: Passed syntax (`ast.parse`), `--test-bridge`, or runtime audit.",
            "- **`BUILT`**: Compiled into `dist\\HMS_Studio_Suite\\` and `installer_out\\HMS_Studio_Suite_*_Setup.exe`.",
            "- **`PUSHED`**: Committed, tagged, and pushed to `origin/main` (`bizmarke75/hms-stem-cleaner`).",
            "",
            "---",
            "",
            "## Tracked Repairs, Upgrades & Updates",
            "",
            "| Updated | ID | Type | Target Module(s) | Description | Status | Source | EXE / Setup | Git |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]

        for item in entries:
            mods_fmt = ", ".join(f"`{m}`" for m in item.get("modules", []))
            sync = item.get("live_sync", {"source": "OK", "exe": "Pending", "git": "Pending"})
            row = (
                f"| `{item.get('updated_at', now_str)}` "
                f"| `{item.get('id', 'LOG-000')}` "
                f"| **{item.get('category', 'UPDATE')}** "
                f"| {mods_fmt} "
                f"| {item.get('description', '')} "
                f"| `{item.get('status', 'PATCHED')}` "
                f"| `{sync.get('source', 'OK')}` "
                f"| `{sync.get('exe', 'Pending')}` "
                f"| `{sync.get('git', 'Pending')}` |"
            )
            lines.append(row)

        lines.extend([
            "",
            "---",
            "",
            "## CLI Quick Reference",
            "- **Refresh live Source/EXE/Git audit:** `python.exe .\\log_suite_status.py --sync`",
            "- **Log a new repair/upgrade/update:** `python.exe .\\log_suite_status.py --log REPAIR hms_ai_api_bridge.py \"Fixed port check\" --status VERIFIED`",
            "- **Mark verified items built after Inno Setup:** `python.exe .\\log_suite_status.py --sync --mark-built`",
            "- **Mark built items pushed after Git push:** `python.exe .\\log_suite_status.py --sync --mark-pushed`",
            "",
        ])

        tmp_path.write_text("\n".join(lines), encoding="utf-8")
        os.replace(tmp_path, md_path)
        print(f"[SUCCESS] Wrote {MARKDOWN_FILENAME} ({len(entries)} entries) -> {md_path}")
        return md_path
    except Exception:
        print(f"[ERROR] Failed rendering {MARKDOWN_FILENAME}:")
        print(traceback.format_exc())
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        return None


# ==============================================================================
# FUNCTION 4: RECORD NEW OR UPDATED REPAIR / UPGRADE / UPDATE ENTRY
# ==============================================================================
def record_status_entry(
    repo_dir: Path,
    category: str,
    modules: list[str],
    description: str,
    status: str = "PATCHED",
    item_id: str | None = None,
) -> dict | None:
    """
    Adds or updates an item in status_ledger.json and re-renders UPDATE_STATUS_LOG.md.
    """
    cat_u = category.strip().upper()
    stat_u = status.strip().upper()
    if cat_u not in VALID_CATEGORIES:
        print(f"[ERROR] Invalid category '{category}'. Use one of: {VALID_CATEGORIES}")
        return None
    if stat_u not in VALID_STATUSES:
        print(f"[ERROR] Invalid status '{status}'. Use one of: {VALID_STATUSES}")
        return None

    try:
        ledger = load_or_init_ledger(repo_dir)
        entries = ledger["entries"]
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

        # Auto-generate sequential ID if not explicitly supplied
        if not item_id:
            prefix = {"REPAIR": "FIX", "UPGRADE": "UPG", "UPDATE": "UPD"}[cat_u]
            item_id = f"{prefix}-141-{len(entries) + 1:02d}"

        live_sync = inspect_artifact_states(repo_dir, modules)
        new_record = {
            "id": item_id,
            "category": cat_u,
            "modules": modules,
            "description": description.strip(),
            "status": stat_u,
            "updated_at": now_str,
            "live_sync": live_sync,
        }

        # Update in-place if ID already exists, else append
        existing_idx = next((i for i, e in enumerate(entries) if e.get("id") == item_id), None)
        if existing_idx is not None:
            entries[existing_idx] = new_record
            print(f"[RUN] Updated existing status entry {item_id} -> {stat_u}")
        else:
            entries.append(new_record)
            print(f"[RUN] Appended new status entry {item_id} ({cat_u}) -> {stat_u}")

        ledger_path = repo_dir / LEDGER_FILENAME
        tmp_path = ledger_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
        os.replace(tmp_path, ledger_path)

        render_update_status_markdown(repo_dir, ledger)
        return new_record
    except Exception:
        print("[ERROR] Failed recording status entry:")
        print(traceback.format_exc())
        return None


# ==============================================================================
# FUNCTION 5: SYNC ALL ENTRIES WITH LIVE DISK / EXE / GIT STATE
# ==============================================================================
def sync_all_entries_with_repo(
    repo_dir: Path = DEFAULT_REPO_DIR,
    promote_built: bool = False,
    promote_pushed: bool = False,
) -> dict | None:
    """
    Re-evaluates live Source, EXE/Setup, and Git status for every logged entry.
    Optionally promotes VERIFIED -> BUILT and BUILT -> PUSHED during release builds.
    """
    print("=" * 75)
    print(f"[RUN] Syncing all status ledger items against live repo -> {repo_dir}")
    print("=" * 75)
    try:
        ledger = load_or_init_ledger(repo_dir)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

        for item in ledger.get("entries", []):
            sync = inspect_artifact_states(repo_dir, item.get("modules", []))
            item["live_sync"] = sync

            # Auto-promote lifecycle status when build/push flags or live states confirm
            if promote_built and item.get("status") in ("PATCHED", "VERIFIED") and sync["exe"] != "Stale":
                item["status"] = "BUILT"
                item["updated_at"] = now_str
            if promote_pushed and item.get("status") == "BUILT" and sync["git"] == "Synced":
                item["status"] = "PUSHED"
                item["updated_at"] = now_str

        ledger_path = repo_dir / LEDGER_FILENAME
        tmp_path = ledger_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
        os.replace(tmp_path, ledger_path)

        render_update_status_markdown(repo_dir, ledger)
        print("[SUCCESS] Status ledger and UPDATE_STATUS_LOG.md synced with live repo state.")
        return ledger
    except Exception:
        print("[ERROR] Failed syncing status ledger with repo:")
        print(traceback.format_exc())
        return None


# ==============================================================================
# FUNCTION 6: ISOLATED SELF-TEST DRIVER
# ==============================================================================
def run_isolated_self_test() -> bool:
    """
    Runs end-to-end verification in a temporary directory without touching live files.
    """
    print("[RUN] Running isolated self-test in temporary directory...")
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_repo = Path(tmp_dir)
            (tmp_repo / "sample_mod.py").write_text("x = 1\n", encoding="utf-8")
            rec = record_status_entry(
                repo_dir=tmp_repo,
                category="REPAIR",
                modules=["sample_mod.py"],
                description="Isolated self-test repair entry",
                status="VERIFIED",
                item_id="TEST-01",
            )
            md_file = tmp_repo / MARKDOWN_FILENAME
            assert rec is not None and md_file.is_file()
            assert "TEST-01" in md_file.read_text(encoding="utf-8")
        print("[SUCCESS] Isolated self-test passed 100%.")
        return True
    except Exception:
        print("[ERROR] Isolated self-test failed:")
        print(traceback.format_exc())
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HMS Suite Repair, Upgrade & Update Status Logger")
    parser.add_argument("--repo", type=str, default=str(DEFAULT_REPO_DIR), help="Target repository directory")
    parser.add_argument("--init", action="store_true", help="Initialize status_ledger.json and UPDATE_STATUS_LOG.md")
    parser.add_argument("--sync", action="store_true", help="Refresh live Source/EXE/Git states across all items")
    parser.add_argument("--mark-built", action="store_true", help="Promote VERIFIED items to BUILT when packaged")
    parser.add_argument("--mark-pushed", action="store_true", help="Promote BUILT items to PUSHED when synced on Git")
    parser.add_argument("--log", nargs=3, metavar=("CATEGORY", "MODULES_CSV", "DESCRIPTION"), help="Record an entry")
    parser.add_argument("--id", type=str, default=None, help="Optional explicit ID (e.g., FIX-141-08)")
    parser.add_argument("--status", type=str, default="PATCHED", help="OPEN | PATCHED | VERIFIED | BUILT | PUSHED")
    parser.add_argument("--self-test", action="store_true", help="Run isolated temp-directory self-test")
    args = parser.parse_args()

    if args.self_test:
        sys.exit(0 if run_isolated_self_test() else 1)

    target_repo = Path(args.repo)
    if args.log:
        cat, mods_csv, desc = args.log
        mod_list = [m.strip() for m in mods_csv.split(",") if m.strip()]
        res = record_status_entry(target_repo, cat, mod_list, desc, status=args.status, item_id=args.id)
        sys.exit(0 if res else 1)

    if args.init or args.sync or args.mark_built or args.mark_pushed:
        res = sync_all_entries_with_repo(
            repo_dir=target_repo,
            promote_built=args.mark_built,
            promote_pushed=args.mark_pushed,
        )
        sys.exit(0 if res else 1)

    parser.print_help()