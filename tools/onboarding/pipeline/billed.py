from __future__ import annotations

import re

BILLED_FLAG = "billed"
BILLED_SEGMENT_RE = re.compile(r"(?<![a-z])billed", re.IGNORECASE)


def path_is_billed(path: str) -> bool:
    return any(BILLED_SEGMENT_RE.search(part) for part in str(path or "").replace("\\", "/").split("/"))


def is_billed(matter_id: str = "", *folder_paths: str) -> tuple[bool, str]:
    for path in folder_paths:
        if path_is_billed(path):
            return True, "its folder is in a Billed folder"
    if str(matter_id or "").strip():
        try:
            from vergil import client_edits

            if client_edits.list_flags(str(matter_id)).get(BILLED_FLAG):
                return True, "its Billed flag is ticked"
        except Exception:
            return True, "its Billed flag could not be read"
    return False, ""


def refusal(why: str) -> str:
    return (
        f"this matter is billed ({why}), and a billed matter is immutable: the work in its folders is what was billed for. "
        "Nothing was written, moved, renamed or overwritten. Only the owner can reopen it."
    )
