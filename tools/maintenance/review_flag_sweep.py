#!/usr/bin/env python3
"Clear To check flags whose data is now right, without anyone having to edit the matter again."
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parent.parent
for _p in (_TOOLS_DIR, _TOOLS_DIR / "vergil"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="resolve the flags that are now fixed (default: count only)")
    args = parser.parse_args(argv)
    from vergil import client_edits

    result = client_edits.sweep_review_flags(apply=args.apply)
    print(("applied: " if args.apply else "dry run: ") + ", ".join(f"{k} {v}" for k, v in result.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
