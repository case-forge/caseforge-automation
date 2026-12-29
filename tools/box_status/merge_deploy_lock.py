#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from atomic_json import atomic_write_json

KINDS = ("merge", "deploy")
DEFAULT_TTL = {"merge": 900, "deploy": 1800}


def prod_host() -> str:
    if "BOX_STATUS_PROD_HOST" not in os.environ:
        try:
            lines = (Path(os.environ.get("BOX_STATUS_ENV_FILE") or Path.home() / ".config" / "box-status" / "env")).read_text(encoding="utf-8").splitlines()
        except OSError:
            return ""
        for line in lines:
            key, _, value = line.partition("=")
            if key.strip() == "BOX_STATUS_PROD_HOST":
                return value.strip()
        return ""
    return os.environ["BOX_STATUS_PROD_HOST"].strip()


def cache_dir() -> Path:
    return Path(os.environ.get("BOX_STATUS_CACHE_DIR") or Path.home() / ".cache" / "box-status")


def _lock_dir() -> Path:
    return cache_dir() / "locks"


def _path(kind: str) -> Path:
    if kind not in KINDS:
        raise ValueError(f"unknown lock kind {kind!r}; use one of {KINDS}")
    return _lock_dir() / f"{kind}.json"


def _read(kind: str, now: float) -> dict | None:
    try:
        record = json.loads(_path(kind).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or float(record.get("expires_at") or 0) <= now:
        return None
    return record


def holders(now: float | None = None) -> dict[str, dict]:
    now = time.time() if now is None else now
    return {kind: rec for kind in KINDS if (rec := _read(kind, now))}


def acquire(kind: str, holder: str, session: str = "", ttl: int | None = None, what: str = "", now: float | None = None) -> tuple[bool, dict]:
    now = time.time() if now is None else now
    live = _read(kind, now)
    if live and live.get("holder") != holder:
        return False, live
    record = {
        "kind": kind,
        "holder": holder,
        "session": session,
        "what": what[:120],
        "started_at": live.get("started_at", now) if live else now,
        "expires_at": now + (ttl or DEFAULT_TTL[kind]),
    }
    _lock_dir().mkdir(parents=True, exist_ok=True)
    atomic_write_json(_path(kind), record, indent=None)
    return True, record


def release(kind: str, holder: str = "", now: float | None = None) -> bool:
    live = _read(kind, time.time() if now is None else now)
    if not live or (holder and live.get("holder") != holder):
        return False
    try:
        _path(kind).unlink()
    except OSError:
        return False
    return True


def release_session(session: str) -> list[str]:
    dropped = []
    for kind, record in holders().items():
        if session and record.get("session") == session and release(kind, record.get("holder", "")):
            dropped.append(kind)
    return dropped


def minutes(seconds: float) -> str:
    return f"{max(1, round(seconds / 60))}m"


_minutes = minutes


def _describe(record: dict, now: float) -> str:
    what = f" ({record['what']})" if record.get("what") else ""
    return f"{record.get('kind')} lock held by {record.get('holder') or 'a session'}{what} for {_minutes(now - float(record.get('started_at') or now))}, expires in {_minutes(float(record['expires_at']) - now)}"


def verdict(
    *,
    who: str = "",
    prod_deploy_running: bool = False,
    main_red: bool = False,
    ci_lines: list[str] | None = None,
    stale: list[str] | None = None,
    age_seconds: float | None = None,
    now: float | None = None,
) -> dict:
    now = time.time() if now is None else now
    reasons: list[str] = []
    for kind, record in holders(now).items():
        if record.get("holder") != who:
            reasons.append(_describe(record, now))
    if prod_deploy_running:
        reasons.append("production is running its deploy job")
    stale = list(stale or [])
    merge_reasons = list(reasons)
    if main_red:
        merge_reasons.append("main's last CI verdict is red")

    def answer(why: list[str]) -> str:
        return "WAIT" if why else "UNKNOWN" if stale else "SAFE"

    return {
        "push": answer(reasons),
        "merge": answer(merge_reasons),
        "reasons": merge_reasons,
        "stale": stale,
        "age": age_seconds,
        "info": list(ci_lines or []),
    }


def is_clear(result: dict) -> bool:
    return result["push"] == "SAFE" and result["merge"] == "SAFE"


def canary_line(result: dict) -> str:
    return "" if is_clear(result) else summary_line(result)


def summary_line(result: dict) -> str:
    age = result.get("age")
    when = f" (checked {minutes(age)} ago)" if age is not None else ""
    if result["push"] == "WAIT" or result["merge"] == "WAIT":
        waits = [name for name in ("push", "merge") if result[name] == "WAIT"]
        return f"Merge and deploy lock: WAIT to {' and '.join(waits)}: " + "; ".join(result["reasons"]) + when
    if result.get("stale"):
        return "Merge and deploy lock: UNKNOWN, check before pushing: " + "; ".join(result["stale"]) + ". Run: python3 tools/box_status/merge_deploy_lock.py status --fresh"
    return "Merge and deploy lock: clear to push, merge and deploy" + when


def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Merge and deploy lock: is it safe to push, merge or deploy?")
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status", help="print the verdict; exit 1 when pushing should wait")
    status.add_argument("--as", dest="who", default="", help="the asker; their own locks do not block them")
    status.add_argument("--json", action="store_true")
    status.add_argument("--fresh", action="store_true", help="read CI and production's deploy job now, not from the cache")
    take = sub.add_parser("acquire", help="take the merge or deploy lock; exit 1 when someone else holds it")
    take.add_argument("kind", choices=KINDS)
    take.add_argument("--by", required=True)
    take.add_argument("--what", default="")
    take.add_argument("--ttl", type=int)
    drop = sub.add_parser("release", help="drop a lock this holder took")
    drop.add_argument("kind", choices=KINDS)
    drop.add_argument("--by", required=True)
    args = parser.parse_args(argv)

    if args.command == "acquire":
        ok, record = acquire(args.kind, args.by, what=args.what, ttl=args.ttl)
        print(("taken: " if ok else "held: ") + _describe(record, time.time()))
        return 0 if ok else 1
    if args.command == "release":
        print("released" if release(args.kind, args.by) else "nothing of yours to release")
        return 0

    import box_status

    if args.fresh:
        box_status.refresh_now()
    result = box_status.lock_verdict(who=args.who)
    print(json.dumps(result, indent=2) if args.json else summary_line(result))
    if not args.json:
        for line in result["info"]:
            print(f"  {line}")
    return {"SAFE": 0, "WAIT": 1}.get(result["push"], 2)


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
