from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

SITE_DIR = Path(__file__).resolve().parents[2] / "products" / "statement-editor"


def site_module(name: str) -> ModuleType:
    key = f"amend_board_site_{name}"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, SITE_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module
