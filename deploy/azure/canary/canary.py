
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

POLICY_PATH = Path(__file__).with_name("policy.json")
MAX_SKEW_SECONDS = 300
MAX_BODY_BYTES = 2048
MAX_NOTE_CHARS = 80
UK = ZoneInfo("Europe/London")

UNKNOWN, UP, DOWN = "unknown", "up", "down"

STATE_FIELDS = ("state", "silent_since", "first_seen_at", "pending_alert")
BEAT_FIELDS = ("last_beat_at", "last_note", "grace_until")


def load_policy(path: Path | str = POLICY_PATH) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sign(secret: bytes, timestamp: str, body: bytes) -> str:
    return hmac.new(secret, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def verify_signature(secret: bytes, body: bytes, signature: str, timestamp: str, now: dt.datetime) -> bool:
    if not secret:
        return False
    try:
        sent = dt.datetime.fromtimestamp(int(timestamp), tz=dt.timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return False
    if abs((now - sent).total_seconds()) > MAX_SKEW_SECONDS:
        return False
    return hmac.compare_digest(sign(secret, timestamp, body), str(signature or ""))


def parse_beat(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_BODY_BYTES:
        raise ValueError("body too large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("not json") from exc
    if not isinstance(data, dict) or not isinstance(data.get("source"), str) or not data["source"]:
        raise ValueError("no source")
    note = data.get("note", "")
    if not isinstance(note, str):
        raise ValueError("bad note")
    return {"source": data["source"], "note": note[:MAX_NOTE_CHARS], "deploy": data.get("deploy") is True}


def record_beat(beat: dict[str, Any], rule: dict[str, Any], now: dt.datetime) -> dict[str, Any]:
    out = {"last_beat_at": now.isoformat(), "last_note": beat.get("note", "")}
    grace = rule.get("grace_after_deploy")
    if beat.get("deploy") and isinstance(grace, (int, float)) and grace > 0:
        out["grace_until"] = (now + dt.timedelta(minutes=grace)).isoformat()
    return out


def _when(value: Any) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _minutes(delta: dt.timedelta) -> int:
    return max(0, int(delta.total_seconds() // 60))


def step(source: str, rule: dict[str, Any], row: dict[str, Any] | None, now: dt.datetime) -> tuple[dict[str, Any], dict[str, Any] | None]:
    row = dict(row or {})
    state = row.get("state") or UNKNOWN
    first_seen = _when(row.get("first_seen_at")) or now
    row["first_seen_at"] = first_seen.isoformat()
    last = _when(row.get("last_beat_at"))
    grace_until = _when(row.get("grace_until"))
    limit = dt.timedelta(minutes=float(rule.get("max_silence_minutes", 5)))
    new_alert = None

    if last is None:
        deadline = rule.get("first_beat_deadline")
        if state == UNKNOWN and isinstance(deadline, (int, float)) and now - first_seen > dt.timedelta(minutes=deadline):
            state, row["silent_since"] = DOWN, first_seen.isoformat()
            new_alert = {"kind": DOWN, "source": source, "silent_minutes": _minutes(now - first_seen), "never": True}
    else:
        silent = max(dt.timedelta(0), now - last)
        in_grace = grace_until is not None and now < grace_until
        if silent > limit and not in_grace:
            if state != DOWN:
                state, row["silent_since"] = DOWN, last.isoformat()
                new_alert = {"kind": DOWN, "source": source, "silent_minutes": _minutes(silent), "never": False}
        elif silent <= limit:
            if state == DOWN:
                since = _when(row.get("silent_since")) or last
                new_alert = {"kind": UP, "source": source, "silent_minutes": _minutes(max(dt.timedelta(0), last - since)), "never": False}
            state = UP
            row["silent_since"] = ""
        elif state == UNKNOWN:
            state = UP

    row["state"] = state
    if new_alert is not None:
        new_alert["at"] = now.isoformat()
        row["pending_alert"] = json.dumps(new_alert, sort_keys=True)
    pending = row.get("pending_alert")
    try:
        alert = json.loads(pending) if pending else None
    except ValueError:
        alert = None
    return row, alert


def format_alert(alert: dict[str, Any]) -> str:
    at = _when(alert.get("at")) or dt.datetime.now(dt.timezone.utc)
    uk = at.astimezone(UK).strftime("%a %d %b %Y %H:%M %Z")
    source, minutes = str(alert.get("source", "?"))[:40], int(alert.get("silent_minutes") or 0)
    if alert.get("kind") == DOWN:
        what = "has never checked in since the watch began" if alert.get("never") else "has gone quiet"
        return f"CANARY DOWN: {source} {what}. Silent for {minutes} min. {uk}."
    return f"CANARY UP: {source} is checking in again after {minutes} min of silence. {uk}."


def telegram_request(token: str, chat_id: str, text: str) -> urllib.request.Request:
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    return urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data, method="POST")
