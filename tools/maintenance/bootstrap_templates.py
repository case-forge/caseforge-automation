#!/usr/bin/env python3

from __future__ import annotations

import sys
from pathlib import Path

LOCAL_DIR = Path(__file__).resolve().parent.parent.parent / "templates" / "Email Templates"

MINIMUM_EXPECTED = 30


def main() -> int:
    if not LOCAL_DIR.is_dir():
        print(f"ERROR: {LOCAL_DIR} is missing — templates are git-tracked, so this "
              "checkout is incomplete (bad clone or sparse checkout).")
        return 1
    count = sum(1 for p in LOCAL_DIR.iterdir() if p.is_file())
    if count < MINIMUM_EXPECTED:
        print(f"ERROR: only {count} files in {LOCAL_DIR} (expected >= {MINIMUM_EXPECTED}). "
              "Templates are git-tracked; restore them with `git checkout -- templates/`.")
        return 1
    print(f"Templates present: {count} files in {LOCAL_DIR}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
