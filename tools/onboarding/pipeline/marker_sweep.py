from __future__ import annotations

import datetime as dt
import json
import sys
from typing import Any

SWEEP_KEY = "marker_sweep.checked"
FINDER_VERSION = 2
SWEEP_LIMIT = 10
RESCAN_AFTER = dt.timedelta(days=7)
UNKNOWN_RETRY_AFTER = dt.timedelta(hours=6)
_LOOKED_FOR = ("intro", "initial_ws")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _read_checked(db_path: Any) -> dict[str, dict[str, Any]]:
    import ops_db

    try:
        raw = ops_db.get_meta(SWEEP_KEY, db_path=db_path)
        data = json.loads(raw) if raw else {}
        return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}
    except Exception:
        return {}


def searched(matter_id: str, db_path: Any = None) -> bool:
    entry = _read_checked(db_path).get(str(matter_id))
    return bool(entry and not entry.get("unknown"))


def is_due(entry: dict[str, Any] | None, *, now: dt.datetime) -> bool:
    if not entry or entry.get("v") != FINDER_VERSION:
        return True
    wait = UNKNOWN_RETRY_AFTER if entry.get("unknown") else RESCAN_AFTER
    try:
        return now - dt.datetime.fromisoformat(str(entry.get("at"))) >= wait
    except ValueError:
        return True


def due_matters(rows: list[dict[str, str]], checked: dict[str, dict[str, Any]], *, now: dt.datetime, db_path: Any = None) -> list[str]:
    due = [(str((checked.get(r["matter_id"]) or {}).get("at", "")), r["matter_id"]) for r in rows if is_due(checked.get(r["matter_id"]), now=now)]
    return [mid for _at, mid in sorted(due)]


def sweep(limit: int = SWEEP_LIMIT, *, now: dt.datetime | None = None, db_path: Any = None, matters: list[dict[str, str]] | None = None) -> dict[str, int]:
    import ops_db
    from onboarding.pipeline import markers, milestones

    clock = now or _now()
    rows = milestones.open_matters() if matters is None else matters
    checked = _read_checked(db_path)
    out = {"visited": 0, "found": 0, "searched_none": 0, "unsearchable": 0, "unknown": 0, "failed": 0}
    for mid in due_matters(rows, checked, now=clock, db_path=db_path)[: max(0, int(limit))]:
        try:
            got = markers.markers(mid, db_path=db_path)
            statuses = [(got.get(name) or {}).get("status") for name in _LOOKED_FOR]
            out["visited"] += 1
            if "unknown" in statuses:
                out["unknown"] += 1
                checked[mid] = {"at": clock.isoformat(), "v": FINDER_VERSION, "unknown": True}
                continue
            out["found"] += statuses.count("received")
            out["searched_none"] += statuses.count("missing")
            out["unsearchable"] += statuses.count("unsearchable")
            checked[mid] = {"at": clock.isoformat(), "v": FINDER_VERSION}
        except Exception as exc:
            out["failed"] += 1
            print(f"Marker sweep: a matter could not be read ({type(exc).__name__})", file=sys.stderr)
    try:
        ops_db.set_meta(SWEEP_KEY, json.dumps(checked), db_path=db_path)
    except Exception as exc:
        print(f"Marker sweep times not saved: {type(exc).__name__}", file=sys.stderr)
    return out
