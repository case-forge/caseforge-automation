from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any

WRITE_METHODS = frozenset({"PUT", "POST", "PATCH", "DELETE"})
JSONL_NAME = "graph-writes.jsonl"
_THIS_DIR = Path(__file__).resolve().parent
_SKIP_FILES = {Path(__file__).resolve(), _THIS_DIR / "graph_files.py"}
_ITEM_RE = re.compile(r"/items/([^/:?]+)")
_UNIT_RE = re.compile(r"([^/]+\.(?:service|scope))(?:/|$)")
_LOCK = threading.Lock()


def program_name() -> str:
    try:
        main = sys.modules.get("__main__")
        spec = getattr(main, "__spec__", None)
        if spec is not None and getattr(spec, "name", ""):
            return "python -m " + str(spec.name)
        return Path(sys.argv[0] or "").name or "(interactive)"
    except Exception:
        return "(unknown)"


def systemd_unit() -> str:
    try:
        text = Path("/proc/self/cgroup").read_text()
    except OSError:
        return ""
    for line in text.splitlines():
        match = _UNIT_RE.search(line.rpartition(":")[2])
        if match and not match.group(1).startswith("session-"):
            return match.group(1)
    return ""


def caller_frames(depth: int = 3) -> list[str]:
    out: list[str] = []
    try:
        frame = sys._getframe(1)
        while frame is not None and len(out) < depth:
            try:
                code_file = Path(frame.f_code.co_filename).resolve()
            except OSError:
                code_file = Path(frame.f_code.co_filename)
            if code_file not in _SKIP_FILES:
                try:
                    module = str(code_file.relative_to(_THIS_DIR.parent))
                except ValueError:
                    module = code_file.name
                out.append(f"{module}:{frame.f_code.co_name}:{frame.f_lineno}")
            frame = frame.f_back
    except Exception:
        pass
    return out


def item_id_from(url: str, response: dict[str, Any] | None = None) -> str:
    if isinstance(response, dict) and response.get("id"):
        return str(response["id"])
    match = _ITEM_RE.search(url or "")
    return match.group(1) if match and match.group(1) not in ("root",) else ""


def matter_for_path(path: str) -> str:
    if not path:
        return ""
    try:
        if str(_THIS_DIR) not in sys.path:
            sys.path.insert(0, str(_THIS_DIR))
        import ops_db
        from agwu import mover

        with ops_db.connect() as conn:
            return mover.matter_root_of(conn, path)
    except Exception:
        return ""


def _actor_kind() -> str:
    try:
        if str(_THIS_DIR) not in sys.path:
            sys.path.insert(0, str(_THIS_DIR))
        import actor_kind

        return actor_kind.resolve()
    except Exception:
        return ""


def enrich(event: dict[str, Any], *, url: str, method: str, item_id: str = "", response: dict[str, Any] | None = None) -> None:
    try:
        if method.upper() not in WRITE_METHODS:
            return
        event["program"] = program_name()
        unit = systemd_unit()
        if unit:
            event["unit"] = unit
        event["caller"] = caller_frames()
        event["host"] = socket.gethostname()
        kind = _actor_kind()
        if kind:
            event["actor_kind"] = kind
        item = item_id or item_id_from(url, response)
        if item:
            event["item_id"] = item
        for key in ("new_path", "old_path", "path", "parent_path"):
            matter = matter_for_path(str(event.get(key) or ""))
            if matter:
                event["matter_id"] = matter
                break
    except Exception:
        pass


def jsonl_path() -> Path:
    try:
        import telemetry_sqlite

        return Path(telemetry_sqlite.resolve_telemetry_root()) / JSONL_NAME
    except Exception:
        return _THIS_DIR.parent / "telemetry" / JSONL_NAME


def append_jsonl(event: dict[str, Any]) -> bool:
    try:
        if str(event.get("method", "")).upper() not in WRITE_METHODS:
            return False
        path = jsonl_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, default=str, sort_keys=True) + "\n"
        with _LOCK, open(path, "a", encoding="utf-8") as handle:
            handle.write(line)
        return True
    except Exception:
        return False




def _summary(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "at": event.get("timestamp", ""), "operation": event.get("graph_action") or event.get("method", ""),
        "path": event.get("new_path") or event.get("path") or event.get("old_path") or "", "old_path": event.get("old_path", ""),
        "item_id": event.get("item_id", ""), "matter_id": event.get("matter_id", ""),
        "program": event.get("program", ""), "unit": event.get("unit", ""), "caller": event.get("caller", []),
        "host": event.get("host", ""), "session": event.get("agent_session_id", ""),
        "result": "ok" if event.get("success") else f"failed ({event.get('status', '')})", "event_id": event.get("event_id", ""),
    }


def who_wrote(*, path: str = "", item_id: str = "", since: str = "", until: str = "", db_path: Any = None) -> list[dict[str, Any]]:
    if not (path or item_id):
        raise ValueError("give a path or an item id")
    events: dict[str, dict[str, Any]] = {}

    def keep(event: dict[str, Any]) -> None:
        if str(event.get("method", "")).upper() not in WRITE_METHODS or event.get("phase", "response") != "response":
            return
        stamp = str(event.get("timestamp", ""))
        if (since and stamp < since) or (until and stamp > until):
            return
        haystack = " ".join(str(event.get(k) or "") for k in ("path", "old_path", "new_path", "parent_path", "item_name")).lower()
        if (item_id and event.get("item_id") == item_id) or (path and path.lower().strip("/") in haystack):
            events.setdefault(str(event.get("event_id") or stamp), event)

    try:
        import telemetry_sqlite

        with telemetry_sqlite._connect() as conn:
            sql, args = "SELECT payload_json FROM graph_api_calls WHERE method IN ('PUT','POST','PATCH','DELETE')", []
            if since:
                sql, args = sql + " AND timestamp >= ?", args + [since]
            if until:
                sql, args = sql + " AND timestamp <= ?", args + [until]
            for (payload,) in conn.execute(sql, args):
                try:
                    keep(json.loads(payload or "{}"))
                except ValueError:
                    continue
    except (sqlite3.Error, OSError, ImportError, ValueError):
        pass
    try:
        for line in jsonl_path().read_text(encoding="utf-8").splitlines():
            try:
                keep(json.loads(line))
            except ValueError:
                continue
    except OSError:
        pass
    return [_summary(e) for e in sorted(events.values(), key=lambda e: str(e.get("timestamp", "")), reverse=True)]
