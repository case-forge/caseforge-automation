from __future__ import annotations

from typing import Any


class CorrectionError(ValueError):
    pass


def _need_who_and_why(by: str, note: str) -> None:
    if not str(by or "").strip() or not str(note or "").strip():
        raise CorrectionError("--apply needs --by (who) and --note (why): both are written to the edit history.")


def parse_assignments(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        key = key.strip()
        if not sep or not key:
            raise CorrectionError(f"{pair!r} is not field=value")
        if key in out:
            raise CorrectionError(f"{key!r} is given twice")
        out[key] = value.strip()
    if not out:
        raise CorrectionError("give at least one --set field=value")
    return out


def plan_party(matter_id: str, party_id: str, fields: dict[str, str]) -> dict[str, Any]:
    import clientdb_sql

    unknown = sorted(set(fields) - clientdb_sql.PARTY_EDITABLE_FIELDS)
    if unknown:
        raise CorrectionError(f"not editable party field(s) {unknown}; editable: {sorted(clientdb_sql.PARTY_EDITABLE_FIELDS)}")
    current = next((p for p in clientdb_sql.list_parties(matter_id) if str(p.get("party_id")) == str(party_id)), None)
    if current is None:
        raise CorrectionError(f"party {party_id!r} is not a party of matter {matter_id!r}")
    changes = {k: {"from": current.get(k), "to": v} for k, v in fields.items()}
    written = clientdb_sql._party_row_for_write(fields, current)
    for column, value in written.items():
        if column not in changes and value != current.get(column) and not (value is None and not current.get(column)):
            changes[column] = {"from": current.get(column), "to": value, "derived": True}
    return {
        "kind": "party", "matter_id": str(matter_id), "party_id": str(party_id),
        "party": current.get("display_name"),
        "changes": changes,
        "fields": fields,
    }


def apply_party(plan: dict[str, Any], by: str, note: str) -> dict[str, Any]:
    _need_who_and_why(by, note)
    from vergil import client_edits

    return client_edits.update_party(
        matter_id=plan["matter_id"], party_id=plan["party_id"], fields=plan["fields"], note=note, edited_by=by,
    )


def plan_field(matter_id: str, field_name: str, value: str) -> dict[str, Any]:
    import clientdb_sql

    if field_name not in clientdb_sql.EDITABLE_FIELDS:
        raise CorrectionError(f"{field_name!r} is not an editable field; editable: {sorted(clientdb_sql.EDITABLE_FIELDS)}")
    return {
        "kind": "field", "matter_id": str(matter_id), "field": field_name,
        "changes": {field_name: {"from": clientdb_sql.get_editable_field(matter_id, field_name), "to": value}},
        "value": value,
    }


def apply_field(plan: dict[str, Any], by: str, note: str) -> dict[str, Any]:
    _need_who_and_why(by, note)
    from vergil import client_edits

    return client_edits.record_edit(
        matter_id=plan["matter_id"], field_name=plan["field"], new_value=plan["value"], note=note, edited_by=by,
    )


def plan_flag(matter_id: str, flag_name: str, is_set: bool) -> dict[str, Any]:
    from vergil import client_edits

    if flag_name not in client_edits.FLAG_LABELS:
        raise CorrectionError(f"unknown flag {flag_name!r}; expected one of {sorted(client_edits.FLAG_LABELS)}")
    return {"kind": "flag", "matter_id": str(matter_id), "flag": flag_name, "set": bool(is_set)}


def apply_flag(plan: dict[str, Any], by: str) -> dict[str, Any]:
    if not str(by or "").strip():
        raise CorrectionError("--apply needs --by (who): it is written to the edit history.")
    from vergil import client_edits

    return client_edits.set_flag(matter_id=plan["matter_id"], flag_name=plan["flag"], is_set=plan["set"], set_by=by)


def _norm(path: str) -> str:
    return "/".join(part for part in str(path or "").replace("\\", "/").split("/") if part)


def plan_folder(matter_id: str, new_path: str) -> dict[str, Any]:
    import clientdb_sql
    import ops_db
    from agwu import mover

    new = _norm(new_path)
    if not new:
        raise CorrectionError("give the folder path")
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT live_matter_folder FROM dbo.matters WHERE matter_id = ?", (str(matter_id),))
        row = cur.fetchone()
        if row is None:
            raise CorrectionError(f"matter {matter_id!r} not found")
        old = _norm(row[0])
        cur.execute("SELECT matter_id FROM dbo.matters WHERE matter_id <> ? AND live_matter_folder = ?", (str(matter_id), new))
        taken = [str(r[0]) for r in cur.fetchall()]
    with ops_db.connect() as conn:
        found = conn.execute(
            "SELECT 1 FROM onedrive_items WHERE path = ? COLLATE NOCASE AND item_type = 'folder' AND deleted_at_utc IS NULL LIMIT 1", (new,)
        ).fetchone()
        owner = mover.matter_root_of(conn, new)
    if not found:
        raise CorrectionError("that path is not a live folder in the OneDrive index (refresh the index, or check the path)")
    others = sorted({m for m in [*taken, owner] if m and m != str(matter_id)})
    if others:
        raise CorrectionError(f"that folder already belongs to matter(s) {others}: never point a record at another client's folder")
    return {"kind": "folder", "matter_id": str(matter_id), "changes": {"live_matter_folder": {"from": old, "to": new}}, "old": old, "new": new}


def apply_folder(plan: dict[str, Any], by: str, note: str) -> dict[str, Any]:
    _need_who_and_why(by, note)
    from vergil import client_edits

    done = client_edits.record_folder_move(
        matter_id=plan["matter_id"], old_path=plan["old"], new_path=plan["new"], edited_by=by, note=note,
    )
    if not done.get("applied") and done.get("reason") != "unchanged":
        raise CorrectionError(f"not changed: {done.get('reason')}")
    import clientdb_sql

    clientdb_sql.seed_matter_folder_location(plan["matter_id"])
    return {**done, "ops_pointer_reseeded": True}
