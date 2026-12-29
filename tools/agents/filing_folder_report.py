#!/usr/bin/env python3
"Read-only reports on where filed email sits in the OneDrive library. Nothing is moved,"

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import firm_profile
import graph_files
from agents import email_print_archive as epa

CLIENT_CORRESPONDENCE_KINDS = ("correspondence_client", "correspondence_general")
SAMPLE_PATHS = 3


def _parts_below_library(path: str) -> list[str]:
    root = epa.normalise_graph_path(firm_profile.load_profile().library_root)
    clean = epa.normalise_graph_path(path)
    if clean.lower() == root.lower() or not clean.lower().startswith(root.lower() + "/"):
        return []
    return [part for part in clean[len(root) + 1:].split("/") if part]


def unknown_folder_spellings(index_items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    "Client subfolder names (``<book>/<client>/<subfolder>``) that ``graph_files.folder_kind`` does not"
    seen: dict[str, list[str]] = defaultdict(list)
    for item in index_items:
        if str(item.get("type") or "").lower() != "folder" or item.get("deleted_at_utc"):
            continue
        parts = _parts_below_library(str(item.get("path") or ""))
        if len(parts) != 3:
            continue
        if not graph_files.folder_kind(parts[2]):
            seen[parts[2]].append(str(item["path"]))
    rows = [{"name": name, "count": len(paths), "examples": sorted(paths)[:SAMPLE_PATHS]} for name, paths in seen.items()]
    return sorted(rows, key=lambda row: (-row["count"], row["name"].lower()))


def court_mail_in_client_folders(jobs: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    "Done email-print jobs whose route was Court and whose target folder is the client's own"
    rows = []
    for job in jobs:
        try:
            payload = json.loads(str(job.get("payload_json") or "{}"))
        except ValueError:
            continue
        target = payload.get("explicit_target") or {}
        category = str(target.get("file_category") or target.get("category") or "")
        folder = epa.normalise_graph_path(str(target.get("target_folder") or ""))
        if category != "Court" or not folder or payload.get("dry_run"):
            continue
        if graph_files.folder_kind(folder.rsplit("/", 1)[-1]).kind not in CLIENT_CORRESPONDENCE_KINDS:
            continue
        rows.append({
            "job_id": str(job.get("job_id") or ""),
            "created_utc": str(job.get("created_utc") or ""),
            "message_id": str(payload.get("message_id") or ""),
            "client_name": str(target.get("client_name") or ""),
            "target_folder": folder,
        })
    return sorted(rows, key=lambda row: row["created_utc"], reverse=True)


def _done_email_print_jobs() -> list[dict[str, Any]]:
    from agents import job_queue

    with job_queue.connect(None) as conn:
        rows = conn.execute(
            "SELECT job_id, payload_json, created_utc FROM agent_jobs WHERE job_type = ? AND status = 'done'",
            ("email-print-archive",),
        ).fetchall()
    return [dict(row) for row in rows]


def build_report(which: str, index_items: list[dict[str, Any]], jobs: list[dict[str, Any]]) -> dict[str, Any]:
    report: dict[str, Any] = {}
    if which in ("spellings", "all"):
        report["unknown_spellings"] = unknown_folder_spellings(index_items)
    if which in ("court", "all"):
        report["court_mail_in_client_folders"] = court_mail_in_client_folders(jobs)
    return report


def render(report: dict[str, Any]) -> str:
    lines: list[str] = []
    if "unknown_spellings" in report:
        lines.append(f"## Client subfolder names folder_kind does not know ({len(report['unknown_spellings'])})")
        lines += [f"- {row['name']} x{row['count']}: {', '.join(row['examples'])}" for row in report["unknown_spellings"]] or ["- none"]
    if "court_mail_in_client_folders" in report:
        lines.append(f"## Court mail filed in a client correspondence folder ({len(report['court_mail_in_client_folders'])})")
        lines += [
            f"- {row['created_utc']} {row['client_name']}: {row['target_folder']} (job {row['job_id']}, message {row['message_id']})"
            for row in report["court_mail_in_client_folders"]
        ] or ["- none"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("which", choices=("spellings", "court", "all"))
    parser.add_argument("--json", action="store_true", help="print JSON instead of the readable list")
    args = parser.parse_args(argv)
    index_items = epa.load_onedrive_index() if args.which != "court" else []
    jobs = _done_email_print_jobs() if args.which in ("court", "all") else []
    report = build_report(args.which, index_items, jobs)
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
