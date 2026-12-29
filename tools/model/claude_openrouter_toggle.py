#!/usr/bin/env python3
from __future__ import annotations

import datetime
import fcntl
import json
import os
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).parent.parent.parent
_FLAG_PATH = _REPO_ROOT / "telemetry" / "claude-openrouter.json"
_SETTINGS_PATH = _REPO_ROOT / ".claude" / "settings.local.json"
_SECRETS_ENV = _REPO_ROOT / ".secrets" / "caseforge-env"

_ENV_KEYS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")


def _read_flag() -> dict:
    try:
        return json.loads(_FLAG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        print(f"[claude_openrouter_toggle] WARNING: {_FLAG_PATH} unreadable — treating as disabled", file=sys.stderr)
        return {}


def _write_flag(data: dict) -> None:
    data["updated_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    _FLAG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FLAG_PATH.with_suffix(f".json.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, _FLAG_PATH)


def _locked_update(mutate_fn) -> None:
    _FLAG_PATH.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _FLAG_PATH.with_suffix(".json.lock")
    with open(lock_path, "a", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        data = _read_flag()
        mutate_fn(data)
        _write_flag(data)


def is_enabled() -> bool:
    return bool(_read_flag().get("enabled", False))


def _openrouter_key() -> str:
    key = (os.getenv("OPENROUTER_API_KEY") or "").strip()
    if key:
        return key
    if _SECRETS_ENV.exists():
        for line in _SECRETS_ENV.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("export OPENROUTER_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _load_settings() -> dict:
    try:
        return json.loads(_SETTINGS_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_settings(data: dict) -> None:
    _SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(_SETTINGS_PATH), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(data, indent=2) + "\n")
    os.chmod(str(_SETTINGS_PATH), 0o600)


def _apply_disabled() -> None:
    data = _load_settings()
    env = data.get("env")
    if not env:
        return
    changed = False
    for key in _ENV_KEYS:
        if key in env:
            del env[key]
            changed = True
    if not env:
        del data["env"]
        changed = True
    if changed:
        _save_settings(data)
        print(f"[claude_openrouter_toggle] {_SETTINGS_PATH} OpenRouter routing removed")


def _apply_enabled() -> bool:
    key = _openrouter_key()
    if not key:
        print("[claude_openrouter_toggle] WARNING: OPENROUTER_API_KEY not available — cannot enable", file=sys.stderr)
        return False
    data = _load_settings()
    env = data.setdefault("env", {})
    updates = {
        "ANTHROPIC_BASE_URL": "https://openrouter.ai/api",
        "ANTHROPIC_AUTH_TOKEN": key,
        "ANTHROPIC_API_KEY": "",
    }
    changed = False
    for k, v in updates.items():
        if env.get(k) != v:
            env[k] = v
            changed = True
    if changed:
        _save_settings(data)
        print(f"[claude_openrouter_toggle] {_SETTINGS_PATH} OpenRouter routing written")
    return True


def sync() -> None:
    if is_enabled():
        if not _apply_enabled():
            _apply_disabled()
    else:
        _apply_disabled()


def enable() -> int:
    if not _openrouter_key():
        print("[claude_openrouter_toggle] OPENROUTER_API_KEY not set in env or .secrets/caseforge-env — refusing to enable", file=sys.stderr)
        return 1
    _locked_update(lambda d: d.update({"enabled": True}))
    sync()
    return 0


def disable() -> int:
    _locked_update(lambda d: d.update({"enabled": False}))
    sync()
    return 0


def status() -> dict:
    settings = _load_settings()
    wired = bool(settings.get("env", {}).get("ANTHROPIC_BASE_URL") == "https://openrouter.ai/api")
    data = _read_flag()
    return {
        "enabled": bool(data.get("enabled", False)),
        "settings_local_json_wired": wired,
        "updated_utc": data.get("updated_utc", ""),
    }


def _bootstrap_caseforge_env() -> None:
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from env_bootstrap import load_repo_secrets

        load_repo_secrets()
    except Exception:
        pass

def main(argv: list[str] | None = None) -> int:
    _bootstrap_caseforge_env()
    args = argv if argv is not None else sys.argv[1:]
    cmd = args[0] if args else "status"
    if cmd == "status":
        print(json.dumps(status(), indent=2))
        return 0
    if cmd == "enable":
        return enable()
    if cmd == "disable":
        return disable()
    if cmd == "sync":
        sync()
        return 0
    print(f"Unknown command: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
