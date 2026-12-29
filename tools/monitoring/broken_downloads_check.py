#!/usr/bin/env python3

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

SCHEMA = "caseforge.broken-downloads.v1"
REPORT_NAME = "broken-downloads.json"
SMALL_BYTES = 2048
WINDOW_DAYS = 30
MAX_CHECKS = 400
MAX_EDGE_CHECKS = 400
EDGE_BYTES = 4096
PDF_MAGIC = b"%PDF-"
ZIP_MAGIC = b"PK\x03\x04"
ZIP_END = b"PK\x05\x06"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
HTML_STARTS = (b"<!doctype html", b"<html", b"<head", b"<body")
PDFINFO_TIMEOUT_SECONDS = 20


class FileGone(Exception):
    pass


def _utc_z(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def candidates(
    conn: Any, books: list[str], *, now: dt.datetime, window_days: int, large: bool = False
) -> tuple[list[dict], int]:
    marks = ",".join("?" for _ in books)
    size_test = ">=" if large else "<"
    rows = conn.execute(
        f"""
        SELECT drive_id, item_id, path, lower(name), size_bytes, COALESCE(modified_utc, ''), root_name
        FROM onedrive_items
        WHERE item_type = 'file' AND deleted_at_utc IS NULL
          AND size_bytes IS NOT NULL AND size_bytes {size_test} ?
          AND (lower(name) LIKE '%.pdf' OR lower(name) LIKE '%.docx')
          AND root_name COLLATE NOCASE IN ({marks})
        """,
        [SMALL_BYTES, *books],
    ).fetchall()
    cutoff = _utc_z(now - dt.timedelta(days=window_days))
    recent: list[dict] = []
    older = 0
    for drive_id, item_id, path, lname, size, modified, root in rows:
        if not modified or modified < cutoff:
            older += 1
            continue
        recent.append(
            {
                "drive_id": drive_id,
                "item_id": item_id,
                "path": path,
                "ext": "pdf" if lname.endswith(".pdf") else "docx",
                "indexed_size": int(size),
                "modified": modified,
                "book": root,
            }
        )
    recent.sort(key=lambda c: c["modified"], reverse=True)
    return recent, older


def matter_lookup(conn: Any) -> Callable[[str], str | None]:
    folders = sorted(
        (
            (str(folder).strip().rstrip("/").lower(), str(matter))
            for matter, folder in conn.execute(
                "SELECT matter_id, folder_path FROM matter_onedrive_roots WHERE folder_path IS NOT NULL"
            ).fetchall()
            if folder
        ),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )

    def lookup(path: str) -> str | None:
        p = str(path or "").strip().lower()
        for folder, matter in folders:
            if p == folder or p.startswith(folder + "/"):
                return matter
        return None

    return lookup


def pdfinfo_reads(data: bytes) -> bool:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
        handle.write(data)
        handle.flush()
        try:
            result = subprocess.run(
                ["pdfinfo", handle.name], capture_output=True, timeout=PDFINFO_TIMEOUT_SECONDS, check=False
            )
        except FileNotFoundError as exc:
            raise RuntimeError("pdfinfo (poppler-utils) is not installed") from exc
        except subprocess.TimeoutExpired:
            return False
    return result.returncode == 0


def looks_like_html(head: bytes) -> bool:
    start = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return start.startswith(HTML_STARTS)


def classify(ext: str, data: bytes, pdf_reads: Callable[[bytes], bool] = pdfinfo_reads) -> str | None:
    if len(data) == 0:
        return "empty"
    if looks_like_html(data[:1024]):
        return "html_page"
    if ext == "pdf":
        if PDF_MAGIC not in data[:1024]:
            return "not_pdf"
        return None if pdf_reads(data) else "pdf_unreadable"
    if not zipfile.is_zipfile(io.BytesIO(data)):
        return "not_docx"
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return None if "word/document.xml" in archive.namelist() else "not_docx"


def classify_edges(ext: str, head: bytes, tail: bytes) -> str | None:
    if not head:
        return "empty"
    if looks_like_html(head[:1024]):
        return "html_page"
    if ext == "pdf":
        if PDF_MAGIC not in head[:1024]:
            return "not_pdf"
        return None if b"%%EOF" in tail else "pdf_truncated"
    if head.startswith(OLE_MAGIC):
        return None
    if not head.startswith(ZIP_MAGIC):
        return "not_docx"
    return None if ZIP_END in tail else "docx_truncated"


def _edges(fetch_range: Callable[[str, str, str], bytes], item: dict) -> tuple[bytes, bytes]:
    head = fetch_range(item["drive_id"], item["item_id"], f"bytes=0-{EDGE_BYTES - 1}")[:EDGE_BYTES]
    tail = fetch_range(item["drive_id"], item["item_id"], f"bytes=-{EDGE_BYTES}")[-EDGE_BYTES:]
    return head, tail


def run(
    conn: Any,
    fetch: Callable[[str, str], bytes],
    *,
    books: list[str],
    now: dt.datetime,
    window_days: int = WINDOW_DAYS,
    max_checks: int = MAX_CHECKS,
    pdf_reads: Callable[[bytes], bool] = pdfinfo_reads,
    fetch_range: Callable[[str, str, str], bytes] | None = None,
    max_edge_checks: int = MAX_EDGE_CHECKS,
) -> dict[str, Any]:
    recent, older = candidates(conn, books, now=now, window_days=window_days)
    to_check = recent[:max_checks]
    if fetch_range is None:
        large: list[dict] = []
        large_older = 0
    else:
        large, large_older = candidates(conn, books, now=now, window_days=window_days, large=True)
    large_to_check = large[:max_edge_checks]
    matter_of = matter_lookup(conn)
    broken: list[dict[str, Any]] = []
    unchecked = gone = 0

    def record(item: dict, reason: str, size: int) -> None:
        broken.append(
            {
                "matter_id": matter_of(item["path"]),
                "book": item["book"],
                "reason": reason,
                "size_bytes": size,
                "modified": item["modified"][:10],
            }
        )

    for item in to_check:
        try:
            data = fetch(item["drive_id"], item["item_id"])
        except FileGone:
            gone += 1
            continue
        except Exception:
            unchecked += 1
            continue
        reason = classify(item["ext"], data, pdf_reads)
        if reason:
            record(item, reason, len(data))
    for item in large_to_check:
        try:
            head, tail = _edges(fetch_range, item)
        except FileGone:
            gone += 1
            continue
        except Exception:
            unchecked += 1
            continue
        reason = classify_edges(item["ext"], head, tail)
        if reason:
            record(item, reason, item["indexed_size"])
    matter_ids = sorted({b["matter_id"] for b in broken if b["matter_id"]}, key=lambda m: (not m.isdigit(), int(m) if m.isdigit() else 0, m))
    return {
        "schema": SCHEMA,
        "available": True,
        "computed_at": _utc_z(now),
        "window_days": window_days,
        "small_bytes": SMALL_BYTES,
        "books": books,
        "edge_bytes": EDGE_BYTES,
        "candidates_in_window": len(recent) + len(large),
        "edge_candidates_in_window": len(large),
        "checked": len(to_check) + len(large_to_check) - unchecked - gone,
        "unchecked": unchecked,
        "gone": gone,
        "truncated": len(recent) > len(to_check) or len(large) > len(large_to_check),
        "older_candidates": older + large_older,
        "broken_count": len(broken),
        "matter_ids": matter_ids,
        "unmatched_count": sum(1 for b in broken if not b["matter_id"]),
        "by_reason": dict(Counter(b["reason"] for b in broken)),
        "broken": broken,
    }


def graph_fetchers() -> tuple[Callable[[str, str], bytes], Callable[[str, str, str], bytes]]:
    import graph_files

    access_token = graph_files.token()

    def fetch_range(drive_id: str, item_id: str, byte_range: str) -> bytes:
        headers = {"Range": byte_range} if byte_range else None
        try:
            return graph_files.graph_bytes(
                f"{graph_files.GRAPH}/drives/{drive_id}/items/{item_id}/content", access_token, headers=headers
            )
        except Exception as exc:
            if "404" in str(exc):
                raise FileGone from exc
            raise

    def fetch(drive_id: str, item_id: str) -> bytes:
        return fetch_range(drive_id, item_id, "")

    return fetch, fetch_range


def _report_path(output: str) -> Path:
    if output:
        return Path(output)
    return Path(os.environ.get("CASEFORGE_TELEMETRY_ROOT") or REPO_ROOT / "telemetry") / REPORT_NAME


def main(argv: list[str] | None = None) -> int:
    from monitoring import ops_supervisor
    import ops_db

    parser = argparse.ArgumentParser(description="Find empty or broken PDF and Word files in the in-scope books")
    parser.add_argument("--db-path", default="", help="Override the ops DB path")
    parser.add_argument("--output", default="", help="Report path (default: telemetry root / broken-downloads.json)")
    parser.add_argument("--window-days", type=int, default=WINDOW_DAYS)
    parser.add_argument("--max-checks", type=int, default=MAX_CHECKS)
    parser.add_argument("--max-edge-checks", type=int, default=MAX_EDGE_CHECKS, help="Files of 2 KB or more checked by their edges")
    parser.add_argument("--dry-run", action="store_true", help="Print the report; write nothing")
    args = parser.parse_args(argv)

    books = ops_supervisor.in_scope_book_names()
    fetch, fetch_range = graph_fetchers()
    with ops_db.connect(args.db_path or None) as conn:
        report = run(
            conn,
            fetch,
            fetch_range=fetch_range,
            max_edge_checks=max(0, args.max_edge_checks),
            books=books,
            now=dt.datetime.now(dt.timezone.utc),
            window_days=max(1, args.window_days),
            max_checks=max(1, args.max_checks),
        )
    if args.dry_run:
        print(json.dumps(report, indent=2))
        return 0
    path = _report_path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    print(
        f"broken-downloads: {report['broken_count']} broken in {len(report['matter_ids'])} matter(s); "
        f"checked {report['checked']} of {report['candidates_in_window']} candidates "
        f"({report['unchecked']} unchecked, {report['gone']} gone, {report['older_candidates']} older than the window)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
