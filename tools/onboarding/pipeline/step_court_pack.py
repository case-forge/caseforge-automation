"The ``court_pack`` step: the court pack, for a person to finish."
from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from onboarding.pipeline import ACTOR_FLOW, ACTOR_YOU, NOT_NEEDED, Context, last_ok_event, result, step_ref
from onboarding.pipeline import court_common as cc

FORMS_FINISHED = "forms_finished"
FORMS_FINISHED_VARIANT = {"key": FORMS_FINISHED, "label": "The forms are finished and printed"}
MAKE = "make"
AUTO_VARIANT = MAKE
MAKE_VARIANT = {"key": MAKE, "label": "Make court pack"}
VARIANTS = [MAKE_VARIANT]
SIDE_INSTANCES = ("ws_signing",)
PAGES_CATEGORY = "court_document_pages"
LETTER_CATEGORY = "routine_letter_out"
NOTICE_KEY = "noa"
AUTO_NOTE = "court-pack-auto-note"
_FINISHING: set[str] = set()
_FINISHING_GUARD = threading.Lock()
AUTO_FINISH_SETTING = "pipeline_auto_finish_court_pack"
_SKIP_LOGGED: set[tuple[str, str]] = set()


def forms_finished(ctx: Context) -> dict[str, Any] | None:
    "The newest \"The forms are finished\" press since the last reset, or None."
    return last_ok_event(ctx.matter_id, "court_pack", instance=FORMS_FINISHED)


def missing_pieces(ctx: Context, codes: list[str]) -> list[str]:
    "What the ``court_pack`` step would still make, by name (from the cached Preliminary Docs listing)."
    names = {n.lower() for n in cc.files_in(ctx, cc.prelim_path(ctx))}
    notices = [n for n in names if cc.is_notice(n)]
    out = []
    if not any(n.endswith(".docx") for n in notices) and not any(n.endswith(".pdf") for n in notices):
        out.append("Notice of Acting")
    if not any(n.endswith(".pdf") for n in notices):
        out.append("Notice of Acting PDF")
    wanted = cc.draft_order_names(ctx, codes) + cc.soft_forms_wanted(ctx, codes)
    return out + [w for w in wanted if not cc.soft_on_file(names, w)]


def missing_finals(ctx: Context, codes: list[str]) -> list[str]:
    return [n for n in cc.final_form_names(ctx, codes) if not cc.find_file(ctx, cc.form_paths(ctx), n)]


def _not_due(ctx: Context) -> dict[str, Any] | None:
    "The step's answer when it cannot make anything yet, else None."
    codes = cc.order_codes(ctx)
    if not codes:
        return result(
            "attention",
            "The matter's order is not recorded as an NMO, OO, PSO, CAO or SIO, so the court pack cannot be chosen.",
            ["Record the order on the matter, then look again."],
            can_run=False,
            actor=ACTOR_YOU,
        )
    if not cc.signed_ws(ctx):
        return result(
            "blocked",
            f"Waiting for the client's signed witness statement ({cc.signed_ws_name(ctx)} in Client's-Docs-{ctx.surname}).",
            can_run=False,
            actor=ACTOR_FLOW,
        )
    if cc.listing(ctx, cc.prelim_path(ctx)) is None:
        return result("blocked", f"There is no Preliminary Docs folder yet. Generate folders first ({step_ref('folder')}).", can_run=False, actor=ACTOR_FLOW)
    return None


def gone_to_court(ctx: Context) -> tuple[str, str]:
    "``(ISO date, how)`` when the application has already reached the court (the court email is in Sent"
    from onboarding import pipeline as pl
    from onboarding.pipeline import step_court_email

    day, how = step_court_email.gone_to_court(ctx)
    if how:
        return day, how
    try:
        marked = pl.done_views(ctx.matter_id).get("court_email") or {}
    except Exception:
        marked = {}
    if marked.get("status") == "done":
        return str(marked.get("checked_utc") or marked.get("created_utc") or "")[:10], "the court email step is marked done"
    return "", ""


def status(ctx: Context) -> dict[str, Any]:
    day, how = gone_to_court(ctx)
    if how:
        view = result(
            "done",
            f"The court pack went to the court: {how} on {day or 'an unknown date'}.",
            ["Nothing more is made for this step."],
            can_run=False,
        )
        return view if forms_finished(ctx) else {**view, "outside": "found"}
    at_court = cc.court_has_it(ctx) if not forms_finished(ctx) else ""
    if at_court:
        return result(NOT_NEEDED, f"Not needed: {at_court}", ["Nothing is made for this step."], can_run=False, actor="")
    early = _not_due(ctx)
    if early is not None:
        return early
    codes = cc.order_codes(ctx)
    orders = ", ".join(codes)
    missing = missing_pieces(ctx, codes)
    if missing:
        detail = [f"Orders: {orders}.", "Makes: " + "; ".join(missing) + ".", "Nothing is replaced and nothing is sent."]
        if cc.needs_c100(codes):
            detail.append("The C100 and C1A are filled from the client's statement by two bounded model calls each.")
        detail += cc.copies_note(ctx)
        detail += fact_check_lines(ctx)
        return result("todo", "Ready to make the court pack.", detail, can_run=True, run_label="Make court pack", variants=VARIANTS, actor=ACTOR_FLOW)
    finals = missing_finals(ctx, codes)
    soft = ", ".join(cc.soft_forms_wanted(ctx, codes))
    if finals:
        return result(
            "attention",
            "The forms need your hand: finish the soft copies and print the final PDFs.",
            [f"Soft copies in Preliminary Docs: {soft}.", "Still to print: " + ", ".join(finals) + ".", *fact_check_lines(ctx)],
            can_run=False,
            actor=ACTOR_YOU,
        )
    if not forms_finished(ctx):
        why = str(ctx._cache.get(AUTO_NOTE) or "")
        return result(
            "attention",
            "The final forms are there. Press \"The forms are finished\" once you have checked them.",
            [
                *([f"The forms were not finished automatically: {why}"] if why else []),
                "Finished: " + ", ".join(cc.final_form_names(ctx, codes)) + ".",
                *fact_check_lines(ctx),
                "The press bills the forms and draft orders by their real page count. The court email, when it goes, is billed as one letter out for itself and one for each attachment.",
            ],
            can_run=True,
            run_label="The forms are finished",
            variants=[FORMS_FINISHED_VARIANT],
            actor=ACTOR_YOU,
        )
    return result("done", "The court pack is ready: " + ", ".join(cc.final_form_names(ctx, codes)) + ", the draft orders and the Notice of Acting.", can_run=False)


def _undone_by_a_person(ctx: Context) -> bool:
    "True when the newest thing in the log about this step is a reset of it (or of the whole matter): a person"
    from onboarding import pipeline as pl

    for e in pl.events(ctx.matter_id, limit=1000):
        if e["step"] == "reset" or (e["step"] == "court_pack" and e["status"] == pl.STEP_RESET):
            return True
        if e["step"] == "court_pack":
            return False
    return False


def _auto_finish_enabled() -> bool:
    "The setting's value; a setting that cannot be read counts as off."
    try:
        import app_settings

        return app_settings.get_setting(AUTO_FINISH_SETTING) is True
    except Exception:
        return False


def _log_skip(mid: str) -> None:
    "One telemetry event per matter per day (per process) saying the automatic finish was due and held back."
    import datetime as dt

    day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    with _FINISHING_GUARD:
        if (mid, day) in _SKIP_LOGGED:
            return
        _SKIP_LOGGED.add((mid, day))
    try:
        from telemetry_sqlite import record_runtime_event, utc_now_z

        record_runtime_event(
            {
                "timestamp": utc_now_z(),
                "event_name": "court_pack_auto_finish_skipped",
                "command": "onboarding.pipeline.step_court_pack.auto_finish",
                "metrics": {"matter_id": mid, "setting": AUTO_FINISH_SETTING, "day": day},
            }
        )
    except Exception:
        pass


def auto_finish_due(ctx: Context) -> bool:
    "True when every precondition of ``auto_finish`` holds (read-only: it lists folders and reads the log, and writes"
    from onboarding import pipeline as pl

    try:
        if ctx.closed or forms_finished(ctx) or gone_to_court(ctx)[1] or cc.court_has_it(ctx) or _not_due(ctx) is not None:
            return False
        if _undone_by_a_person(ctx):
            return False
        codes = cc.order_codes(ctx)
        return not (missing_pieces(ctx, codes) or missing_finals(ctx, codes) or cc.locked_folder(ctx) or pl.lock_state(str(ctx.matter_id))[0])
    except Exception:
        return False


def auto_finish(ctx: Context) -> bool:
    "Press \"The forms are finished\" once, itself, when everything the press waits on is on file: the signed"
    from onboarding import pipeline as pl

    mid = str(ctx.matter_id)
    if not auto_finish_due(ctx):
        return False
    if not _auto_finish_enabled():
        _log_skip(mid)
        return False
    with _FINISHING_GUARD:
        if mid in _FINISHING:
            return False
        _FINISHING.add(mid)
    try:
        if forms_finished(ctx):
            return False
        out = _finish(ctx, "auto")
        billing = out.get("billing") or {"not_billed": []}
        if not out.get("ok") or billing["not_billed"]:
            ctx._cache[AUTO_NOTE] = out["summary"] if not out.get("ok") else billing_note(billing)
            return False
        pl.log_event(mid, "court_pack", "ok", out["summary"], "auto", pl.effective_mode(mid), instance=FORMS_FINISHED)
        pl.forget_done(mid, "court_pack")
        pl.forget_cached(mid)
        return True
    except Exception as exc:
        ctx._cache[AUTO_NOTE] = f"Finishing the forms automatically stopped ({type(exc).__name__})."
        return False
    finally:
        with _FINISHING_GUARD:
            _FINISHING.discard(mid)


def work_id(document: str) -> str:
    "The billing key of one court pack document for a matter: ``court-pack:fl401``, ``court-pack:c100``,"
    return f"court-pack:{document.lower()}"


def paged_documents(ctx: Context, codes: list[str]) -> list[tuple[str, str, str]]:
    "``(key, what it is called on the bill, full path or \"\")`` for each document billed by the page:"
    out = []
    for name in cc.final_form_names(ctx, codes):
        form = name.split(".", 1)[0]
        out.append((form.lower(), form, cc.find_file(ctx, cc.form_paths(ctx), name)))
    drafts = [c for c in codes if c in cc.DRAFT_ORDER_CODES]
    for code, name in zip(drafts, cc.draft_order_names(ctx, codes)):
        out.append((f"draft-{code.lower()}", f"Draft {code} order", cc.find_file(ctx, [cc.prelim_path(ctx)], name)))
    return out


def notice_path(ctx: Context) -> str:
    "Where the Notice of Acting is on file in Preliminary Docs (the PDF first, else the Word file), else \"\"."
    found = cc.notice_pdf(ctx)
    if found:
        return found
    prelim = cc.prelim_path(ctx)
    return next((f"{prelim}/{n}" for n in cc.files_in(ctx, prelim) if cc.is_notice(n) and n.lower().endswith(".docx")), "")


def real_pages(ctx: Context, path: str) -> int | None:
    "The document's real page count, read from a PDF, or None when it cannot be read. A PDF is read"
    import io

    try:
        from pypdf import PdfReader

        data = cc.download(path) if path.lower().endswith(".pdf") else cc.pdf_of(path, ctx.token())
        pages = len(PdfReader(io.BytesIO(data)).pages)
    except Exception:
        return None
    return pages if pages > 0 else None


def _pages_phrase(pages: int) -> str:
    return f"{pages} page{'' if pages == 1 else 's'}"


def bill_pack(ctx: Context, codes: list[str], *, db_path: Any = None) -> dict[str, list[str]]:
    "Bill the finished court pack, each document once. Returns ``{billed, already, not_billed}``, each"
    out: dict[str, list[str]] = {"billed": [], "already": [], "not_billed": []}

    def one(key: str, label: str, path: str, category: str) -> None:
        try:
            from billing import billing_items
            from onboarding.pipeline import hearings as hh

            if billing_items.item_id_for_work(ctx.matter_id, work_id(key), category, db_path=db_path):
                out["already"].append(label)
                return
            if not path:
                out["not_billed"].append(f"{label} (not on file)")
                return
            paged = category == PAGES_CATEGORY
            pages = real_pages(ctx, path) if paged else None
            if paged and pages is None:
                out["not_billed"].append(f"{label} (its page count could not be read)")
                return
            folder, _, name = path.rpartition("/")
            billing_items.record_item(
                matter_id=ctx.matter_id,
                item_date=hh.london_today().isoformat(),
                category=category,
                description=f"{label} ({_pages_phrase(pages)})" if pages else label,
                quantity=pages or 1,
                work_id=work_id(key),
                source_file=name,
                client_name=ctx.client_name,
                party="" if paged else "court",
                document_url=cc.item_url(ctx, folder, name),
                db_path=db_path,
            )
            out["billed"].append(f"{label}, {_pages_phrase(pages)}" if pages else f"{label}, one letter out")
        except Exception as exc:
            out["not_billed"].append(f"{label} ({type(exc).__name__})")

    for key, label, path in paged_documents(ctx, codes):
        one(key, label, path, PAGES_CATEGORY)
    return out


def billing_note(billing: dict[str, list[str]]) -> str:
    "What the press tells the person about billing, the unbilled first so it is never cut off."
    parts = []
    if billing["not_billed"]:
        parts.append("NOT billed, nothing guessed: " + "; ".join(billing["not_billed"]) + ". Put it right, reset this step and press again, or bill it by hand.")
    if billing["billed"]:
        parts.append("Billed: " + "; ".join(billing["billed"]) + ".")
    if billing["already"]:
        parts.append("Already billed: " + ", ".join(billing["already"]) + ".")
    return " ".join(parts)


def _finish(ctx: Context, by: str) -> dict[str, Any]:
    codes = cc.order_codes(ctx)
    if not codes:
        return {"ok": False, "summary": "The matter's order is not recorded, so there are no forms to finish."}
    finals = missing_finals(ctx, codes)
    if finals:
        return {"ok": False, "summary": "Not yet: print " + ", ".join(finals) + " first, then press this again."}
    billing = bill_pack(ctx, codes)
    return {
        "ok": True,
        "summary": f"Forms marked finished by {by or 'a person'}. " + billing_note(billing),
        "instance": FORMS_FINISHED,
        "billing": billing,
    }


def _record_court(ctx: Context) -> None:
    "The court is found, not typed: with none recorded, the court finder's nearest court for the"
    from documents.court_of_record import first_family_court, venue_from_finder_name
    from onboarding import matter_court
    from onboarding.pipeline import step_court_email, step_statement
    from documents.court_of_record import auto_record_court

    try:
        if matter_court.recorded_court(ctx.matter_id):
            return
        postcode = step_statement.client_postcode(ctx, use_model=True)
        rows = step_court_email.finder_courts(ctx)
        nearest = first_family_court(rows or [])
        if nearest:
            auto_record_court(
                ctx.matter_id,
                venue_from_finder_name(str(nearest["name"])),
                postcode=postcode,
                service_area=step_statement.service_area(ctx),
            )
    except Exception:
        return


def _notice(ctx: Context, token: str, made: list[str], problems: list[str]) -> None:
    from onboarding import notice_of_acting

    prelim = cc.prelim_path(ctx)
    names = cc.files_in(ctx, prelim)
    notices = [n for n in names if cc.is_notice(n)]
    pdf_on_file = next((n for n in notices if n.lower().endswith(".pdf")), "")
    if pdf_on_file:
        why = cc.wrong_matter(ctx, f"{prelim}/{pdf_on_file}", cc.download(f"{prelim}/{pdf_on_file}"))
        if why:
            problems.append(f"Notice of Acting: {why}")
        return
    docx = next((n for n in notices if n.lower().endswith(".docx")), "")
    ours = False
    if not docx:
        _record_court(ctx)
        out = notice_of_acting.make_notice_for_matter(ctx.matter_id)
        if out.get("status") not in ("created", "exists"):
            problems.append(f"Notice of Acting: {out.get('reason') or 'not made'}")
            return
        docx = str(out.get("filename") or "")
        ours = out.get("status") == "created"
        if ours:
            made.append(docx)
        if docx.lower().endswith(".pdf"):
            why = "" if ours else cc.wrong_matter(ctx, f"{prelim}/{docx}", cc.download(f"{prelim}/{docx}"))
            if why:
                problems.append(f"Notice of Acting: {why}")
            return
    if not docx.lower().endswith(".docx"):
        problems.append("Notice of Acting: the notice found is not a Word file, so no PDF was made")
        return
    if not ours:
        why = cc.wrong_matter(ctx, f"{prelim}/{docx}", cc.download(f"{prelim}/{docx}"))
        if why:
            problems.append(f"Notice of Acting: {why}; no PDF was made")
            return
    pdf_name = docx[: -len(".docx")] + ".pdf"
    pdf = cc.pdf_of(f"{cc.prelim_path(ctx)}/{docx}", token)
    if cc.upload_new(pdf, f"{cc.prelim_path(ctx)}/{pdf_name}", token) == "created":
        made.append(pdf_name)


def fact_check_lines(ctx: Context) -> list[str]:
    "The matter's facts check on the step (counts and what disagrees, never a value), from the stored fact sheet:"
    try:
        import matter_fact_extraction

        return matter_fact_extraction.check_lines(matter_fact_extraction.stored_sheet(ctx.matter_id), ctx.surname)
    except Exception:
        return []


def _fact_sheet(ctx: Context, notes: list[str]) -> dict[str, Any] | None:
    "The matter's fact sheet, made (or reused, when the papers are unchanged) before anything is filled, so the"
    try:
        import matter_fact_extraction

        sheet = matter_fact_extraction.fact_sheet_for(ctx)
    except Exception as exc:
        notes.append(f"The facts check could not run ({type(exc).__name__}); the forms were filled from the record and the papers' own boxes.")
        return None
    notes += matter_fact_extraction.check_lines(sheet, ctx.surname)[:1]
    return sheet


def _fl401_pack(ctx: Context, codes: list[str], token: str, made: list[str], problems: list[str], sheet: dict[str, Any] | None = None, notes: list[str] | None = None) -> None:
    from documents import draft_orders

    names = {n.lower() for n in cc.files_in(ctx, cc.prelim_path(ctx))}
    wanted = cc.soft_forms_wanted(ctx, ["NMO"])[:1] + cc.draft_order_names(ctx, codes)
    if all(cc.soft_on_file(names, w) for w in wanted):
        return
    out = draft_orders.make_fl401_pack_from_row({"matter_id": ctx.matter_id}, access_token=token, no_overwrite=True, fact_sheet=sheet)
    if not out.get("ok"):
        issues = len(out.get("issues") or [])
        problems.append(f"FL401 pack: {out.get('message') or 'not made'}" + (f" ({issues} issue(s) for a person)" if issues else ""))
        return
    made += [str(f.get("name")) for f in out.get("files") or [] if f.get("status") != "exists"]
    if notes is not None:
        notes += [n for n in out.get("statement_notes") or [] if n not in notes]


def _at_portal_court(ctx: Context) -> bool:
    "Whether the matter's court is portal-only: its soft copies are then named ``C100.portal-only.SURNAME.pdf``. Not known reads as no."
    from onboarding.pipeline import portal_courts

    try:
        return bool(portal_courts.for_matter(ctx))
    except Exception:
        return False


def _c100_forms(ctx: Context, codes: list[str], token: str, made: list[str], problems: list[str], sheet: dict[str, Any] | None = None, notes: list[str] | None = None) -> None:
    import tempfile
    from pathlib import Path

    from documents import form_fill_pipeline, sot_signature
    from onboarding.pipeline import step_statement

    names = {n.lower() for n in cc.files_in(ctx, cc.prelim_path(ctx))}
    if "PSO" in codes and not cc.needs_fl401(codes) and not cc.soft_on_file(names, cc.draft_order_names(ctx, ["PSO"])[0]):
        from documents import draft_order_packs
        from onboarding import notice_of_acting

        out = draft_order_packs.make_pso_pack_from_sql(ctx.matter_id, notice_of_acting.fetch_matter_details(ctx.matter_id, {"matter_id": ctx.matter_id}), access_token=token)
        if not out.get("ok"):
            problems.append(f"Draft PSO: {out.get('message') or 'not made'}")
        elif out.get("status") == "created":
            made.append(cc.draft_order_names(ctx, ["PSO"])[0])
            if notes is not None:
                notes += [n for n in out.get("statement_notes") or [] if n not in notes]
    soft = {"c100": cc.soft_form_name("C100", ctx.surname), "c1a": cc.soft_form_name("C1A", ctx.surname)}
    still_wanted = {n.lower() for n in cc.soft_forms_wanted(ctx, codes)}
    todo = {form: name for form, name in soft.items() if not cc.soft_on_file(names, name) and name.lower() in still_wanted}
    if not todo:
        return
    portal = _at_portal_court(ctx)
    statement = step_statement.output_name(ctx)
    source_path = f"{cc.prelim_path(ctx)}/{statement}" if statement.lower() in names else ""
    if not source_path:
        source_path = cc.signed_ws(ctx)
    if not source_path:
        problems.append(f"C100/C1A: neither {statement} in Preliminary Docs ({step_ref('statement')}) nor the signed {cc.signed_ws_name(ctx)} is on file, so the forms cannot be filled")
        return
    with tempfile.TemporaryDirectory(prefix="caseflow-c100-") as tmp:
        source = Path(tmp) / source_path.rsplit("/", 1)[-1]
        source.write_bytes(cc.download(source_path))
        facts = None
        for form, name in todo.items():
            if portal:
                name = cc.soft_form_name(form, ctx.surname, portal_only=True)
            out_pdf = Path(tmp) / name
            report = form_fill_pipeline.run(source, form, out_pdf, facts=facts, fact_sheet=sheet,
                                            matter={"company_reference": ctx.company_reference, "order_codes": list(codes), "matter_id": ctx.matter_id,
                                                    "has_c8": bool(ctx.has_c8)})
            if not report.get("ok"):
                problems.append(f"{form.upper()}: the form could not be filled (stage {report.get('stage') or 'unknown'})")
                continue
            facts = report.get("facts") or facts
            if cc.upload_new(out_pdf.read_bytes(), f"{cc.prelim_path(ctx)}/{name}", token) == "created":
                note = sot_signature.unsigned_note(report.get("signature"))
                made.append(f"{name} ({note.rstrip('.')})" if note else name)


def _check_found_drafts(ctx: Context, codes: list[str], made: list[str], problems: list[str]) -> None:
    "Each draft order this run found by its name rather than made is read: it must name this matter's applicant and"
    fresh = {m.split(" (", 1)[0].lower() for m in made}
    for name in cc.draft_order_names(ctx, codes):
        path = cc.find_file(ctx, [cc.prelim_path(ctx)], name)
        if not path or path.rsplit("/", 1)[-1].lower() in fresh:
            continue
        why = cc.wrong_matter(ctx, path, cc.download(path))
        if why:
            problems.append(f"Draft order: {why}")


def _c8_form(ctx: Context, token: str, made: list[str], problems: list[str]) -> None:
    "Our own finished C8 for a client whose contact details are kept from the respondent (``c8_form``). A failure is said, never raised."
    import graph_files

    from onboarding.pipeline import c8_form

    try:
        c8_form.make(ctx, token, made, problems)
    except graph_files.GraphFileSafetyError:
        raise
    except Exception as exc:
        problems.append(f"C8.{ctx.surname}.pdf: not made ({type(exc).__name__})")


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    if variant == FORMS_FINISHED:
        return _finish(ctx, by)
    if gone_to_court(ctx)[1]:
        return {"ok": False, "summary": "Nothing was made: the application has already gone to the court, so the court pack is done."}
    early = _not_due(ctx)
    if early is not None:
        return {"ok": False, "summary": f"Nothing was made: {early['summary']}"}
    import graph_files

    codes = cc.order_codes(ctx)
    token = ctx.token()
    made: list[str] = []
    problems: list[str] = []
    notes: list[str] = []
    try:
        sheet = _fact_sheet(ctx, notes)
        _notice(ctx, token, made, problems)
        if cc.needs_fl401(codes):
            _fl401_pack(ctx, codes, token, made, problems, sheet, notes)
        if cc.needs_c100(codes):
            _c100_forms(ctx, codes, token, made, problems, sheet, notes)
        if ctx.has_c8:
            _c8_form(ctx, token, made, problems)
        _check_found_drafts(ctx, codes, made, problems)
    except graph_files.GraphFileSafetyError:
        return {"ok": False, "summary": cc.GUARD_REFUSED}
    head = ("Made: " + ", ".join(made) + ".") if made else "Nothing new was needed."
    tail = (" " + " ".join(notes)) if notes else ""
    if problems:
        return {"ok": False, "summary": f"{head} Not finished: " + "; ".join(problems) + "." + tail}
    return {"ok": True, "summary": f"{head} Now finish the forms and print the final PDFs. Nothing was sent.{tail}"}


def main(argv: list[str] | None = None) -> int:
    "``python3 -m onboarding.pipeline.step_court_pack`` (from ``tools/``): read-only list of the open matters the"
    import argparse
    import json

    from onboarding import pipeline as pl

    parser = argparse.ArgumentParser(description=main.__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print one JSON list instead of lines")
    args = parser.parse_args(argv)
    ids = pl.open_matter_ids()
    due = []
    for mid in ids:
        try:
            ctx = pl.load_context(mid)
            if auto_finish_due(ctx):
                codes = cc.order_codes(ctx)
                due.append({"matter_id": mid, "documents": [name for _k, name, _p in paged_documents(ctx, codes)] + ["Notice of Acting"]})
        except Exception:
            continue
    if args.json:
        print(json.dumps(due, indent=2))
    else:
        for row in due:
            print(f"matter {row['matter_id']}: {', '.join(row['documents'])}")
        print(f"{len(due)} of {len(ids)} open matters would be billed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
