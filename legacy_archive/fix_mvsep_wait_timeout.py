# Save as: C:\github\projects\hms-stem-cleaner\fix_mvsep_wait_timeout.py
# 1. Check / Download Your Timed-Out Job Right Now:
#      python.exe C:\github\projects\hms-stem-cleaner\fix_mvsep_wait_timeout.py --recover 20261120230817-7205938ad1-hms-mvsep-r3rv-ljm.flac
# 2. Preview Where 1200.0s Lives (Read-Only):
#      python.exe C:\github\projects\hms-stem-cleaner\fix_mvsep_wait_timeout.py --scan
# 3. Raise 1200.0s Wait Cap to 7200.0s (2 Hours):
#      python.exe C:\github\projects\hms-stem-cleaner\fix_mvsep_wait_timeout.py --apply --max-wait 7200

import argparse
import os
import py_compile
import re
import sys
import traceback
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests

HMS_REPO_DIR = r"C:\github\projects\hms-stem-cleaner"
API_GET_URL = "https://mvsep.com/api/separation/get"
REQUEST_TIMEOUT = (15, 120)


# ==============================================================================
# FUNCTION 1: CHECK LIVE STATUS OR RECOVER STEMS FROM A TIMED-OUT MVSEP HASH
# ==============================================================================
def check_or_recover_mvsep_job(job_hash, download_dir=None):
    """
    Queries MVSep for an existing job hash so a locally timed-out Pass 1 job
    can be inspected or downloaded immediately without re-queuing.

    Args:
        job_hash (str): MVSep job hash ID from the log.
        download_dir (str | None): Folder to save finished stems into when status == 'done'.

    Returns:
        dict | None: Job status payload and list of saved files, or None on error.
    """
    clean_hash = (job_hash or "").strip()
    print("=" * 75)
    print(f"[RUN] Checking remote MVSep status for hash: {clean_hash}")
    print("=" * 75)

    if not clean_hash:
        print("[ERROR] Empty job hash provided.")
        return None

    try:
        resp = requests.get(API_GET_URL, params={"hash": clean_hash}, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            print(f"[ERROR] MVSep returned HTTP {resp.status_code}: {resp.text[:300]}")
            return None

        payload = resp.json()
        status = payload.get("status", "unknown")
        data_block = payload.get("data", {}) or {}
        print(f"[INFO] Remote MVSep Job Status: {status.upper()}")

        if status == "waiting":
            order = data_block.get("current_order", "?")
            ahead = data_block.get("queue_count", "?")
            print(f"[INFO] Still queued on MVSep GPU servers (position={order}, total_ahead={ahead}).")
            print("[INFO] Wait for this job to finish before starting a new Free-Tier job.")
            return {"status": status, "queue_order": order, "queue_count": ahead, "saved_files": []}

        if status in ("processing", "distributing", "merging"):
            print(f"[INFO] GPU is actively working on this job ({status}). Re-run --recover in ~1 minute.")
            return {"status": status, "saved_files": []}

        if status != "done":
            msg = data_block.get("message", "No extra message returned.")
            print(f"[ERROR] Job is not downloadable (status={status}): {msg}")
            return {"status": status, "saved_files": []}

        # Job is DONE — collect download URLs (either direct stem list or ZIP link)
        files_list = data_block.get("files") or []
        zip_link = data_block.get("link")
        saved_files = []

        if not download_dir:
            download_dir = str(Path.home() / "Downloads" / f"MVSep_Recovered_{clean_hash[:14]}")
        os.makedirs(download_dir, exist_ok=True)
        print(f"[INFO] Saving completed stems into: {download_dir}")

        download_targets = []
        if isinstance(files_list, list) and files_list:
            for item in files_list:
                if not isinstance(item, dict):
                    continue
                url = item.get("url") or item.get("link")
                name = item.get("name") or (unquote(urlparse(url).path.rsplit("/", 1)[-1]) if url else "")
                if url and name:
                    download_targets.append((url, os.path.basename(str(name).replace("\\", "/"))))
        elif zip_link:
            zname = unquote(urlparse(zip_link).path.rsplit("/", 1)[-1]) or "stems.zip"
            download_targets.append((zip_link, os.path.basename(zname)))

        if not download_targets:
            print("[ERROR] Job is 'done' but no download URLs were present in MVSep's response.")
            return {"status": status, "saved_files": []}

        for url, fname in download_targets:
            out_path = os.path.join(download_dir, fname)
            print(f"[RUN] Downloading {fname}...")
            with requests.get(url, stream=True, timeout=REQUEST_TIMEOUT) as dr:
                dr.raise_for_status()
                with open(out_path, "wb") as out_f:
                    for chunk in dr.iter_content(chunk_size=16384):
                        if chunk:
                            out_f.write(chunk)
            mb = os.path.getsize(out_path) / (1024 * 1024)
            print(f"[SUCCESS] Saved ({mb:.2f} MB) -> {out_path}")
            saved_files.append(out_path)

        print(f"[SUCCESS] Recovered {len(saved_files)} file(s) from timed-out job!")
        return {"status": status, "saved_files": saved_files, "download_dir": download_dir}

    except Exception:
        print("[ERROR] Failed checking or recovering MVSep job:")
        print(traceback.format_exc())
        return None


# ==============================================================================
# FUNCTION 2: LOCATE & RAISE HARDCODED 1200.0s MAX WAIT TIMEOUT IN REPO
# ==============================================================================
def raise_mvsep_max_wait_timeout(repo_dir=HMS_REPO_DIR, new_max_wait=7200.0, dry_run=True):
    """
    Finds the Python file(s) containing 'exceeded max wait time' and updates
    their 1200 / 1200.0 second polling limit to new_max_wait (default 7200.0s = 2h).

    Args:
        repo_dir (str): Path to the HMS repository root.
        new_max_wait (float): Replacement max queue wait timeout in seconds.
        dry_run (bool): When True, previews matching lines without writing files.

    Returns:
        list[str]: Paths of matched/updated files.
    """
    norm_repo = os.path.normpath(repo_dir)
    updated_files = []

    print("\n" + "=" * 75)
    print(f"[RUN] Scanning {norm_repo} for 1200.0s MVSep max-wait cap (new={new_max_wait:.1f}s, dry_run={dry_run})")
    print("=" * 75)

    try:
        for fname in sorted(os.listdir(norm_repo)):
            if not fname.lower().endswith(".py") or fname == os.path.basename(__file__):
                continue
            fpath = os.path.join(norm_repo, fname)
            if not os.path.isfile(fpath):
                continue

            with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()

            full_text_low = "".join(lines).lower()
            # Restrict edits strictly to modules implementing the MVSep max-wait check
            if "exceeded max wait time" not in full_text_low:
                continue

            print(f"[INFO] Found MVSep max-wait poller in: {fname}")
            new_lines = []
            file_changed = False

            for lineno, line in enumerate(lines, start=1):
                low = line.lower()
                # Guard against touching window dimensions (geometry/width/height)
                is_wait_line = any(k in low for k in ("wait", "poll", "timeout", "deadline"))
                is_ui_size = any(k in low for k in ("geometry", "width", "height", "minsize"))

                if is_wait_line and not is_ui_size and re.search(r"\b1200(?:\.0)?\b", line):
                    # Preserve int vs float style cleanly
                    replacement = f"{new_max_wait:.1f}" if "1200.0" in line else str(int(new_max_wait))
                    patched_line = re.sub(r"\b1200(?:\.0)?\b", replacement, line)
                    print(f"       Line {lineno:4d} OLD: {line.rstrip()}")
                    print(f"       Line {lineno:4d} NEW: {patched_line.rstrip()}")
                    new_lines.append(patched_line)
                    file_changed = True
                else:
                    new_lines.append(line)

            if not file_changed:
                print(f"[INFO] '{fname}' mentions 'exceeded max wait time', but no literal 1200 wait line matched.")
                print("[INFO] Check if max_wait is passed from a caller or UI payload.")
                continue

            if not dry_run:
                tmp_path = f"{fpath}.tmp"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    f.writelines(new_lines)
                # Verify valid Python syntax before atomically swapping
                py_compile.compile(tmp_path, doraise=True)
                os.replace(tmp_path, fpath)
                print(f"[SUCCESS] Updated & syntax-verified: {fpath}")

            updated_files.append(fpath)

        if not updated_files:
            print("[INFO] No files modified.")
        return updated_files

    except Exception:
        print("[ERROR] Failed scanning/patching MVSep max wait timeout:")
        print(traceback.format_exc())
        return []


# ==============================================================================
# ISOLATED CLI VERIFICATION DRIVER
# ==============================================================================
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Recover timed-out MVSep jobs & raise 1200.0s wait cap")
    parser.add_argument("--recover", metavar="HASH", help="Check status / download stems for a timed-out MVSep hash")
    parser.add_argument("--out", metavar="DIR", help="Optional folder to save recovered stems into")
    parser.add_argument("--scan", action="store_true", help="Read-only scan for hardcoded 1200.0s MVSep wait caps")
    parser.add_argument("--apply", action="store_true", help="Patch 1200.0s wait cap to --max-wait seconds")
    parser.add_argument("--max-wait", type=float, default=7200.0, help="New max wait time in seconds (default: 7200 = 2 hours)")
    args = parser.parse_args()

    if args.recover:
        check_or_recover_mvsep_job(args.recover, download_dir=args.out)

    if args.scan or (not args.recover and not args.apply):
        raise_mvsep_max_wait_timeout(HMS_REPO_DIR, new_max_wait=args.max_wait, dry_run=True)

    if args.apply:
        raise_mvsep_max_wait_timeout(HMS_REPO_DIR, new_max_wait=args.max_wait, dry_run=False)