from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

_TOOLS = str(Path(__file__).resolve().parent.parent)
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)

try:
    from firm_profile_defaults import NEVER_CLIENT_FIRM_NUMBERS as FIRM_NUMBERS
    from firm_profile_defaults import NEVER_CLIENT_PARTNER_NUMBERS as PARTNER_NUMBERS
except ImportError:
    FIRM_NUMBERS = frozenset()
    PARTNER_NUMBERS = frozenset()

_counsel_cache: dict[str, Any] = {}


def digits(value: Any) -> str:
    d = re.sub(r"\D", "", str(value or ""))
    if d.startswith("0044"):
        d = "0" + d[4:]
    elif d.startswith("44") and len(d) >= 12:
        d = "0" + d[2:]
    return d if len(d) >= 10 else ""


def counsel_numbers() -> frozenset[str]:
    if "value" in _counsel_cache:
        return _counsel_cache["value"]
    found: set[str] = set()
    try:
        from counsel.omni_list import list_path

        data = json.loads(list_path().read_text(encoding="utf-8"))
        chambers = data if isinstance(data, list) else data.get("chambers", [])
        for c in chambers:
            for src in [c, *list(c.get("branches") or [])]:
                if isinstance(src, dict):
                    for key in ("phone", "tel", "telephone", "clerks_phone", "mobile"):
                        for part in re.split(r"[;,/]|\bor\b", str(src.get(key) or "")):
                            if digits(part):
                                found.add(digits(part))
    except Exception:
        found = set()
    _counsel_cache["value"] = frozenset(found)
    return _counsel_cache["value"]


def why_not_client(number: Any) -> str:
    d = digits(number)
    if not d:
        return ""
    if d in FIRM_NUMBERS:
        return "the firm's own number"
    if d in PARTNER_NUMBERS:
        return "the referral partner's number"
    if d in counsel_numbers():
        return "a counsel or chambers number"
    return ""


def client_phone(matter_id: str) -> str:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT p.phone_primary FROM dbo.matters m JOIN dbo.people p ON p.person_id = m.primary_person_id WHERE m.matter_id = ?",
            (int(matter_id),),
        )
        row = cur.fetchone()
        candidates = [str(row[0] or "")] if row else []
        cur.execute(
            "SELECT phone_primary FROM dbo.matter_parties WHERE matter_id = ? AND lower(role) = 'applicant' ORDER BY matter_party_id",
            (int(matter_id),),
        )
        candidates += [str(r[0] or "") for r in cur.fetchall()]
    for number in candidates:
        if digits(number) and not why_not_client(number):
            return number.strip()
    return ""
