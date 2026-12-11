"""Deprecated compatibility import; stem separation now lives in hms_stem_engine."""

from __future__ import annotations

import argparse
import sys

from hms_stem_engine import *  # noqa: F401, F403
from hms_stem_engine import run_selftest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Deprecated shim; use hms_stem_engine.py")
    parser.add_argument("--selftest", action="store_true", help="Run localized module self-tests")
    parser.add_argument("--self-test", action="store_true", help="Alias for --selftest")
    args = parser.parse_args()
    if args.selftest or args.self_test:
        sys.exit(0 if run_selftest() else 1)
    sys.exit(0 if run_selftest() else 1)
