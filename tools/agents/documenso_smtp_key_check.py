#!/usr/bin/env python3

from __future__ import annotations

import hashlib
import hmac
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

LIVE = "resend-api-key"
COPIES = ("documenso-env",)
_SMTP_LINE = re.compile(r"^NEXT_PRIVATE_SMTP_PASSWORD=(.*)$", re.MULTILINE)


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def _documenso_smtp_password(env_text: str) -> str:
    found = _SMTP_LINE.findall(env_text or "")
    return found[0].strip().strip("\"'") if len(found) == 1 else ""


def _default_reader(name: str) -> str:
    import env_config

    return env_config.get_secret(name).reveal()


ENV_FILE_NAME = "documenso-env-file"


def _default_env_file() -> str | None:
    path = Path(os.getenv("DOCUMENSO_ENV_FILE", "/opt/caseforge-documenso/.env"))
    return path.read_text(encoding="utf-8") if path.is_file() else None


def check(*, read: Callable[[str], str] | None = None, env_file: Callable[[], str | None] | None = None) -> dict[str, Any]:
    if os.getenv("DOCUMENSO_API_ENABLED", "").strip() != "1":
        return {"available": False, "skipped": True, "in_sync": True, "differing": [], "error": ""}
    reader = read or _default_reader
    try:
        live = _digest(reader(LIVE).strip())
        differing: list[str] = []
        copies = [(name, _documenso_smtp_password(reader(name))) for name in COPIES]
        on_box = (env_file or _default_env_file)()
        if on_box is not None:
            copies.append((ENV_FILE_NAME, _documenso_smtp_password(on_box)))
        for name, copy in copies:
            if not copy:
                return {"available": False, "skipped": False, "in_sync": False, "differing": [], "error": f"{name}_unreadable"}
            if not hmac.compare_digest(live, _digest(copy)):
                differing.append(name)
    except Exception as exc:
        return {"available": False, "skipped": False, "in_sync": False, "differing": [], "error": type(exc).__name__}
    return {"available": True, "skipped": False, "in_sync": not differing, "differing": differing, "error": ""}


def main() -> int:
    result = check()
    print(result)
    if result["skipped"]:
        return 2
    return 0 if result["available"] and result["in_sync"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
