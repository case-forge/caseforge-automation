from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable

import ops_db
from onboarding.pipeline import PipelineError

try:
    from rapidfuzz import fuzz
    from rapidfuzz.distance import OSA
except ImportError:
    fuzz = OSA = None

MAX_SHOWN = 8
STRONG, POSSIBLE, WEAK = "strong", "possible", "weak"
_RANK = {STRONG: 0, POSSIBLE: 1, WEAK: 2}
_NAME_SIMILAR = 0.92
_FIRST_SIMILAR = 0.8
_BY_MAX = 60

CLIENT_IS_OPPONENT = "client_is_opponent"
OPPONENT_IS_CLIENT = "opponent_is_client"




def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def _name_key(value: Any) -> str:
    text = _text(value).lower()
    text = re.sub(r"['’]", "", text)
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _phones(value: Any) -> set[str]:
    digits = re.sub(r"\D+", "", str(value or ""))
    if len(digits) < 10:
        return set()
    out = {digits}
    if digits.startswith("44") and len(digits) >= 12:
        out.add("0" + digits[2:])
    if digits.startswith("0"):
        out.add("44" + digits[1:])
    return out


def _postcode(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _dob(value: Any) -> str:
    text = _text(value)[:10]
    try:
        return dt.date.fromisoformat(text).isoformat()
    except ValueError:
        return ""


def identity(row: dict[str, Any], *, names: tuple[str, ...] = ("display_name", "canonical_name")) -> dict[str, Any]:
    first = _name_key(row.get("name_first"))
    last = _name_key(row.get("name_last"))
    keys: list[str] = []
    for field in names:
        key = _name_key(row.get(field))
        if key and key not in keys:
            keys.append(key)
    if first and last and f"{first} {last}" not in keys:
        keys.insert(0, f"{first} {last}")
    aka = _name_key(row.get("aka_name"))
    if aka and aka not in keys:
        keys.append(aka)
    anchor = keys[0] if keys else ""
    if not last and anchor:
        last = anchor.split()[-1]
    if not first and anchor and len(anchor.split()) > 1:
        first = anchor.split()[0]
    return {
        "name": _text(row.get("display_name") or row.get("canonical_name")) or " ".join(p for p in (_text(row.get("name_first")), _text(row.get("name_last"))) if p),
        "name_keys": keys,
        "first": first,
        "last": last,
        "dob": _dob(row.get("dob_iso")),
        "phones": _phones(row.get("phone_digits")) | _phones(row.get("phone_primary")),
        "email": _text(row.get("email_primary")).lower(),
        "postcode": _postcode(row.get("address_postcode")),
    }




def _surname_close(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) < 5 or abs(len(a) - len(b)) > 1:
        return False
    return OSA is not None and OSA.distance(a, b, score_cutoff=1) <= 1


def _name_signal(a: dict[str, Any], b: dict[str, Any]) -> str:
    for left in a["name_keys"]:
        if left and left in b["name_keys"]:
            return "same name"
    if _surname_close(a["last"], b["last"]):
        fa, fb = a["first"], b["first"]
        if fa and fb:
            short, long_ = sorted((fa, fb), key=len)
            if fa == fb or (len(short) == 1 and long_.startswith(short)) or (len(short) >= 3 and long_.startswith(short)):
                return "similar name"
            if fuzz is not None and fuzz.ratio(fa, fb) / 100 >= _FIRST_SIMILAR:
                return "similar name"
    if fuzz is not None:
        for left in a["name_keys"]:
            for right in b["name_keys"]:
                if len(left.split()) > 1 and len(right.split()) > 1 and fuzz.ratio(left, right) / 100 >= _NAME_SIMILAR:
                    return "similar name"
    return ""


def compare(a: dict[str, Any], b: dict[str, Any]) -> tuple[str, list[str]]:
    name = _name_signal(a, b)
    reasons: list[str] = []
    dob_same = bool(a["dob"] and b["dob"] and a["dob"] == b["dob"])
    dob_differs = bool(a["dob"] and b["dob"] and a["dob"] != b["dob"])
    phone = bool(a["phones"] & b["phones"])
    email = bool(a["email"] and a["email"] == b["email"])
    postcode = bool(a["postcode"] and a["postcode"] == b["postcode"])
    if name:
        reasons.append(name)
    if dob_same:
        reasons.append("same date of birth")
    if phone:
        reasons.append("same phone number")
    if email:
        reasons.append("same email address")
    if postcode:
        reasons.append("same postcode")
    if not (name or dob_same or phone or email):
        return "", []
    if dob_differs:
        if not (phone or email):
            return WEAK, [*reasons, "different date of birth"]
        reasons.append("different date of birth")
    contact = phone or email or dob_same
    if contact and name:
        return STRONG, reasons
    if name == "same name" and postcode:
        return STRONG, reasons
    if contact or name == "same name" or (name and postcode):
        return POSSIBLE, reasons
    return WEAK, reasons




def load_records() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    import clientdb_sql

    def dicts(cursor) -> list[dict[str, Any]]:
        columns = [c[0] for c in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT m.matter_id, m.primary_person_id, m.company_reference, m.closed_at, m.client_role, "
            "p.canonical_name, p.name_first, p.name_middle, p.name_last, p.dob_iso, p.phone_digits, p.email_primary, p.address_postcode "
            "FROM dbo.matters m JOIN dbo.people p ON p.person_id = m.primary_person_id"
        )
        clients = dicts(cur)
        cur.execute(
            "SELECT matter_id, role, display_name, name_first, name_middle, name_last, aka_name, dob_iso, phone_digits, "
            "email_primary, address_postcode FROM dbo.matter_parties"
        )
        parties = dicts(cur)
    return clients, parties


def _mid(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _closed(value: Any) -> bool:
    return bool(_text(value))


def _role(value: Any) -> str:
    return _text(value).replace("_", " ") or "other party"


def _subject(matter_id: str, clients: list[dict[str, Any]], parties: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    mine = next((c for c in clients if _mid(c.get("matter_id")) == matter_id), None)
    if mine is None:
        raise PipelineError("that matter is not on the client database")
    return mine, [p for p in parties if _mid(p.get("matter_id")) == matter_id]


def fingerprint(matter_id: str, *, records: Callable[[], tuple[list, list]] | None = None) -> str:
    clients, parties = (records or load_records)()
    mine, others = _subject(_mid(matter_id), clients, parties)
    parts = [json.dumps(_stable(identity(mine, names=("canonical_name",))), sort_keys=True)]
    parts += sorted(json.dumps(_stable(identity(p)), sort_keys=True) for p in others)
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def _stable(ident: dict[str, Any]) -> dict[str, Any]:
    return {**ident, "phones": sorted(ident["phones"])}


def search(matter_id: str, *, records: Callable[[], tuple[list, list]] | None = None) -> dict[str, Any]:
    mid = _mid(matter_id)
    if not mid.isdigit():
        raise PipelineError("matter_id must be a matter number")
    clients, parties = (records or load_records)()
    mine, my_parties = _subject(mid, clients, parties)
    person = mine.get("primary_person_id")
    own = {_mid(c.get("matter_id")) for c in clients if person is not None and c.get("primary_person_id") == person}
    other_clients = [c for c in clients if _mid(c.get("matter_id")) not in own]
    other_parties = [p for p in parties if _mid(p.get("matter_id")) not in own]
    by_matter = {_mid(c.get("matter_id")): c for c in clients}

    me = identity(mine, names=("canonical_name",))
    matches: list[dict[str, Any]] = []

    for row in other_parties:
        strength, reasons = compare(me, identity(row))
        if not strength:
            continue
        there = by_matter.get(_mid(row.get("matter_id"))) or {}
        matches.append(
            {
                "direction": CLIENT_IS_OPPONENT,
                "strength": strength,
                "reasons": reasons,
                "this_is": "This client",
                "that_is": f"{_role(row.get('role')).capitalize()} in another matter",
                "other_name": identity(row)["name"],
                "other_matter_id": _mid(row.get("matter_id")),
                "other_reference": _text(there.get("company_reference")),
                "other_client": _text(there.get("canonical_name")),
                "other_closed": _closed(there.get("closed_at")),
            }
        )

    for party in my_parties:
        pid = identity(party)
        for row in other_clients:
            strength, reasons = compare(pid, identity(row, names=("canonical_name",)))
            if not strength:
                continue
            matches.append(
                {
                    "direction": OPPONENT_IS_CLIENT,
                    "strength": strength,
                    "reasons": reasons,
                    "this_is": f"{_role(party.get('role')).capitalize()} on this matter: {pid['name'] or 'unnamed'}",
                    "that_is": "Client in another matter",
                    "other_name": _text(row.get("canonical_name")),
                    "other_matter_id": _mid(row.get("matter_id")),
                    "other_reference": _text(row.get("company_reference")),
                    "other_client": _text(row.get("canonical_name")),
                    "other_closed": _closed(row.get("closed_at")),
                }
            )

    matches.sort(key=lambda m: (_RANK[m["strength"]], m["direction"], m["other_matter_id"]))
    shown = matches[:MAX_SHOWN]
    gaps: list[str] = []
    if not my_parties:
        gaps.append("No other party is recorded on this matter, so only the client was checked. Record the respondent and run the check again.")
    else:
        name_only = [p for p in my_parties if not (identity(p)["dob"] or identity(p)["phones"] or identity(p)["email"])]
        if name_only:
            n = len(name_only)
            gaps.append(
                f"{n} other part{'y has' if n == 1 else 'ies have'} no date of birth, phone or email on record, so "
                f"{'it was' if n == 1 else 'they were'} matched on name alone."
            )
    if not (me["dob"] or me["phones"] or me["email"]):
        gaps.append("The client has no date of birth, phone or email on record, so the client was matched on name alone.")
    top = shown[0]["strength"] if shown else ""
    return {
        "matter_id": mid,
        "verdict": "review" if top in (STRONG, POSSIBLE) else ("weak" if top == WEAK else "clear"),
        "matches": shown,
        "held_back": len(matches) - len(shown),
        "parties_checked": len(my_parties),
        "compared": {"clients": len(other_clients), "parties": len(other_parties)},
        "gaps": gaps,
        "fingerprint": fingerprint(mid, records=lambda: (clients, parties)),
    }




def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def latest(matter_id: str, *, db_path: str | Path | None = None, records: Callable[[], tuple[list, list]] | None = None) -> dict[str, Any]:
    mid = _mid(matter_id)
    if not mid.isdigit():
        raise PipelineError("matter_id must be a matter number")
    with ops_db.connect(db_path) as conn:
        row = conn.execute(
            "SELECT run_utc, run_by, result FROM matter_conflict_checks WHERE matter_id = ? ORDER BY run_utc DESC LIMIT 1", (mid,)
        ).fetchone()
    if not row:
        return {"matter_id": mid, "run": False}
    try:
        result = json.loads(row[2])
    except ValueError:
        return {"matter_id": mid, "run": False}
    try:
        stale = fingerprint(mid, records=records) != result.get("fingerprint")
    except Exception:
        stale = False
    return {**result, "matter_id": mid, "run": True, "run_utc": row[0], "run_by": row[1], "stale": stale}


def run(matter_id: str, by: str, *, db_path: str | Path | None = None, records: Callable[[], tuple[list, list]] | None = None) -> dict[str, Any]:
    name = _text(by)[:_BY_MAX]
    if not name:
        raise PipelineError("type your name first")
    result = search(matter_id, records=records)
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO matter_conflict_checks (matter_id, run_utc, run_by, result) VALUES (?, ?, ?, ?)",
            (result["matter_id"], _now(), name, json.dumps(result, sort_keys=True)),
        )
    return latest(result["matter_id"], db_path=db_path, records=records)
