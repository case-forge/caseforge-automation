from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_VAR = "CASEFORGE_FIRM_PACK"


class PackError(RuntimeError):
    pass


def root() -> Path | None:
    named = os.environ.get(ENV_VAR, "").strip()
    if not named:
        return None
    folder = Path(named).expanduser()
    if not folder.is_dir():
        raise PackError(f"{ENV_VAR} names {folder}, which is not a folder")
    return folder


def path(*parts: str) -> Path:
    pack = root()
    if pack is not None and (pack / Path(*parts)).exists():
        return pack / Path(*parts)
    return REPO_ROOT / Path(*parts)


def profile_json(name: str) -> dict[str, Any]:
    own = path("profile", f"{name}.json")
    source = own if own.is_file() else REPO_ROOT / "profile" / f"{name}.example.json"
    return json.loads(source.read_text(encoding="utf-8"))
