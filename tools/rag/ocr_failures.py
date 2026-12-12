#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import ops_db


def failures_path() -> Path:
    root = os.environ.get("CASEFORGE_TELEMETRY_ROOT", "").strip() or ops_db.read_luks_paths_env("CASEFORGE_TELEMETRY_ROOT")
    base = Path(root) if root else (REPO_ROOT / "telemetry")
    return base / "matter-content-extractor" / "ocr-failures.jsonl"


def load_failures(path: Path | None = None) -> list[dict]:
    p = path or failures_path()
    if not p.exists():
        return []
    out: list[dict] = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def by_matter(rows: list[dict] | None = None) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for row in (rows if rows is not None else load_failures()):
        mid = str(row.get("matter_id") or "").strip()
        if not mid:
            continue
        grouped.setdefault(mid, []).append(row)
    return grouped


def note_for_matter(matter_id: str, rows: list[dict] | None = None) -> str:
    mine = by_matter(rows).get(str(matter_id).strip(), [])
    if not mine:
        return ""
    docs = sorted({str(r.get("path") or "").rsplit("/", 1)[-1] for r in mine if r.get("path")})
    n = len(docs)
    if n == 0:
        return (
            f"{len(mine)} page(s) of source material could not be read automatically. "
            "This summary may be incomplete; the originals may need rescanning."
        )
    listed = ", ".join(docs[:3]) + (f", and {n - 3} more" if n > 3 else "")
    return (
        f"{n} source document(s) could not be read automatically ({listed}). "
        "This summary may be incomplete; those originals may need rescanning."
    )


def aggregate(rows: list[dict] | None = None, *, since_hours: int | None = None) -> dict:
    data = rows if rows is not None else load_failures()
    if since_hours is not None:
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=since_hours)
        kept = []
        for row in data:
            stamp = str(row.get("logged_utc") or "")
            try:
                when = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError:
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt.timezone.utc)
            if when >= cutoff:
                kept.append(row)
        data = kept

    stamps = [str(r.get("logged_utc") or "") for r in data if r.get("logged_utc")]
    return {
        "failures": len(data),
        "matters_affected": len(by_matter(data)),
        "unattributed": sum(1 for r in data if not str(r.get("matter_id") or "").strip()),
        "latest_utc": max(stamps) if stamps else "",
    }
