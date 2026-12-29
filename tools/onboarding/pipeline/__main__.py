"Caseflow pipeline settings and catch-up from the command line."
from __future__ import annotations

import argparse
import json
import sys

from onboarding import pipeline
from onboarding.pipeline import given_facts


def board_matters() -> list[str]:
    "The matters on the Case flow board firm-wide: open, and not past the last step."
    from vergil import case_board

    return [str(item["matter_id"]) for item in case_board.board(case_board.ANYONE, limit=case_board.LIMIT)["items"]]


def catch_up_matters(matter_ids: list[str]) -> dict[str, int]:
    "Read each matter's picture once; count the matters read, failed, and the steps found done."
    read = failed = found = 0
    for mid in matter_ids:
        before = pipeline.outside_done(mid)
        try:
            pipeline.pipeline(mid, fresh=False)
        except Exception as exc:
            failed += 1
            print(f"matter {mid}: could not be read ({type(exc).__name__})", file=sys.stderr)
            continue
        read += 1
        found += len(pipeline.outside_done(mid) - before)
    return {"matters": read, "failed": failed, "found": found}


def resolve_step(token: str) -> str:
    "A step key, or its number in the registry (a number is a place in STEPS, never typed into data)."
    rows = pipeline.step_registry()
    for row in rows:
        if token == row["key"] or (token.isdigit() and int(token) == row["number"]):
            return row["key"]
    raise pipeline.PipelineError(f"unknown step: {token} (see `steps`)")


BEFORE_YOU_REPORT = (
    "ok means the step ran, not that what it made is right.",
    "Open the file it made (links above) and read it through.",
    "Find the owner's latest sent or finished one of the same kind and compare: layout, heading, facts, what is asked.",
)

NO_MODEL_KEY = (
    "Not run: this box has no model key (OPENROUTER_API_KEY), so any step that drafts with a model fails here. "
    "Run the same command on production (ssh caseforge-production, in /root/caseforge-automation/tools). "
    "--here runs it on this box anyway, for a step that needs no model."
)


def has_model_key() -> bool:
    import os

    return bool((os.environ.get("OPENROUTER_API_KEY") or "").strip())


def _run_command(args: argparse.Namespace) -> int:
    try:
        key = resolve_step(str(args.step))
        if args.check:
            ctx = pipeline.load_context(args.matter_id)
            print(json.dumps({"step": key, "matter_id": args.matter_id, "status": pipeline._module(key).status(ctx)}, indent=2, default=str))
            return 0
        if not getattr(args, "here", False) and not has_model_key():
            print(NO_MODEL_KEY, file=sys.stderr)
            return 2
        try:
            given = given_facts.from_args(key, args)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        with given_facts.using(given):
            out = pipeline.run_step(args.matter_id, key, args.by, variant=args.variant)
    except pipeline.PipelineError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    shown = {"step": key, "ok": out.get("ok"), "message": out.get("message"), "links": out.get("links")}
    if out.get("ok"):
        shown["before_you_report"] = list(BEFORE_YOU_REPORT)
    print(json.dumps(shown, indent=2, default=str))
    return 0 if out.get("ok") else 1


def event_rows(raw_events: list[dict], limit: int) -> list[dict]:
    "The newest ``limit`` Case flow events as status prints them. ``at`` is the event's UTC time: the log"
    return [
        {"at": e.get("created_utc") or e.get("at") or "", **{k: e.get(k) for k in ("step", "status", "by", "mode", "instance", "summary")}}
        for e in raw_events[: max(0, int(limit))]
    ]


def status_picture(matter_id: str, *, events: int = 10) -> dict:
    "What ``status`` prints, as data: the matter's mode, each step in shown order with its status, summary"
    view = pipeline.pipeline(str(matter_id))
    steps = [
        {
            "number": row.get("number"), "key": row.get("key"), "status": row.get("status"),
            "actor": row.get("actor") or "", "summary": str(row.get("summary") or "")[:240],
            "tries_used": row.get("auto_tries", 0) if row.get("auto_max") else 0, "tries_max": row.get("auto_max", 0),
        }
        for row in view.get("steps", [])
    ]
    log = event_rows(view.get("events") or [], events)
    return {
        "matter_id": view.get("matter_id"), "client_name": view.get("client_name"),
        "mode": view.get("effective_mode"), "matter_mode": view.get("matter_mode"),
        "auto_reason": view.get("auto_reason") or "", "waiting": (view.get("waiting") or {}).get("label") or "",
        "steps": steps, "events": log,
    }


def _status_command(args: argparse.Namespace) -> int:
    picture = status_picture(args.matter_id, events=args.events)
    if args.json:
        print(json.dumps(picture, indent=2, default=str))
        return 0
    own = f" (matter setting: {picture['matter_mode']})" if picture["matter_mode"] else ""
    waiting = f" | waiting: {picture['waiting']}" if picture["waiting"] else ""
    print(f"Matter {picture['matter_id']} {picture['client_name']}: {str(picture['mode']).upper()}{own}{waiting}")
    if picture["auto_reason"]:
        print(f"Auto: {picture['auto_reason']}")
    for row in picture["steps"]:
        tries = f" tries {row['tries_used']}/{row['tries_max']}" if row["tries_max"] else ""
        print(f"{row['number']:>2} {row['key']:<15} {str(row['status']):<11}{tries} {row['summary']}")
    print(f"Last {len(picture['events'])} events:")
    for e in picture["events"]:
        print(f"  {str(e['at'])[:19]} {str(e['step']):<14} {str(e['status']):<8} {str(e['by'] or ''):<10} {str(e['summary'] or '')[:100]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    mark = sub.add_parser("mark-auto-since", help="Record now as the time auto mode was switched on")
    mark.add_argument("--by", required=True)
    catch = sub.add_parser("catch-up", help="Record steps found done outside Case flow, for the board's matters")
    catch.add_argument("--matter", action="append", default=[], help="A matter id (repeatable); default: every matter on the board")
    off = sub.add_parser("board-remove", help="Take matters off the Case flow board (deletes nothing)")
    off.add_argument("--matter", action="append", required=True, help="A matter id (repeatable)")
    off.add_argument("--by", required=True)
    scan = sub.add_parser("sync-scan", help="Sync level, start step and folder findings for open matters (read only)")
    scan.add_argument("--matter", action="append", default=[], help="A matter id (repeatable); instead of --all")
    scan.add_argument("--json", action="store_true")
    scan.add_argument("--book", default="", help="One-off: every open matter recorded in this book, e.g. 'Clients - NMO-CAO'")
    scan.add_argument("--all", action="store_true", help="Every open matter (the daily timer)")
    scan.add_argument("--include-removed", dest="include_removed", action="store_true", help="With --book: also matters taken off the board (never used by the daily timer)")
    scan.add_argument("--batch", type=int, default=0, help="With --book: rest after this many matters")
    scan.add_argument("--pause", type=float, default=0, help="With --book: seconds to rest between batches")
    scan.add_argument("--by", default="", help="Your name, for --accept")
    scan.add_argument("--accept", action="append", default=[], help="A matter id (repeatable): its current saved state is right, clear its regressions")
    scan.add_argument("--save", action="store_true", help="Keep the newest result per matter for the board (needs CASEFORGE_OPS_DB)")
    blk = sub.add_parser("blockers", help="Catalogue of Auto's failures and of presses on Auto clients, grouped by step and reason (read only)")
    blk.add_argument("--days", type=int, default=30)
    blk.add_argument("--json", action="store_true")
    tsh = sub.add_parser("troubleshoot", help="Why a client is stuck, or what a CF- code means: cause and fix, from the table, nothing run (read only)")
    tsh.add_argument("--matter-id", default="")
    tsh.add_argument("--code", default="")
    tsh.add_argument("--json", action="store_true")
    sub.add_parser("casework-scans", help="Auto scan (at most hourly), new-client pass and legal aid scan, counts only")
    run = sub.add_parser("run", help="Check or run one step for one matter, as its button does (drafts only, nothing is sent)")
    run.add_argument("step", help="step key or its number in the registry (see `steps`)")
    run.add_argument("--matter-id", required=True)
    run.add_argument("--by", default="", help="who is pressing it (required unless --check)")
    run.add_argument("--check", action="store_true", help="print the step's own status for the matter; runs nothing")
    run.add_argument("--variant", default="")
    facts = run.add_argument_group("facts for a blocked step (client_papers, serve): the email is made from the house template")
    facts.add_argument("--paper", action="append", default=[], help="a court paper on this box (repeatable); the client gets only the order and notice")
    facts.add_argument("--order", action="append", default=[], help="an order the court MADE or the hearing is about: NMO, OO, PSO, CAO, SIO (repeatable)")
    facts.add_argument("--hearing-date", default="", help="YYYY-MM-DD")
    facts.add_argument("--hearing-time", default="", help="HH:MM")
    facts.add_argument("--court", default="")
    facts.add_argument("--case-ref", default="", help="the court case number, when the record has none")
    facts.add_argument("--mode", default="", help="'in person', 'video' or 'telephone'")
    facts.add_argument("--respondent-address", default="")
    facts.add_argument("--respondent-dob", default="", help="DD/MM/YYYY")
    facts.add_argument("--respondent-phone", default="")
    run.add_argument("--here", action="store_true", help="run on this box even though it has no model key")
    stat = sub.add_parser("status", help="One matter at a glance: mode, every step in shown order, tries used, recent events (runs nothing)")
    stat.add_argument("--matter-id", required=True)
    stat.add_argument("--json", action="store_true", help="Machine-readable output")
    stat.add_argument("--events", type=int, default=10, help="how many recent events to list (default 10)")
    steps = sub.add_parser("steps", help="Print the step registry")
    steps.add_argument("--json", action="store_true", help="Machine-readable output")
    args = parser.parse_args(argv)
    if args.command == "steps":
        rows = pipeline.step_registry()
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            for row in rows:
                tags = ", ".join(t for t, on in (("repeats", row["repeats"]), ("optional", row["optional"]), ("drafts", row["drafts"])) if on)
                print(f"{row['number']:>2} {row['key']:<15} {row['label']} ({row['actor']}; waits on {row['waits_on']}){f' [{tags}]' if tags else ''}")
        return 0
    if args.command == "run":
        return _run_command(args)
    if args.command == "status":
        return _status_command(args)
    if args.command == "blockers":
        from onboarding.pipeline import blockers

        rows = blockers.report(days=args.days)
        if args.json:
            print(json.dumps(rows, indent=2))
        for g in rows if not args.json else []:
            print(f"{g['matters']:>3} matter(s) {g['count']:>3}x  {g['step']:<14} {g['kind']:<15} {g['reason'][:110]}  (latest {g['latest'][:10]})")
        if not rows and not args.json:
            print(f"No blockers in the last {args.days} days.")
        return 0
    if args.command == "troubleshoot":
        from onboarding.pipeline import troubleshooter

        if bool(args.matter_id) == bool(args.code):
            parser.error("give exactly one of --matter-id or --code")
        rows = troubleshooter.explain(args.matter_id) if args.matter_id else [troubleshooter.explain_code(args.code)]
        rows = [r for r in rows if r]
        if args.json:
            print(json.dumps(rows, indent=2))
        for r in rows if not args.json else []:
            print(f"{r['code']}  {r.get('step', '')}\n  Cause: {r['cause']}\n  Fix:   {r['fix']}" + (f"\n  Step said: {r['note']}" if r.get("note") else ""))
        if not rows and not args.json:
            print("Nothing is stuck for that client." if args.matter_id else f"{args.code} is not a code Case flow has given out.")
        return 0 if rows or args.matter_id else 1
    if args.command == "casework-scans":
        from onboarding.pipeline import casework_scans

        summary = casework_scans.run()
        print(json.dumps(summary, indent=2, default=str))
        return 1 if any(key.endswith("_error") for key in summary) else 0
    if args.command == "sync-scan":
        from onboarding.pipeline import sync_scan

        if args.accept:
            try:
                print(f"accepted: {sync_scan.accept(args.accept, args.by)} matter(s)")
            except pipeline.PipelineError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            return 0
        if not (args.matter or args.book or args.all):
            print("give --all, --matter or --book", file=sys.stderr)
            return 2

        def progress(done: int, total: int, row: dict) -> None:
            print(f"[{done}/{total}] matter {row['matter_id']} level {row['level']}", file=sys.stderr, flush=True)

        if args.book:
            rows = sync_scan.scan_book(args.book, include_removed=args.include_removed, batch=args.batch, pause=args.pause, progress=progress)
        else:
            rows = sync_scan.scan_all(batch=args.batch, pause=args.pause, progress=progress) if args.all else sync_scan.scan_matters(args.matter)
        if args.matter and len(rows) < len(set(args.matter)):
            print(f"{len(set(args.matter)) - len(rows)} matter(s) skipped: closed, taken off the board, or unknown", file=sys.stderr)
        if args.save:
            written = sync_scan.save(rows)
            if written < len(rows):
                print(f"{len(rows) - written} result(s) not saved: the scan failed or a source could not be read", file=sys.stderr)
        else:
            sync_scan.annotate(rows)
        print(json.dumps(rows, indent=2) if args.json else sync_scan.render(rows))
        return 0
    if args.command == "board-remove":
        from vergil import case_board

        try:
            for mid in args.matter:
                out = case_board.remove(mid, args.by)
                print(f"matter {out['matter_id']}: {'taken off the board' if out['removed'] else 'already off the board'}")
        except pipeline.PipelineError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return 0
    if args.command == "catch-up":
        out = catch_up_matters(args.matter or board_matters())
        print(f"matters read: {out['matters']}, could not read: {out['failed']}, steps found done: {out['found']}")
        return 1 if out["failed"] else 0
    try:
        print(f"auto_since = {pipeline.mark_auto_since(args.by)}")
    except pipeline.PipelineError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
