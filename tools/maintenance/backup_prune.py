#!/usr/bin/env python3
"Retention for the backup folder: keep it about ``backup_retention_days`` deep."
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import app_settings
import firm_profile
import graph_files

log = logging.getLogger(__name__)

SETTING = "backup_retention_days"
DEFAULT_RETENTION_DAYS = 14
MIN_RETENTION_DAYS = 3
MAX_FAMILY_FRACTION = 0.95
ENCRYPTED_SUFFIX = ".age"
_STAMP_RES = (
    re.compile(r"\d{8}T\d{6}Z"),
    re.compile(r"\d{4}-\d{2}-\d{2}(?:(?:[-T]\d{2}[-:]?\d{2}[-:]?\d{2})(?:-\d{1,2}(?=\.))?)?"),
)
_ID_TOKEN_RE = re.compile(r"(?<=[-_])\d{5,}(?=[-_.])")


def retention_days() -> int:
    "The retention in days: the ``backup_retention_days`` setting, never below ``MIN_RETENTION_DAYS``."
    try:
        days = int(app_settings.get_setting(SETTING))
    except Exception:
        days = DEFAULT_RETENTION_DAYS
    return max(MIN_RETENTION_DAYS, days)


def backup_folder() -> str:
    return firm_profile.load_profile().backup_folder


def family_of(name: str) -> str | None:
    "The backup family of a file name, or None for a one-off (no date stamp)."
    base = name[: -len(ENCRYPTED_SUFFIX)] if name.lower().endswith(ENCRYPTED_SUFFIX) else name
    for pattern in _STAMP_RES:
        match = pattern.search(base)
        if match:
            key = base[: match.start()] + "{date}" + base[match.end():]
            return _ID_TOKEN_RE.sub("{id}", key).lower()
    return None


def parse_time(value: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


@dataclass
class File:
    item_id: str
    name: str
    size: int
    created: dt.datetime
    created_raw: str
    family: str


@dataclass
class Plan:
    days: int
    delete: list[File] = field(default_factory=list)
    families: dict[str, dict[str, Any]] = field(default_factory=dict)
    one_offs: int = 0
    subfolders: int = 0
    unreadable: int = 0
    stopped: list[str] = field(default_factory=list)

    @property
    def bytes(self) -> int:
        return sum(f.size for f in self.delete)


def build_plan(items: Iterable[dict[str, Any]], now: dt.datetime, days: int, *, accept: Iterable[str] = ()) -> Plan:
    "What would be deleted. Pure: nothing is read or changed."
    plan = Plan(days=days)
    cutoff = now - dt.timedelta(days=days)
    by_family: dict[str, list[File]] = {}
    for item in items:
        if "folder" in item:
            plan.subfolders += 1
            continue
        name = str(item.get("name") or "")
        family = family_of(name)
        if family is None:
            plan.one_offs += 1
            continue
        created = parse_time(item.get("createdDateTime"))
        if created is None or not item.get("id"):
            plan.unreadable += 1
            continue
        by_family.setdefault(family, []).append(
            File(str(item["id"]), name, int(item.get("size") or 0), created, str(item.get("createdDateTime")), family)
        )
    accepted = set(accept)
    for family, files in sorted(by_family.items()):
        files.sort(key=lambda f: (f.created, f.name))
        newest = files[-1]
        old = [f for f in files if f.created < cutoff and f is not newest]
        info = {
            "files": len(files), "bytes": sum(f.size for f in files), "oldest": files[0].created_raw, "newest": newest.created_raw,
            "delete": len(old), "delete_bytes": sum(f.size for f in old),
        }
        plan.families[family] = info
        if old and len(old) / len(files) > MAX_FAMILY_FRACTION and family not in accepted:
            plan.stopped.append(family)
        plan.delete.extend(old)
    return plan


def render(plan: Plan, *, applied: bool = False) -> str:
    gib = 1024 ** 3
    lines = [
        f"{'Deleted' if applied else 'Would delete'} {len(plan.delete)} files, {plan.bytes / gib:.2f} GiB "
        f"(older than {plan.days} days; the newest of every family is kept)."
    ]
    for family, info in plan.families.items():
        lines.append(
            f"- {family}: {info['files']} files, would delete {info['delete']} ({info['delete_bytes'] / gib:.2f} GiB), "
            f"oldest {info['oldest']}, newest {info['newest']}"
        )
    lines.append(f"Left alone: {plan.one_offs} one-off(s) with no date stamp, {plan.subfolders} subfolder(s), {plan.unreadable} unreadable.")
    for family in plan.stopped:
        lines.append(f"STOPPED: over {MAX_FAMILY_FRACTION:.0%} of {family} would be deleted; nothing was deleted.")
    return "\n".join(lines)


def _record(metrics: dict[str, Any]) -> None:
    try:
        import telemetry_sqlite

        telemetry_sqlite.record_runtime_event({
            "timestamp": telemetry_sqlite.utc_now_z(), "event_name": "backup_prune",
            "runtime_label": "backup-prune", "model_label": "",
            "command": "backup_prune", "files_read": [], "files_written": [], "metrics": metrics,
        })
    except Exception as exc:
        log.warning("telemetry not written (%s)", type(exc).__name__)


def _notice(title: str, detail: str, key: str) -> None:
    try:
        import robot_notices

        robot_notices.add("backup_prune", title, detail, dedupe_key=key)
    except Exception as exc:
        log.warning("notice not raised (%s)", type(exc).__name__)


def apply_plan(plan: Plan, folder: str, access_token: str, *, reread=None, delete=None) -> dict[str, int]:
    "Delete the planned files, re-reading each first. ``reread`` and ``delete`` are the Graph calls (injectable)."
    reread = reread or (lambda path: graph_files.metadata(path, access_token))
    delete = delete or (lambda path: graph_files.delete_item(path, access_token))
    result = {"deleted": 0, "skipped_changed": 0, "failed": 0, "bytes": 0}
    for file in plan.delete:
        path = f"{folder}/{file.name}"
        try:
            now_item = reread(path)
        except Exception as exc:
            log.warning("could not re-read a backup (%s); skipped", type(exc).__name__)
            result["failed"] += 1
            continue
        if (str(now_item.get("id")), str(now_item.get("name")), str(now_item.get("createdDateTime"))) != (file.item_id, file.name, file.created_raw):
            log.warning("a backup changed since the plan; skipped")
            result["skipped_changed"] += 1
            continue
        try:
            delete(path)
        except Exception as exc:
            log.warning("delete failed (%s)", type(exc).__name__)
            result["failed"] += 1
            continue
        result["deleted"] += 1
        result["bytes"] += file.size
    return result


def run(*, apply: bool = False, accept: Iterable[str] = (), now: dt.datetime | None = None) -> tuple[Plan, dict[str, int] | None]:
    now = now or dt.datetime.now(dt.timezone.utc)
    folder = backup_folder()
    access_token = graph_files.token()
    items = graph_files.list_children(folder, access_token)["value"]
    plan = build_plan(items, now, retention_days(), accept=accept)
    if plan.stopped:
        _notice(
            "Backup pruning stopped",
            "Over " + f"{MAX_FAMILY_FRACTION:.0%}" + " of these backup families would be deleted, so nothing was: "
            + ", ".join(plan.stopped) + ". A backup that stopped, or a wrong retention setting? Re-run with --accept-family once checked.",
            f"backup_prune_stopped:{now:%Y-%m-%d}",
        )
        _record({"stopped": plan.stopped, "would_delete": len(plan.delete), "days": plan.days})
        return plan, None
    if not apply:
        return plan, None
    if not graph_files._graph_file_move_approved():
        raise SystemExit("--apply needs the Graph delete approval switched on for this invocation (the job's own unit sets it).")
    result = apply_plan(plan, folder, access_token)
    _record({**result, "planned": len(plan.delete), "days": plan.days})
    if result["skipped_changed"] or result["failed"]:
        _notice(
            "Backup pruning left some files",
            f"{result['skipped_changed']} changed since the plan and {result['failed']} failed; the rest were deleted.",
            f"backup_prune_partial:{now:%Y-%m-%d}",
        )
    return plan, result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="delete; the default is a dry run")
    parser.add_argument("--accept-family", action="append", default=[], help="let this family exceed the 95 percent guard for this run")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    plan, result = run(apply=args.apply, accept=args.accept_family)
    if args.json:
        print(json.dumps({"days": plan.days, "would_delete": len(plan.delete), "bytes": plan.bytes, "families": plan.families,
                          "stopped": plan.stopped, "result": result}, indent=2))
    else:
        print(render(plan, applied=result is not None))
        if result is not None:
            print(f"Deleted {result['deleted']}, skipped {result['skipped_changed']} changed, {result['failed']} failed.")
    return 2 if plan.stopped else 0


if __name__ == "__main__":
    raise SystemExit(main())
