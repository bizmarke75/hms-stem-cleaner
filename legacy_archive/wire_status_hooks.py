# Save as: C:\github\projects\hms-stem-cleaner\wire_status_hooks.py
# Run    : python.exe C:\github\projects\hms-stem-cleaner\wire_status_hooks.py

import os
import py_compile
import shutil
import sys
import traceback
from pathlib import Path

REPO_DIR = Path(r"C:\github\projects\hms-stem-cleaner")


def _atomic_write_verified(target: Path, text: str) -> None:
    tmp = target.with_suffix(".tmp.py")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    py_compile.compile(str(tmp), doraise=True)
    shutil.copy2(target, target.with_suffix(".py.bak"))
    os.replace(tmp, target)


def wire_release_script_hook(repo_dir: Path = REPO_DIR) -> bool:
    target = repo_dir / "release_v1_4_1_suite.py"
    print("=" * 75)
    print(f"[RUN] Inspecting line numbers in: {target}")
    print("=" * 75)
    try:
        if not target.is_file():
            print(f"[ERROR] File not found: {target}")
            return False

        raw = target.read_text(encoding="utf-8")
        if "sync_all_entries_with_repo" in raw:
            print("[INFO] release_v1_4_1_suite.py already has the status hook wired.")
            return True

        lines = raw.splitlines(keepends=True)

        # Find the last 'push' line in the script so promote_pushed runs right after git push
        push_idx = None
        for idx, line in enumerate(lines):
            low = line.lower()
            if "push" in low and ("git" in low or "origin" in low or "run(" in low):
                push_idx = idx

        # Fallback: insert right before the final sys.exit / return True in main
        if push_idx is None:
            for idx in range(len(lines) - 1, -1, -1):
                s = lines[idx].strip()
                if s.startswith("sys.exit(") or s == "return True":
                    push_idx = idx - 1
                    break

        if push_idx is None:
            print("[ERROR] Could not locate git push or main exit line in release_v1_4_1_suite.py.")
            return False

        ref_line = lines[push_idx]
        indent = ref_line[: len(ref_line) - len(ref_line.lstrip())]
        insert_line_num = push_idx + 2  # 1-based line number immediately after push_idx

        hook_lines = [
            f"{indent}from pathlib import Path as _StatusPath\n",
            f"{indent}from log_suite_status import sync_all_entries_with_repo as _sync_status\n",
            f"{indent}_sync_status(repo_dir=_StatusPath(__file__).resolve().parent, promote_pushed=True)\n",
        ]

        updated_lines = lines[: push_idx + 1] + hook_lines + lines[push_idx + 1 :]
        _atomic_write_verified(target, "".join(updated_lines))

        print(f"[SUCCESS] Inserted 3-line PUSHED hook at Line {insert_line_num} in {target.name}")
        print(f"[INFO] Backup saved -> {target.with_suffix('.py.bak')}")
        return True
    except Exception:
        print("[ERROR] Failed wiring release_v1_4_1_suite.py:")
        print(traceback.format_exc())
        return False


if __name__ == "__main__":
    ok = wire_release_script_hook()
    sys.exit(0 if ok else 1)