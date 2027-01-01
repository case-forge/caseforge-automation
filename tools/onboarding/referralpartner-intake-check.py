#!/usr/bin/env python3
from __future__ import annotations

import runpy
import sys
from pathlib import Path

_NEW = Path(__file__).with_name("referrer_intake_check.py")

if __name__ == "__main__":
    sys.argv[0] = str(_NEW)
    runpy.run_path(str(_NEW), run_name="__main__")
else:
    globals().update(runpy.run_path(str(_NEW)))
