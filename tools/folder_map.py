from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Sequence

from agwu.folder_index import FOLDER_CODE_OF

STORE_KEY = "folder_map"
MAX_ENTRIES = 60
MAX_NAME = 60
MAX_VERSIONS = 200
ORDER_CODES = ("NMO", "OO", "CAO", "PSO", "SIO")
_FORBIDDEN = set('\\/:*?"<>|{}')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
PREVIEW_SURNAME = "EXAMPLE"
PREVIEW_ORDERS = ("NMO", "CAO")

DEFAULT_ENTRIES: tuple[dict[str, Any], ...] = (
    {"name": "Attendance-Notes", "per_order": True},
    {"name": "Court-Orders", "per_order": True},
    {"name": "Lexcel-Docs", "per_order": False},
    {"name": "Client's-Docs", "per_order": False},
    {"name": "Correspondence-with-Client", "per_order": False},
    {"name": "Correspondence-with-Counsel", "per_order": False},
    {"name": "Correspondence-with-Court", "per_order": False},
    {"name": "Correspondence-with-LAA", "per_order": False},
    {"name": "Correspondence-with-Other-Side", "per_order": False},
    {"name": "Correspondence-with-Process-Server", "per_order": False},
    {"name": "Invoices-and-Fee-Notes", "per_order": False},
    {"name": "LAA-Billing", "per_order": False},
    {"name": "LAA-Evidence", "per_order": False},
    {"name": "Other-Side's-Docs", "per_order": False},
    {"name": "Preliminary-Docs", "per_order": False},
)


class FolderMapError(ValueError):
    pass


def _key(name: str) -> str:
    import graph_files

    return graph_files.standard_folder_key(name)


def defaults() -> list[dict[str, Any]]:
    return [dict(e) for e in DEFAULT_ENTRIES]


def clean_entries(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise FolderMapError("The folder map needs at least one folder.")
    if len(raw) > MAX_ENTRIES:
        raise FolderMapError(f"The folder map can have at most {MAX_ENTRIES} folders.")
    out: list[dict[str, Any]] = []
    seen: dict[str, str] = {}
    for position, item in enumerate(raw, start=1):
        if not isinstance(item, dict) or not isinstance(item.get("name", ""), str) or not isinstance(item.get("per_order", False), bool):
            raise FolderMapError(f"Folder {position} is not a name and a per-order tick.")
        if any(ord(c) < 32 or ord(c) == 127 for c in str(item.get("name", ""))):
            raise FolderMapError(f"Folder {position} has a control character in its name.")
        name = " ".join(str(item.get("name", "")).split())
        if not name:
            raise FolderMapError(f"Folder {position} has no name.")
        label = f"Folder {position} ({name[:MAX_NAME]})"
        if len(name) > MAX_NAME:
            raise FolderMapError(f"{label} has a name longer than {MAX_NAME} characters.")
        if _FORBIDDEN & set(name):
            raise FolderMapError(f"{label} has a character a folder name cannot have (any of \\ / : * ? \" < > | {{ }}).")
        if ".." in name or name.startswith(".") or name.endswith((".", " ")):
            raise FolderMapError(f"{label} cannot start with a dot, end with a dot or contain two dots in a row.")
        if name.split(".")[0].lower() in _RESERVED:
            raise FolderMapError(f"{label} is a name Windows keeps for itself.")
        if not any(c.isalnum() for c in name):
            raise FolderMapError(f"{label} needs letters or numbers in its name.")
        key = _key(name)
        if key in seen:
            raise FolderMapError(f"{label} is the same folder as {seen[key]!r}; each name can appear once.")
        seen[key] = name
        out.append({"name": name, "per_order": bool(item.get("per_order", False))})
    return out


def _order_codes(order_types: Sequence[str]) -> list[str]:
    codes: list[str] = []
    for order_type in order_types:
        token = str(order_type or "").strip().upper()
        code = FOLDER_CODE_OF.get(token) if token in ORDER_CODES else None
        if code and code not in codes:
            codes.append(code)
    return codes


def folder_names(surname: str, order_types: Sequence[str] | None, entries: Sequence[dict[str, Any]] | None = None) -> list[str]:
    entries = defaults() if entries is None else entries
    suffix = str(surname).upper()
    codes = None if order_types is None else _order_codes(order_types)
    names: list[str] = []
    for entry in entries:
        if entry.get("per_order"):
            if codes is None:
                names.append(f"{entry['name']}-{suffix}")
                continue
            names += [f"{entry['name']}-({code})-{suffix}" for code in codes]
        else:
            names.append(f"{entry['name']}-{suffix}")
    return names


def _utc(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def read_versions(db_path: Any = None) -> list[dict[str, Any]]:
    import ops_db

    try:
        with ops_db.connect(db_path) as conn:
            row = conn.execute("SELECT value FROM pipeline_settings WHERE key = ?", (STORE_KEY,)).fetchone()
        if row is None:
            return []
        data = json.loads(str(row[0]))
        versions = []
        for v in data["versions"]:
            when = _utc(v["from_utc"])
            if when is None:
                raise FolderMapError("bad time")
            versions.append({"from_utc": str(v["from_utc"]), "by": str(v.get("by") or ""), "entries": clean_entries(v["entries"])})
        versions.sort(key=lambda v: _utc(v["from_utc"]))
        return versions
    except Exception as exc:
        ops_db.warn_store_unreadable_once("folder_map", exc, db_path)
        return []


def current_entries(db_path: Any = None) -> list[dict[str, Any]]:
    versions = read_versions(db_path)
    return [dict(e) for e in versions[-1]["entries"]] if versions else defaults()


def entries_for(created_utc: str | None, db_path: Any = None) -> list[dict[str, Any]]:
    versions = read_versions(db_path)
    if created_utc is None:
        return [dict(e) for e in versions[-1]["entries"]] if versions else defaults()
    opened = _utc(created_utc)
    if opened is None:
        return defaults()
    chosen = None
    for v in versions:
        if _utc(v["from_utc"]) <= opened:
            chosen = v
    return [dict(e) for e in chosen["entries"]] if chosen else defaults()


def save(actor: str, raw_entries: Any, *, db_path: Any = None) -> list[dict[str, Any]]:
    import ops_db

    actor = " ".join(str(actor or "").split())[:200]
    if not actor:
        raise FolderMapError("A change needs a named person.")
    entries = clean_entries(raw_entries)
    with ops_db.acting_as(actor), ops_db.connect(db_path) as conn:
        row = conn.execute("SELECT value FROM pipeline_settings WHERE key = ?", (STORE_KEY,)).fetchone()
        versions = read_versions(db_path) if row is not None else []
        if (versions[-1]["entries"] if versions else defaults()) == entries:
            return entries
        if len(versions) >= MAX_VERSIONS:
            raise FolderMapError("The folder map has been changed too many times to keep a record; ask a developer to tidy it.")
        versions.append({"from_utc": ops_db.utc_now_z(), "by": actor[:80], "entries": entries})
        conn.execute(
            "INSERT INTO pipeline_settings (key, value, updated_by, updated_utc) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_by = excluded.updated_by, updated_utc = excluded.updated_utc",
            (STORE_KEY, json.dumps({"versions": versions}, separators=(",", ":")), actor[:80], ops_db.utc_now_z()),
        )
    return entries


def preview(raw_entries: Any) -> dict[str, Any]:
    entries = clean_entries(raw_entries)
    have = {_key(e["name"]) for e in entries}
    gone = [e["name"] for e in DEFAULT_ENTRIES if _key(e["name"]) not in have]
    warnings = [f"Not in this map any more: {', '.join(gone)}. Parts of the system find a folder by its usual name, so a client made with a different name may not have it found."] if gone else []
    return {
        "surname": PREVIEW_SURNAME,
        "orders": list(PREVIEW_ORDERS),
        "folders": folder_names(PREVIEW_SURNAME, PREVIEW_ORDERS, entries),
        "without_orders": folder_names(PREVIEW_SURNAME, None, entries),
        "warnings": warnings,
    }


def view(*, can_edit: bool, db_path: Any = None) -> dict[str, Any]:
    versions = read_versions(db_path)
    last = versions[-1] if versions else None
    return {
        "can_edit": can_edit,
        "entries": current_entries(db_path),
        "default": defaults(),
        "is_default": current_entries(db_path) == defaults(),
        "changed_by": last["by"] if last else "",
        "changed_at": last["from_utc"] if last else "",
        "max_entries": MAX_ENTRIES,
        "max_name": MAX_NAME,
        "order_codes": list(ORDER_CODES),
        "preview": preview(current_entries(db_path)),
        "note": "Changes apply to clients opened after you save. Existing client folders are never moved, renamed or removed.",
    }
