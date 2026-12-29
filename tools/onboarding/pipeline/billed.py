from __future__ import annotations

import re

BILLED_FLAG = "billed"


def path_is_billed(path: str) -> bool:
    from graph_files import in_billed_folder

    return in_billed_folder(path)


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


def post_bill_name(name: str) -> str:
    from graph_files import POST_BILL_PREFIX, is_post_bill_name

    return name if is_post_bill_name(name) else POST_BILL_PREFIX + name


def refusal(why: str) -> str:
    return (
        f"this matter is billed ({why}), and a billed matter is immutable: the work in its folders is what was billed for. "
        "Nothing was written, moved, renamed or overwritten. Only the owner can reopen it."
    )
