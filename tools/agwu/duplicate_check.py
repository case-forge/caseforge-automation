#!/usr/bin/env python3
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Iterable

_TOOLS_DIR = str(Path(__file__).resolve().parent.parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from field_shapes import known_value


def name_words(name: str | None) -> frozenset[str]:
    text = re.sub(r"\([^)]*\)", " ", known_value(name).lower())
    return frozenset(w for w in re.split(r"[^a-z]+", text) if len(w) > 1)


def name_variants(name: str | None) -> list[frozenset[str]]:
    text = known_value(name)
    main = re.sub(r"\([^)]*\)", " ", text).split()
    out = [name_words(text)]
    for other in re.findall(r"\(\s*aka\b([^)]*)\)", text, re.IGNORECASE):
        out.append(name_words(other))
        if main and other.split():
            out.append(name_words(f"{other.split()[0]} {main[-1]}"))
    return [w for w in out if w]


def _email(value: str | None) -> str:
    text = known_value(value).lower()
    return "" if not text or "@" not in text else text


def _phone(value: str | None) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[-10:] if len(digits) >= 10 else ""


def _dob(value: object) -> str:
    text = str(value or "").strip()[:10]
    return text if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else ""


def why_duplicate(a: dict, b: dict) -> str | None:
    pa_id, pb_id = str(a.get("person_id") or ""), str(b.get("person_id") or "")
    if pa_id and pa_id == pb_id:
        return None
    da, db = _dob(a.get("dob")), _dob(b.get("dob"))
    if da and db and da != db:
        return None
    va, vb = name_variants(a.get("name")), name_variants(b.get("name"))
    if va and vb and va[0] == vb[0]:
        return "same name"
    for i, wa in enumerate(va):
        for j, wb in enumerate(vb):
            small, big = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
            if len(small) >= 2 and small <= big:
                return "also known as" if i or j else "one name contains the other"
    ea, eb = _email(a.get("email")), _email(b.get("email"))
    if ea and ea == eb:
        return "same email"
    pa, pb = _phone(a.get("phone")), _phone(b.get("phone"))
    if pa and pa == pb:
        return "same phone"
    return None


def _pair_key(a: object, b: object) -> tuple[str, str]:
    x, y = str(a or "").strip(), str(b or "").strip()
    return tuple(sorted((x, y), key=lambda v: (int(v) if v.isdigit() else 10**12, v)))


def marked_not_duplicates() -> set[tuple[str, str]]:
    try:
        import ops_db

        with ops_db.connect() as conn:
            return {_pair_key(a, b) for a, b in conn.execute("SELECT matter_a, matter_b FROM not_duplicates").fetchall()}
    except Exception:
        return set()


def mark_not_duplicate(a: object, b: object, by: str, note: str = "") -> tuple[str, str]:
    import datetime as dt

    import ops_db

    who = " ".join(str(by or "").split())
    pair = _pair_key(a, b)
    if not who:
        raise ValueError("who is marking the pair is required")
    if not all(p.isdigit() for p in pair) or pair[0] == pair[1]:
        raise ValueError("give two different matter numbers")
    with ops_db.connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO not_duplicates (matter_a, matter_b, marked_by, marked_utc, note) VALUES (?, ?, ?, ?, ?)",
            (pair[0], pair[1], who, dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"), str(note or "")[:300]),
        )
    return pair


def possible_duplicates(record: dict, others: Iterable[dict]) -> list[dict]:
    found = []
    marked = marked_not_duplicates()
    for other in others:
        if str(other.get("matter_id")) == str(record.get("matter_id") or ""):
            continue
        if _pair_key(record.get("matter_id"), other.get("matter_id")) in marked:
            continue
        reason = why_duplicate(record, other)
        if reason:
            found.append({**other, "reason": reason})
    return found


def load_records() -> list[dict]:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT m.matter_id AS matter_id, m.canonical_name AS name, "
            "p.email_primary AS email, p.phone_primary AS phone, "
            "m.primary_person_id AS person_id, p.dob_iso AS dob "
            "FROM matters m LEFT JOIN people p ON p.person_id = m.primary_person_id "
            "WHERE m.closed_at IS NULL"
        )
        return [dict(r._asdict()) for r in cur.fetchall()]


FLAG_FIELD = "possible_duplicate"
FLAG_LABEL = "Possible duplicate"
FLAGGED_BY = "Duplicate check"


def flag_for_check(record: dict, other: dict, reason: str) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from vergil import client_edits

    client_edits.flag_field_for_review(
        matter_id=str(record["matter_id"]),
        client_name=str(record.get("name") or ""),
        field_name=FLAG_FIELD,
        field_label=FLAG_LABEL,
        value_snapshot=f"May be the same client as matter {other['matter_id']} ({reason})",
        flagged_by=FLAGGED_BY,
        note="Check whether these are one client filed twice; merge or resolve this flag.",
    )


def pairs(records: Iterable[dict] | None = None) -> list[dict]:
    rows = list(load_records() if records is None else records)
    marked = marked_not_duplicates()
    found = []
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if _pair_key(a.get("matter_id"), b.get("matter_id")) in marked:
                continue
            reason = why_duplicate(a, b)
            if reason:
                found.append({"a": a, "b": b, "reason": reason})
    return found


def main(argv: list[str]) -> int:
    if "--not-duplicate" in argv:
        import argparse

        parser = argparse.ArgumentParser()
        parser.add_argument("--not-duplicate", nargs=2, metavar=("A", "B"), required=True)
        parser.add_argument("--by", required=True)
        parser.add_argument("--note", default="")
        args = parser.parse_args(argv)
        try:
            pair = mark_not_duplicate(*args.not_duplicate, by=args.by, note=args.note)
        except ValueError as exc:
            print(exc)
            return 2
        print(f"marked matters {pair[0]} and {pair[1]} as not a duplicate")
        return 0
    flag = "--flag" in argv
    argv = [a for a in argv if a != "--flag"]
    records = load_records()
    if argv:
        probe = {"matter_id": "", "name": " ".join(argv)}
        for hit in possible_duplicates(probe, records):
            print(f"{hit['matter_id']}\t{hit['name']}\t{hit['reason']}")
        return 0
    seen = set()
    marked = marked_not_duplicates()
    for i, a in enumerate(records):
        for b in records[i + 1:]:
            if _pair_key(a.get("matter_id"), b.get("matter_id")) in marked:
                continue
            reason = why_duplicate(a, b)
            if reason and (a["matter_id"], b["matter_id"]) not in seen:
                seen.add((a["matter_id"], b["matter_id"]))
                if flag:
                    flag_for_check(a, b, reason)
                    flag_for_check(b, a, reason)
                print(f"{a['matter_id']} {a['name']!r} ~ {b['matter_id']} {b['name']!r}: {reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
