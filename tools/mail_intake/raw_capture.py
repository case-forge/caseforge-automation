
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


CAPTURE_ROOT = REPO_ROOT / "artifacts" / "mail-intake" / "raw-capture"

RETENTION_DAYS = 14
_MIN_RETENTION_DAYS = 3
OPEN_JOB_RETENTION_DAYS = 90
_OPEN_STATUSES = ("blocked", "queued", "running", "waiting_approval")
_PRUNE_MARKER = ".last-prune"
_PRUNE_EVERY_SECONDS = 24 * 3600
_CAPTURE_NAME_RE = re.compile(r"^[0-9a-f]{24}\.(json|eml)$")


def retention_days() -> int:
    try:
        days = int(os.environ.get("MAIL_RAW_CAPTURE_RETENTION_DAYS") or RETENTION_DAYS)
    except ValueError:
        days = RETENTION_DAYS
    return max(days, _MIN_RETENTION_DAYS)


def open_job_keys(db_path: str | Path | None = None) -> set[str] | None:
    try:
        from agents import job_queue

        marks = ",".join("?" for _ in _OPEN_STATUSES)
        with job_queue.connect(db_path) as conn:
            rows = conn.execute(
                f"SELECT payload_json FROM agent_jobs WHERE job_type = 'mail-intake' AND status IN ({marks})",
                _OPEN_STATUSES,
            ).fetchall()
        keys = set()
        for (payload,) in rows:
            message_id = str((json.loads(payload or "{}") or {}).get("message_id") or "")
            if message_id:
                keys.add(_message_key(message_id))
        return keys
    except Exception:
        return None


def prune_old_captures(
    root: Path | None = None, *, days: int | None = None, now: float | None = None, open_keys: set[str] | None = frozenset()
) -> dict[str, int]:
    root = root if root is not None else CAPTURE_ROOT
    if open_keys is None:
        return {"removed": 0, "kept": 0, "bytes": 0}
    moment = now if now is not None else time.time()
    cutoff = moment - 86400 * (days if days is not None else retention_days())
    open_cutoff = moment - 86400 * OPEN_JOB_RETENTION_DAYS
    removed = kept = freed = 0
    try:
        for entry in os.scandir(root):
            if not entry.is_file(follow_symlinks=False) or not _CAPTURE_NAME_RE.match(entry.name):
                continue
            try:
                info = entry.stat()
                waiting = entry.name.split(".", 1)[0] in open_keys
                if info.st_mtime < (open_cutoff if waiting else cutoff):
                    os.unlink(entry.path)
                    removed += 1
                    freed += info.st_size
                else:
                    kept += 1
            except OSError:
                continue
    except OSError:
        pass
    return {"removed": removed, "kept": kept, "bytes": freed}


def _prune_if_due(root: Path) -> None:
    marker = root / _PRUNE_MARKER
    try:
        if marker.exists() and time.time() - marker.stat().st_mtime < _PRUNE_EVERY_SECONDS:
            return
        marker.touch()
        prune_old_captures(root, open_keys=open_job_keys())
    except OSError:
        pass


def _message_key(message_id: str) -> str:
    return hashlib.sha256(str(message_id or "").encode("utf-8")).hexdigest()[:24]


def _attachment_metadata(attachments: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in attachments or []:
        if not isinstance(row, dict):
            continue
        try:
            size = int(row.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        rows.append(
            {
                "name": str(row.get("name") or ""),
                "content_type": str(row.get("content_type") or row.get("contentType") or ""),
                "size": size,
            }
        )
    return rows


def capture_message_raw(
    message: dict[str, Any],
    attachments: list[dict[str, Any]],
    *,
    mime_bytes: bytes | None = None,
    capture_root: Path | None = None,
) -> dict[str, Any]:
    try:
        message_id = str(message.get("id") or "")
        root = capture_root if capture_root is not None else CAPTURE_ROOT
        key = _message_key(message_id) if message_id else "unknown"
        root.mkdir(parents=True, exist_ok=True)
        _prune_if_due(root)
        json_path = root / f"{key}.json"
        json_path.write_text(
            json.dumps(
                {"message": message, "attachments": _attachment_metadata(attachments)},
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
        eml_path = root / f"{key}.eml"
        if mime_bytes is not None:
            eml_path.write_bytes(mime_bytes)
        else:
            eml_path = None
        return {
            "captured": True,
            "message_id": message_id,
            "json_path": str(json_path),
            "eml_path": str(eml_path) if eml_path is not None else "",
            "error": "",
        }
    except Exception as exc:
        return {
            "captured": False,
            "message_id": "",
            "json_path": "",
            "eml_path": "",
            "error": f"{type(exc).__name__}: {exc}"[:400],
        }

