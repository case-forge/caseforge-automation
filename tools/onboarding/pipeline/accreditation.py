from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from onboarding.pipeline import PipelineError, events, letter_options, run_step

ACCREDITATION_MODE = "lexcel"
LEXCEL_MODE = ACCREDITATION_MODE
OPENING, MID, CLOSING = "opening", "mid", "closing"
LETTERS: tuple[dict[str, str], ...] = (
    {"kind": OPENING, "step": "ccl", "label": "Opening client care letter", "button": "Make the opening client care letter"},
    {"kind": MID, "step": "mid_letter", "label": "Court outcome letter", "button": "Make the court outcome letter"},
    {"kind": CLOSING, "step": "closing_letter", "label": "Closing letter", "button": "Make the closing letter"},
)
_NOT_MADE_PREFIX = "already there"
_EMAIL_SUFFIX = "/email"
_OFFERS: tuple[tuple[str, str, str, str], ...] = (
    (OPENING, "days old", "force", "Make it anyway: skip the 7-day referral check"),
    (OPENING, "client email address not confirmed", "address_checked", "Make it: I have checked the client's email address"),
    (MID, "Fix before sending", "email", "I have fixed the letter: draft the email"),
    (MID, "flagged by lint", "email", "I have fixed the letter: draft the email"),
)


def _letter(kind: str) -> dict[str, str]:
    for row in LETTERS:
        if row["kind"] == kind:
            return row
    raise PipelineError("say which letter: opening, mid or closing")


def _made(event: dict[str, Any], kind: str) -> bool:
    if event.get("status") != "ok":
        return False
    if str(event.get("summary") or "").strip().lower().startswith(_NOT_MADE_PREFIX):
        return False
    return not (kind == MID and str(event.get("instance") or "").endswith(_EMAIL_SUFFIX))


def heard_hearings(matter_id: str) -> list[dict[str, Any]]:
    from onboarding.pipeline import Context, step_mid_letter

    return step_mid_letter.heard(Context(matter_id=str(matter_id), client_name="", surname="", folder_path=""))


def _mid_next(matter_id: str, log: list[dict[str, Any]], made: bool) -> tuple[bool, str]:
    from onboarding.pipeline import OUTSIDE_EVENT
    from onboarding.pipeline import hearings as hh

    try:
        heard = heard_hearings(matter_id)
    except Exception:
        return True, ""
    dealt = {str(e.get("instance") or "") for e in log if e["step"] == "mid_letter" and e["status"] in ("ok", OUTSIDE_EVENT)}
    for hearing in heard:
        if hh.instance(hearing) not in dealt:
            return True, f"Generate makes the letter for the hearing on {hh.long_date(hearing)}."
    for hearing in heard:
        if f"{hh.instance(hearing)}{_EMAIL_SUFFIX}" not in dealt:
            return True, f"Generate drafts the email for the letter about the hearing on {hh.long_date(hearing)}."
    return (not made), ("" if not made else "Every hearing that has happened has its letter.")


def _opening_lock(ctx) -> str:
    try:
        from onboarding.pipeline import step_ccl

        lock = step_ccl.regenerate_lock(ctx)
    except Exception:
        return ""
    return "" if "could not be read" in lock else lock


def _advice(matter_id: str, *, made_opening: bool = False) -> dict[str, dict[str, Any]]:
    try:
        from onboarding.pipeline import load_context
        from onboarding.pipeline import letter_advice

        ctx = load_context(matter_id)
    except Exception:
        return {}
    try:
        hearings = heard_hearings(matter_id)
    except Exception:
        hearings = []
    countdown = _auto_countdown(ctx)
    present = {row["kind"]: letter_advice.file_present(ctx, row["kind"]) for row in LETTERS}
    locked = _opening_lock(ctx) if made_opening or present.get(OPENING) else ""
    return {
        row["kind"]: {
            **({"auto": countdown} if row["kind"] == OPENING and countdown else {}),
            **({"locked": locked} if row["kind"] == OPENING and locked else {}),
            "checklist": letter_advice.checklist(ctx, row["kind"], hearings=hearings),
            "file_present": present[row["kind"]],
            "date_rule": _rule(ctx, row["kind"], hearings[0] if row["kind"] == MID and hearings else None),
            "hearings": (
                [
                    {"key": f"hearing:{_instance(h)}", "date": str(h.get("hearing_date") or "")[:10], "label": _hearing_label(h), "date_rule": _rule(ctx, MID, h)}
                    for h in hearings
                ]
                if row["kind"] == MID
                else []
            ),
        }
        for row in LETTERS
    }


MAX_BATCH = 10

_DATING_KIND = {OPENING: "opening", MID: "court-outcome", CLOSING: "closing"}


def _rule(ctx, kind: str, hearing: dict[str, Any] | None = None) -> dict[str, str]:
    try:
        from onboarding.pipeline import client_letters as cl
        from onboarding.pipeline import hearings as hh

        date = hh.date_of(hearing) if hearing else None
        if kind == CLOSING:
            from onboarding.pipeline import step_closing_letter

            last = step_closing_letter.last_hearing(ctx)
            date = hh.date_of(last) if last else None
        return cl.date_rule(ctx, _DATING_KIND[kind], hearing=date)
    except Exception:
        return {}


def _mid_hearing_for(ctx, variant: str) -> dict[str, Any] | None:
    from onboarding.pipeline import step_mid_letter

    if variant.startswith("hearing:"):
        return next((h for h in heard_hearings(ctx.matter_id) if _instance(h) == variant[len("hearing:"):]), None)
    pending = step_mid_letter.pending(ctx)
    return pending[0] if pending else None


def _auto_countdown(ctx) -> dict[str, Any] | None:
    try:
        from onboarding.pipeline import effective_mode, step_ccl

        if effective_mode(ctx.matter_id) != "auto":
            return None
        return step_ccl.countdown(ctx)
    except Exception:
        return None


def _instance(hearing: dict[str, Any]) -> str:
    from onboarding.pipeline import hearings as hh

    return hh.instance(hearing)


def _hearing_label(hearing: dict[str, Any]) -> str:
    from onboarding.pipeline import hearings as hh

    return f"{hearing.get('hearing_type') or 'Hearing'} on {hh.long_date(hearing)}"


def state(matter_id: str, *, db_path: str | Path | None = None, advice: bool = False) -> dict[str, Any]:
    mid = str(matter_id or "").strip()
    if not mid.isdigit():
        raise PipelineError("matter_id must be a matter number")
    log = events(mid, limit=5000, db_path=db_path)
    letters = []
    for row in LETTERS:
        made = [e for e in log if e["step"] == row["step"] and _made(e, row["kind"])]
        newest = made[0] if made else {}
        can_make, note = _mid_next(mid, log, bool(made)) if row["kind"] == MID else (not made, "")
        letters.append(
            {
                "kind": row["kind"],
                "label": row["label"],
                "button": row["button"],
                "made": bool(made),
                "made_utc": str(newest.get("created_utc") or ""),
                "made_by": str(newest.get("by") or ""),
                "made_via": ("Lexcel" if newest.get("mode") == ACCREDITATION_MODE else "Case flow") if made else "",
                "times": len(made),
                "summary": str(newest.get("summary") or ""),
                "links": list(newest.get("links") or []),
                "can_make": can_make,
                "note": note,
            }
        )
    if advice:
        extra = _advice(mid, made_opening=any(l["made"] for l in letters if l["kind"] == OPENING))
        for letter in letters:
            letter.update(extra.get(letter["kind"], {}))
    return {"matter_id": mid, "letters": letters}


def kind_of(step: str) -> str:
    return next((row["kind"] for row in LETTERS if row["step"] == step), "")


def work_id(kind: str, instance: str = "") -> str:
    return f"ccl:{kind}:{instance}"[:64] if kind == MID else f"ccl:{kind}"


def bill_letter(
    matter_id: str, step: str, event: dict[str, Any], *, client_name: str = "", document_url: str = "", db_path: str | Path | None = None
) -> str:
    kind = kind_of(step)
    if not kind or not str(matter_id).isdigit() or not _made(event, kind):
        return ""
    if not letter_options.current().bill:
        return " Not billed, as asked."
    try:
        from billing import billing_items
        from onboarding.pipeline import hearings as hh

        key = work_id(kind, str(event.get("instance") or ""))
        if billing_items.item_id_for_work(str(matter_id), key, "routine_letter_out", db_path=db_path):
            return " Already billed."
        billing_items.record_item(
            matter_id=str(matter_id),
            item_date=hh.london_today().isoformat(),
            category="routine_letter_out",
            description=_letter(kind)["label"],
            work_id=key,
            client_name=client_name,
            party="client",
            document_url=document_url,
            db_path=db_path,
        )
        return " Billed as one letter out."
    except Exception as exc:
        return f" NOT billed ({type(exc).__name__}): add one letter out by hand."


_FILE_NAMES = {OPENING: "Client Care Letter - Opening - {surname}.docx", CLOSING: "Client Care Letter - Closing - {surname}.docx"}


def record_made(matter_id: str, kind: str, by: str, *, ctx=None, db_path: str | Path | None = None) -> dict[str, Any]:
    from onboarding.pipeline import court_common as cc
    from onboarding.pipeline import load_context, log_event

    row = _letter(str(kind or "").strip().lower())
    who = str(by or "").strip()[:60]
    mid = str(matter_id or "").strip()
    if row["kind"] not in _FILE_NAMES:
        raise PipelineError("only an opening or a closing letter can be recorded this way")
    if not who or not mid.isdigit():
        raise PipelineError("a matter number and a name are needed")
    if any(l["made"] for l in state(mid, db_path=db_path)["letters"] if l["kind"] == row["kind"]):
        return {"ok": False, "message": "That letter is already recorded as made."}
    ctx = ctx or load_context(mid)
    name = _FILE_NAMES[row["kind"]].format(surname=ctx.surname)
    from onboarding.pipeline import client_letters as cl

    at_root = name.lower() in {n.lower() for n in cc.files_in(ctx, ctx.folder_path)}
    if not at_root and name.lower() not in {n.lower() for n in cl.lexcel_files(ctx)}:
        return {"ok": False, "message": f"{name} is not in the client's folder, so nothing was recorded."}
    links: list[dict[str, str]] = []
    try:
        import graph_files

        links = [{"label": "Open the letter in SharePoint", "url": graph_files.short_link_for_path(f"{ctx.folder_path if at_root else cl.lexcel_folder(ctx)}/{name}", access_token=ctx.token())}]
    except Exception:
        links = []
    summary = f"Recorded: {name} was made for this client outside the button. Nothing was made or sent."
    event = {"status": "ok", "summary": summary, "instance": ""}
    summary += bill_letter(mid, row["step"], event, client_name=ctx.client_name, document_url=links[0]["url"] if links else "", db_path=db_path)
    log_event(mid, row["step"], "ok", summary, who, ACCREDITATION_MODE, db_path=db_path, links=links)
    return {"ok": True, "message": summary}


def correct(matter_id: str, kind: str, changes: list[dict[str, Any]], by: str, *, ctx=None, db_path: str | Path | None = None) -> dict[str, Any]:
    import tempfile

    import graph_files
    from documents.lint_letter import lint_file
    from onboarding.pipeline import client_letters as cl, court_common as cc, folder_guard, load_context, log_event

    row, who, mid = _letter(str(kind or "").strip().lower()), str(by or "").strip()[:60], str(matter_id or "").strip()
    if row["kind"] not in _FILE_NAMES or not who or not changes:
        raise PipelineError("an opening or closing letter, a name and at least one change are needed")
    ctx = ctx or load_context(mid)
    name = _FILE_NAMES[row["kind"]].format(surname=ctx.surname)
    found = next((i["name"] for i in cc.listing(ctx, cl.lexcel_folder(ctx)) or [] if "file" in i and i["name"].lower() == name.lower()), "")
    if not found:
        return {"ok": False, "message": f"{name} is not in the client's Lexcel folder. Nothing was changed."}
    path = folder_guard.before_write(f"{cl.lexcel_folder(ctx)}/{found}")
    meta = graph_files.metadata(path, ctx.token())
    if not graph_files.saved_by_a_program(meta):
        return {"ok": False, "message": f"A person has saved {found} since it was made, so it is theirs: nothing was changed."}
    try:
        data = cl.corrected(cc.download(path), changes)
    except ValueError as exc:
        return {"ok": False, "message": f"Nothing was changed: {exc}"}
    with tempfile.TemporaryDirectory(prefix="caseflow-correct-") as tmp:
        local = Path(tmp) / found
        local.write_bytes(data)
        errors = [f"{i.code}: {i.message}" for i in lint_file(local, "closing" if row["kind"] == CLOSING else "opening").issues if i.severity == "error" and i.code not in ("C009", "P012")]
        if errors:
            return {"ok": False, "message": f"Nothing was changed: {'; '.join(errors)}"}
        why = f"corrections to the {row['label'].lower()}"
        graph_files.replace_file(local, path, ctx.token(), reason=why, by=who)
        pdf = local.with_suffix(".pdf")
        graph_files.convert_to_pdf(path, pdf, ctx.token())
        pdf_path = f"{path.rpartition('/')[0]}/{pdf.name}"
        if any(i["name"].lower() == pdf.name.lower() for i in cc.listing(ctx, cl.lexcel_folder(ctx)) or []):
            graph_files.replace_file(pdf, pdf_path, ctx.token(), reason=why, by=who)
        else:
            cc.upload_new_file(pdf, pdf_path, ctx.token())
    summary = f"Already there: {found} corrected by hand ({len(changes)} change{'s' if len(changes) != 1 else ''}), with its PDF. Nothing was sent."
    log_event(mid, row["step"], "ok", summary, who, ACCREDITATION_MODE, db_path=db_path)
    return {"ok": True, "message": summary}


def on_file(matter_id: str, *, ctx=None) -> dict[str, Any]:
    from onboarding.pipeline import client_letters as cl, court_common as cc, load_context

    ctx = ctx or load_context(str(matter_id))
    places = [(ctx.folder_path, False)] + [
        (f"{ctx.folder_path}/{n}", cc.kind_of(n, ctx.surname).kind == "lexcel_docs")
        for n in cc.folder_names(ctx)
        if cc.kind_of(n, ctx.surname).kind in ("lexcel_docs", "preliminary_docs", "clients_docs")
    ]
    letters: dict[str, list[dict[str, Any]]] = {OPENING: [], CLOSING: []}
    for folder, in_lexcel in places:
        for item in cc.listing(ctx, folder) or []:
            low = str(item.get("name") or "").lower().replace("-", " ")
            if "file" not in item or "care" not in low or ctx.surname.lower().replace("-", " ") not in low:
                continue
            kind = OPENING if "opening" in low else CLOSING if "closing" in low else ""
            if kind:
                letters[kind].append({"name": item["name"], "folder": folder, "url": str(item.get("webUrl") or ""), "in_lexcel": in_lexcel})
    arrived = cl.arrival_from_reference(ctx.company_reference)
    return {
        "matter_id": ctx.matter_id,
        "client": ctx.client_name,
        "reference": ctx.company_reference,
        "arrived": arrived.isoformat() if arrived else "",
        "letters": letters,
    }


def file_opening(matter_id: str, by: str, *, ctx=None, db_path: str | Path | None = None) -> dict[str, Any]:
    from onboarding.pipeline import client_letters as cl, court_common as cc, load_context, log_event

    who = str(by or "").strip()[:60]
    if not who:
        raise PipelineError("say who is asking (--by)")
    ctx = ctx or load_context(str(matter_id))
    found = on_file(str(matter_id), ctx=ctx)["letters"][OPENING]
    if any(l["in_lexcel"] for l in found):
        return {"ok": True, "message": "The opening letter is in the Lexcel folder already. Nothing was copied."}
    own = [l for l in found if not l["name"].lower().startswith("draft")]
    words = [l for l in own if l["name"].lower().endswith(".docx")] or [l for l in own if l["name"].lower().endswith(".pdf")]
    if not words:
        return {"ok": False, "message": "No opening letter of this client's own was found."}
    first, target = words[0], cl.lexcel_folder(ctx)
    stem = first["name"].rpartition(".")[0]
    copied = []
    for letter in [l for l in own if l["folder"] == first["folder"] and l["name"].rpartition(".")[0] == stem]:
        if cc.upload_new(cc.download(f"{letter['folder']}/{letter['name']}"), f"{target}/{letter['name']}", ctx.token()) == "created":
            copied.append(letter["name"])
    note = "" if any(n.lower().endswith(".pdf") for n in copied) else cl.save_pdf_beside(ctx, f"{target}/{first['name']}")
    summary = f"Already there: the opening letter ({', '.join(copied)}) was copied into the Lexcel folder; the original is where it was.{note}"
    log_event(str(matter_id), _letter(OPENING)["step"], "ok", summary, who, ACCREDITATION_MODE, db_path=db_path)
    return {"ok": True, "message": summary}


def offers(kind: str, message: str) -> list[dict[str, str]]:
    return [{"key": key, "label": label} for k, marker, key, label in _OFFERS if k == kind and marker.lower() in str(message or "").lower()]


def make(
    matter_id: str,
    kind: str,
    by: str,
    *,
    variant: str = "",
    letter_date: str = "",
    dated_today: bool = False,
    bill: bool = True,
    narrative: tuple[str, ...] = (),
    from_file: bool = False,
    ctx=None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    row = _letter(str(kind or "").strip().lower())
    variant = str(variant or "").strip()
    allowed = {key for k, _marker, key, _label in _OFFERS if k == row["kind"]}
    regenerate = variant == "regenerate"
    if variant and variant not in allowed and not regenerate and not (row["kind"] == MID and variant.startswith("hearing:") and len(variant) <= 39):
        raise PipelineError("that is not a choice this letter offers")
    try:
        from onboarding.pipeline import letter_advice

        letter_advice.ensure_court_reference_placeholder(str(matter_id))
    except Exception:
        pass
    try:
        chosen = letter_options.parse_date(letter_date)
    except ValueError as exc:
        raise PipelineError(str(exc)) from exc
    if narrative and row["kind"] != CLOSING:
        raise PipelineError("only a closing letter takes its paragraphs from a person")
    if from_file and row["kind"] != OPENING:
        raise PipelineError("only an opening letter is made from the file this way")
    if dated_today and chosen is not None:
        raise PipelineError("choose a date, or today's, not both")
    if chosen is not None:
        _refuse_date_the_rule_forbids(str(matter_id), row["kind"], chosen, variant, ctx)
    options = letter_options.LetterOptions(letter_date=chosen, dated_today=dated_today, bill=bill, narrative=tuple(narrative), from_file=from_file)
    with letter_options.using(options):
        out = run_step(str(matter_id), row["step"], by, variant=variant, mode=ACCREDITATION_MODE, ctx=ctx, db_path=db_path, on_request=True)
    return {
        "ok": bool(out["ok"]),
        "message": str(out["message"]),
        "offers": offers(row["kind"], out["message"]),
        "links": list(out.get("links") or []),
        "lexcel": state(str(matter_id), db_path=db_path, advice=True),
    }


def _refuse_date_the_rule_forbids(matter_id: str, kind: str, chosen, variant: str, ctx) -> None:
    from documents.letters import dating
    from london_time import london_today
    from onboarding.pipeline import client_letters as cl
    from onboarding.pipeline import hearings as hh
    from onboarding.pipeline import load_context

    try:
        ctx = ctx or load_context(matter_id)
        hearing = None
        if kind == MID:
            h = _mid_hearing_for(ctx, variant)
            hearing = hh.date_of(h) if h else None
        elif kind == CLOSING:
            from onboarding.pipeline import step_closing_letter

            last = step_closing_letter.last_hearing(ctx)
            hearing = hh.date_of(last) if last else None
        anchors = cl.anchors_for(ctx, _DATING_KIND[kind], hearing=hearing)
    except Exception:
        return
    try:
        dating.chosen_date(_DATING_KIND[kind], chosen, london_today(), **anchors)
    except ValueError as exc:
        raise PipelineError(str(exc)) from exc


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Lexcel letters: what is recorded as made, and recording one made outside the button")
    sub = parser.add_subparsers(dest="command", required=True)
    show = sub.add_parser("state", help="which of the three letters are recorded as made")
    show.add_argument("--matter-id", required=True)
    rep = sub.add_parser("report", help="the letters really on file for one or more clients, with their SharePoint addresses")
    rep.add_argument("--matter-id", required=True, nargs="+")
    rec = sub.add_parser("record", help="record an opening or closing letter already in the client's folder")
    rec.add_argument("--matter-id", required=True)
    rec.add_argument("--kind", required=True, choices=[OPENING, CLOSING])
    rec.add_argument("--by", required=True)
    put = sub.add_parser("file-opening", help="copy a client's own opening letter into their Lexcel folder when it is only elsewhere")
    put.add_argument("--matter-id", required=True, nargs="+")
    put.add_argument("--by", required=True)
    fix = sub.add_parser("correct", help="put corrections into letters the maker made, and make their PDFs again")
    fix.add_argument("--kind", required=True, choices=[OPENING, CLOSING])
    fix.add_argument("--changes", required=True, help='a JSON file: {"MATTER": [{"find": "...", "replace": "..."}]}')
    fix.add_argument("--by", required=True)
    mk = sub.add_parser("make", help="make a letter, as the Lexcel button does, for one client or a batch of up to ten")
    mk.add_argument("--matter-id", required=True, nargs="+")
    mk.add_argument("--kind", required=True, choices=[OPENING, MID, CLOSING])
    mk.add_argument("--by", required=True)
    mk.add_argument("--variant", default="")
    mk.add_argument("--dated-today", action="store_true", help="put the day it is really made on it, however late that is")
    mk.add_argument("--no-bill", action="store_true", help="do not bill a letter out: it is for the file and has not gone out")
    mk.add_argument("--narrative", help='a closing letter\'s own paragraphs, a JSON file: {"MATTER": ["...", "..."]}')
    mk.add_argument("--from-file", action="store_true", help="an opening letter for a matter that is over: use the best statement on file, signed or not, and read a missing address or reference from the file")
    args = parser.parse_args(argv)
    try:
        from env_bootstrap import load_repo_secrets

        load_repo_secrets()
    except Exception:
        pass
    if args.command == "state":
        print(json.dumps([{k: l[k] for k in ("kind", "made", "made_utc", "made_by", "can_make")} for l in state(args.matter_id)["letters"]], indent=2))
        return 0
    if args.command == "report":
        rows = []
        for mid in args.matter_id:
            try:
                rows.append(on_file(mid))
            except Exception as exc:
                rows.append({"matter_id": mid, "error": f"{type(exc).__name__}: {exc}"})
        print(json.dumps(rows, indent=2))
        return 0
    if args.command == "file-opening":
        for mid in args.matter_id:
            try:
                out = file_opening(mid, args.by)
            except Exception as exc:
                out = {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
            print(json.dumps({"matter_id": mid, **out}), flush=True)
        return 0
    if args.command == "correct":
        failed = 0
        for mid, changes in json.loads(Path(args.changes).read_text(encoding="utf-8")).items():
            try:
                out = correct(mid, args.kind, changes, args.by)
            except Exception as exc:
                out = {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
            failed += not out["ok"]
            print(json.dumps({"matter_id": mid, **out}), flush=True)
        return 1 if failed else 0
    if args.command == "make":
        if len(args.matter_id) > MAX_BATCH:
            parser.error(f"a batch is at most {MAX_BATCH} clients: read what it made before the next one")
        failed = 0
        written = json.loads(Path(args.narrative).read_text(encoding="utf-8")) if args.narrative else {}
        for mid in args.matter_id:
            try:
                out = make(
                    mid, args.kind, args.by, variant=args.variant, dated_today=args.dated_today, bill=not args.no_bill, narrative=tuple(written.get(mid, ())), from_file=args.from_file,
                )
            except PipelineError as exc:
                out = {"ok": False, "message": str(exc)}
            failed += not out["ok"]
            print(json.dumps({"matter_id": mid, **{k: out.get(k) for k in ("ok", "message", "offers", "links")}}), flush=True)
        return 1 if failed else 0
    out = record_made(args.matter_id, args.kind, args.by)
    print(out["message"])
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
