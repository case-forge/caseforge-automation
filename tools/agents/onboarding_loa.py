#!/usr/bin/env python3

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db
from agents import opening_letter_finalise as ccl_finalise
from env_bootstrap import load_repo_secrets
from graph_mail_safe_ops import GraphClient, _must


@dataclass
class FilePair:
    docx: dict[str, str]
    pdf: dict[str, str]
    pdf_from_docx: bool = False


@dataclass
class WsCheck:
    ok: bool
    pair: FilePair | None
    expected_docx: str
    expected_pdf: str
    issue: str = ""
    found: list[str] | None = None


def clean_text(value: Any) -> str:
    return ccl_finalise.clean_text(value)


def surname_label(name: str) -> str:
    bits = clean_text(name).split()
    return bits[-1].upper() if bits else "CLIENT"


def graph_mail_client_from_env() -> GraphClient:
    load_repo_secrets(repo_root=REPO_ROOT, required_keys=())
    return GraphClient(
        tenant_id=_must(os.getenv("GRAPH_TENANT_ID", ""), "GRAPH_TENANT_ID"),
        client_id=_must(os.getenv("GRAPH_MAIL_CLIENT_ID", os.getenv("GRAPH_CLIENT_ID", "")), "GRAPH_MAIL_CLIENT_ID or GRAPH_CLIENT_ID"),
        client_secret=_must(os.getenv("GRAPH_MAIL_CLIENT_SECRET", os.getenv("GRAPH_CLIENT_SECRET", "")), "GRAPH_MAIL_CLIENT_SECRET or GRAPH_CLIENT_SECRET"),
        mailbox_upn=_must(os.getenv("GRAPH_MAILBOX_UPN", ""), "GRAPH_MAILBOX_UPN"),
        max_retries=max(0, int(os.getenv("CASEFORGE_ONBOARDING_LOA_MAX_RETRIES", "3") or "3")),
        retry_base_seconds=max(0.1, float(os.getenv("CASEFORGE_ONBOARDING_LOA_RETRY_BASE_SECONDS", "0.8") or "0.8")),
    )


def _append_files_under_folder(
    conn: Any,
    rows: list[dict[str, str]],
    seen: set[tuple[str, str]],
    folder_path: str,
    *,
    scan_limit: int,
) -> None:
    clean_path = ops_db.normalise_graph_path(folder_path)
    if not clean_path:
        return
    prefix = f"{clean_path}/"
    found = conn.execute(
        """
        SELECT item_id, drive_id, path, name, modified_utc
        FROM onedrive_items
        WHERE deleted_at_utc IS NULL
          AND item_type = 'file'
          AND (
            path = ? COLLATE NOCASE
            OR substr(path, 1, ?) = ? COLLATE NOCASE
          )
        ORDER BY COALESCE(modified_utc, '') DESC, path COLLATE NOCASE
        LIMIT ?
        """,
        (clean_path, len(prefix), prefix, max(50, min(int(scan_limit or 1500), 5000))),
    ).fetchall()
    for row in found:
        key = (str(row["drive_id"] or ""), str(row["item_id"] or ""))
        if key in seen:
            continue
        seen.add(key)
        rows.append({name: clean_text(row[name]) for name in ("item_id", "drive_id", "path", "name", "modified_utc")})


def _fallback_client_folder_paths(conn: Any, client_name: str) -> list[str]:
    name = clean_text(client_name)
    if not name:
        return []
    found = conn.execute(
        """
        SELECT path, root_name
        FROM onedrive_items
        WHERE deleted_at_utc IS NULL
          AND item_type = 'folder'
          AND name = ? COLLATE NOCASE
        ORDER BY
          CASE
            WHEN root_name LIKE '%Jordan%' THEN 0
            WHEN root_name LIKE '%Sam%' THEN 1
            WHEN root_name LIKE '%NMO%' THEN 2
            ELSE 5
          END,
          modified_utc DESC
        LIMIT 5
        """,
        (name,),
    ).fetchall()
    return [clean_text(row["path"]) for row in found if clean_text(row["path"])]


def matter_files(matter_id: str, client_name: str = "", *, db_path: str | Path | None = None, scan_limit: int = 1500) -> list[dict[str, str]]:
    mid = clean_text(matter_id)
    if not mid:
        return []
    try:
        if db_path is None:
            import agwu

            _result = agwu.resolve_folder(mid, caller="onboarding_loa.matter_files")
            roots = [] if _result.status == "not_found" else [_result.__dict__]
        else:
            roots = ops_db.find_matter_onedrive_roots(matter_id=mid, limit=3, db_path=db_path)
    except Exception:
        return []
    rows: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    try:
        with ops_db.connect(db_path) as conn:
            for root in roots:
                folder_path = ops_db.normalise_graph_path(str(root.get("matter_folder_path") or root.get("folder_path") or ""))
                _append_files_under_folder(conn, rows, seen, folder_path, scan_limit=scan_limit)
            if not rows and clean_text(client_name):
                for folder_path in _fallback_client_folder_paths(conn, client_name):
                    _append_files_under_folder(conn, rows, seen, folder_path, scan_limit=scan_limit)
    except Exception:
        return rows
    return rows


def extension(name: str) -> str:
    return Path(clean_text(name)).suffix.lower()


def exact_name(files: Sequence[Mapping[str, str]], wanted: str) -> dict[str, str]:
    wanted_clean = clean_text(wanted).lower()
    for item in files:
        if clean_text(item.get("name")).lower() == wanted_clean:
            return {key: clean_text(item.get(key)) for key in ("item_id", "drive_id", "path", "name", "modified_utc")}
    return {}


def possible_ws_names(files: Sequence[Mapping[str, str]], surname: str) -> list[str]:
    surname_l = clean_text(surname).lower()
    matches: list[str] = []
    for item in files:
        name = clean_text(item.get("name"))
        lower = name.lower()
        if extension(name) not in {".docx", ".pdf"}:
            continue
        if "witness" in lower or lower.startswith("ws") or surname_l in lower and "statement" in lower:
            matches.append(name)
    return sorted(dict.fromkeys(matches))


def find_ws_pair(files: Sequence[Mapping[str, str]], client_name: str) -> WsCheck:
    surname = surname_label(client_name)
    expected_docx = f"WS.{surname}.docx"
    expected_pdf = f"WS.{surname}.pdf"
    docx = exact_name(files, expected_docx)
    pdf = exact_name(files, expected_pdf)
    if docx and pdf:
        return WsCheck(True, FilePair(docx=docx, pdf=pdf), expected_docx, expected_pdf)
    missing = []
    if not docx:
        missing.append(f"Word file is missing or not titled {expected_docx}")
    if not pdf:
        missing.append(f"PDF file is missing or not titled {expected_pdf}")
    found = possible_ws_names(files, surname)
    return WsCheck(False, None, expected_docx, expected_pdf, "; ".join(missing), found)


def looks_like_loa(item: Mapping[str, str], surname: str) -> bool:
    name = clean_text(item.get("name")).lower()
    if extension(name) not in {".docx", ".pdf"}:
        return False
    if "letter of authority" not in name:
        return False
    return surname.lower() in name


def find_loa_pair(files: Sequence[Mapping[str, str]], client_name: str) -> FilePair | None:
    surname = surname_label(client_name)
    expected_docx = f"Letter of Authority - {surname}.docx"
    expected_pdf = f"Letter of Authority - {surname}.pdf"
    docx = exact_name(files, expected_docx)
    pdf = exact_name(files, expected_pdf)
    if not docx:
        candidates = [item for item in files if looks_like_loa(item, surname) and extension(clean_text(item.get("name"))) == ".docx"]
        docx = dict(candidates[0]) if candidates else {}
    if not docx:
        return None
    if not pdf:
        candidates = [item for item in files if looks_like_loa(item, surname) and extension(clean_text(item.get("name"))) == ".pdf"]
        pdf = dict(candidates[0]) if candidates else {}
    return FilePair(docx=docx, pdf=pdf or docx, pdf_from_docx=not bool(pdf))
