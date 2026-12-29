
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

import firm_profile
import graph_files

try:
    import ops_db
except Exception:
    ops_db = None

MAX_CLIENTS_PER_REQUEST = 10
LIVE_ROOT_PREFIX = f"{firm_profile.load_profile().library_root}/"


def clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def normalise_key(value: Any) -> str:
    text = clean_text(value).lower().replace("’", "'")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def normalise_graph_path(path: Any) -> str:
    raw = str(path or "").strip()
    if not raw:
        return ""
    try:
        return re.sub(r"/+", "/", graph_files.normalise_onedrive_path(raw).relative_path).strip("/")
    except Exception:
        return re.sub(r"/+", "/", raw.replace("\\", "/")).strip("/")


def candidate_label(row: Mapping[str, Any]) -> str:
    name = clean_text(row.get("client_name") or row.get("matter_name") or "Unknown")
    ref = clean_text(row.get("company_reference") or row.get("case_reference"))
    dob = clean_text(row.get("dob_iso"))
    bits = [bit for bit in [f"ref {ref}" if ref else "", f"DOB {dob}" if dob else ""] if bit]
    return f"{name} ({' | '.join(bits)})" if bits else name


def select_single_client_row(rows: Sequence[Mapping[str, Any]], query: str) -> tuple[dict[str, Any] | None, str]:
    unique: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = clean_text(row.get("matter_id"))
        if not key:
            key = "|".join(
                clean_text(row.get(field)).lower()
                for field in ("client_name", "matter_name", "company_reference", "case_reference")
            )
        unique.setdefault(key, dict(row))
    candidates = list(unique.values())
    if not candidates:
        return None, f"No local client DB match found for: {query}"
    if len(candidates) == 1:
        return candidates[0], ""

    q = clean_text(query).lower()
    exact = [
        row for row in candidates
        if q in {
            clean_text(row.get("client_name")).lower(),
            clean_text(row.get("matter_name")).lower(),
            clean_text(row.get("company_reference")).lower(),
            clean_text(row.get("case_reference")).lower(),
        }
    ]
    if len(exact) == 1:
        return exact[0], ""
    options = "\n".join(f"- {candidate_label(row)}" for row in candidates[:6])
    return None, f"More than one possible client for '{query}'. Add the CaseForge reference or pick one:\n{options}"




def _cached_matter_path(row: Mapping[str, Any], query: str) -> str:
    matter_id = clean_text(row.get("matter_id"))
    try:
        import agwu

        _result = agwu.resolve_folder(matter_id, caller="agwu.client_rows._cached_matter_path")
        locations = [] if _result.status == "not_found" else [_result.__dict__]
    except Exception:
        locations = []
    fallback = ""
    for location in locations:
        path = normalise_graph_path(location.get("matter_folder_path"))
        if path:
            if not fallback:
                fallback = path
            try:
                if ops_db is not None and ops_db.get_onedrive_item_by_path(path):
                    return path
            except Exception:
                pass
    return fallback if ops_db is None else ""


def matter_path_for_row(row: Mapping[str, Any], query: str = "") -> str:
    cached = _cached_matter_path(row, query or clean_text(row.get("client_name")))
    if cached:
        return cached
    direct = normalise_graph_path(row.get("live_matter_folder"))
    if direct:
        try:
            if ops_db is not None and ops_db.get_onedrive_item_by_path(direct):
                return direct
        except Exception:
            pass
    if ops_db is None:
        return direct
    client_name = clean_text(row.get("client_name") or row.get("matter_name") or query)
    if not client_name:
        return direct
    try:
        matches = ops_db.search_onedrive_items(client_name, folders_only=True, limit=20)
    except Exception:
        return ""
    name_key = normalise_key(client_name)
    scored: list[tuple[int, str]] = []
    for item in matches:
        path = normalise_graph_path(item.get("path"))
        name = clean_text(item.get("name"))
        if not path or LIVE_ROOT_PREFIX not in path:
            continue
        depth_after_live = len(path.split(LIVE_ROOT_PREFIX, 1)[1].split("/"))
        if depth_after_live != 2:
            continue
        item_key = normalise_key(name)
        score = 100 if item_key == name_key else 80 if name_key and name_key in item_key else 20
        scored.append((score, path))
    scored.sort(reverse=True)
    return scored[0][1] if scored else direct
