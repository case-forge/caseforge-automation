#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

DEFAULT_STATE = REPO_ROOT / "telemetry" / "signin_watch_state.json"
OPERATION = "UserLoggedIn"
SEED_DAYS = 30
STALE_HOURS = 6.0
OVERLAP_HOURS = 6.0
DEFAULT_TIMEOUT = 1500


class WatchError(RuntimeError):
    pass




def network_key(address: str) -> str:
    text = (address or "").strip()
    if text.startswith("[") and "]" in text:
        text = text[1:text.index("]")]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return ""
    if ip.version == 4:
        return str(ip)
    return str(ipaddress.ip_network(f"{ip}/64", strict=False))


def device_key(record: dict[str, Any]) -> tuple[str, str]:
    data = record.get("auditData") or {}
    props = {str(p.get("Name")): str(p.get("Value") or "") for p in data.get("DeviceProperties") or []}
    device_id = props.get("Id", "").strip().lower()
    if device_id:
        name = props.get("DisplayName") or "an Entra-joined device"
        return f"id:{device_id}", name
    os_name = props.get("OS") or "unknown OS"
    browser = props.get("BrowserType") or "unknown browser"
    return f"{os_name}|{browser}", f"{os_name} with {browser} (no device id)"


def keys_from(record: dict[str, Any], user: str) -> dict[str, Any] | None:
    if str(record.get("operation") or "") != OPERATION:
        return None
    data = record.get("auditData") or {}
    if str(data.get("ResultStatus") or "Success") != "Success":
        return None
    who = str(record.get("userPrincipalName") or data.get("UserId") or "").lower()
    if who != user.lower():
        return None
    when = str(record.get("createdDateTime") or data.get("CreationTime") or "")
    net = network_key(str(data.get("ClientIP") or data.get("ActorIpAddress") or record.get("clientIp") or ""))
    dev, label = device_key(record)
    return {"when": when, "network": net, "device": dev, "label": label}




def state_path() -> Path:
    return Path(os.environ.get("CASEFORGE_SIGNIN_WATCH_STATE") or DEFAULT_STATE)


def _blank(user: str) -> dict[str, Any]:
    return {"user": user, "seeded_at": "", "last_run": "", "last_ok": "", "last_error": "", "inflight": None,
            "known": {"device": {}, "network": {}}, "pending": {"device": {}, "network": {}}, "labels": {}}


def load_state(path: Path, user: str) -> dict[str, Any]:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _blank(user)
    except (OSError, ValueError) as exc:
        raise WatchError(f"the state file cannot be read ({type(exc).__name__})") from exc
    if state.get("user", "").lower() != user.lower():
        raise WatchError("the state file belongs to a different account")
    for section in ("known", "pending"):
        state.setdefault(section, {}).setdefault("device", {})
        state[section].setdefault("network", {})
    state.setdefault("labels", {})
    return state


def save_state(path: Path, state: dict[str, Any]) -> None:
    from atomic_json import atomic_write_json

    atomic_write_json(path, state, indent=1, sort_keys=True)
    os.chmod(path, 0o600)


def _stamp(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text: str) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    except (ValueError, AttributeError):
        return None




def apply_records(state: dict[str, Any], records: list[dict[str, Any]], *, seed: bool) -> dict[str, int]:
    user = state["user"]
    added = {"device": 0, "network": 0}
    for record in records:
        keys = keys_from(record, user)
        if not keys:
            continue
        for kind in ("device", "network"):
            key = keys[kind]
            if not key:
                continue
            if kind == "device":
                state["labels"][key] = keys["label"]
            known, pending = state["known"][kind], state["pending"][kind]
            if key in known:
                continue
            if seed:
                known[key] = keys["when"]
                continue
            seen = pending.get(key)
            if seen is None:
                pending[key] = {"first_seen": keys["when"], "last_seen": keys["when"]}
                added[kind] += 1
            else:
                seen["first_seen"] = min(seen["first_seen"], keys["when"])
                seen["last_seen"] = max(seen["last_seen"], keys["when"])
    return added




def _audit() -> Any:
    from usage import m365_audit

    return m365_audit


def start_search(user: str, since: dt.datetime, until: dt.datetime, *, http: Any = None, token: Callable[[Any], str] | None = None) -> str:
    audit = _audit()
    http = http or audit._ingest._http
    token = token or audit._ingest._token
    args = audit.build_parser().parse_args(
        ["search", "--since", _stamp(since), "--until", _stamp(until), "--include-signins", "--op", OPERATION, "--user", user])
    try:
        body = audit.build_query(args, now=until)
        return audit.create_query(http, audit._headers(token(http)), body)
    except (audit.AuditCliError, RuntimeError) as exc:
        raise WatchError(f"the audit search could not start: {exc}") from exc


def read_search(query_id: str, *, timeout: float, http: Any = None, token: Callable[[Any], str] | None = None,
                sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> list[dict[str, Any]] | None:
    audit = _audit()
    http = http or audit._ingest._http
    token = token or audit._ingest._token
    try:
        headers = audit._headers(token(http))
        state = audit.wait_for(http, headers, query_id, timeout=timeout, err=sys.stderr, sleep=sleep, clock=clock)
        if state == "timeout":
            return None
        if state != "succeeded":
            raise WatchError(f"the audit search {state}")
        return list(audit.iter_records(http, headers, query_id))
    except (audit.AuditCliError, RuntimeError) as exc:
        if isinstance(exc, WatchError):
            raise
        raise WatchError(f"the audit search could not be read: {exc}") from exc


def run(*, user: str, path: Path | None = None, now: dt.datetime | None = None, timeout: float = DEFAULT_TIMEOUT,
        search: Callable[..., str] = start_search, read: Callable[..., list[dict[str, Any]] | None] = read_search,
        **io: Any) -> dict[str, Any]:
    path = path or state_path()
    now = now or dt.datetime.now(dt.timezone.utc)
    state = load_state(path, user)
    state["last_run"] = _stamp(now)
    state.setdefault("started", _stamp(now))
    seeded_now = not state["seeded_at"]
    try:
        inflight = state.get("inflight")
        if inflight:
            since, until, query_id = _parse(inflight["since"]), _parse(inflight["until"]), inflight["id"]
            seed = bool(inflight.get("seed"))
        else:
            seed = seeded_now
            until = now
            if seed:
                since = now - dt.timedelta(days=SEED_DAYS)
            else:
                last_ok = _parse(state["last_ok"]) or now - dt.timedelta(hours=STALE_HOURS)
                since = max(last_ok - dt.timedelta(hours=OVERLAP_HOURS), now - dt.timedelta(days=SEED_DAYS))
            query_id = search(user, since, until, **io)
            state["inflight"] = {"id": query_id, "since": _stamp(since), "until": _stamp(until), "seed": seed}
            save_state(path, state)
        records = read(query_id, timeout=timeout, **io)
        if records is None:
            state["last_error"] = "the audit search is still building; it will be read on the next run"
            save_state(path, state)
            return {"status": "waiting", "seeded": False, "new_device": 0, "new_network": 0,
                    "pending": _pending_counts(state)}
        added = apply_records(state, records, seed=seed)
        if seed:
            state["seeded_at"] = _stamp(now)
        state.update(inflight=None, last_ok=_stamp(until), last_error="")
        save_state(path, state)
        return {"status": "seeded" if seed else "ok", "seeded": seed, "new_device": added["device"],
                "new_network": added["network"], "pending": _pending_counts(state), "records": len(records)}
    except WatchError as exc:
        state["last_error"] = str(exc)[:200]
        if state.get("inflight") and ("failed" in str(exc) or "cancelled" in str(exc)):
            state["inflight"] = None
        save_state(path, state)
        raise


def _pending_counts(state: dict[str, Any]) -> dict[str, int]:
    return {kind: len(state["pending"][kind]) for kind in ("device", "network")}




def status(path: Path | None = None, *, user: str | None = None, now: dt.datetime | None = None) -> dict[str, Any]:
    path = path or state_path()
    now = now or dt.datetime.now(dt.timezone.utc)
    if not path.exists():
        return {"skipped": True}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"skipped": False, "available": False, "error": type(exc).__name__, "pending": [], "user": user or ""}
    last_ok = _parse(state.get("last_ok") or "") or _parse(state.get("started") or "") or _parse(state.get("last_run") or "")
    hours = (now - last_ok).total_seconds() / 3600 if last_ok else None
    stale_after = float(os.environ.get("CASEFORGE_SIGNIN_WATCH_STALE_HOURS") or STALE_HOURS)
    pending = []
    for kind in ("device", "network"):
        for key, seen in sorted((state.get("pending", {}).get(kind) or {}).items(), key=lambda kv: kv[1].get("first_seen", "")):
            pending.append({"kind": kind, "key": key, "first_seen": seen.get("first_seen", ""),
                            "label": (state.get("labels") or {}).get(key, "") if kind == "device" else ""})
    return {"skipped": False, "available": hours is not None and hours <= stale_after,
            "error": state.get("last_error") or ("never seeded" if not state.get("seeded_at") else ""),
            "hours_since_ok": None if hours is None else round(hours, 1), "pending": pending, "user": state.get("user", "")}


def acknowledge(path: Path, user: str, keys: list[str], *, everything: bool = False) -> list[str]:
    state = load_state(path, user)
    accepted: list[str] = []
    for kind in ("device", "network"):
        for key in list(state["pending"][kind]):
            if everything or key in keys:
                state["known"][kind][key] = state["pending"][kind].pop(key)["first_seen"]
                accepted.append(key)
    save_state(path, state)
    return accepted




def watched_user(explicit: str | None = None) -> str:
    users = explicit or os.environ.get("CASEFORGE_SIGNIN_WATCH_USERS") or os.environ.get("GRAPH_MAILBOX_UPN") or ""
    user = users.split(",")[0].strip()
    if not user:
        raise WatchError("no account to watch: set CASEFORGE_SIGNIN_WATCH_USERS")
    return user


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Watch an account for sign-ins from new devices or networks (read-only).")
    parser.add_argument("--user", help="account to watch (default CASEFORGE_SIGNIN_WATCH_USERS, then the firm mailbox)")
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="one pass: search, compare, record")
    run_p.add_argument("--timeout", type=int, default=int(os.environ.get("CASEFORGE_SIGNIN_WATCH_TIMEOUT") or DEFAULT_TIMEOUT))
    sub.add_parser("status", help="print what is pending")
    ack_p = sub.add_parser("ack", help="accept pending keys as normal")
    ack_p.add_argument("--all", action="store_true", dest="everything")
    ack_p.add_argument("keys", nargs="*")
    args = parser.parse_args(argv)
    try:
        user = watched_user(args.user)
        if args.command == "run":
            result = run(user=user, timeout=args.timeout)
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command == "status":
            info = status(user=user)
            print(json.dumps(info, sort_keys=True, indent=1))
            return 0
        if not args.keys and not args.everything:
            raise WatchError("name the keys to accept, or pass --all")
        accepted = acknowledge(state_path(), user, args.keys, everything=args.everything)
        print(f"accepted {len(accepted)} key(s)" + (": " + ", ".join(accepted) if accepted else ""))
        return 0
    except WatchError as exc:
        print(f"signin_watch: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
