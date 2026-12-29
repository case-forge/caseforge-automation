from __future__ import annotations

import logging
import re
import tempfile
import urllib.error
from pathlib import Path
from typing import Any

from onboarding.pipeline import ACTOR_YOU, NOT_NEEDED, Context, active_events, get_mode, log_event, result

log = logging.getLogger(__name__)

MAX_DOCX_BYTES = 8 * 1024 * 1024
_NOT_A_STATEMENT = re.compile(r"gateway|letter[\s_-]*of[\s_-]*auth|\bloa\b|intro|referral|client care|notice of acting|invoice", re.I)
UNCHECKED_INSTANCE = "spelling_unchecked"
HEADING_INSTANCE = "heading_children_missing"
HEADING_PHRASE = "HEADING NEEDS A PERSON"
CHECKS_INSTANCE = "statement_checks_failed"
CHECKS_PHRASE = "STATEMENT NEEDS A PERSON"
_DETECTED: dict[tuple[str, int, str], bool] = {}


def output_name(ctx: Context) -> str:
    return f"WS.{ctx.surname}.docx"


def signing_name(ctx: Context) -> str:
    return f"WS.{ctx.surname}.signing.docx"


def signing_copy_name(ctx: Context) -> str:
    return f"WS.{ctx.surname}.signing-copy.docx"


def kind_path(ctx: Context, kind: str, canonical: str) -> str:
    import graph_files

    def resolve() -> str:
        try:
            items = _list(ctx, ctx.folder_path) or []
        except Exception:
            items = []
        names = [str(i.get("name") or "") for i in items if "folder" in i]
        return graph_files.folder_for_kind(names, kind, ctx.surname, canonical)

    return f"{ctx.folder_path}/{ctx.cached(f'kind-folder:{kind}', resolve)}"


def prelim_path(ctx: Context) -> str:
    return kind_path(ctx, "preliminary_docs", f"Preliminary-Docs-{ctx.surname}")


def _list(ctx: Context, path: str) -> list[dict[str, Any]]:
    import graph_files

    def read():
        try:
            return graph_files.list_children(path, access_token=ctx.token()).get("value", [])
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    return ctx.cached(f"children:{path}", read)


def docx_candidates(ctx: Context) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]]]:
    top = _list(ctx, prelim_path(ctx))
    if top is None:
        return None, []
    files = [dict(i, _dir=prelim_path(ctx)) for i in top if "file" in i]
    for sub in [i for i in top if "folder" in i][:12]:
        inner = _list(ctx, f"{prelim_path(ctx)}/{sub['name']}") or []
        files += [dict(i, _dir=f"{prelim_path(ctx)}/{sub['name']}") for i in inner if "file" in i]
    docs = [f for f in files if str(f.get("name", "")).lower().endswith(".docx") and not str(f["name"]).startswith("~$")]
    return docs, files


def _download(item: dict[str, Any]) -> bytes:
    import graph_files

    token = graph_files.token()
    graph_path = graph_files.normalise_onedrive_path(f"{item['_dir']}/{item['name']}")
    drive_id = graph_files.drive_id_for(graph_path, token)
    return graph_files.graph_bytes(graph_files.item_url(drive_id, graph_path.relative_path) + ":/content", token)


def is_statement(item: dict[str, Any]) -> bool:
    key = (str(item.get("id")), int(item.get("size") or 0), str(item.get("lastModifiedDateTime") or ""))
    if key in _DETECTED:
        return _DETECTED[key]
    found = False
    if int(item.get("size") or 0) <= MAX_DOCX_BYTES:
        from docx import Document
        import io

        from documents.ws_cleanup import ANCHOR_RE

        try:
            doc = Document(io.BytesIO(_download(item)))
            found = any(ANCHOR_RE.search(p.text or "") for p in doc.paragraphs[:60])
        except Exception:
            found = False
    _DETECTED[key] = found
    return found


def statement_candidates(ctx: Context, docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    mine = {output_name(ctx).lower(), signing_name(ctx).lower(), signing_copy_name(ctx).lower()}
    kept = re.compile(rf"^ws\.{re.escape(ctx.surname.lower())}\.before-(?:round\d+|clean)\.docx$")
    return [d for d in docs if d["name"].lower() not in mine and not kept.match(d["name"].lower()) and not _NOT_A_STATEMENT.search(d["name"])]


def before_clean_name(ctx: Context) -> str:
    return f"WS.{ctx.surname}.before-clean.docx"


def report_name(ctx: Context) -> str:
    return f"WS-cleanup-report-{ctx.surname}.txt"


def made_by_case_flow(ctx: Context, files: list[dict[str, Any]]) -> bool:
    if any(e["step"] == "statement" and e.get("status") == "ok" for e in active_events(ctx.matter_id, limit=1000)):
        return True
    if any(str(f.get("name") or "").lower() == report_name(ctx).lower() for f in files):
        return True
    try:
        import graph_write_audit

        rows = graph_write_audit.who_wrote(path=f"{prelim_path(ctx)}/{output_name(ctx)}")
    except Exception:
        return True
    return any(r.get("operation") == "upload_file" and str(r.get("program") or "-") != "-" for r in rows)


def hand_saved(ctx: Context) -> dict[str, Any] | None:
    if not any(e["step"] in ("record", "folder") and e.get("status") == "ok" for e in active_events(ctx.matter_id, limit=1000)):
        return None
    docs, files = docx_candidates(ctx)
    item = next((d for d in docs or [] if d["name"].lower() == output_name(ctx).lower()), None)
    if item is None or made_by_case_flow(ctx, files):
        return None
    if any(e["step"] == "email" and e.get("status") == "ok" for e in active_events(ctx.matter_id, limit=1000)):
        return None
    return item


def find_original(ctx: Context) -> tuple[dict[str, Any] | None, list[str], bool]:
    docs, _files = docx_candidates(ctx)
    if docs is None:
        return None, [], False
    others = statement_candidates(ctx, docs)
    hits = [d for d in others if is_statement(d)]
    return (hits[0] if len(hits) == 1 else None), [d["name"] for d in hits] if len(hits) > 1 else [d["name"] for d in others], True


def unchecked_mark(ctx: Context) -> dict[str, Any] | None:
    return _mark(ctx, UNCHECKED_INSTANCE, "SPELLING NOT CHECKED")


def heading_mark(ctx: Context) -> dict[str, Any] | None:
    return _mark(ctx, HEADING_INSTANCE, HEADING_PHRASE)


def checks_mark(ctx: Context) -> dict[str, Any] | None:
    return _mark(ctx, CHECKS_INSTANCE, CHECKS_PHRASE)


_PLACEHOLDER_SEEN: dict[tuple[str, int, str], list[str]] = {}


def placeholders_in_saved(item: dict[str, Any]) -> list[str]:
    key = (str(item.get("id")), int(item.get("size") or 0), str(item.get("lastModifiedDateTime") or ""))
    if key in _PLACEHOLDER_SEEN:
        return _PLACEHOLDER_SEEN[key]
    found: list[str] = []
    if int(item.get("size") or 0) <= MAX_DOCX_BYTES:
        from documents import placeholder_check

        try:
            found = placeholder_check.find_placeholders(placeholder_check.attachment_text(item["name"], _download(item)))
        except Exception:
            found = []
    _PLACEHOLDER_SEEN[key] = found
    return found


def _email_done(ctx: Context) -> bool:
    return any(e["step"] == "email" and e.get("status") == "ok" for e in active_events(ctx.matter_id, limit=1000))


def _mark(ctx: Context, instance: str, phrase: str) -> dict[str, Any] | None:
    for e in active_events(ctx.matter_id, limit=1000):
        if e["step"] != "statement":
            continue
        if e.get("instance") == instance:
            return e
        if e.get("status") == "ok" and phrase not in str(e.get("summary") or ""):
            return None
    return None


def status(ctx: Context) -> dict[str, Any]:
    docs, _files = docx_candidates(ctx)
    if docs is None:
        return result("blocked", "There is no Preliminary Docs folder yet. Generate folders first.", can_run=False)
    if any(d["name"].lower() == output_name(ctx).lower() for d in docs):
        if unchecked_mark(ctx):
            return result(
                "attention",
                f"{output_name(ctx)} is saved, but its spelling was NOT checked: the model proofread could not run.",
                ["Read the statement through for spelling and punctuation, then mark this step done."],
                can_run=False,
                actor=ACTOR_YOU,
            )
        if heading_mark(ctx):
            return result(
                "attention",
                f"{output_name(ctx)} is saved, but its heading names no child: no child's name was found for the children line.",
                ["Add the children's names to the heading by hand (names only, (MINOR)/(MINORS)), then mark this step done."],
                can_run=False,
                actor=ACTOR_YOU,
            )
        if checks_mark(ctx):
            return result(
                "attention",
                f"{output_name(ctx)} is saved, but its checks failed: a blank date or a wrong respondent name. It is not sent until a person has read it.",
                [f"Read {report_name(ctx)}: it lists each blank date or name, with its paragraph. Fix the statement by hand, then mark this step done."],
                can_run=False,
                actor=ACTOR_YOU,
            )
        if not _email_done(ctx):
            saved_item = next((d for d in docs if d["name"].lower() == output_name(ctx).lower()), None)
            left = placeholders_in_saved(saved_item) if saved_item is not None else []
            if left:
                return result(
                    "attention",
                    f"{output_name(ctx)} has placeholder text still in the statement: " + "; ".join(left[:4]),
                    ["The send gate would refuse it. Set the court on the record (or fill the gap by hand), then press Clean statement or mark this step done."],
                    can_run=False,
                    actor=ACTOR_YOU,
                )
        if hand_saved(ctx) is not None and not signed_ws_exists(ctx):
            return result(
                "todo",
                f"{output_name(ctx)} is in Preliminary Docs but a person saved it: Case flow never cleaned it, so its court heading, spelling and layout are the original's.",
                [f"Clean statement copies it into the CaseForge template (court from the postcode) and keeps the saved file as {before_clean_name(ctx)}."],
                can_run=True,
                run_label="Clean statement",
            )
        return result("done", f"{output_name(ctx)} is in Preliminary Docs.", can_run=False)
    from onboarding.pipeline import court_common as cc

    original, names, _ = find_original(ctx)
    if original is not None:
        signed = signed_ws_exists(ctx)
        if signed:
            flag_signed_ws(ctx, signed, "statement")
            return result("attention", signed_ws_message(ctx, signed), ["A signed statement is on file, so no other statement is offered or built.", "Signed: " + "; ".join(signed[:4])], can_run=False, actor=ACTOR_YOU)
        return result("todo", f"Found the client's statement: {original['name']}.", ["It will be copied into the CaseForge template as " + output_name(ctx)], can_run=True, run_label="Draft statement")
    signed_name = signed_on_file(ctx)
    if signed_name:
        return result(NOT_NEEDED, signed_not_needed(signed_name), ["The statement is not made again."], can_run=False, actor="")
    if names:
        return result("attention", "Word files found, but none has a '1st witness statement of ...' heading (or more than one does).", ["Looked at: " + "; ".join(names[:6])], can_run=False)
    return result("unknown", "No client statement found yet. Unpack the zip, or save it in Preliminary Docs.", can_run=False)


def signed_on_file(ctx: Context) -> str:
    from onboarding.pipeline import ws_signing

    try:
        name = ws_signing.signed_statement(ctx)
        if name:
            return name
        found = signed_ws_files(ctx)
        if found:
            return found[0].rsplit("/", 1)[-1]
        from onboarding.pipeline import markers

        old = re.compile(rf"^ws\d*[.\s_-]+.*{re.escape(ctx.surname.lower())}.*\.pdf$", re.I)
        for folder in markers.clients_docs_paths(ctx):
            for item in _list(ctx, folder) or []:
                if "file" in item and old.match(str(item.get("name") or "")):
                    return str(item["name"])
    except Exception:
        return ""
    return ""


def signed_not_needed(name: str) -> str:
    return f"Not needed: the client's signed statement is already in their documents ({name}), so no statement is made or emailed."


SIGNED_WS_NOTICE_KIND = "signed_ws_exists"


def signed_ws_pattern(ctx: Context) -> re.Pattern[str]:
    from onboarding.pipeline import court_common as cc

    stem = re.escape(cc.signed_ws_name(ctx)[: -len(".pdf")])
    surname = re.escape(ctx.surname)
    return re.compile(
        rf"^(?:{stem}(?:-\d+)?\.pdf|ws\d*\.{surname}-documenso(?:-\d+)?\.pdf"
        r"|(?:ws\.|witness[\s_-]*statement).*signed.*\.pdf|signed.*(?:ws\.|witness[\s_-]*statement).*\.pdf)$",
        re.I,
    )


def signed_ws_files(ctx: Context) -> list[str]:
    from onboarding.pipeline import markers

    pattern = signed_ws_pattern(ctx)
    found: list[str] = []
    for folder in [*markers.clients_docs_paths(ctx), prelim_path(ctx)]:
        try:
            items = _list(ctx, folder) or []
        except Exception:
            continue
        found += [f"{folder}/{i['name']}" for i in items if "file" in i and pattern.match(str(i.get("name") or ""))]
    return found


def signed_ws_exists(ctx: Context) -> list[str]:
    found = signed_ws_files(ctx)
    if found:
        return found
    try:
        from onboarding.pipeline import markers

        return ["the filing record for the signed witness statement"] if markers.on_record(ctx.matter_id, "initial_ws") else []
    except Exception:
        return []


def signed_ws_message(ctx: Context, found: list[str], step: str = "") -> str:
    stopped = f" Case flow stopped the {step} step." if step else ""
    return f"{ctx.client_name} already has a signed witness statement ({Path(found[0]).name if '/' in found[0] else found[0]}).{stopped} Do not tell the client no statement exists and do not make another."


def flag_signed_ws(ctx: Context, found: list[str], step: str = "statement", *, db_path: Any = None) -> bool:
    import robot_notices

    key = f"signed-ws-exists:{ctx.matter_id}"
    try:
        if robot_notices.ever_raised(key, db_path=db_path):
            return False
        text = signed_ws_message(ctx, found, step)
        robot_notices.add(SIGNED_WS_NOTICE_KIND, "A signed witness statement already exists", text + " Case flow's statement step will not run.", matter_id=ctx.matter_id, client_name=ctx.client_name, dedupe_key=key, db_path=db_path)
    except Exception:
        return False
    try:
        from onboarding.pipeline import court_common as cc

        stopped = f" Case flow stopped the {step} step." if step else ""
        message = f"Case flow: matter {ctx.matter_id} already has a signed witness statement.{stopped}"
        cc.alert(message, ctx.matter_id)
    except Exception:
        pass
    return True


def court_case_number(ctx: Context) -> str:
    kinds = ("court_children",) if service_area(ctx) == "childcare-arrangements" else ("court_family", "court_children")
    try:
        import clientdb_sql

        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            for kind in kinds:
                cur.execute(
                    "SELECT ref_value FROM matter_references WHERE matter_id = ? AND ref_type = ? ORDER BY is_primary DESC, updated_utc DESC",
                    (ctx.matter_id, kind),
                )
                row = cur.fetchone()
                if row and str(row[0] or "").strip():
                    return str(row[0]).strip()
    except Exception:
        return ""
    return ""


def _recorded_dates(ctx: Context) -> dict[str, Any]:
    try:
        import clientdb_sql

        parties = clientdb_sql.list_parties(ctx.matter_id)
        children = clientdb_sql.list_children(ctx.matter_id)
    except Exception:
        return {}
    dob = next((str(p.get("dob_iso") or "") for p in parties if str(p.get("role") or "").strip().lower().startswith("respondent") and p.get("dob_iso")), "")
    return {
        "RespondentDOB": dob,
        "ChildrenRecord": [{"name": str(c.get("child_name") or ""), "dob_iso": str(c.get("dob_iso") or "")} for c in children if c.get("dob_iso")],
    }


def _details_for_template(ctx: Context) -> dict[str, Any]:
    from onboarding import notice_of_acting as noa

    family, codes, role = "", "", "Applicant"
    try:
        details = noa.fetch_matter_details(ctx.matter_id)
        role = noa.client_party_role(details)[0]
        family = noa.build_family_matters(details)
        codes = ",".join(sorted(noa.normalise_order_codes(details)))
    except Exception:
        family, codes = "", ""
    record = _recorded_dates(ctx)
    return {
        **record,
        "ClientName": ctx.client_name,
        "ClientRole": role,
        "RespondentName": ctx.respondent,
        "InternalCaseReferenceNumber": court_case_number(ctx),
        "FamilyMatters": family,
        "ClientAddress": "" if getattr(ctx, "has_c8", False) else str(getattr(ctx, "address", "") or ""),
        "OrderCodes": codes,
        "WitnessStatementOrdinal": "First",
    }


POSTCODE_NOTICE_KIND = "postcode_check"
_POSTCODE_CACHE_KEY = "postcode-check"
_MODEL_PROPOSALS: dict[str, str] = {}
_POSTCODE_PROMPT = (
    "Below is a UK postal address typed by a person. Copy the postcode exactly as it is written there, "
    "mistakes included: do not correct it, complete it or guess one. If no postcode is written, give an "
    'empty string. Answer with JSON only: {"postcode": "..."}\n\nAddress:\n'
)


def propose_postcode(address: str) -> str:
    import hashlib
    import json

    text = str(address or "").strip()
    if not text:
        return ""
    key = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if key in _MODEL_PROPOSALS:
        return _MODEL_PROPOSALS[key]
    import model_backend

    answer = model_backend.run_model(
        model_backend.ROLE_STATEMENT_POSTCODE, _POSTCODE_PROMPT + text, backend="openrouter", timeout=45, route_reason="caseflow_postcode", max_tokens=60
    )
    if not getattr(answer, "ok", False):
        raise RuntimeError("the model gave no answer for the postcode")
    match = re.search(r"\{.*\}", str(getattr(answer, "text", "") or ""), re.S)
    value = str((json.loads(match.group(0)) if match else {}).get("postcode") or "").strip()
    _MODEL_PROPOSALS[key] = value
    return value


def postcode_check(ctx: Context, *, use_model: bool = False, propose=None) -> dict[str, Any]:
    import field_shapes

    if not use_model and _POSTCODE_CACHE_KEY in ctx._cache:
        return ctx._cache[_POSTCODE_CACHE_KEY]
    address = ctx.address or ""
    proposed, source, notes = "", "the address", []
    if use_model and address.strip():
        try:
            reading = (propose or propose_postcode)(address)
        except Exception as exc:
            reading = ""
            notes.append(f"The model could not read the address ({type(exc).__name__}); the postcode pattern was used instead.")
        if reading and field_shapes.postcode_in_text(reading, address):
            proposed, source = reading, "the address (read by the model)"
        elif reading:
            notes.append("The model gave a postcode that is not in the address; it was ignored.")
    if not proposed:
        found = field_shapes.postcodes_in_text(address)
        proposed = found[-1].given if found else ""
    looked_up = False
    if not proposed and not (ctx.postcode or "").strip() and use_model and address.strip():
        proposed = _looked_up_postcode(address)
        if proposed:
            source, looked_up = "a free address lookup", True
    check = field_shapes.reconcile_postcode(ctx.postcode, proposed, proposed_from=source)
    check["flags"] = list(check["flags"]) + notes
    info: list[str] = []
    if looked_up and check["postcode"]:
        check["flags"].append(f"The postcode {check['postcode']} was found by an address lookup, not written on the record: check it before relying on the court.")
    if check["postcode"] and ctx.has_c8:
        info.append("The court was found from the client's withheld (C8) address; the address is not shown here.")
    if check["status"] == "none":
        check["blocker"] = "missing_postcode"
        message = "The client has no postcode on the record or in the address, so no court could be found."
        fallback = _respondent_postcode(ctx)
        if fallback:
            message += f" The respondent's postcode on file is {fallback}: it is not used automatically, and a person may use it only if it is near the client."
        check["flags"].append(message)
    check["info"] = info
    if use_model:
        ctx._cache[_POSTCODE_CACHE_KEY] = check
    return check


def _no_court_reason(ctx: Context) -> str:
    if postcode_check(ctx).get("blocker") == "missing_postcode":
        return "no court found (the client has no postcode)"
    return "no court found"


def _looked_up_postcode(address: str) -> str:
    from documents import postcode_lookup

    if not postcode_lookup.enabled():
        return ""
    found = postcode_lookup.lookup(address)
    return found.postcode if found else ""


def _respondent_postcode(ctx: Context) -> str:
    try:
        import clientdb_sql

        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT address_postcode FROM dbo.matter_parties WHERE matter_id = ? AND LOWER(role) = 'respondent'",
                (int(ctx.matter_id),),
            )
            for (value,) in cur.fetchall():
                import field_shapes

                checked = field_shapes.check_uk_postcode(str(value or ""))
                if checked.postcode:
                    return checked.postcode
    except Exception:
        return ""
    return ""


def flag_postcode(ctx: Context, check: dict[str, Any], *, db_path: Any = None) -> None:
    import hashlib

    import robot_notices

    try:
        flags = list(check.get("flags") or [])
        if not flags:
            for notice in robot_notices.open_for(ctx.matter_id, POSTCODE_NOTICE_KIND, db_path=db_path):
                robot_notices.resolve(notice["dedupe_key"], db_path=db_path)
            return
        digest = hashlib.sha256("\n".join(flags).encode("utf-8")).hexdigest()[:12]
        used = check.get("postcode") or "none"
        robot_notices.add(
            POSTCODE_NOTICE_KIND,
            "Check the client's postcode",
            " ".join(flags) + f" Case flow used: {used}. The client record has not been changed.",
            matter_id=ctx.matter_id,
            client_name=ctx.client_name,
            dedupe_key=f"postcode-check:{ctx.matter_id}:{digest}",
            db_path=db_path,
        )
    except Exception:
        return


def client_postcode(ctx: Context, *, use_model: bool = False, propose=None) -> str:
    check = postcode_check(ctx, use_model=use_model, propose=propose)
    if use_model:
        flag_postcode(ctx, check)
    return check["postcode"]


def service_area(ctx: Context) -> str:
    orders = ctx.order_info
    if orders.codes:
        children_only = bool({"PSO", "CAO", "SIO"} & set(orders.codes)) and not ({"NMO", "OO"} & set(orders.codes))
        return "childcare-arrangements" if children_only else "domestic-abuse"
    text = ctx.order_text.lower()
    children_only = any(w in text for w in ("prohibited", "child", "c100", "arrangements", "specific issue")) and not any(
        w in text for w in ("molestation", "occupation", "nmo", "fl401")
    )
    return "childcare-arrangements" if children_only else "domestic-abuse"


def report_text(report: dict[str, Any]) -> str:
    lines = ["Witness statement clean-up report", ""]
    lines.append(f"Paragraphs copied: {report.get('paragraphs_copied')}. Numbering: {report.get('numbering')}.")
    lines.append(f"Court used: {(report.get('court') or {}).get('court') or 'none found'}")
    lines.append(f"Spelling checker: {report.get('checker') or 'unknown'}.")
    if report.get("spelling_checked") is False:
        lines.append("SPELLING NOT CHECKED: neither proofreading model could run. Read the statement through before it goes anywhere.")
    if report.get("model_check_failures"):
        lines.append(f"The model could not check {report['model_check_failures']} paragraph(s); they are left exactly as written.")
    applied = report.get("spelling_applied") or []
    lines.append(f"Corrections made ({len(applied)}):")
    lines += [f"  Paragraph {a.get('para', '?')}: {a['from']!r} -> {a['to']!r}" for a in applied[:80]]
    left = report.get("spelling_left_for_review") or []
    if left:
        lines.append(f"Kept as the client wrote it, after a second model looked ({len(left)}):")
        lines += [
            f"  Paragraph {item.get('para', '?')}: {item['word']!r}" + (f" (model suggested {item['suggestion']!r})" if item.get("suggestion") else "") + f": {item.get('why', '')}"
            for item in left[:80]
        ]
    ex = report.get("exhibits")
    if ex:
        lines.append(f"Exhibits: {ex}")
    if report.get("heading_needs_person"):
        lines.append("HEADING NEEDS A PERSON: no child's name was found for the children line, so none was written. Add the children by hand.")
    problems = report.get("needs_a_person") or []
    if problems:
        lines.append(f"{CHECKS_PHRASE}: the checks found {len(problems)} thing(s) that must be put right before this goes to the client:")
        lines += [f"  {p}" for p in problems[:40]]
    gaps = report.get("for_a_person") or []
    if gaps:
        lines.append(f"For a person to decide: words that look missing, left exactly as written ({len(gaps)}):")
        lines += [f"  {g}" for g in gaps[:40]]
    for note in report.get("notes") or []:
        lines.append(f"Note: {note}")
    return "\n".join(lines) + "\n"


C8_WITHHELD_NOTICE_KIND = "statement_address_withheld"
C8_WITHHELD_NOTE = "Statement gives the address as withheld"


def mark_c8_if_address_withheld(ctx: Context, report: dict[str, Any], *, db_path: Any = None, get_flag: Any = None) -> bool:
    if not report.get("applicant_address_withheld"):
        return False
    try:
        import robot_notices
        import clientdb_sql

        read_flag = get_flag or clientdb_sql.get_editable_field
        from vergil import client_edits

        address = (read_flag(ctx.matter_id, "c8_address") or "0") == "1"
        has_c8 = (read_flag(ctx.matter_id, "has_c8") or "0") == "1"
        if address:
            return False
        note = C8_WITHHELD_NOTE + ("; the matter was already C8, address added" if has_c8 else "")
        client_edits.record_edit(matter_id=ctx.matter_id, field_name="c8_address", new_value="1", note=note, edited_by="Case flow")
        if not has_c8 and (read_flag(ctx.matter_id, "has_c8") or "0") != "1":
            client_edits.record_edit(matter_id=ctx.matter_id, field_name="has_c8", new_value="1", note=C8_WITHHELD_NOTE, edited_by="Case flow")
        robot_notices.add(
            C8_WITHHELD_NOTICE_KIND,
            "Statement says address withheld",
            "Statement says address withheld: client marked C8 (address); check the C8 order is on file.",
            matter_id=ctx.matter_id,
            client_name=ctx.client_name,
            dedupe_key=f"statement-address-withheld:{ctx.matter_id}",
            db_path=db_path,
        )
        return True
    except Exception as exc:
        log.warning("C8 check on the statement failed: %s", type(exc).__name__)
        return False


def record_header_court(ctx: Context, report: dict[str, Any]) -> bool:
    court = report.get("court") or {}
    if court.get("status") != "suggested":
        return False
    try:
        from onboarding.pipeline import step_court_email

        return step_court_email.record_court_from_header(ctx, str(court.get("court") or ""))
    except Exception as exc:
        logging.getLogger(__name__).warning("court from the statement header not recorded (%s)", type(exc).__name__)
        return False


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    import graph_files
    from documents import ws_cleanup
    from onboarding.pipeline import court_common as cc
    from onboarding.pipeline import step_unpack

    signed = signed_ws_exists(ctx)
    if signed:
        flag_signed_ws(ctx, signed, "statement")
        return {"ok": False, "summary": "Refused: " + signed_ws_message(ctx, signed, "statement")}
    original, names, present = find_original(ctx)
    if not present:
        return {"ok": False, "summary": "There is no Preliminary Docs folder yet."}
    saved = hand_saved(ctx)
    if original is None and saved is not None:
        original = saved
    if original is None:
        return {"ok": False, "summary": "No single client statement was found to copy."}
    token = graph_files.token()
    with tempfile.TemporaryDirectory() as tmp:
        src, out = Path(tmp) / "original.docx", Path(tmp) / output_name(ctx)
        src.write_bytes(_download(original))
        recorded = ""
        try:
            from documents.court_of_record import recorded_court_name

            recorded = recorded_court_name(ctx.matter_id)
        except Exception:
            recorded = ""
        postcode = client_postcode(ctx, use_model=True)
        sources = [("client record", postcode)] if postcode else []
        report = ws_cleanup.clean(src, out, _details_for_template(ctx), recorded_court=recorded, postcode_sources=sources, service_area=service_area(ctx), keep_opening=not ctx.has_c8)
        if mark_c8_if_address_withheld(ctx, report):
            report["c8_marked"] = True
        record_header_court(ctx, report)
        checked_postcode = postcode_check(ctx)
        report["notes"] = list(report.get("notes") or []) + checked_postcode["flags"] + checked_postcode.get("info", [])
        target = f"{prelim_path(ctx)}/{output_name(ctx)}"
        from onboarding.pipeline.folder_guard import before_write as guarded

        target = guarded(target)
        try:
            if saved is not None:
                kept = Path(tmp) / before_clean_name(ctx)
                kept.write_bytes(_download(saved))
                try:
                    graph_files.upload(kept, guarded(f"{prelim_path(ctx)}/{before_clean_name(ctx)}"), token, conflict_behavior="fail")
                except urllib.error.HTTPError as exc:
                    if exc.code == 409:
                        return {"ok": False, "summary": f"{before_clean_name(ctx)} is already in Preliminary Docs, so nothing was replaced. Look at both files, then remove or rename the old copy."}
                    raise
                graph_files.upload(out, target, token, conflict_behavior="replace")
            else:
                graph_files.upload(out, target, token, conflict_behavior="fail")
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                return {"ok": True, "summary": f"{output_name(ctx)} was already there, so nothing was replaced."}
            raise
        note = Path(tmp) / "report.txt"
        note.write_text(report_text(report), encoding="utf-8")
        try:
            graph_files.upload(note, guarded(f"{prelim_path(ctx)}/WS-cleanup-report-{ctx.surname}.txt"), token, conflict_behavior="replace")
        except Exception:
            pass
    fixed, left = len(report.get("spelling_applied") or []), len(report.get("spelling_left_for_review") or [])
    court = (report.get("court") or {}).get("court") or _no_court_reason(ctx)
    checker = report.get("checker") or "unknown checker"
    heading_flag = ""
    if report.get("heading_needs_person"):
        heading_flag = f"{HEADING_PHRASE} (no child named). "
        log_event(ctx.matter_id, "statement", "info", "Saved with no children line in the heading: no child's name was found.", by or "case flow", get_mode(), instance=HEADING_INSTANCE)
    if report.get("heading_needs_person"):
        from onboarding.pipeline import court_common as cc

        cc.alert(f"Case flow: the witness statement for matter {ctx.matter_id} was saved with no child's name in its heading, so Auto stopped. Add the children by hand.", ctx.matter_id)
    if report.get("needs_a_person"):
        from onboarding.pipeline import court_common as cc

        heading_flag = f"{CHECKS_PHRASE} ({len(report['needs_a_person'])} check(s) failed: see {report_name(ctx)}). " + heading_flag
        log_event(ctx.matter_id, "statement", "info", "Saved with a blank date or a wrong respondent name; held for a person.", by or "case flow", get_mode(), instance=CHECKS_INSTANCE)
        cc.alert(f"Case flow: the witness statement for matter {ctx.matter_id} was saved but its checks failed (a blank date or a wrong respondent name). It is held: read the clean-up report before it goes anywhere.", ctx.matter_id)
    if report.get("spelling_checked") is False:
        log_event(ctx.matter_id, "statement", "info", "Saved with spelling not checked (the model proofread could not run).", by or "case flow", get_mode(), instance=UNCHECKED_INSTANCE)
        from onboarding.pipeline import court_common as cc

        cc.alert(f"Case flow: the witness statement for matter {ctx.matter_id} was saved but its spelling was NOT checked (the model proofread could not run). Read it through before it goes anywhere.", ctx.matter_id)
        court = (report.get("court") or {}).get("court") or _no_court_reason(ctx)
        return {"ok": True, "summary": f"{heading_flag}Saved {output_name(ctx)} from {original['name']}: {report.get('paragraphs_copied')} paragraphs, SPELLING NOT CHECKED (model proofread could not run), court: {court}. Read it through before it goes on."[:300]}
    failed = f", model check failed {report['model_check_failures']} times" if report.get("model_check_failures") else ""
    return {"ok": True, "summary": f"{heading_flag}Saved {output_name(ctx)} from {original['name']}: {report.get('paragraphs_copied')} paragraphs, {fixed} spelling fixes ({checker}{failed}), {left} kept as written, court: {court}."}


C8_FORM_NOTICE_KIND = "c8_form_read"
_C8_FLAGS = (("address", "c8_address", "address"), ("phone", "c8_phone", "phone number"), ("email", "c8_email", "email address"))


def read_c8_form(ctx: Context, *, fetch=None, get_flag=None, record=None, notify=None, was_cleared=None) -> dict[str, Any]:
    from documents import c8_form_reader
    from onboarding.pipeline import court_common as cc

    result: dict[str, Any] = {"read": False, "set": []}
    try:
        paths = cc.c8_pdfs(ctx)
        if not paths:
            return result
        if fetch is None:
            import graph_files

            token = graph_files.token()

            def fetch(path: str) -> bytes:
                graph_path = graph_files.normalise_onedrive_path(path)
                drive_id = graph_files.drive_id_for(graph_path, token)
                return graph_files.graph_bytes(graph_files.item_url(drive_id, graph_path.relative_path) + ":/content", token)

        if get_flag is None:
            import clientdb_sql

            get_flag = clientdb_sql.get_editable_field
        if record is None or was_cleared is None:
            from vergil import client_edits

            record = record or client_edits.record_edit
            was_cleared = was_cleared or client_edits.cleared_by_person
        if notify is None:
            import robot_notices

            notify = robot_notices.add
        readings = [c8_form_reader.read_c8(fetch(path)) for path in paths]
        result["read"] = True
        filled = [r for r in readings if r.status == "filled"]
        already = {key: (get_flag(ctx.matter_id, key) or "0") == "1" for _, key, _ in _C8_FLAGS}
        if filled:
            asked = {name: any(getattr(r, name) for r in filled) for name, _, _ in _C8_FLAGS}
            set_now, person_cleared = [], []
            for name, key, label in _C8_FLAGS:
                if asked[name] and not already[key] and was_cleared(ctx.matter_id, key):
                    person_cleared.append(label)
                elif asked[name] and not already[key]:
                    record(matter_id=ctx.matter_id, field_name=key, new_value="1", note="C8 form in the referral pack asks to keep the " + label + " confidential", edited_by="Case flow")
                    set_now.append(label)
            flagged = set_now or any(already[key] for name, key, _ in _C8_FLAGS if asked[name])
            if flagged and (get_flag(ctx.matter_id, "has_c8") or "0") != "1" and not was_cleared(ctx.matter_id, "has_c8"):
                record(matter_id=ctx.matter_id, field_name="has_c8", new_value="1", note="C8 form in the referral pack", edited_by="Case flow")
            not_in_form = [label for name, key, label in _C8_FLAGS if already[key] and not asked[name]]
            result["set"] = set_now
            parts = ["The C8 form in Preliminary Docs asks to keep the " + ", ".join(label for name, _, label in _C8_FLAGS if asked[name]) + " confidential."]
            parts.append(("Set now: " + ", ".join(set_now) + ".") if set_now else ("Nothing was changed." if person_cleared else "Nothing was changed: those flags were already set."))
            if person_cleared:
                parts.append("The form names the " + ", ".join(person_cleared) + " but a person had cleared that flag, so it was left clear: someone needs to look.")
            if not_in_form:
                parts.append("The record already marks the " + ", ".join(not_in_form) + " as withheld (from the intro, the statement or a person) but the form does not name it: check they agree.")
            title = "C8 form read: flags set from it" if set_now else ("C8 form read: a person had cleared a flag" if person_cleared else "C8 form read: flags already set")
            detail = " ".join(parts)
        else:
            reason = next((r.reason for r in readings if r.reason), "The form could not be read.")
            title = "C8 form could not be read" if all(r.status == "unreadable" for r in readings) else "C8 form names no contact detail"
            detail = reason + " No C8 flags were set from it: a person needs to look at the form."
        key_text = "|".join(sorted(f"{r.status}:{int(r.address)}{int(r.phone)}{int(r.email)}" for r in readings))
        import hashlib

        notify(
            C8_FORM_NOTICE_KIND, title, detail, matter_id=ctx.matter_id, client_name=ctx.client_name,
            dedupe_key=f"c8-form:{ctx.matter_id}:{hashlib.sha256(key_text.encode()).hexdigest()[:10]}",
        )
    except Exception as exc:
        log.warning("C8 form read failed: %s", type(exc).__name__)
    return result
