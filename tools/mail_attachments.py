
from __future__ import annotations

import argparse
import base64
import io
import os
import re
import subprocess
import sys
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from documents.finance_evidence import is_finance_evidence_name
from graph_mail_safe_ops import GraphClient, _must
from zip_safe import read_member

_ONEDRIVE_ROOT_NAME = "OneDrive - Example Family Law LLP"
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9 ._'&()-]+")
ZIP_CONTENT_TYPES = {
    "application/zip",
    "application/x-zip-compressed",
    "application/octet-stream",
}
MAX_ZIP_MEMBERS = 250
MAX_ZIP_EXTRACTED_BYTES = 250 * 1024 * 1024


def normalise_space(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def safe_filename(value: str, default: str = "attachment") -> str:
    name = normalise_space(value).strip(". ")
    name = SAFE_FILENAME_RE.sub("_", name).strip(". ")
    if name.lower() == _ONEDRIVE_ROOT_NAME.lower():
        return default
    return name or default


def _attachment_type(row: dict[str, Any]) -> str:
    return str(row.get("@odata.type") or "").lower()


def is_real_file_attachment(row: dict[str, Any]) -> bool:
    if not isinstance(row, dict):
        return False
    if bool(row.get("isInline")):
        return False
    odata_type = _attachment_type(row)
    if odata_type and "fileattachment" not in odata_type:
        return False
    if "contentBytes" in row and not str(row.get("contentBytes") or "").strip():
        return False
    return bool(str(row.get("name") or "").strip())


def is_zip_attachment(row: Mapping[str, Any]) -> bool:
    name = normalise_space(row.get("name") or "").lower()
    content_type = normalise_space(row.get("content_type") or row.get("contentType") or "").lower()
    return name.endswith(".zip") or content_type in ZIP_CONTENT_TYPES and "zip" in content_type


def _safe_zip_member_path(raw_name: str) -> str:
    raw = str(raw_name or "").replace("\\", "/").strip()
    if not raw or raw.endswith("/") or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return ""
    parts: list[str] = []
    for raw_part in raw.split("/"):
        part = raw_part.strip()
        if not part or part in {".", ".."}:
            return ""
        clean = safe_filename(part)
        if not clean or clean in {".", ".."} or part.lower() == _ONEDRIVE_ROOT_NAME.lower():
            return ""
        parts.append(clean)
    if not parts:
        return ""
    return "/".join(parts)


def _dedupe_zip_member_path(member_path: str, used_paths: set[str]) -> str:
    candidate = member_path
    if candidate not in used_paths:
        used_paths.add(candidate)
        return candidate
    parent = ""
    name = candidate
    if "/" in candidate:
        parent, name = candidate.rsplit("/", 1)
    stem = name
    suffix = ""
    if "." in name and not name.startswith("."):
        stem, suffix = name.rsplit(".", 1)
        suffix = f".{suffix}"
    counter = 2
    while True:
        deduped_name = f"{stem} ({counter}){suffix}"
        candidate = f"{parent}/{deduped_name}" if parent else deduped_name
        if candidate not in used_paths:
            used_paths.add(candidate)
            return candidate
        counter += 1


def _is_finance_evidence_path(member_path: str) -> bool:
    return is_finance_evidence_name(member_path)


def extracted_zip_members(attachment: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not is_zip_attachment(attachment):
        return []
    try:
        raw = base64.b64decode(str(attachment.get("content_bytes") or attachment.get("contentBytes") or ""), validate=True)
    except Exception:
        return []
    extracted: list[dict[str, Any]] = []
    used_paths: set[str] = set()
    total_bytes = 0
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            for info in archive.infolist():
                if len(extracted) >= MAX_ZIP_MEMBERS:
                    break
                if info.is_dir():
                    continue
                safe_path = _safe_zip_member_path(info.filename)
                if not safe_path:
                    continue
                total_bytes += max(0, int(info.file_size or 0))
                if total_bytes > MAX_ZIP_EXTRACTED_BYTES:
                    break
                data = read_member(archive, info, MAX_ZIP_EXTRACTED_BYTES)
                candidate = _dedupe_zip_member_path(safe_path, used_paths)
                extracted.append(
                    {
                        "name": candidate,
                        "relative_path": candidate,
                        "finance_evidence": _is_finance_evidence_path(candidate),
                        "content_bytes": base64.b64encode(data).decode("ascii"),
                        "size": len(data),
                        "source_archive": str(attachment.get("name") or ""),
                    }
                )
    except zipfile.BadZipFile:
        return []
    return extracted


def _new_graph_client(args: argparse.Namespace, client_id: str, client_secret: str) -> GraphClient:
    return GraphClient(
        tenant_id=_must(getattr(args, "tenant_id", "") or os.getenv("GRAPH_TENANT_ID", ""), "GRAPH_TENANT_ID"),
        client_id=_must(client_id, "GRAPH_MAIL_CLIENT_ID/GRAPH_CLIENT_ID/GRAPH_OBSERVER_CLIENT_ID"),
        client_secret=_must(client_secret, "GRAPH_MAIL_CLIENT_SECRET/GRAPH_CLIENT_SECRET/GRAPH_OBSERVER_CLIENT_SECRET"),
        mailbox_upn=_must(getattr(args, "mailbox_upn", "") or os.getenv("GRAPH_MAILBOX_UPN", ""), "GRAPH_MAILBOX_UPN"),
        max_retries=max(0, int(getattr(args, "max_retries", 5) or 5)),
        retry_base_seconds=max(0.1, float(getattr(args, "retry_base_seconds", 0.8) or 0.8)),
    )


def make_mail_client(args: argparse.Namespace) -> GraphClient:
    explicit_id = str(getattr(args, "client_id", "") or "").strip()
    explicit_secret = str(getattr(args, "client_secret", "") or "").strip()
    if explicit_id or explicit_secret:
        return _new_graph_client(args, explicit_id, explicit_secret)
    candidates = [
        (os.getenv("GRAPH_MAIL_CLIENT_ID", ""), os.getenv("GRAPH_MAIL_CLIENT_SECRET", "")),
        (os.getenv("GRAPH_CLIENT_ID", ""), os.getenv("GRAPH_CLIENT_SECRET", "")),
        (os.getenv("GRAPH_OBSERVER_CLIENT_ID", "") or os.getenv("GRAPH_OBSERVER_APP_ID", ""), os.getenv("GRAPH_OBSERVER_CLIENT_SECRET", "") or os.getenv("GRAPH_OBSERVER_APP_SECRET", "")),
    ]
    for client_id, client_secret in candidates:
        if str(client_id or "").strip() and str(client_secret or "").strip():
            return _new_graph_client(args, str(client_id), str(client_secret))
    return _new_graph_client(args, "", "")


def fetch_real_attachments(client: GraphClient, message_id: str) -> list[dict[str, Any]]:
    quoted = urllib.parse.quote(message_id, safe="")
    payload = client.graph("GET", client.mailbox_path(f"/messages/{quoted}/attachments"))
    attachments: list[dict[str, Any]] = []
    for row in payload.get("value", []) or []:
        if not isinstance(row, dict):
            continue
        if bool(row.get("isInline")):
            continue
        attachment_id = str(row.get("id") or "").strip()
        if not attachment_id:
            continue
        detail = client.graph(
            "GET",
            client.mailbox_path(f"/messages/{quoted}/attachments/{urllib.parse.quote(attachment_id, safe='')}"),
        )
        if not isinstance(detail, dict) or not is_real_file_attachment(detail):
            continue
        content = str(detail.get("contentBytes") or "").strip()
        if not content:
            continue
        attachments.append(
            {
                "id": attachment_id,
                "name": str(detail.get("name") or "attachment"),
                "content_bytes": content,
                "content_type": str(detail.get("contentType") or ""),
                "size": int(detail.get("size") or 0),
                "@odata.type": str(detail.get("@odata.type") or ""),
            }
        )
    return attachments


def print_source_email_pdf(message_id: str, output_pdf: Path, *, dry_run: bool = False) -> None:
    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    if dry_run:
        output_pdf.write_bytes(b"%PDF-1.4\n% dry run placeholder\n")
        return
    subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "documents" / "print_email_to_pdf.py"),
            "--message-id",
            message_id,
            "--output",
            str(output_pdf),
            "--skip-permission-check",
        ],
        cwd=str(REPO_ROOT),
        check=True,
        capture_output=True,
        text=True,
        timeout=900,
    )


def list_subscriptions(client: GraphClient) -> list[dict[str, Any]]:
    payload = client.graph("GET", "/subscriptions")
    return [row for row in payload.get("value", []) or [] if isinstance(row, dict)]
