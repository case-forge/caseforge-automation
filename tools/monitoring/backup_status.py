#!/usr/bin/env python3
"Backup freshness and size, from the backup folder's metadata only (never contents)."
from __future__ import annotations

import argparse
import datetime as dt
import statistics
import sys
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from atomic_json import atomic_write_json

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = REPO_ROOT / "telemetry" / "backup-status.json"
SHRINK_FRACTION = 0.30
AMBER_PERIODS, RED_PERIODS = 1.5, 3.0
DEFAULT_PERIOD_SECONDS = 86400.0
TREND_LENGTH = 7


def _time(value: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def build_rows(items: Iterable[dict], family_of, now: dt.datetime) -> list[dict]:
    "Families from Graph drive items (``name``, ``size``, ``createdDateTime``; folders skipped)."
    families: dict[str, list[tuple[dt.datetime, int]]] = {}
    for item in items:
        if not isinstance(item, dict) or "folder" in item or not item.get("name"):
            continue
        family = family_of(str(item["name"]))
        when = _time(item.get("createdDateTime") or item.get("lastModifiedDateTime"))
        size = item.get("size")
        if family is None or when is None or not isinstance(size, int):
            continue
        families.setdefault(family, []).append((when, size))
    rows = []
    for family, files in sorted(families.items()):
        files.sort()
        times = [t for t, _ in files]
        gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:]) if b > a]
        period = statistics.median(gaps) if gaps else DEFAULT_PERIOD_SECONDS
        age = (now - times[-1]).total_seconds()
        sizes = [s for _, s in files][-TREND_LENGTH:]
        shrank = len(sizes) >= 2 and sizes[-2] > 0 and sizes[-1] < sizes[-2] * (1 - SHRINK_FRACTION)
        status = "red" if age > RED_PERIODS * period else "amber" if age > AMBER_PERIODS * period or shrank else "ok"
        rows.append(
            {
                "name": family.replace("{date}", "<date>").replace("{id}", "<id>"),
                "last_good": times[-1].astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
                "age_seconds": int(age),
                "period_seconds": int(period),
                "latest_size_bytes": sizes[-1],
                "sizes": sizes,
                "shrank": shrank,
                "status": status,
            }
        )
    return rows


def collect(now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    base = {"generated_at": now.isoformat(timespec="seconds")}
    try:
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        import graph_files
        from maintenance import backup_prune

        items = graph_files.list_children(backup_prune.backup_folder(), graph_files.token())["value"]
        return {**base, "available": True, "note": "", "rows": build_rows(items, backup_prune.family_of, now)}
    except Exception as exc:
        return {**base, "available": False, "note": f"Could not check ({type(exc).__name__})", "rows": []}


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    atomic_write_json(SNAPSHOT, collect())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
