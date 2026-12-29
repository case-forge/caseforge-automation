from __future__ import annotations

import argparse
import json

from agwu import children, mover, resolve_client, resolve_folder


def _rename_client(args, parser) -> int:
    from pathlib import Path

    from agwu import renamer

    rows = renamer.read_list(Path(args.list).read_text(encoding="utf-8")) if args.list else [(args.matter_id, args.new_name)]
    if not rows or not all(m and n for m, n in rows):
        parser.error("give a matter id and the new name, or --list FILE of 'matter_id|New Name' lines")
    plans = [renamer.plan_rename(m, n) for m, n in rows]
    for plan in plans:
        print(json.dumps(plan, indent=2))
    if not all(p["ok"] for p in plans):
        print("refused: at least one rename is not allowed, so none was made.")
        return 2
    if not args.apply:
        print(f"dry run: nothing renamed ({len(plans)}). Add --apply --by NAME to make them.")
        return 0
    for plan in plans:
        try:
            result = renamer.apply_rename(plan, args.by)
        except ValueError as exc:
            print(f"refused: {exc}")
            return 2
        print(json.dumps({"matter_id": plan["matter_id"], **result}, indent=2))
        if not result["renamed"]:
            return 2
    return 0


def _folder_ids(matter_id) -> dict:
    try:
        found = mover.where(matter_id=str(matter_id or ""))
    except Exception:
        return {}
    if not found.get("found"):
        return {}
    return {"folder": found["path"], "folder_item_id": found["item_id"], "drive_id": found["drive_id"]}


def _correct(args, parser) -> int:
    from agwu import correct

    try:
        if args.what == "party":
            plan = correct.plan_party(args.matter_id, args.party_id, correct.parse_assignments(args.set))
        elif args.what == "field":
            plan = correct.plan_field(args.matter_id, args.field, args.value)
        elif args.what == "folder":
            plan = correct.plan_folder(args.matter_id, args.path)
        else:
            plan = correct.plan_flag(args.matter_id, args.flag, not args.clear)
        print(json.dumps({k: v for k, v in plan.items() if k not in ("fields", "value", "old", "new")}, indent=2, default=str))
        if not args.apply:
            print("dry run: nothing changed. Add --apply --by NAME" + ("" if args.what == "flag" else " --note WHY") + " to make it.")
            return 0
        if args.what == "party":
            done = correct.apply_party(plan, args.by, args.note)
        elif args.what == "field":
            done = correct.apply_field(plan, args.by, args.note)
        elif args.what == "folder":
            done = correct.apply_folder(plan, args.by, args.note)
        else:
            done = correct.apply_flag(plan, args.by)
    except (correct.CorrectionError, ValueError) as exc:
        print(f"refused: {exc}")
        return 2
    print(json.dumps({"applied": True, "result": done}, indent=2, default=str))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agwu")
    sub = parser.add_subparsers(dest="command", required=True)
    client = sub.add_parser("client", help="resolve a client name to a matter (read only)")
    client.add_argument("query")
    where = sub.add_parser("where", help="where a matter's folder, an item or a path sits in the OneDrive index (read only)")
    where.add_argument("--matter", default="")
    where.add_argument("--item", default="")
    where.add_argument("--path", default="")
    ls = sub.add_parser("ls", help="list a matter's folder (or any indexed path): name, modified, size, ids; index unless --live (read only)")
    ls.add_argument("--matter", default="")
    ls.add_argument("--path", default="")
    ls.add_argument("--depth", type=int, default=1)
    ls.add_argument("--since", default="", help="ISO date or time; older items are left out")
    ls.add_argument("--live", action="store_true", help="ask Graph, not the index (adds who last modified each item)")
    state = sub.add_parser("state", help="a client's snapshot, stuck attendance notes and last Case flow events (read only)")
    state.add_argument("query", nargs="?", default="")
    state.add_argument("--matter-id", default="")
    stuck = sub.add_parser("stuck", help="queued attendance notes that gave up, by reason and matter (read only)")
    stuck.add_argument("--matter-id", default="")
    schema = sub.add_parser("schema", help="the ops database's tables, or one table's columns (read only)")
    schema.add_argument("table", nargs="?", default="")
    portal_p = sub.add_parser("portal", help="is this matter a portal case: yes, no or unknown (a court not known is never read as no); read only")
    portal_p.add_argument("matter_ids", nargs="+")
    hear = sub.add_parser("hearings", help="a matter's hearings as the calendar holds them: date, court, review state, source email, counsel and chambers (read only)")
    hear.add_argument("matter_ids", nargs="+")
    tocheck = sub.add_parser("to-check", help="the To check list in counts: open and cleared, by type and by who (read only; run it on production)")
    tocheck.add_argument("--verify", action="store_true", help="re-run each flag's own rule: which would clear now, and which resolved flags are still wrong")
    tocheck.add_argument("--ids", action="store_true", help="add the matter ids of flags only a person can clear (no names)")
    tocheck.add_argument("--list", action="store_true", help="list the flags one per row: matter id, type, status, who and when")
    tocheck.add_argument("--status", default="open", choices=("open", "cleared", "all"), help="with --list: which flags (default open)")
    tocheck.add_argument("--field", default="", help="with --list: only this flag type, e.g. respondent_address")
    tocheck.add_argument("--values", action="store_true", help="with --list: add the value each flag was raised on (a name or address)")
    empty = sub.add_parser("empty", help="which fields of a matter's record are empty: client, parties, children (read only; names fields, never values)")
    empty.add_argument("matter_ids", nargs="*")
    empty.add_argument("--open-flag", default="", help="also take the matters that have an open To check flag of this type (production only)")
    who = sub.add_parser("who-wrote", help="which program and caller wrote a path or item id, between two times (read only)")
    who.add_argument("--path", default="")
    who.add_argument("--item", default="")
    who.add_argument("--since", default="", help="ISO time, e.g. 2026-11-09T07:55:00Z")
    who.add_argument("--until", default="")
    move = sub.add_parser("move", help="move or rename one item inside one client's folder; a dry run unless --apply")
    move.add_argument("source")
    move.add_argument("target")
    move.add_argument("--apply", action="store_true")
    move.add_argument("--by", default="")
    rename = sub.add_parser("rename-client", help="rename a client's folder, files and record together; a dry run unless --apply")
    rename.add_argument("matter_id", nargs="?", default="")
    rename.add_argument("new_name", nargs="?", default="")
    rename.add_argument("--list", default="", help="a file of 'matter_id|New Name' lines, for a bulk rename")
    rename.add_argument("--apply", action="store_true")
    rename.add_argument("--by", default="")
    correct_p = sub.add_parser("correct", help="an audited correction to a party, a client/matter field or a flag; a dry run unless --apply")
    what = correct_p.add_subparsers(dest="what", required=True)
    cp = what.add_parser("party", help="change fields of one matter party (address, name, DOB, contact)")
    cp.add_argument("matter_id")
    cp.add_argument("party_id")
    cp.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE")
    cf = what.add_parser("field", help="change one client or matter field the CRM lets a person edit")
    cf.add_argument("matter_id")
    cf.add_argument("field")
    cf.add_argument("value")
    cd = what.add_parser("folder", help="point a matter's record at its real folder (the record only; no file or folder is touched)")
    cd.add_argument("matter_id")
    cd.add_argument("path", help="the folder's path from Company_Data/, as the index lists it")
    cg = what.add_parser("flag", help="set or clear one flag on a matter")
    cg.add_argument("matter_id")
    cg.add_argument("flag")
    cg.add_argument("--clear", action="store_true", help="clear it (default: set it)")
    for sp in (cp, cf, cd, cg):
        sp.add_argument("--apply", action="store_true")
        sp.add_argument("--by", default="")
        sp.add_argument("--note", default="", help="why (written to the edit history)")
    args = parser.parse_args(argv)
    if args.command == "correct":
        return _correct(args, parser)
    if args.command == "rename-client":
        return _rename_client(args, parser)
    if args.command in ("state", "stuck", "schema"):
        from agwu import matter_state

        try:
            if args.command == "state":
                if not (args.query or args.matter_id):
                    parser.error("give a client name or --matter-id N")
                out = matter_state.state(args.query, args.matter_id)
            elif args.command == "stuck":
                out = matter_state.stuck(args.matter_id)
            else:
                out = matter_state.schema(args.table)
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(out, indent=2, default=str))
        return 0
    if args.command == "portal":
        from agwu import portal

        print(json.dumps(portal.check(args.matter_ids), indent=2, default=str))
        return 0
    if args.command == "hearings":
        from agwu import hearings

        try:
            print(json.dumps(hearings.report(args.matter_ids), indent=2, default=str))
        except ValueError as exc:
            parser.error(str(exc))
        return 0
    if args.command == "to-check":
        from agwu import to_check

        if args.list:
            print(json.dumps(to_check.flag_rows(status=args.status, field=args.field, values=args.values), indent=2, default=str))
        else:
            print(json.dumps(to_check.report(verify=args.verify, ids=args.ids), indent=2, default=str))
        return 0
    if args.command == "empty":
        from agwu import empty_fields

        if not args.matter_ids and not args.open_flag:
            parser.error("give matter ids, or --open-flag FIELD")
        print(json.dumps(empty_fields.report(args.matter_ids, args.open_flag), indent=2, default=str))
        return 0
    if args.command == "client":
        res = resolve_client(args.query, caller="agwu.cli")
        from agwu import portal

        portal_by = portal.check([str(c.row.get("matter_id") or "") for c in res.matches])
        rows = [{"matter_id": c.row.get("matter_id"), "client_name": c.row.get("client_name"), "sources": c.match_sources, **_folder_ids(c.row.get("matter_id")), "portal": portal_by.get(str(c.row.get("matter_id") or ""), {}).get("portal", "unknown")} for c in res.matches]
        print(json.dumps({"status": res.status, "matches": rows}, indent=2, default=str))
    elif args.command == "ls":
        if not (args.matter or args.path):
            parser.error("give --matter N or --path PATH")
        folder = args.path
        if args.matter:
            found = mover.where(matter_id=args.matter)
            if not found.get("found"):
                print(json.dumps({"found": False, "matter_id": args.matter}))
                return 2
            folder = found["path"]
        print(json.dumps(children.listing(folder, depth=max(1, args.depth), since=args.since, live=args.live), indent=2, default=str))
    elif args.command == "who-wrote":
        import graph_write_audit

        try:
            print(json.dumps(graph_write_audit.who_wrote(path=args.path, item_id=args.item, since=args.since, until=args.until), indent=2, default=str))
        except ValueError as exc:
            parser.error(str(exc))
    elif args.command == "where":
        try:
            out = mover.where(matter_id=args.matter, item_id=args.item, path=args.path)
        except ValueError as exc:
            parser.error(str(exc))
        if args.matter:
            cached = resolve_folder(args.matter, caller="agwu.cli")
            out["resolver"] = {"status": cached.status, "path": cached.matter_folder_path, "attendance_folder_id": cached.attendance_folder_id}
        print(json.dumps(out, indent=2, default=str))
    else:
        plan = mover.plan_move(args.source, args.target)
        print(json.dumps(plan, indent=2))
        if not plan["ok"]:
            return 2
        if not args.apply:
            print("dry run: nothing moved. Add --apply --by NAME to make it.")
            return 0
        try:
            print(json.dumps(mover.apply_move(args.source, args.target, args.by), indent=2))
        except ValueError as exc:
            print(f"refused: {exc}")
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
