from __future__ import annotations

import urllib.error
from typing import Any

import matter_orders
from onboarding.pipeline import LIVE_BASE, Context, result

SIMILAR_FIRST_NAME_SCORE = 80


def attendance_types(orders: "str | matter_orders.MatterOrders") -> list[str] | None:
    resolved = orders if isinstance(orders, matter_orders.MatterOrders) else matter_orders.resolve_orders(orders)
    return list(resolved.codes) or None


def map_for(ctx: Any) -> list[dict[str, Any]]:
    import folder_map

    return folder_map.entries_for(str(getattr(ctx, "created_utc", "") or ""))


def _expected(surname: str, order_text: str = "", entries: list[dict[str, Any]] | None = None) -> list[str]:
    import folder_map

    return folder_map.folder_names(surname, attendance_types(order_text), entries)


def _key(name: str) -> str:
    import graph_files

    return graph_files.standard_folder_key(name)


def existing_subfolders(ctx: Context) -> list[str] | None:
    import graph_files

    def read():
        try:
            listing = graph_files.list_children(ctx.folder_path, access_token=ctx.token())
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        return [str(i.get("name") or "") for i in listing.get("value", []) if "folder" in i]

    return ctx.cached("subfolders", read)


def _orders_of(ctx: Any) -> "matter_orders.MatterOrders":
    orders = getattr(ctx, "order_info", None)
    return orders if orders is not None else matter_orders.resolve_orders(getattr(ctx, "order_text", ""))


def _has_attendance_folder(have: list[str] | None) -> bool:
    return any("attendance" in str(n).lower() for n in (have or []))


def _order_types_for(have: list[str] | None, orders: "str | matter_orders.MatterOrders") -> list[str] | None:
    return [] if _has_attendance_folder(have) else attendance_types(orders)


def _has_court_orders_folder(have: list[str] | None, surname: str | list[str] = "") -> bool:
    import graph_files

    return any(graph_files.folder_kind(n, surname or None).kind == "court_orders" for n in (have or []))


def _expected_for(ctx: Context, have: list[str] | None) -> list[str]:
    import folder_map
    import graph_files

    orders = _order_types_for(have, _orders_of(ctx))
    mine = [ctx.surname, *graph_files.near_surnames(ctx.surname, have or [])]
    names: list[str] = []
    for entry in map_for(ctx):
        if entry["per_order"] and _has_court_orders_folder(have, mine) and graph_files.standard_folder_key(entry["name"]) == graph_files.standard_folder_key("Court-Orders"):
            continue
        names += folder_map.folder_names(ctx.surname, orders, [entry])
    return names


def missing_subfolders(ctx: Context) -> list[str] | None:
    have = existing_subfolders(ctx)
    if have is None:
        return None
    import graph_files

    present = {_key(n) for n in have}
    mine = [ctx.surname, *graph_files.near_surnames(ctx.surname, have)]
    return [n for n in _expected_for(ctx, have) if _key(n) not in present and not graph_files.same_kind_folder(n, have, mine)]


def spelling_notice(ctx: Context) -> str:
    import graph_files

    have = existing_subfolders(ctx) or []
    near = graph_files.near_surnames(ctx.surname, have)
    if not near:
        return ""
    return f"Notice: folders here end in {', '.join(near)} but the record says {ctx.surname.upper()}. They were treated as this client's own and no second set was made. Check which spelling is right."


def similar_folders(ctx: Context) -> list[str]:
    import ops_db

    def first(name: str) -> str:
        return (name.split() or [""])[0].lower()

    try:
        from rapidfuzz import fuzz
    except Exception:
        fuzz = None
    out = []
    own = ctx.folder_path.lower()
    for row in ops_db.search_onedrive_items(ctx.surname.title(), folders_only=True, limit=200):
        path = ops_db.normalise_graph_path(str(row.get("path") or ""))
        rest = path[len(LIVE_BASE) + 1 :].split("/") if path.startswith(LIVE_BASE + "/") else []
        if len(rest) != 2 or path.lower() == own:
            continue
        name = rest[1]
        if ctx.surname.lower() not in name.lower().split() and ctx.surname.lower() not in name.lower():
            continue
        score = fuzz.ratio(first(name), first(ctx.client_name)) if fuzz else (100 if first(name) == first(ctx.client_name) else 0)
        if score >= SIMILAR_FIRST_NAME_SCORE:
            out.append(f"{name} (in {rest[0]})")
    return out[:5]


def name_only_twins(ctx: Context) -> list[str]:
    try:
        import clientdb_sql
        from monitoring.same_name_matters import _name_key, referral_day
        from onboarding import client_removal
        from onboarding.pipeline.board_sink import REPEAT_REFERRAL_DAYS
        import datetime as dt

        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT m.matter_id, m.canonical_name, m.referral_sent_at, m.source_email_sent_at, m.created_utc, p.dob_iso, p.email_primary "
                "FROM matters m LEFT JOIN people p ON p.person_id = m.primary_person_id"
            )
            rows = list(cur.fetchall())
        hidden = client_removal.hidden_ids()
    except Exception:
        return []
    mine = next((r for r in rows if str(r[0]) == str(ctx.matter_id)), None)
    if mine is None or str(mine[5] or "").strip() or str(mine[6] or "").strip():
        return []
    own_day = referral_day(mine[2], mine[3], mine[4])
    if not own_day:
        return []
    own, name = dt.date.fromisoformat(own_day), _name_key(mine[1])
    twins = []
    for r in rows:
        day = referral_day(r[2], r[3], r[4])
        if str(r[0]) == str(ctx.matter_id) or str(r[0]) in hidden or not day or _name_key(r[1]) != name:
            continue
        if abs((dt.date.fromisoformat(day) - own).days) < REPEAT_REFERRAL_DAYS:
            twins.append(str(r[0]))
    return sorted(twins)


def _name_only_refusal(twins: list[str]) -> str:
    return ("Not created: the record rests on the name alone (no date of birth or email) and matter "
            + ", ".join(twins) + " has the same name, referred within 14 days. It may be the same client: a person decides.")


def status(ctx: Context) -> dict[str, Any]:
    if not ctx.folder_path:
        return result("blocked", "This matter has no folder path recorded.", can_run=False)
    missing = missing_subfolders(ctx)
    if missing is None and (same := name_only_twins(ctx)):
        return result("blocked", _name_only_refusal(same), [f"Folder: {ctx.book} / {ctx.folder_name}"], can_run=False)
    twins = similar_folders(ctx)
    detail = [f"Folder: {ctx.book} / {ctx.folder_name}"]
    notice = spelling_notice(ctx)
    if notice:
        detail.append(notice)
    if twins:
        detail.append("Similar folder(s) elsewhere: " + "; ".join(twins))
    if missing is None:
        if twins:
            return result("attention", "No folder yet, and a similar one exists elsewhere. Check before creating.", detail, can_run=True, run_label="Generate folders anyway")
        return result("todo", "There is no folder for this client yet.", detail, can_run=True, run_label="Generate folders")
    total = len(_expected_for(ctx, existing_subfolders(ctx)))
    if not missing:
        return result("done", f"All {total} standard subfolders are in place.", detail, can_run=False)
    have = total - len(missing)
    label = "The folder is empty of structure." if have == 0 else f"{have} of {total} standard subfolders are in place."
    detail.append("Missing: " + ", ".join(missing))
    return result("todo", label, detail, can_run=True, run_label="Generate missing folders")


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    import graph_files

    before = missing_subfolders(ctx)
    if before == []:
        return {"ok": True, "summary": "Nothing to do: every standard subfolder is already there."}
    if before is None and (same := name_only_twins(ctx)):
        return {"ok": False, "summary": _name_only_refusal(same)}
    if before is None and similar_folders(ctx):
        return {"ok": False, "summary": "Not created: a similar folder for this client exists elsewhere. Check it, then create by hand."}
    from onboarding.pipeline.folder_guard import before_write

    before_write()
    out = graph_files.create_client_folder(
        ctx.parent_path, ctx.folder_name, ctx.surname, order_types=_order_types_for(existing_subfolders(ctx), _orders_of(ctx)), use_existing=before is not None,
        folder_map=map_for(ctx),
    )
    made = sum(1 for s in out.get("subfolders", []) if not s.get("note"))
    errors = len(out.get("errors", []))
    what = "Created the folder and " if before is None else "Added "
    line = f"{what}{made} subfolder(s); existing folders and files were left alone."
    papers = put_standing_papers(ctx)
    if papers:
        line += " " + papers
    notice = spelling_notice(ctx)
    if notice:
        line += " " + notice
    return {"ok": errors == 0, "summary": line if not errors else f"{line} {errors} could not be created."}


def put_standing_papers(ctx: Context) -> str:
    from onboarding.pipeline import standing_papers
    from onboarding.pipeline.folder_guard import FolderStop

    try:
        done = standing_papers.put_in_lexcel(ctx)
    except FolderStop as exc:
        return f"The Terms of Business and Privacy Notice were not added: {exc}"
    except Exception as exc:
        return f"The Terms of Business and Privacy Notice could not be added ({type(exc).__name__})."
    if done["errors"]:
        return "The Terms of Business and Privacy Notice could not all be added: " + "; ".join(done["errors"])
    return f"Terms of Business and Privacy Notice: {len(done['created'])} added to the Lexcel folder, {len(done['present'])} already there."

