"""Deprecated compatibility import; stem planning and download now live in hms_stem_engine."""

from __future__ import annotations

import argparse
import os
import sys

from hms_stem_engine import *  # noqa: F401, F403
from hms_stem_engine import download_mvsep_job_stems, normalize_selected_stems, run_selftest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Deprecated shim; use hms_stem_engine.py")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    parser.add_argument("--self-test", action="store_true", help="Alias for --selftest")
    parser.add_argument("--recover-hash", default="")
    parser.add_argument("--out", default="")
    parser.add_argument("--stems", default="")
    args = parser.parse_args()
    if args.recover_hash:
        output = os.path.abspath(args.out or os.path.join(os.getcwd(), f"Recovered_{args.recover_hash}_Stems"))
        result = download_mvsep_job_stems(
            args.recover_hash,
            output,
            f"{output}_Unused_Passes",
            pass_id="recovered",
            keep_stems=normalize_selected_stems(args.stems.split(",") if args.stems else None),
        )
        sys.exit(0 if result["ok"] else 1)
    if args.selftest or args.self_test:
        sys.exit(0 if run_selftest() else 1)
    sys.exit(0 if run_selftest() else 1)
