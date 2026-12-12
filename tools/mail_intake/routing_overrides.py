
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SETTING_KEY = "email_routing_overrides"
RULES_PATH = Path(__file__).resolve().parents[2] / "context" / "email-routing-rules.json"
MIN_CHARS, MAX_CHARS = 3, 120
MAX_ADDED_PER_LIST, MAX_REMOVED_PER_LIST, MAX_AUDIT = 200, 500, 50
_BARE_SUFFIXES = frozenset("com net org uk io co eu info biz gov edu co.uk org.uk gov.uk ac.uk nhs.uk sch.uk police.uk ltd.uk".split())
_DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
_ADDRESS_RE = re.compile(r"^[^@\s]+@[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


def editable_lists(rules_path: Path | None = None) -> list[str]:
    try:
        data = json.loads((rules_path or RULES_PATH).read_text(encoding="utf-8"))
    except Exception:
        return []
    return [k for k, v in data.items() if not k.startswith("_") and isinstance(v, list) and all(isinstance(x, str) for x in v)]


def _kind(name: str) -> str:
    if name.endswith("_domains"):
        return "domain"
    if name.endswith("_addresses"):
        return "address"
    return "keyword"


def _clean_entry(name: str, raw: Any, *, adding: bool) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{name}: each entry must be text")
    kind = _kind(name)
    entry = raw.strip().lower().lstrip("@" if kind == "domain" else "")
    if not adding:
        if not entry:
            raise ValueError(f"{name}: an entry to remove is empty")
        return entry[:MAX_CHARS]
    if any(ord(ch) < 32 for ch in entry) or not MIN_CHARS <= len(entry) <= MAX_CHARS:
        raise ValueError(f"{name}: '{entry[:40]}' must be {MIN_CHARS} to {MAX_CHARS} characters")
    if kind == "domain":
        if entry in _BARE_SUFFIXES or "." not in entry:
            raise ValueError(f"{name}: '{entry}' is only a top-level domain; give a full domain such as example.org")
        if not _DOMAIN_RE.match(entry):
            raise ValueError(f"{name}: '{entry}' is not a domain (no spaces; letters, digits, dots and hyphens)")
    elif kind == "address" and not _ADDRESS_RE.match(entry):
        raise ValueError(f"{name}: '{entry}' is not an email address (no spaces)")
    elif entry in _BARE_SUFFIXES:
        raise ValueError(f"{name}: '{entry}' is only a top-level domain and would match far too much")
    return entry


def _clean_section(section: Any, label: str, allowed: list[str], cap: int, adding: bool) -> dict[str, list[str]]:
    if not section:
        return {}
    if not isinstance(section, dict):
        raise ValueError(f"'{label}' must map list names to entries")
    out: dict[str, list[str]] = {}
    for name, entries in section.items():
        if name not in allowed:
            raise ValueError(f"'{name}' is not a list that can be edited")
        if not isinstance(entries, list):
            raise ValueError(f"{name}: entries must be a list")
        cleaned = list(dict.fromkeys(_clean_entry(name, raw, adding=adding) for raw in entries))
        if len(cleaned) > cap:
            raise ValueError(f"{name}: at most {cap} entries can be {'added' if adding else 'removed'} ({len(cleaned)} given)")
        if cleaned:
            out[name] = cleaned
    return out


def _empty() -> dict[str, Any]:
    return {"add": {}, "remove": {}, "_audit": []}
def load(*, db_path: Any = None) -> dict[str, Any]:
    import ops_db

    try:
        with ops_db.connect(db_path) as conn:
            row = conn.execute("SELECT value FROM pipeline_settings WHERE key = ?", (SETTING_KEY,)).fetchone()
        data = json.loads(row[0]) if row else None
    except Exception as exc:
        ops_db.warn_store_unreadable_once("routing_overrides", exc, db_path)
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    out = _empty()
    for key in ("add", "remove"):
        if isinstance(data.get(key), dict):
            out[key] = {k: [str(x) for x in v] for k, v in data[key].items() if isinstance(v, list)}
    if isinstance(data.get("_audit"), list):
        out["_audit"] = [a for a in data["_audit"] if isinstance(a, dict)][-MAX_AUDIT:]
    return out


def save(overrides: Any, who: str, *, db_path: Any = None, rules_path: Path | None = None) -> dict[str, Any]:
    if not isinstance(overrides, dict):
        raise ValueError("send an object with 'add' and 'remove'")
    allowed = editable_lists(rules_path)
    add = _clean_section(overrides.get("add"), "add", allowed, MAX_ADDED_PER_LIST, True)
    remove = _clean_section(overrides.get("remove"), "remove", allowed, MAX_REMOVED_PER_LIST, False)
    import ops_db

    stamp = ops_db.utc_now_z()
    name = str(who or "").strip()[:80] or "unknown"
    summary = f"{sum(map(len, add.values()))} added, {sum(map(len, remove.values()))} removed in {len(set(add) | set(remove))} list(s)"
    audit = (load(db_path=db_path)["_audit"] + [{"who": name, "at": stamp, "summary": summary}])[-MAX_AUDIT:]
    value = {"add": add, "remove": remove, "_audit": audit}
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO pipeline_settings (key, value, updated_by, updated_utc) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_by = excluded.updated_by, updated_utc = excluded.updated_utc",
            (SETTING_KEY, json.dumps(value, sort_keys=True), name, stamp),
        )
        conn.commit()
    return value


def apply(name: str, merged: Any, overrides: dict[str, Any] | None = None) -> Any:
    data = load() if overrides is None else overrides
    added = (data.get("add") or {}).get(name) or []
    removed = {str(x).strip().lower() for x in (data.get("remove") or {}).get(name) or []}
    if not added and not removed:
        return merged
    seen = {str(x).lower() for x in merged}
    result = list(merged) + [a for a in added if str(a).lower() not in seen and not seen.add(str(a).lower())]
    result = [x for x in result if str(x).lower() not in removed]
    return tuple(result) if isinstance(merged, tuple) else result
