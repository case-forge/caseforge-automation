from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Mapping

from vergil.primitives import (
    SESSION_DIR,
    safe_upload_name,
)


log = logging.getLogger(__name__)


def is_guest(username: str | None) -> bool:
    del username
    return False


def can_auto_run_tools(username: str | None) -> bool:
    return not is_guest(username)


def session_file(username: str) -> Path:
    return SESSION_DIR / f"{username}.session_id"


def load_session(username: str) -> str | None:
    f = session_file(username)
    return f.read_text().strip() if f.exists() else None


def save_session(username: str, sid: str) -> None:
    session_file(username).write_text(sid)


def history_file(username: str) -> Path:
    return SESSION_DIR / f"{username}.history.json"


def load_history(username: str) -> list:
    f = history_file(username)
    if not f.exists():
        return []
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_history(username: str, messages: list) -> None:
    try:
        history_file(username).write_text(
            json.dumps(messages, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        pass


def preferences_file(username: str) -> Path:
    return SESSION_DIR / f"{safe_upload_name(username or 'user')}.preferences.json"


def preference_value(raw: object, key: str, default: object) -> object:
    getter = getattr(raw, "get", None)
    if callable(getter):
        try:
            return getter(key, default)
        except Exception:
            return default
    return default


def normalise_preferences(raw: object, username: str) -> dict:
    theme = str(preference_value(raw, "theme", "system") or "system").strip().lower()
    if theme not in {"system", "dark", "light"}:
        theme = "system"
    return {
        "theme": theme,
        "auto_approve": bool(preference_value(raw, "auto_approve", can_auto_run_tools(username))),
        "enter_sends": bool(preference_value(raw, "enter_sends", True)),
        "show_debug_details": bool(preference_value(raw, "show_debug_details", False)),
    }


def load_user_preferences(username: str) -> dict:
    path = preferences_file(username)
    if not path.exists():
        return normalise_preferences({}, username)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return normalise_preferences(payload if isinstance(payload, Mapping) else {}, username)
    except Exception:
        return normalise_preferences({}, username)


def save_user_preferences(username: str, values: Mapping) -> None:
    try:
        prefs = normalise_preferences(values, username)
        preferences_file(username).write_text(
            json.dumps(prefs, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except Exception:
        pass


def archive_dir(username: str) -> Path:
    d = SESSION_DIR / f"{username}-sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_archived_session(username: str, session_id: str) -> dict | None:
    path = archive_dir(username) / f"{session_id}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


UNATTRIBUTED_IDENTITY = "__unattributed__"


def caller_identity(remote_user: str | None) -> str:
    name = (remote_user or "").strip()
    if name:
        return name
    from vergil import tailnet_identity

    caller = tailnet_identity.current_caller()
    return tailnet_identity.identity_for(caller) if caller else UNATTRIBUTED_IDENTITY
