#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Iterable

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db
from onboarding import client_removal as cr

UNDO_DAYS = cr.UNDO_DAYS
SECOND_APPLICANT = "second_applicant:"

OPS_MOVES: tuple[tuple[str, str], ...] = (
    ("pipeline_events", "Activity log"),
    ("matter_billing_items", "Billing rows"),
    ("matter_work_log", "Notes (work log)"),
    ("an_backups", "Notes (attendance-note backup)"),
    ("form_draft_backups", "Unsaved form drafts"),
    ("matter_markers", "Markers"),
    ("matter_flags", "Flags"),
    ("user_matter_flags", "Personal flags and stars"),
    ("matter_onedrive_roots", "Folder links"),
)
CLIENTDB_MOVES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("matter_hearings", "Hearings", ("hearing_id",)),
    ("client_todos", "Notes (to-dos)", ("todo_id",)),
    ("matter_folder_locations", "Folder links", ("matter_id",)),
)
CLIENTDB_MATCHED: tuple[tuple[str, str, str], ...] = (
    ("matter_references", "Court references", "reference_id"),
    ("matter_parties", "Parties", "matter_party_id"),
    ("matter_children", "Children", "child_id"),
)
FOLDER_TABLES = frozenset({"matter_onedrive_roots", "matter_folder_locations"})
FILL_PERSON = ("people", "person_id", ("email_primary", "phone_primary", "nino_canonical", "dob_iso"))
FILL_PARTY = ("matter_parties", "matter_party_id", ("address_text", "phone_primary", "email_primary", "dob_iso"))


class MergeError(ValueError):
    pass


def _clean(value: Any, limit: int = 500) -> str:
    return " ".join(str(value or "").split())[:limit]




def _ops_key_columns(conn: sqlite3.Connection, table: str) -> list[str] | None:
    cols = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    if not cols:
        return None
    keys = [str(c[1]) for c in sorted(cols, key=lambda c: c[5]) if c[5]]
    return keys or None


def _clientdb_tables(conn: Any) -> set[str]:
    import clientdb_sql

    wanted = [t for t, _label, _keys in CLIENTDB_MOVES] + [t for t, _label, _key in CLIENTDB_MATCHED]
    if clientdb_sql._using_sqlite():
        return {t for t in wanted if clientdb_sql._sqlite_table_exists(conn, t)}
    present = set()
    cur = conn.cursor()
    for table in wanted:
        cur.execute("SELECT 1 FROM information_schema.tables WHERE table_name = ? AND table_schema = current_schema()", (table,))
        if cur.fetchone():
            present.add(table)
    return present


def _columns(conn: Any, table: str) -> set[str]:
    import clientdb_sql

    if clientdb_sql._using_sqlite():
        return {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}
    cur = conn.cursor()
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = ? AND table_schema = current_schema()", (table,))
    return {str(r[0]) for r in cur.fetchall()}


def _norm_name(value: Any) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(value or "").casefold()).split())


def _norm_ref(value: Any) -> str:
    return re.sub(r"[^0-9A-Z]", "", str(value or "").upper())


def _dob_agrees(x: Any, y: Any) -> bool:
    x, y = str(x or "").strip()[:10], str(y or "").strip()[:10]
    return not (x and y and x != y)


def _person_name(row: dict[str, Any], whole: str) -> str:
    key = _norm_name(row.get(whole))
    if not key:
        key = _norm_name(" ".join(str(row.get(c) or "") for c in ("name_first", "name_middle", "name_last")))
    return key


def _same_reference(row: dict[str, Any], other: dict[str, Any]) -> bool:
    def norm(r: dict[str, Any]) -> str:
        return _norm_ref(r.get("ref_value_normalised") or r.get("ref_value"))

    return str(row.get("ref_type") or "") == str(other.get("ref_type") or "") and bool(norm(row)) and norm(row) == norm(other)


def _same_person(whole: str):
    def same(row: dict[str, Any], other: dict[str, Any]) -> bool:
        name = _person_name(row, whole)
        return bool(name) and name == _person_name(other, whole) and _dob_agrees(row.get("dob_iso"), other.get("dob_iso"))

    return same


_SAME = {"matter_references": _same_reference, "matter_parties": _same_person("display_name"), "matter_children": _same_person("child_name")}
_READ = {
    "matter_references": ("ref_type", "ref_value", "ref_value_normalised", "is_primary"),
    "matter_parties": ("display_name", "name_first", "name_middle", "name_last", "dob_iso", "role"),
    "matter_children": ("child_name", "name_first", "name_middle", "name_last", "dob_iso", "client_person_id", "respondent_party_id"),
}


def _is_applicant(row: dict[str, Any]) -> bool:
    return str(row.get("role") or "").strip().casefold() == "applicant"


def _is_primary(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true"}


def _parse_leave(leave: Iterable[str] | None) -> set[tuple[str, str]]:
    known = {t for t, _label, _key in CLIENTDB_MATCHED}
    out = set()
    for item in leave or ():
        table, _, rid = str(item).strip().partition(":")
        if table not in known or not rid.strip().isdigit():
            raise MergeError(f"--leave takes TABLE:ID with TABLE one of {', '.join(sorted(known))}.")
        out.add((table, rid.strip()))
    return out


def _parse_choices(choices: dict[str, Any] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in (choices or {}).items():
        key, value = str(key).strip(), str(value).strip().lower()
        if key.startswith(SECOND_APPLICANT):
            ok = key[len(SECOND_APPLICANT):].isdigit() and value in {"keep", "discard"}
        else:
            ok = bool(re.fullmatch(r"[a-z_]+\.[a-z_]+(#\d+)?", key)) and value in {"a", "b"}
        if not ok:
            raise MergeError("A choice is not one the merge offers.")
        out[key] = value
    return out


def _primary_person(cur: Any, matter_id: str) -> Any:
    try:
        cur.execute("SELECT primary_person_id FROM dbo.matters WHERE matter_id = ?", (int(matter_id),))
        row = cur.fetchone()
    except Exception:
        return None
    return row[0] if row else None


def _matched_plan(conn: Any, a: str, b: str, present: set[str], leave: set[tuple[str, str]]) -> list[dict[str, Any]]:
    cur = conn.cursor()
    plan: list[dict[str, Any]] = []
    party_after: dict[Any, Any] = {}
    moving_children: list[dict[str, Any]] = []
    for table, label, key in CLIENTDB_MATCHED:
        if table not in present:
            continue
        have = _columns(conn, table)
        if table == "matter_parties" and key not in have and "party_id" in have:
            key = "party_id"
        if key not in have:
            continue
        cols = [key] + [c for c in _READ[table] if c in have]
        rows = {}
        for mid in (a, b):
            cur.execute(f"SELECT {', '.join(cols)} FROM dbo.{table} WHERE matter_id = ? ORDER BY {key}", (int(mid),))
            rows[mid] = [dict(zip(cols, r)) for r in cur.fetchall()]
        b_primary = {str(r.get("ref_type")) for r in rows[b] if _is_primary(r.get("is_primary"))}
        part: dict[str, Any] = {"db": "clientdb", "table": table, "label": label, "move": [], "stay": [], "why": {}, "fixups": [], "pairs": [], "second_applicants": []}
        b_applicant = next((o for o in rows[b] if _is_applicant(o)), None)
        for row in rows[a]:
            rid, k = row[key], {key: row[key]}
            match = next((o for o in rows[b] if _SAME[table](row, o)), None)
            if table == "matter_references" and not str(row.get("ref_type") or "").startswith("court"):
                why = "not a court reference"
            elif (table, str(rid)) in leave:
                why = "left on A by request"
            elif match is not None:
                why = f"same as B row {match[key]}"
            else:
                why = ""
            if table == "matter_parties" and b_applicant is not None and _is_applicant(row) and (not why or why == "left on A by request"):
                part["second_applicants"].append({"party_id": rid, "b_party_id": b_applicant[key], "row": row, "b_row": b_applicant})
            if why:
                part["stay"].append(k)
                part["why"][str(rid)] = why
                if match is not None and why.startswith("same"):
                    part["pairs"].append((rid, match[key]))
            else:
                part["move"].append(k)
            if table == "matter_parties":
                party_after[rid] = rid if not why else (match[key] if match is not None and why.startswith("same") else None)
            elif table == "matter_children" and not why:
                moving_children.append(row)
            elif table == "matter_references" and not why and _is_primary(row.get("is_primary")) and str(row.get("ref_type")) in b_primary:
                off = False if isinstance(row["is_primary"], bool) else 0
                part["fixups"].append({"table": table, "key": k, "column": "is_primary", "old": row["is_primary"], "new": off})
        plan.append(part)
    children = next((p for p in plan if p["table"] == "matter_children"), None)
    if children is not None and moving_children:
        a_person, b_person = _primary_person(cur, a), _primary_person(cur, b)
        for row in moving_children:
            k = {"child_id": row["child_id"]}
            cp = row.get("client_person_id")
            if cp is not None and b_person is not None and cp == a_person and a_person != b_person:
                children["fixups"].append({"table": "matter_children", "key": k, "column": "client_person_id", "old": cp, "new": b_person})
            rp = row.get("respondent_party_id")
            if rp is not None and rp in party_after and party_after[rp] != rp:
                children["fixups"].append({"table": "matter_children", "key": k, "column": "respondent_party_id", "old": rp, "new": party_after[rp]})
    return plan


def _blank(value: Any) -> bool:
    return not str(value if value is not None else "").strip()


def _same_value(column: str, x: Any, y: Any) -> bool:
    if column == "dob_iso":
        return str(x).strip()[:10] == str(y).strip()[:10]
    return " ".join(str(x).split()).casefold() == " ".join(str(y).split()).casefold()


def _fill_plan(
    conn: Any, a: str, b: str, plan: list[dict[str, Any]], present: set[str], choices: dict[str, str] | None = None
) -> dict[str, Any] | None:
    cur = conn.cursor()
    chosen = choices or {}
    fills: list[dict[str, Any]] = []
    conflicts: list[str] = []
    items: list[dict[str, Any]] = []

    def pair(table: str, key_col: str, columns: tuple[str, ...], a_id: Any, b_id: Any) -> None:
        have = _columns(conn, table)
        if key_col not in have:
            return
        cols = [c for c in columns if c in have]
        if not cols:
            return
        extra = ["email_primary_key"] if table == "matter_parties" and "email_primary" in cols and "email_primary_key" in have else []
        rows = []
        for rid in (a_id, b_id):
            cur.execute(f"SELECT {', '.join(cols + extra)} FROM dbo.{table} WHERE {key_col} = ?", (rid,))
            row = cur.fetchone()
            rows.append(dict(zip(cols + extra, row)) if row else None)
        if rows[0] is None or rows[1] is None:
            return
        for col in cols:
            av, bv = rows[0][col], rows[1][col]
            if _blank(av):
                continue
            if _blank(bv):
                fills.append({"table": table, "key_col": key_col, "key": b_id, "column": col, "old": bv, "new": av})
                if table == "matter_parties" and col == "email_primary" and "email_primary_key" in have:
                    fills.append({"table": table, "key_col": key_col, "key": b_id, "column": "email_primary_key", "old": None, "new": str(av).strip().lower()})
            elif not _same_value(col, av, bv):
                conflicts.append(f"{table}.{col}")
                cid = f"{table}.{col}" if table == "people" else f"{table}.{col}#{b_id}"
                item = {"id": cid, "table": table, "column": col, "a": av, "b": bv, "choice": chosen.get(cid, "b")}
                if item["choice"] == "a":
                    overwrite = {"table": table, "key_col": key_col, "key": b_id, "column": col, "old": bv, "new": av, "overwrite": True}
                    fills.append(overwrite)
                    if col == "email_primary" and extra:
                        fills.append({**overwrite, "column": "email_primary_key", "old": rows[1].get("email_primary_key"), "new": str(av).strip().lower()})
                items.append(item)

    pa, pb = _primary_person(cur, a), _primary_person(cur, b)
    table, key_col, columns = FILL_PERSON
    if table in _all_tables(conn) and pa is not None and pb is not None and pa != pb:
        pair(table, key_col, columns, pa, pb)
    table, key_col, columns = FILL_PARTY
    parties = next((p for p in plan if p["table"] == table), None)
    if parties is not None:
        for a_id, b_id in parties.get("pairs") or ():
            pair(table, key_col if key_col in _columns(conn, table) else "party_id", columns, a_id, b_id)
    if not fills and not conflicts:
        return None
    return {
        "db": "clientdb", "table": "fills", "label": "Details filled in", "move": [], "stay": [],
        "fills": fills, "conflicts": sorted(set(conflicts)), "conflict_items": items,
    }


def _all_tables(conn: Any) -> set[str]:
    import clientdb_sql

    if clientdb_sql._using_sqlite():
        return {"people"} if clientdb_sql._sqlite_table_exists(conn, "people") else set()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'people' AND table_schema = current_schema()")
    return {"people"} if cur.fetchone() else set()


def _client(matter_id: str) -> dict[str, str]:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT matter_id, canonical_name, live_matter_folder FROM dbo.matters WHERE matter_id = ?", (int(matter_id),))
        row = cur.fetchone()
    if not row:
        return {}
    return {"matter_id": str(row[0]), "client_name": _clean(row[1]), "folder": str(row[2] or "").strip()}


def _ops_plan(a: str, b: str, *, move_folders: bool, db_path: str | Path | None) -> list[dict[str, Any]]:
    from billing import billing_store

    if billing_store.uses_clientdb(db_path):
        raise RuntimeError("Billing rows are in the client database (CASEFORGE_BILLING_STORE=postgres); merging two clients does not move them yet.")
    plan = []
    with ops_db.connect(db_path) as conn:
        for table, label in OPS_MOVES:
            keys = _ops_key_columns(conn, table)
            if keys is None or "matter_id" not in {str(c[1]) for c in conn.execute(f'PRAGMA table_info("{table}")')}:
                continue
            others = [k for k in keys if k != "matter_id"]
            select = ", ".join(f'"{k}"' for k in others) or "1"
            rows = [tuple(r) for r in conn.execute(f'SELECT {select} FROM "{table}" WHERE matter_id = ?', (a,)).fetchall()]
            move, stay = [], []
            for values in rows:
                key = dict(zip(others, values))
                if table in FOLDER_TABLES and not move_folders:
                    stay.append(key)
                    continue
                where = " AND ".join(["matter_id = ?"] + [f'"{k}" = ?' for k in others])
                taken = conn.execute(f'SELECT 1 FROM "{table}" WHERE {where}', (b, *key.values())).fetchone()
                if not taken and table == "matter_billing_items":
                    taken = conn.execute(
                        "SELECT 1 FROM matter_billing_items a JOIN matter_billing_items t "
                        "ON t.matter_id = ? AND t.work_id = a.work_id AND COALESCE(t.tbc_category, t.category) = COALESCE(a.tbc_category, a.category) "
                        "WHERE a.item_id = ? AND a.work_id IS NOT NULL AND a.work_id <> ''",
                        (b, key["item_id"]),
                    ).fetchone()
                (stay if taken else move).append(key)
            plan.append({"db": "ops", "table": table, "label": label, "move": move, "stay": stay})
    return plan


def _clientdb_plan(
    a: str, b: str, *, move_folders: bool, leave: set[tuple[str, str]] | None = None, choices: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    import clientdb_sql

    plan = []
    with clientdb_sql.get_connection() as conn:
        present = _clientdb_tables(conn)
        cur = conn.cursor()
        for table, label, keys in CLIENTDB_MOVES:
            if table not in present:
                continue
            others = [k for k in keys if k != "matter_id"]
            select = ", ".join(others) or "1"
            cur.execute(f"SELECT {select} FROM dbo.{table} WHERE matter_id = ?", (int(a),))
            rows = [tuple(r) for r in cur.fetchall()]
            move, stay = [], []
            b_has_one = False
            if not others:
                cur.execute(f"SELECT 1 FROM dbo.{table} WHERE matter_id = ?", (int(b),))
                b_has_one = cur.fetchone() is not None
            for values in rows:
                key = dict(zip(others, values))
                if (table in FOLDER_TABLES and not move_folders) or b_has_one:
                    stay.append(key)
                else:
                    move.append(key)
            plan.append({"db": "clientdb", "table": table, "label": label, "move": move, "stay": stay})
        plan += _matched_plan(conn, a, b, present, leave or set())
        filled = _fill_plan(conn, a, b, plan, present, choices)
        if filled:
            plan.append(filled)
    return plan



DATE_MILESTONES = "matter_milestones"
DATE_COLUMNS = ("at_utc", "source")
DATE_LEGAL_AID_SIGNED = ("signed_item_id", "signed_drive_id", "signed_name", "signed_url", "signed_utc")
DATE_MARKER_COLUMNS = ("item_id", "drive_id", "web_url", "date")


def _when(value: Any) -> dt.datetime | None:
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    try:
        moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)


def _earlier(x: Any, y: Any) -> bool:
    if _blank(x):
        return False
    if _blank(y):
        return True
    px, py = _when(x), _when(y)
    if px is not None and py is not None:
        return px < py
    return px is not None and py is None


def _table_exists(conn: Any, table: str) -> bool:
    import clientdb_sql

    if clientdb_sql._using_sqlite():
        return bool(clientdb_sql._sqlite_table_exists(conn, table))
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM information_schema.tables WHERE table_name = ? AND table_schema = current_schema()", (table,))
    return cur.fetchone() is not None


def _dates_plan(a: str, b: str, *, db_path: str | Path | None) -> dict[str, Any] | None:
    import clientdb_sql

    items: list[dict[str, Any]] = []
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        if _table_exists(conn, DATE_MILESTONES):
            cols = "milestone, at_utc, source, set_by, recorded_utc"
            cur.execute(f"SELECT {cols} FROM dbo.{DATE_MILESTONES} WHERE matter_id = ?", (str(a),))
            a_rows = {str(r[0]): r for r in cur.fetchall()}
            cur.execute(f"SELECT {cols} FROM dbo.{DATE_MILESTONES} WHERE matter_id = ?", (str(b),))
            b_rows = {str(r[0]): r for r in cur.fetchall()}
            links: dict[str, dict[str, str]] = {"a": {}, "b": {}}
            if "link" in _columns(conn, DATE_MILESTONES):
                for side, mid in (("a", a), ("b", b)):
                    cur.execute(f"SELECT milestone, link FROM dbo.{DATE_MILESTONES} WHERE matter_id = ?", (str(mid),))
                    links[side] = {str(r[0]): str(r[1] or "") for r in cur.fetchall()}
            for key, ar in sorted(a_rows.items()):
                if _blank(ar[1]):
                    continue
                where = {"matter_id": str(b), "milestone": key}
                br = b_rows.get(key)
                if br is None:
                    items.append({"store": "clientdb", "table": DATE_MILESTONES, "kind": "insert", "where": where,
                                  "row": {"at_utc": str(ar[1]), "source": str(ar[2] or ""), "set_by": str(ar[3] or ""), "recorded_utc": str(ar[4] or "")},
                                  "guard": {"at_utc": str(ar[1])}})
                elif str(br[2] or "") != "manual" and _earlier(ar[1], br[1]):
                    items.append({"store": "clientdb", "table": DATE_MILESTONES, "kind": "update", "where": where,
                                  "set": {"at_utc": str(ar[1]), "source": str(ar[2] or ""), **({"link": links["a"].get(key, "")} if links["a"] or links["b"] else {})},
                                  "was": {"at_utc": None if br[1] is None else str(br[1]), "source": None if br[2] is None else str(br[2]), **({"link": links["b"].get(key, "")} if links["a"] or links["b"] else {})}})
        have = _columns(conn, "matters")
        if {"referral_sent_at", "source_email_sent_at"} <= have:
            def joined(matter: str) -> tuple[Any, Any]:
                cur.execute("SELECT referral_sent_at, source_email_sent_at FROM dbo.matters WHERE matter_id = ?", (int(matter),))
                row = cur.fetchone()
                return (row[0], row[0] or row[1]) if row else (None, None)

            (_, a_joined), (b_ref, b_joined) = joined(a), joined(b)
            if _earlier(a_joined, b_joined):
                items.append({"store": "clientdb", "table": "matters", "kind": "update", "where": {"matter_id": int(b)},
                              "set": {"referral_sent_at": str(a_joined)}, "was": {"referral_sent_at": None if b_ref is None else str(b_ref)}})
    with ops_db.connect(db_path) as oconn:
        tables = {r[0] for r in oconn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        if "matter_markers" in tables:
            a_m = {r[0]: r for r in oconn.execute("SELECT marker, item_id, drive_id, web_url, date FROM matter_markers WHERE matter_id = ?", (a,)).fetchall()}
            b_m = {r[0]: r for r in oconn.execute("SELECT marker, item_id, drive_id, web_url, date FROM matter_markers WHERE matter_id = ?", (b,)).fetchall()}
            for key, ar in sorted(a_m.items()):
                br = b_m.get(key)
                if br is not None and _earlier(ar[4], br[4]):
                    items.append({"store": "ops", "table": "matter_markers", "kind": "update", "where": {"matter_id": b, "marker": key},
                                  "set": dict(zip(DATE_MARKER_COLUMNS, map(str, ar[1:]))), "was": dict(zip(DATE_MARKER_COLUMNS, map(str, br[1:])))})
        if "matter_legal_aid" in tables:
            cols = ", ".join(DATE_LEGAL_AID_SIGNED)
            ar = oconn.execute(f"SELECT {cols} FROM matter_legal_aid WHERE matter_id = ?", (a,)).fetchone()
            br = oconn.execute(f"SELECT {cols} FROM matter_legal_aid WHERE matter_id = ?", (b,)).fetchone()
            if ar is not None and not _blank(ar[-1]):
                if br is None:
                    names = [r[1] for r in oconn.execute("PRAGMA table_info(matter_legal_aid)").fetchall() if r[1] != "matter_id"]
                    full = oconn.execute(f"SELECT {', '.join(names)} FROM matter_legal_aid WHERE matter_id = ?", (a,)).fetchone()
                    items.append({"store": "ops", "table": "matter_legal_aid", "kind": "insert", "where": {"matter_id": b},
                                  "row": dict(zip(names, map(str, full))), "guard": {"signed_utc": str(ar[-1])}})
                elif _earlier(ar[-1], br[-1]):
                    items.append({"store": "ops", "table": "matter_legal_aid", "kind": "update", "where": {"matter_id": b},
                                  "set": dict(zip(DATE_LEGAL_AID_SIGNED, map(str, ar))), "was": dict(zip(DATE_LEGAL_AID_SIGNED, map(str, br)))})
    if not items:
        return None
    return {"db": "dates", "table": "stage_dates", "label": "Stage dates (the earlier kept)", "move": [], "stay": [], "items": items}


def _eq_clause(columns: Iterable[str], values: dict[str, Any], prefix: str) -> tuple[str, list[Any]]:
    parts, params = [], []
    for col in columns:
        if values[col] is None:
            parts.append(f"{prefix}{col} IS NULL")
        else:
            parts.append(f"{prefix}{col} = ?")
            params.append(values[col])
    return " AND ".join(parts), params


def _run_dates(items: list[dict[str, Any]], *, undo: bool, db_path: str | Path | None) -> int:
    import clientdb_sql

    changed = 0

    def run(cur: Any, item: dict[str, Any], prefix: str) -> int:
        table, where = f"{prefix}{item['table']}", item["where"]
        w_sql, w_params = _eq_clause(where, where, "")
        if item["kind"] == "insert":
            if undo:
                g_sql, g_params = _eq_clause(item["guard"], item["guard"], "")
                cur.execute(f"SELECT 1 FROM {table} WHERE {w_sql} AND {g_sql}", (*w_params, *g_params))
                if not cur.fetchone():
                    return 0
                cur.execute(f"DELETE FROM {table} WHERE {w_sql} AND {g_sql}", (*w_params, *g_params))
                return 1
            cur.execute(f"SELECT 1 FROM {table} WHERE {w_sql}", tuple(w_params))
            if cur.fetchone():
                return 0
            cols = list(where) + list(item["row"])
            cur.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})", (*where.values(), *item["row"].values()))
            return 1
        before, after = (item["set"], item["was"]) if undo else (item["was"], item["set"])
        h_sql, h_params = _eq_clause(before, before, "")
        cur.execute(f"SELECT 1 FROM {table} WHERE {w_sql} AND {h_sql}", (*w_params, *h_params))
        if not cur.fetchone():
            return 0
        sets = ", ".join(f"{c} = ?" for c in after)
        cur.execute(f"UPDATE {table} SET {sets} WHERE {w_sql} AND {h_sql}", (*after.values(), *w_params, *h_params))
        return 1

    ordered = list(reversed(items)) if undo else list(items)
    cdb = [i for i in ordered if i["store"] == "clientdb"]
    ops = [i for i in ordered if i["store"] == "ops"]
    if cdb:
        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            for item in cdb:
                changed += run(cur, item, "dbo.")
    if ops:
        with ops_db.connect(db_path) as conn:
            cur = conn.cursor()
            for item in ops:
                changed += run(cur, item, "")
    return changed


def _row_id(key: dict[str, Any], matter_id: str) -> str:
    return "/".join(str(v) for v in key.values()) or f"matter {matter_id}"


def _public_move(part: dict[str, Any], a: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "label": part["label"],
        "table": part["table"],
        "move": len(part["move"]),
        "stay": len(part["stay"]),
        "move_ids": [_row_id(k, a) for k in part["move"]],
        "stay_ids": [_row_id(k, a) for k in part["stay"]],
    }
    if part.get("fills") is not None:
        plain = [f for f in part["fills"] if not f.get("overwrite")]
        out["fill"] = len(plain)
        out["fill_columns"] = sorted({f"{f['table']}.{f['column']}" for f in plain})
        out["overwrite"] = len({f"{f['table']}.{f['column']}.{f['key']}" for f in part["fills"] if f.get("overwrite")})
        out["conflicts"] = list(part.get("conflicts") or [])
    if part.get("items") is not None:
        out["added"] = len(part["items"])
        out["added_tables"] = sorted({i["table"] for i in part["items"]})
    if part.get("why"):
        out["stay_why"] = dict(part["why"])
    if part.get("fixups"):
        out["links"] = [{"id": _row_id(f["key"], a), "column": f["column"], "from": f["old"], "to": f["new"]} for f in part["fixups"]]
    return out


def _choice_view(plan: list[dict[str, Any]], choices: dict[str, str]) -> dict[str, Any]:
    conflicts = [
        {"id": i["id"], "column": f"{i['table']}.{i['column']}", "a": _clean(i["a"]), "b": _clean(i["b"]), "choice": i["choice"]}
        for part in plan for i in part.get("conflict_items") or ()
    ]
    fills = [
        {"id": f"fill:{f['table']}.{f['column']}#{f['key']}", "column": f"{f['table']}.{f['column']}", "party": f["table"] == "matter_parties", "new": _clean(f["new"])}
        for part in plan for f in part.get("fills") or () if not f.get("overwrite") and f["column"] != "email_primary_key"
    ]
    seconds = []
    for part in plan:
        for s in part.get("second_applicants") or ():
            cid = f"{SECOND_APPLICANT}{s['party_id']}"
            row, b_row = s["row"], s["b_row"]
            seconds.append({
                "id": cid, "party_id": s["party_id"], "b_party_id": s["b_party_id"],
                "name": _clean(row.get("display_name")), "dob": _clean(row.get("dob_iso")),
                "b_name": _clean(b_row.get("display_name")), "b_dob": _clean(b_row.get("dob_iso")),
                "choice": choices.get(cid, "keep"),
            })
    return {"conflicts": conflicts, "fills": fills, "second_applicants": seconds}


def preview(
    from_matter: Any,
    into_matter: Any,
    *,
    db_path: str | Path | None = None,
    leave: Iterable[str] | None = None,
    choices: dict[str, Any] | None = None,
) -> dict[str, Any]:
    a, b = _clean(from_matter, 20), _clean(into_matter, 20)
    picked = _parse_choices(choices)
    left = _parse_leave(leave) | {
        ("matter_parties", k[len(SECOND_APPLICANT):]) for k, v in picked.items() if k.startswith(SECOND_APPLICANT) and v == "discard"
    }
    refusals: list[str] = []
    if not (a.isdigit() and b.isdigit()):
        raise MergeError("Both matter ids must be matter numbers.")
    if a == b:
        raise MergeError("A client cannot be merged into itself.")
    ca, cb = _client(a), _client(b)
    if not ca:
        refusals.append(f"Matter {a} does not exist.")
    if not cb:
        refusals.append(f"Matter {b} does not exist.")
    hidden = cr.hidden_ids(db_path)
    for mid in (a, b):
        if mid in hidden:
            refusals.append(f"Matter {mid} is already removed or merged.")
    if not ca or not cb:
        return {"from": ca or {"matter_id": a}, "into": cb or {"matter_id": b}, "refusals": refusals, "moves": [], "folder": {}}

    both_folders = bool(ca["folder"]) and bool(cb["folder"])
    move_folders = bool(ca["folder"]) and not cb["folder"]
    if both_folders:
        folder = {"action": "none", "note": "Both clients have a OneDrive folder. Folders are never merged here: a person must sort them out. The merged-away client's folder links stay on it."}
    elif move_folders:
        folder = {"action": "link", "note": "Only A has a folder. B's record will point at A's folder; the folder itself does not move."}
    else:
        folder = {"action": "none", "note": "A has no folder." if not ca["folder"] else ""}
    plan = _clientdb_plan(a, b, move_folders=move_folders, leave=left, choices=picked) + _ops_plan(a, b, move_folders=move_folders, db_path=db_path)
    dates = _dates_plan(a, b, db_path=db_path)
    if dates:
        plan.append(dates)
    moves = [_public_move(p, a) for p in plan if p["move"] or p["stay"] or p.get("fills") or p.get("conflicts") or p.get("items")]
    view = _choice_view(plan, picked)
    stale = set(picked) - {c["id"] for c in view["conflicts"]} - {x["id"] for x in view["second_applicants"]}
    if stale:
        raise MergeError("A choice is for something that is no longer in conflict. Preview again.")
    return {
        "_choices": view,
        "from": ca,
        "into": cb,
        "refusals": refusals,
        "moves": moves,
        "folder": {**folder, "from": ca["folder"], "into": cb["folder"]},
        "_plan": plan,
        "_move_folders": move_folders,
    }


def public(result: dict[str, Any], *, values: bool = False) -> dict[str, Any]:
    out = {k: v for k, v in result.items() if not k.startswith("_")}
    if values and result.get("_choices") is not None:
        out["choices"] = result["_choices"]
    return out




def _fixup(cur: Any, fix: dict[str, Any], matter_id: str, *, undo: bool) -> None:
    was, now = (fix["new"], fix["old"]) if undo else (fix["old"], fix["new"])
    col, (k, v) = fix["column"], next(iter(fix["key"].items()))
    test = f"{col} IS NULL" if was is None else f"{col} = ?"
    params = (now, int(matter_id), v) + (() if was is None else (was,))
    cur.execute(f"UPDATE dbo.{fix['table']} SET {col} = ? WHERE matter_id = ? AND {k} = ? AND {test}", params)


def _fill(cur: Any, fill: dict[str, Any]) -> None:
    col = fill["column"]
    if fill.get("overwrite"):
        test = f"{col} IS NULL" if fill["old"] is None else f"{col} = ?"
        params = (fill["new"], fill["key"]) + (() if fill["old"] is None else (fill["old"],))
        cur.execute(f"UPDATE dbo.{fill['table']} SET {col} = ? WHERE {fill['key_col']} = ? AND {test}", params)
        return
    cur.execute(
        f"UPDATE dbo.{fill['table']} SET {col} = ? WHERE {fill['key_col']} = ? AND ({col} IS NULL OR {col} = '')",
        (fill["new"], fill["key"]),
    )


def _unfill(cur: Any, fill: dict[str, Any]) -> None:
    col = fill["column"]
    cur.execute(f"UPDATE dbo.{fill['table']} SET {col} = ? WHERE {fill['key_col']} = ? AND {col} = ?", (fill["old"], fill["key"], fill["new"]))


def _move_clientdb(plan: list[dict[str, Any]], src: str, dst: str, *, undo: bool = False) -> None:
    import clientdb_sql

    fixups = [f for part in plan if part["db"] == "clientdb" for f in part.get("fixups") or ()]
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        fills = [f for part in plan if part["db"] == "clientdb" for f in part.get("fills") or ()]
        if undo:
            for fill in reversed(fills):
                _unfill(cur, fill)
            for fix in reversed(fixups):
                _fixup(cur, fix, src, undo=True)
        for part in plan:
            if part["db"] != "clientdb":
                continue
            for key in part["move"]:
                where = " AND ".join(["matter_id = ?"] + [f"{k} = ?" for k in key])
                cur.execute(f"UPDATE dbo.{part['table']} SET matter_id = ? WHERE {where}", (int(dst), int(src), *key.values()))
        if not undo:
            for fix in fixups:
                _fixup(cur, fix, dst, undo=False)
            for fill in fills:
                _fill(cur, fill)


def _move_ops(plan: list[dict[str, Any]], src: str, dst: str, db_path: str | Path | None) -> None:
    with ops_db.connect(db_path) as conn:
        for part in plan:
            if part["db"] != "ops":
                continue
            for key in part["move"]:
                where = " AND ".join(["matter_id = ?"] + [f'"{k}" = ?' for k in key])
                conn.execute(f'UPDATE "{part["table"]}" SET matter_id = ? WHERE {where}', (dst, src, *key.values()))


def _set_folder(matter_id: str, folder: str) -> None:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        conn.cursor().execute("UPDATE dbo.matters SET live_matter_folder = ? WHERE matter_id = ?", (folder, int(matter_id)))


def _key(value: Any) -> str:
    return _clean(value).casefold()


def merge(
    from_matter: Any,
    into_matter: Any,
    *,
    typed_from: str,
    typed_into: str,
    reason: str,
    by: str,
    db_path: str | Path | None = None,
    leave: Iterable[str] | None = None,
    choices: dict[str, Any] | None = None,
) -> dict[str, Any]:
    who, why = _clean(by, 60), _clean(reason, 500)
    if not who:
        raise MergeError("Type your name first.")
    if len(why) < 3:
        raise MergeError("Say why these clients are being merged.")
    import clientdb_sql

    with clientdb_sql.acting_as(f"client_merge {_clean(from_matter, 20)} into {_clean(into_matter, 20)} by {who}"):
        return _merge(from_matter, into_matter, typed_from=typed_from, typed_into=typed_into, why=why, who=who, db_path=db_path, leave=leave, choices=choices)


def _merge(
    from_matter: Any,
    into_matter: Any,
    *,
    typed_from: str,
    typed_into: str,
    why: str,
    who: str,
    db_path: str | Path | None,
    leave: Iterable[str] | None,
    choices: dict[str, Any] | None = None,
) -> dict[str, Any]:
    plan_all = preview(from_matter, into_matter, db_path=db_path, leave=leave, choices=choices)
    if plan_all["refusals"]:
        raise MergeError(" ".join(plan_all["refusals"]))
    a, b = plan_all["from"], plan_all["into"]
    if _key(typed_from) != _key(a["client_name"]) or _key(typed_into) != _key(b["client_name"]):
        raise MergeError("The names typed do not match both clients' names. Nothing was merged.")
    plan, move_folders = plan_all["_plan"], plan_all["_move_folders"]
    now = cr._iso(cr._utc_now())
    with ops_db.connect(db_path) as conn:
        try:
            cur = conn.execute(
                "INSERT INTO removed_clients (matter_id, client_name, reason, removed_by, removed_utc, folder_from, "
                "state, merged_into) VALUES (?, ?, ?, ?, ?, ?, 'merged', ?)",
                (a["matter_id"], a["client_name"], why, who, now, a["folder"], b["matter_id"]),
            )
        except sqlite3.IntegrityError as exc:
            raise MergeError("This client is already removed or merged.") from exc
        merge_id = cur.lastrowid

    try:
        _move_clientdb(plan, a["matter_id"], b["matter_id"])
        try:
            _move_ops(plan, a["matter_id"], b["matter_id"], db_path)
        except Exception:
            _move_clientdb(plan, b["matter_id"], a["matter_id"], undo=True)
            raise
        if move_folders:
            _set_folder(b["matter_id"], a["folder"])
        date_items = [i for part in plan if part["db"] == "dates" for i in part["items"]]
        if date_items:
            try:
                _run_dates(date_items, undo=False, db_path=db_path)
            except Exception:
                _run_dates(date_items, undo=True, db_path=db_path)
                _move_ops(plan, b["matter_id"], a["matter_id"], db_path)
                _move_clientdb(plan, b["matter_id"], a["matter_id"], undo=True)
                if move_folders:
                    _set_folder(b["matter_id"], "")
                raise
    except Exception as exc:
        with ops_db.connect(db_path) as conn:
            conn.execute("UPDATE removed_clients SET state = 'merge_failed', purge_note = ? WHERE removal_id = ?", (type(exc).__name__, merge_id))
        raise

    record = {"plan": plan, "folder_set_on_into": move_folders, "folder": plan_all["folder"]}
    with ops_db.connect(db_path) as conn:
        conn.execute("UPDATE removed_clients SET actions = ? WHERE removal_id = ?", (json.dumps(record, default=str), merge_id))
    cr._log(b["matter_id"], "info", f"{a['client_name']} (matter {a['matter_id']}) merged into this client by {who}: {why}", who, db_path)
    return {**public(plan_all), "merged": True, "merged_utc": now}


def undo(from_matter: Any, *, by: str, now: dt.datetime | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    a, who = _clean(from_matter, 20), _clean(by, 60)
    if not who:
        raise MergeError("Type your name first.")
    moment = now or cr._utc_now()
    with ops_db.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM removed_clients WHERE matter_id = ? AND state = 'merged'", (a,)).fetchone()
    if row is None:
        raise MergeError("This client is not merged into another.")
    merged = cr._parse(row["removed_utc"])
    if merged is None or moment - merged > dt.timedelta(days=UNDO_DAYS):
        raise MergeError(f"A merge can only be undone within {UNDO_DAYS} days; ask the owner.")
    record = json.loads(row["actions"] or "{}")
    plan, b = record.get("plan") or [], row["merged_into"]
    import clientdb_sql

    with clientdb_sql.acting_as(f"client_merge undo {a} from {b} by {who}"):
        date_items = [i for part in plan if part.get("db") == "dates" for i in part.get("items") or ()]
        if date_items:
            _run_dates(date_items, undo=True, db_path=db_path)
        _move_clientdb(plan, b, a, undo=True)
        _move_ops(plan, b, a, db_path)
        if record.get("folder_set_on_into"):
            _set_folder(b, "")
        with ops_db.connect(db_path) as conn:
            conn.execute(
                "UPDATE removed_clients SET state = 'unmerged', restored_by = ?, restored_utc = ? WHERE removal_id = ?",
                (who, cr._iso(moment), row["removal_id"]),
            )
    cr._log(b, "info", f"Merge of matter {a} into this client undone by {who}", who, db_path)
    return {"matter_id": a, "unmerged": True, "into": b}


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Merge a duplicate client into another (preview is read only).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    pv = sub.add_parser("preview", help="dry run: print what would move, change nothing")
    pv.add_argument("--from", dest="from_matter", required=True)
    pv.add_argument("--into", dest="into_matter", required=True)
    pv.add_argument("--leave", action="append", default=[], metavar="TABLE:ID", help="keep this court reference, party or child on A")
    mg = sub.add_parser("merge", help="merge A into B")
    mg.add_argument("--from", dest="from_matter", required=True)
    mg.add_argument("--into", dest="into_matter", required=True)
    mg.add_argument("--typed-from", required=True, help="A's name, typed to confirm")
    mg.add_argument("--typed-into", required=True, help="B's name, typed to confirm")
    mg.add_argument("--reason", required=True)
    mg.add_argument("--by", required=True)
    mg.add_argument("--leave", action="append", default=[], metavar="TABLE:ID", help="keep this court reference, party or child on A")
    un = sub.add_parser("undo", help="undo a merge within 30 days")
    un.add_argument("--from", dest="from_matter", required=True)
    un.add_argument("--by", required=True)
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.cmd == "preview":
            out = public(preview(args.from_matter, args.into_matter, leave=args.leave))
        elif args.cmd == "merge":
            out = merge(
                args.from_matter,
                args.into_matter,
                typed_from=args.typed_from,
                typed_into=args.typed_into,
                reason=args.reason,
                by=args.by,
                leave=args.leave,
            )
        else:
            out = undo(args.from_matter, by=args.by)
    except MergeError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
