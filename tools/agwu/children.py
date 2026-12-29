#!/usr/bin/env python3
from __future__ import annotations

import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Mapping

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import graph_files

try:
    import ops_db
except Exception:
    ops_db = None

KEYWORD_KINDS = {
    "courtorders": "court_orders",
    "courtorder": "court_orders",
    "preliminary": "preliminary_docs",
    "preliminarydocs": "preliminary_docs",
    "clientsdocs": "clients_docs",
}
SOURCE_KINDS = ("preliminary_docs", "clients_docs", "court_orders")


def _text(value: Any) -> str:
    return str(value or "").strip()


def normalise_path(value: Any) -> str:
    try:
        return graph_files.normalise_onedrive_path(str(value or "")).__dict__["relative_path"]
    except Exception:
        return _text(value)


def normalise_keyword(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def modified_of(item: Mapping[str, Any]) -> str:
    return _text(item.get("modified_utc") or item.get("modified") or item.get("lastModifiedDateTime"))


def _index_rows(parent_path: str, item_type: str) -> list[dict[str, Any]]:
    if ops_db is None:
        return []
    parent = normalise_path(parent_path)
    if not parent:
        return []
    try:
        parent_item = ops_db.get_onedrive_item_by_path(parent)
    except Exception:
        parent_item = None
    try:
        rows: list = []
        if parent_item:
            rows = ops_db.list_onedrive_children(
                drive_id=_text(parent_item.get("drive_id")),
                parent_item_id=_text(parent_item.get("item_id")),
                item_type=item_type,
            )
        if not rows:
            rows = ops_db.list_onedrive_children(parent_path=parent, item_type=item_type)
    except Exception:
        rows = []
    out = []
    for row in rows:
        item = dict(row)
        item["modified_utc"] = modified_of(item)
        item["source"] = "index"
        out.append(item)
    return out


def _graph_row(item: Mapping[str, Any], base: str, drive_id: str = "") -> dict[str, Any] | None:
    name = _text(item.get("name"))
    if not name:
        return None
    modified = _text(item.get("lastModifiedDateTime"))
    return {
        "path": f"{base}/{name}" if base else name,
        "name": name,
        "item_id": _text(item.get("id")),
        "drive_id": _text((item.get("parentReference") or {}).get("driveId") or drive_id),
        "type": "folder" if item.get("folder") else "file",
        "modified": modified,
        "modified_utc": modified,
        "size": item.get("size"),
        "modified_by": _text(((item.get("lastModifiedBy") or {}).get("user") or {}).get("displayName")),
        "webUrl": _text(item.get("webUrl")),
        "source": "graph",
    }


def graph_children(parent_path: str, access_token: str | None = None) -> list[dict[str, Any]]:
    payload = graph_files.list_children(parent_path, access_token=access_token)
    base = normalise_path(parent_path)
    drive_id = _text(payload.get("drive_id"))
    rows = (_graph_row(item, base, drive_id) for item in payload.get("value") or [])
    return [row for row in rows if row]


def children_by_id(drive_id: str, item_id: str, *, parent_path: str = "", access_token: str | None = None) -> list[dict[str, Any]]:
    access_token = access_token or graph_files.token()
    base = normalise_path(parent_path)
    url = (
        f"{graph_files.GRAPH}/drives/{urllib.parse.quote(_text(drive_id), safe='')}"
        f"/items/{urllib.parse.quote(_text(item_id), safe='')}/children?$top=999"
    )
    rows: list[dict[str, Any]] = []
    while url:
        payload = graph_files.graph_json(url, access_token)
        for item in payload.get("value") or []:
            row = _graph_row(item, base, _text(drive_id))
            if row:
                rows.append(row)
        url = str(payload.get("@odata.nextLink") or "")
    return rows


def children_of(
    parent_path: str,
    *,
    item_type: str = "",
    allow_live_fallback: bool = False,
    access_token: str | None = None,
    caller: str = "",
) -> list[dict[str, Any]]:
    rows = _index_rows(parent_path, item_type)
    if rows or not allow_live_fallback:
        return rows
    try:
        return [row for row in graph_children(parent_path, access_token) if not item_type or row.get("type") == item_type]
    except Exception:
        return []


def folder_kind_of(item: Mapping[str, Any]) -> str:
    return graph_files.folder_kind(_text(item.get("name"))).kind


def choose_folder(children: list[Mapping[str, Any]], keyword: str) -> dict[str, Any]:
    key = normalise_keyword(keyword)
    kind = KEYWORD_KINDS.get(key)
    folders = [dict(item) for item in children if item.get("type") == "folder"]
    matches = [item for item in folders if kind and folder_kind_of(item) == kind]
    if not matches:
        matches = [item for item in folders if key in normalise_keyword(_text(item.get("name")))]
    if not matches:
        return {}
    matches.sort(key=lambda item: _text(item.get("name")).lower())
    return matches[0]


def candidate_source_folders(matter_path: str, children: list[Mapping[str, Any]]) -> list[str]:
    paths = [normalise_path(matter_path)]
    for item in children:
        if item.get("type") == "folder" and folder_kind_of(item) in SOURCE_KINDS:
            path = normalise_path(item.get("path"))
            if path and path not in paths:
                paths.append(path)
    return paths


def list_candidate_files(
    matter_path: str,
    children: list[Mapping[str, Any]],
    *,
    allow_live_fallback: bool = False,
    access_token: str | None = None,
    lister: Any = None,
) -> list[dict[str, Any]]:
    files = [dict(item) for item in children if item.get("type") == "file"]
    for folder_path in candidate_source_folders(matter_path, children)[1:]:
        if lister is not None:
            files.extend(lister(folder_path, item_type="file", access_token=access_token))
        else:
            files.extend(children_of(folder_path, item_type="file", allow_live_fallback=allow_live_fallback, access_token=access_token))
    return files


STALE_INDEX_MINUTES = 120


def index_age() -> dict[str, Any]:
    from datetime import datetime, timezone

    if ops_db is None:
        return {"last_seen_utc": "", "age_minutes": None}
    try:
        with ops_db.connect() as conn:
            seen = _text(conn.execute("SELECT MAX(last_seen_utc) FROM onedrive_items").fetchone()[0])
        when = datetime.fromisoformat(seen.replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return {"last_seen_utc": seen, "age_minutes": int((datetime.now(timezone.utc) - when).total_seconds() // 60)}
    except Exception:
        return {"last_seen_utc": "", "age_minutes": None}


def listing(parent_path: str, *, depth: int = 1, since: str = "", live: bool = False, access_token: str | None = None) -> dict[str, Any]:
    base = normalise_path(parent_path)
    out: list[dict[str, Any]] = []

    def walk(path: str, level: int) -> None:
        rows = graph_children(path, access_token) if live else _index_rows(path, "")
        for row in rows:
            if modified_of(row) >= since:
                out.append({k: row.get(k) for k in ("path", "type", "item_type", "modified_utc", "size", "size_bytes", "modified_by", "item_id", "drive_id") if row.get(k) not in (None, "")})
            if level < depth and (row.get("type") or row.get("item_type")) == "folder":
                walk(_text(row.get("path")), level + 1)

    walk(base, 1)
    out.sort(key=lambda r: str(r.get("modified_utc") or ""), reverse=True)
    result: dict[str, Any] = {"folder": base, "source": "graph" if live else "index", "count": len(out), "items": out}
    if not live:
        age = index_age()
        result.update(age)
        if age["age_minutes"] is None or age["age_minutes"] > STALE_INDEX_MINUTES:
            result["warning"] = "the index looks stale or its age is unknown: add --live to ask Graph"
    return result
