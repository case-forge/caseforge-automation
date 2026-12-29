#!/usr/bin/env python3
"Client care letter pipeline: deterministic gather, single-shot draft, deterministic fill."

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from london_time import london_today
import field_shapes
import graph_files
import model_backend
from documents import soft_form_names
from documents.audit_opening_letter_sources import pdf_form_answers, read_text_file, run_audit
from documents.docx_template_fill import populate_docx_template
from documents.ccl_post_process import post_process
from documents.flatten_word_doc import flatten_content_controls
from documents.lint_opening_letter import lint_file, _ADVICE_HEADING_RE, _POSTCODE_RE
from documents.address_split import split_free_text_address
from order_codes import ORDER_LABELS
from graph_mail_safe_ops import post_draft_payload
from documents import letterhead
from onboarding.pipeline import step_ref
from agents import opening_letter_finalise as ccl_finalise
import os
import firm_pack


@dataclass(frozen=True)
class MatterFolder:
    "A client's matter folder, in any book."

    path: str
    surname: str
    matter_id: str
    client_email: str = ""
    client_address: str = ""
    our_ref: str = ""
    intro_path: str = ""
    order_codes: tuple[str, ...] = ()
    source_path: str = ""


def _client_root(client_name: str, folder: MatterFolder) -> str:
    "Where the client's papers are read from. The letter itself is always saved under ``folder.path``."
    return folder.source_path or folder.path


def source_root(folder: MatterFolder, access_token: str) -> str:
    "For a closed file whose papers are one folder down: the first numbered folder (\"001. 2025-NMO-DOE\"), when the"
    names = [str(it.get("name") or "") for it in graph_files.list_children(folder.path, access_token).get("value", []) if "folder" in it]
    if any(graph_files.folder_kind(n, folder.surname).kind in ("clients_docs", "preliminary_docs") for n in names):
        return ""
    first = next((n for n in sorted(names) if re.match(r"\d+\.", n) and "lexcel" not in n.lower()), "")
    return f"{folder.path}/{first}" if first else ""


def _folder_surname(client_name: str, folder: MatterFolder) -> str:
    return folder.surname


def _subfolder_path(client_name: str, folder: MatterFolder, kind: str, base: str, access_token: str) -> str:
    "The client's ``<base>-SURNAME`` subfolder (full path). An older client may have folders spelt"
    root = _client_root(client_name, folder)
    canonical = f"{base}-{_folder_surname(client_name, folder)}"
    try:
        items = graph_files.list_children(root, access_token).get("value", [])
    except Exception:
        return f"{root}/{canonical}"
    names = [str(it.get("name") or "") for it in items if "folder" in it]
    return f"{root}/{graph_files.folder_for_kind(names, kind, folder.surname, canonical)}"


BLOCK_ADVICE_PATH = firm_pack.path("templates", "Client Care Letter Template", "Block - Client Advice.md")
CCL_TEMPLATE_PATH = firm_pack.path("templates", "Client Care Letter Template", "Client Care Letter - Opening.docx")

ORDER_BLOCK_HEADINGS = {"NMO": "## NMO", "PSO": "## PSO", "CAO": "## CAO", "OO": "## OO", "SIO": "## SIO"}


UNVERIFIED_AUDIT_CODES = frozenset({"S013", "S014", "S021", "S030"})


class ReferenceNotKept(RuntimeError):
    "A drafted letter that dropped or misplaced a crime/CAD reference the source states. Not a stop (owner,"

    def __init__(self, message: str, parsed: dict[str, Any]):
        super().__init__(message)
        self.parsed = parsed


class GatherError(RuntimeError):
    "Raised when a required fact cannot be found -- never guessed."


def graph_files_token() -> str:
    return graph_files.token()


class OutOfScopeError(GatherError):
    "Raised when a matter's own document shape rules out an FL401/witness-"


_WS_NAME_RE = re.compile(r"(?<![a-z0-9])ws(?![a-z0-9])")


def _ws_name_candidate(name_lower: str) -> bool:
    return bool(_WS_NAME_RE.search(name_lower)) or ("witness" in name_lower and "statement" in name_lower)


def _pdf_reads_signed(path: str, access_token: str) -> bool:
    "The PDF at ``path`` is signed by ``pdf_signature`` (the reading Case flow uses). One that cannot be"
    import tempfile

    from documents import pdf_signature

    try:
        with tempfile.TemporaryDirectory(prefix="ws-signed-") as tmp:
            out = Path(tmp) / "ws.pdf"
            graph_files.download(path, out, access_token)
            return pdf_signature.pdf_is_signed(out.read_bytes()) is True
    except Exception:
        return False


def find_signed_ws_file(
    client_name: str, *, access_token: str, folder: MatterFolder
) -> dict[str, Any] | None:
    "The client's own signed, returned witness statement -- the CCL"
    folder_path = _subfolder_path(client_name, folder, "clients_docs", "Client's-Docs", access_token)
    try:
        listing = graph_files.list_children(folder_path, access_token)
    except Exception:
        return None
    raw_items = listing.get("value", []) if isinstance(listing, dict) else []
    for item in raw_items:
        if item.get("folder"):
            continue
        name_lower = str(item.get("name", "")).lower()
        if not name_lower.endswith(".pdf"):
            continue
        if not _ws_name_candidate(name_lower):
            continue
        path = f"{folder_path}/{item.get('name')}"
        if _pdf_reads_signed(path, access_token):
            return {"name": item.get("name"), "id": item.get("id"), "path": path}
    return None


NO_APPLICATION_ON_FILE = "(No application form is on file: the matter ended before one was made. Take the orders from the witness statement.)"
MIN_STATEMENT_CHARS = 1500


def statement_text(path: Path) -> str:
    "The statement's text, read by OCR (``document_ocr``) when the PDF is a scan or a phone photo."
    text = read_text_file(path)
    if len(text.strip()) >= MIN_STATEMENT_CHARS or path.suffix.lower() != ".pdf":
        return text
    try:
        from document_ocr import read_pdf_text_with_ocr_fallback

        read = read_pdf_text_with_ocr_fallback(path.read_bytes())[0]
    except Exception as exc:
        print(f"ccl: the statement could not be read by OCR: {type(exc).__name__}", file=sys.stderr)
        return text
    return read if len(read.strip()) > len(text.strip()) else text


def find_statement_on_file(client_name: str, *, access_token: str, folder: MatterFolder) -> dict[str, Any] | None:
    "The best witness statement on the file of a matter that is over, signed or not: ``{name, path}`` or None."
    import tempfile

    words = {w for w in re.findall(r"[a-z]+", client_name.lower()) if len(w) > 1}
    places = [_subfolder_path(client_name, folder, kind, base, access_token) for kind, base in (("clients_docs", "Client's-Docs"), ("preliminary_docs", "Preliminary-Docs"))]
    root = _client_root(client_name, folder)
    try:
        places += [f"{root}/{i['name']}" for i in graph_files.list_children(root, access_token).get("value", []) if "folder" in i and str(i.get("name") or "").lower().startswith("court-orders")]
    except Exception:
        pass
    for folder_path in places:
        try:
            items = graph_files.list_children(folder_path, access_token).get("value", [])
        except Exception:
            continue
        names = [str(i.get("name") or "") for i in items if not i.get("folder")]
        names = [
            n for n in names
            if n.lower().endswith((".pdf", ".docx")) and _ws_name_candidate(n.lower())
            and not re.search(r"draft|e-?mail|request|\bto client\b", n, re.IGNORECASE)
        ]
        for name in sorted(names, key=lambda n: ("signed" not in n.lower(), not n.lower().endswith(".pdf"), n.lower())):
            path = f"{folder_path}/{name}"
            try:
                with tempfile.TemporaryDirectory(prefix="ws-file-") as tmp:
                    out = Path(tmp) / f"ws{Path(name).suffix.lower()}"
                    graph_files.download(path, out, access_token)
                    text = statement_text(out)
            except Exception:
                continue
            if len(text.strip()) >= MIN_STATEMENT_CHARS and words <= set(re.findall(r"[a-z]+", text.lower())) and is_the_clients_statement(text, client_name):
                return {"name": name, "path": path}
    return None


def is_the_clients_statement(text: str, client_name: str) -> bool:
    "False when the statement opens as another person's (\"I, Neil Doe, of ...\": a parent's or a neighbour's, filed"
    opening = " ".join(text.split())[:3000]
    found = re.search(r"(?:\bI|\||\bl)\s*,?\s+((?:[A-Z][\w'’-]+\s*){2,6}),?\s+(?:(?:currently?\s+)?(?:live|reside|living|residing|am)\b|of\b|at\b|will\s+say|make\b)", opening)
    if not found:
        return True
    said = set(re.findall(r"[a-z]+", found.group(1).lower()))
    return bool(re.findall(r"[a-z]+", client_name.lower())[:1]) and re.findall(r"[a-z]+", client_name.lower())[0] in said


def address_in_statement(text: str) -> str:
    "The address a statement opens with (\"I, Jane Doe, of 1 Test Road, AB1 2CD, will say\"), or \"\" when it gives none:"
    found = re.search(r"(?:\bI|\|)\s*,?\s*[^,]{3,50},\s*(?:(?:currently?\s+)?(?:live|reside|living|residing)\s+(?:at\s+)?|of\s+|at\s+)([A-Z0-9][^\n]{5,160}?)[,;]?\s+(?:and\s+)?(?:will\s+say|say\b|make\s+this)", " ".join(text.split())[:2500], re.I)
    return found.group(1).strip(" ,;") if found and _POSTCODE_RE.search(found.group(1)) else ""


def find_statement(client_name: str, *, access_token: str, folder: MatterFolder) -> dict[str, Any] | None:
    "The statement the letter is drafted from: the signed return, or for a matter that is over"
    from onboarding.pipeline import letter_options

    found = find_signed_ws_file(client_name, access_token=access_token, folder=folder)
    if not found and letter_options.current().from_file:
        found = find_statement_on_file(client_name, access_token=access_token, folder=folder)
    return found


class ApplicationError(GatherError):
    "The client's court application is missing or cannot be read as text. ``plain`` is the reason"

    def __init__(self, client_name: str, plain: str):
        super().__init__(f"{client_name}: {plain}")
        self.plain = plain


_NOT_AN_APPLICATION_RE = re.compile(r"^(?:draft\.|ai-draft\.|moj-app-|draft-(?:nmo|oo|pso|cao|sio)-)", re.IGNORECASE)
_APPLICATION_SUFFIXES = (".pdf", ".docx")
MIN_APPLICATION_CHARS = 200
APPLICATION_PROMPT_CHARS = {"FL401": 4000, "FL403": 4000, "C100": 12000, "C1A": 8000}
FAMILY_ORDER_CODES, CHILDREN_ORDER_CODES = ("NMO", "OO"), ("PSO", "CAO", "SIO")


def _finished_form_names(surname: str) -> dict[str, str]:
    "``{\"FL401\": \"fl401.surname.pdf\", \"C100\": ..., \"C1A\": ...}``, lower case: the finished application"
    from onboarding.pipeline import court_common

    finals = [final for _soft, final in court_common.form_pair_names(surname, FAMILY_ORDER_CODES + CHILDREN_ORDER_CODES)]
    return {final.split(".", 1)[0].upper(): final.lower() for final in finals}


def _file_items(path: str, access_token: str) -> list[dict[str, Any]]:
    listing = graph_files.list_children(path, access_token)
    raw_items = listing.get("value", []) if isinstance(listing, dict) else []
    return [
        {
            "name": str(it.get("name") or ""),
            "id": it.get("id"),
            "path": f"{path}/{it.get('name')}",
            "version": str(it.get("eTag") or it.get("lastModifiedDateTime") or ""),
        }
        for it in raw_items
        if not it.get("folder")
    ]


def find_fl401_file(client_name: str, *, access_token: str, folder: MatterFolder) -> dict[str, Any]:
    "The client's court application(s), from ``Preliminary-Docs-<SURNAME>``. Never a model's choice."
    import urllib.error

    surname = _folder_surname(client_name, folder)
    path = _subfolder_path(client_name, folder, "preliminary_docs", "Preliminary-Docs", access_token)
    where = path.rsplit("/", 1)[-1]
    try:
        items = _file_items(path, access_token)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        raise ApplicationError(client_name, f"there is no {where} folder, so there is no application to draft the letter from") from exc
    finished_names = _finished_form_names(surname)
    by_name = {it["name"].lower(): it for it in items}
    from onboarding.pipeline import court_common

    def named(name: str) -> dict[str, Any] | None:
        return next((by_name[a] for a in court_common.finished_name_aliases(name) if a in by_name), None)

    finished = {form: named(name) for form, name in finished_names.items() if named(name)}
    if len(finished) < len(finished_names):
        try:
            for it in _file_items(folder.path, access_token):
                for form, name in finished_names.items():
                    if form not in finished and it["name"].lower() in court_common.finished_name_aliases(name):
                        finished[form] = it
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise

    def other(token: str, suffixes: tuple[str, ...]) -> dict[str, Any] | None:
        "A file that names the form and is not its finished copy: a ``.docx``, or a soft copy."
        for suffix in suffixes:
            for it in items:
                low = it["name"].lower()
                if token in low and low.endswith(suffix) and not _NOT_AN_APPLICATION_RE.match(low) and not soft_form_names.is_never_an_application(low) and not any(low in court_common.finished_name_aliases(n) for n in finished_names.values()):
                    return it
        return None

    applications: list[dict[str, Any]] = []

    def use(form: str, item: dict[str, Any] | None, *, is_finished: bool) -> bool:
        if item is not None:
            applications.append({"form": form, "item": item, "finished": is_finished})
        return item is not None

    if not use("FL401", finished.get("FL401"), is_finished=True) and not use("FL401", other("fl401", (".docx", ".pdf")), is_finished=False):
        use("FL403", next((it for it in items if "fl403" in it["name"].lower()), None), is_finished=True)
    if not use("C100", finished.get("C100"), is_finished=True) and not applications:
        use("C100", other("c100", _APPLICATION_SUFFIXES), is_finished=False)
    if not applications:
        raise ApplicationError(
            client_name,
            f"no finished FL401 or C100 in {where} (looked for {' and '.join(_display(surname, f) for f in ('FL401', 'C100'))} "
            f"in {path}, then for any other FL401, FL403 or C100 there that is not a draft)",
        )
    if any(a["form"] == "C100" for a in applications):
        use("C1A", finished.get("C1A"), is_finished=True)
    return {
        "fl401": applications[0]["item"],
        "applications": applications,
        "folder_path": path,
        "application_type": applications[0]["form"],
    }


def _display(surname: str, form: str) -> str:
    return f"{form}.{surname}.pdf"


def read_application_text(local: Path, name: str, client_name: str, *, form: str, finished: bool = False) -> str:
    "An application's text, or an ``ApplicationError`` naming the file when there is next to none."
    if form == "FL403":
        return read_text_file(local)
    try:
        text = read_text_file(local)
    except Exception:
        text = ""
    answers = pdf_form_answers(local) if local.suffix.lower() == ".pdf" else None
    if local.suffix.lower() == ".pdf" and answers is None and len(" ".join(text.split())) < MIN_APPLICATION_CHARS:
        from onboarding.pipeline import letter_options

        if letter_options.current().from_file:
            text = statement_text(local)
    measured = text
    if local.suffix.lower() == ".pdf" and not finished:
        measured = answers if answers is not None else text
    if len(" ".join(measured.split())) < MIN_APPLICATION_CHARS:
        raise ApplicationError(
            client_name,
            f"the application {name} cannot be read as text (a fillable soft copy with no readable answers, or a scan), "
            f"so no letter is drafted from it. Save the finished, printed form as {form}.SURNAME.pdf in the client's Preliminary Docs",
        )
    return text


def load_applications(files: dict[str, Any], dest_dir: Path, client_name: str) -> list[dict[str, Any]]:
    "Download and read every application ``find_fl401_file`` chose: ``[{form, name, path, text,"
    applications = files.get("applications") or [{"form": files.get("application_type", "FL401"), "item": files["fl401"]}]
    out = []
    for entry in applications:
        item, form = entry["item"], entry["form"]
        name = str(item["name"])
        stem = "FL401" if form == "FL403" else form
        local = dest_dir / f"{stem}{Path(name).suffix or '.docx'}"
        graph_files.download(item["path"], local)
        out.append({"form": form, "name": name, "path": local, "remote": item["path"], "text": read_application_text(local, name, client_name, form=form, finished=bool(entry.get("finished")))})
    return out


_APPLICATION_VERDICTS: dict[tuple, str] = {}


def application_problem(client_name: str, *, access_token: str, folder: MatterFolder) -> tuple[str, list[str]]:
    "``(\"\", forms)`` when the letter's application step would pass (``forms``: FL401, C100, C1A as"
    import tempfile

    try:
        files = find_fl401_file(client_name, access_token=access_token, folder=folder)
    except ApplicationError as exc:
        from onboarding.pipeline import letter_options

        return ("", ["FL401"]) if letter_options.current().from_file else (exc.plain, [])
    forms = [str(a["form"]) for a in files["applications"]]
    key = tuple((str(a["item"]["path"]), str(a["item"].get("version") or "")) for a in files["applications"])
    versioned = all(version for _path, version in key)
    if versioned and key in _APPLICATION_VERDICTS:
        return _APPLICATION_VERDICTS[key], forms
    verdict = ""
    with tempfile.TemporaryDirectory(prefix="ccl-application-check-") as tmp:
        try:
            load_applications(files, Path(tmp), client_name)
        except ApplicationError as exc:
            verdict = exc.plain
    if versioned:
        _APPLICATION_VERDICTS[key] = verdict
    return verdict, forms


def possible_order_types(forms: list[str], recorded: tuple[str, ...] = ()) -> list[str]:
    "The order types a letter drafted from these application forms could name, in the firm's order:"
    wanted = set(recorded)
    if any(f in ("FL401", "FL403") for f in forms):
        wanted.update(FAMILY_ORDER_CODES)
    if "C100" in forms:
        wanted.update(CHILDREN_ORDER_CODES)
    return [code for code in ORDER_BLOCK_HEADINGS if code in wanted]


def missing_advice_blocks(order_types: list[str]) -> list[str]:
    "The order types among ``order_types`` with no block in the firm's advice file, by full name."
    blocks = _parse_advice_blocks()
    return [f"{ORDER_LABELS.get(code, code)} ({code})" for code in order_types if not blocks.get(code)]


def advice_missing_message(missing: list[str]) -> str:
    return (
        f"the firm's advice file ({BLOCK_ADVICE_PATH.name}) has no advice block for {', '.join(missing)}, "
        "and a client care letter is never made without its advice"
    )


def reference_day(folder: MatterFolder) -> dt.date:
    "The day in the matter's CaseForge reference (YYMMDD/NNFL): the day the referral arrived. ``ValueError``"
    our_ref = str(folder.our_ref or "").strip().upper()
    if not field_shapes.looks_like_caseforge_company_reference(our_ref):
        raise ValueError(our_ref)
    return dt.date(2000 + int(our_ref[:2]), int(our_ref[2:4]), int(our_ref[4:6]))


def matter_record_problem(folder: MatterFolder) -> str:
    "\"\" when the matter record carries what a book client's letter needs, else what is missing:"
    try:
        reference_day(folder)
    except ValueError:
        return "the matter record has no valid CaseForge reference (YYMMDD/NNFL)"
    missing = " and ".join(n for n, v in (("email", folder.client_email.strip()), ("address", folder.client_address.strip())) if not v)
    return f"the matter record has no client {missing}" if missing else ""


def intro_missing_message(client_name: str, surname: str) -> str:
    "The plain refusal when a client has no Intro PDF: every client care letter needs one."
    return (
        f"{client_name}: the client care letter needs the client's Intro PDF (Intro.{surname}.pdf), and there is "
        f"none in the client's folder or in Preliminary-Docs-{surname}"
    )


def find_intro_file(
    client_name: str, *, access_token: str, folder: MatterFolder
) -> dict[str, Any] | None:
    "The client's referrer intro PDF, required for every client care letter. ``{name, path}`` or None."
    import urllib.error

    from onboarding.pipeline import letter_options
    from onboarding.pipeline.step_unpack import is_intro

    root = _client_root(client_name, folder)
    surname = _folder_surname(client_name, folder)
    for path in (root, _subfolder_path(client_name, folder, "preliminary_docs", "Preliminary-Docs", access_token)):
        try:
            listing = graph_files.list_children(path, access_token)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            raise
        items = listing.get("value", []) if isinstance(listing, dict) else []
        found = next((item for item in items if is_intro(item, surname)), None)
        if not found and letter_options.current().from_file:
            found = next((item for item in items if is_intro(item, surname, loose=True)), None)
            if not found and path != root:
                named = [item for item in items if is_intro(item, loose=True)]
                found = named[0] if len(named) == 1 else None
        if found:
            return {"name": str(found["name"]), "path": f"{path}/{found['name']}"}
    return None


def require_intro(client_name: str, folder: MatterFolder) -> str:
    "The intro PDF's path, or a ``GatherError`` saying the letter needs it. A ``folder.intro_path``"
    if folder.intro_path:
        return folder.intro_path
    found = find_intro_file(client_name, access_token=graph_files_token(), folder=folder)
    if not found:
        raise GatherError(intro_missing_message(client_name, _folder_surname(client_name, folder)))
    return found["path"]


def _modified_utc(path: str, access_token: str) -> str:
    "Graph's own lastModifiedDateTime for a source document; \"\" when it cannot be read."
    try:
        return str(graph_files.metadata(path, access_token).get("lastModifiedDateTime") or "")
    except Exception:
        return ""


def _gather_matter_folder_facts(client_name: str, folder: MatterFolder) -> dict[str, Any]:
    "``gather_client_facts`` for a client in another Caseflow book, with the same keys."
    access_token = graph_files_token()
    from onboarding.pipeline import letter_options

    signed_ws = find_statement(client_name, access_token=access_token, folder=folder)
    if not signed_ws:
        raise GatherError(
            f"{client_name}: awaiting signed witness statement -- none returned yet in Client's-Docs-{folder.surname}"
        )
    try:
        files = find_fl401_file(client_name, access_token=access_token, folder=folder)
    except ApplicationError:
        if not letter_options.current().from_file:
            raise
        files = None
    our_ref = str(folder.our_ref or "").strip().upper()
    try:
        referral_day = reference_day(folder)
    except ValueError as exc:
        raise GatherError(f"{client_name}: the matter record has no valid CaseForge reference (YYMMDD/NNFL)") from exc
    intro_remote = require_intro(client_name, folder)

    with_tmp = REPO_ROOT / "tmp" / "ccl-pipeline" / folder.surname
    with_tmp.mkdir(parents=True, exist_ok=True)
    ws_path = with_tmp / f"WS{Path(str(signed_ws['name'])).suffix or '.pdf'}"
    intro_path = with_tmp / "Intro.pdf"
    applications = load_applications(files, with_tmp, client_name) if files else []
    graph_files.download(signed_ws["path"], ws_path)
    if not files:
        applications = [{"form": "FL401", "name": signed_ws["name"], "path": ws_path, "remote": signed_ws["path"], "text": NO_APPLICATION_ON_FILE}]
        files = {"folder_path": folder.path, "application_type": "FL401", "fl401": {"path": signed_ws["path"]}}
    graph_files.download(intro_remote, intro_path)
    ws_text = statement_text(ws_path)
    if len(ws_text.strip()) < MIN_STATEMENT_CHARS or not is_the_clients_statement(ws_text, client_name):
        whole = find_statement_on_file(client_name, access_token=access_token, folder=folder)
        if not whole:
            raise GatherError(f"{client_name}: the witness statement ({signed_ws['name']}) cannot be read, or is not the client's own, so no letter was drafted")
        signed_ws = whole
        ws_path = with_tmp / f"WS{Path(whole['name']).suffix.lower()}"
        graph_files.download(whole["path"], ws_path)
        ws_text = statement_text(ws_path)
    ws_read = ws_path
    if ws_text != read_text_file(ws_path):
        ws_read = with_tmp / "WS.read.txt"
        ws_read.write_text(ws_text, encoding="utf-8")

    return {
        "client_name": client_name,
        "surname": folder.surname,
        "fl401_path": applications[0]["path"],
        "ws_path": ws_path,
        "ws_read_path": ws_read,
        "fl401_text": applications[0]["text"],
        "application_sources": applications,
        "recorded_orders": tuple(folder.order_codes),
        "ws_text": ws_text,
        "referral_body_text": read_text_file(intro_path),
        "our_ref": our_ref,
        "folder_path": files["folder_path"],
        "application_type": files.get("application_type", "FL401"),
        "referral_received_utc": f"{referral_day.isoformat()}T00:00:00+00:00",
        "fl401_last_modified_utc": _modified_utc(files["fl401"]["path"], access_token),
        "ws_last_modified_utc": _modified_utc(signed_ws["path"], access_token),
    }


def gather_client_facts(client_name: str, folder: MatterFolder) -> dict[str, Any]:
    "The facts a letter is drafted from, read from the matter's folder (``_gather_matter_folder_facts``)."
    return _gather_matter_folder_facts(client_name, folder)



_CRIME_REF_LABEL_RE = re.compile(
    r"crime\s*ref(?:erence)?(?:\s*no\.?|\s*number)?|CAD\s*ref(?:erence)?(?:\s*no\.?|\s*number)?",
    re.IGNORECASE,
)
_REF_TOKEN_RE = re.compile(r"\b(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{5,20}\b")
_REF_SEARCH_WINDOW = 60



def _extract_crime_references(text: str) -> set[str]:
    text = text or ""
    refs = set()
    for label in _CRIME_REF_LABEL_RE.finditer(text):
        window = text[label.end() : label.end() + _REF_SEARCH_WINDOW]
        token = _REF_TOKEN_RE.search(window)
        if token and not field_shapes.looks_like_nino(token.group(0)):
            refs.add(token.group(0))
    return refs


_MODEL_REF_EXTRACTION_PROMPT = """Read this text from real legal documents (a witness statement, an FL401 \
application, and a referral email). Find every police-issued reference number mentioned anywhere in it -- a \
crime reference, CAD/incident reference, URN (unique reference number), police log number, or any other \
case/report reference a police force would recognise -- in whatever label or format it's given.

--- TEXT ---
{text}

Reply with STRICT JSON only: a list of ONLY the identifier itself, copied character-for-character -- never \
include surrounding words, descriptions, or punctuation that isn't part of the identifier itself (e.g. from \
"Crime Ref: 44269990001- Assault inv 1/2/26" the identifier is "44269990001", not the "- Assault inv \
1/2/26" that follows it). Empty list if none given."""


def _extract_crime_references_via_model(text: str) -> set[str]:
    "Best-effort supplementary signal -- never raises. A failed or"
    text = (text or "").strip()
    if not text:
        return set()
    prompt = _MODEL_REF_EXTRACTION_PROMPT.format(text=text[:12000])
    try:
        result = model_backend.run_model(model_backend.ROLE_CCL_FIELD_CHECK, prompt, backend="openrouter", timeout=45)
        if not result.ok:
            return set()
        raw = result.text.strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            return set()
        found: set[str] = set()
        for item in parsed:
            values = list(item.values()) if isinstance(item, dict) else [item]
            for value in values:
                ref = str(value).strip() if isinstance(value, (str, int)) else ""
                if ref and ref.lower() in text.lower() and not field_shapes.looks_like_nino(ref):
                    found.add(ref)
        return found
    except Exception:
        return set()


def _all_source_crime_references(facts: dict[str, Any]) -> set[str]:
    "Union of the regex and model signals, over every source the drafting"
    combined_text = (
        f"--- WITNESS STATEMENT ---\n{facts['ws_text'][:8000]}\n\n"
        f"--- APPLICATION ---\n{facts['fl401_text'][: APPLICATION_PROMPT_CHARS.get(str(facts.get('application_type')), 4000)]}\n\n"
        f"--- REFERRAL EMAIL ---\n{facts['referral_body_text'][:3000]}"
    )
    for source in (facts.get("application_sources") or [])[1:]:
        combined_text += f"\n\n--- {source['form']} ---\n{source['text'][: APPLICATION_PROMPT_CHARS.get(source['form'], 4000)]}"
    return _extract_crime_references(combined_text) | _extract_crime_references_via_model(combined_text)


DRAFT_PROMPT_TEMPLATE = """You are drafting the "Your Instructions" paragraphs of a Example Family Law \
Client Care Letter, from real source documents. Do not invent any fact not present \
in the sources below.

--- WITNESS STATEMENT ---
{ws_text}

--- {application_heading} ---
{fl401_text}

--- REFERRER REFERRAL EMAIL ---
{referral_text}

Reply with STRICT JSON only, no markdown fences, no commentary, matching \
exactly this shape:

{{
  "order_types": ["NMO"],
  "respondent_name": "Full Name",
  "client_instructions": [
    "paragraph 1: {application_instruction}",
    "paragraph 2: the latest dated incident, with any crime/CAD reference the source gives",
    "paragraph 3: a concise summary (3-4 sentences) of the pattern of abuse/control the source describes -- in your own words, not a bare list of theme words, and not a restatement of every single incident the witness statement gives; select and summarise, do not transcribe",
    "paragraph 4: a concise summary (2-3 sentences) of the wider pattern and the fear/impact the source describes, in your own words"
  ],
  "latest_incident_reference": "the exact crime/CAD reference number for the SAME incident described in paragraph 2 above, copied character-for-character from the source -- empty string if the source gives none for that specific incident"
}}
{crime_ref_reminder}
Rules: "order_types" values must be from NMO, PSO, CAO, OO, SIO only, matching what \
the sources actually show was applied for -- for a variation/extension/discharge, \
this is the type of the EXISTING order being varied, not a new one. Every \
instructions sentence must be past tense. Do not include witness-statement \
statement-of-truth or contempt-warning wording. If a crime/CAD reference is not \
given, just say the report was made -- do not add a caveat about it not being \
confirmed. "latest_incident_reference" must be the reference for paragraph 2's own \
incident specifically, not a different incident mentioned elsewhere in the source -- \
leave it empty rather than guessing which one it belongs to. If you cannot \
determine a required fact from the sources, use an empty \
string for that field rather than inventing a value. Never state as a fact of your \
own (the firm's) that the client is at risk, in danger, or needs protection -- \
this is always the client's own reported account, not a finding of ours: write \
"you told us you..."/"you said you..."/"you were concerned that..." rather than \
"you are at risk" or "you need protection". Summarise in your own words -- do not \
closely reproduce the witness statement's own sentences or phrasing, and do not \
try to include every incident it describes; pick the incidents that best establish \
the pattern and leave the rest out. A client care letter records the substance of \
what was instructed, not a transcript."""

_APPLICATION_HEADING_FL401 = "FL401 APPLICATION"
_APPLICATION_INSTRUCTION_FL401 = (
    "You instructed us in relation to <order type(s)> against the Respondent, <name>."
)
_APPLICATION_HEADING_FL403 = "FL403 APPLICATION TO VARY, EXTEND OR DISCHARGE AN EXISTING ORDER"
_APPLICATION_INSTRUCTION_FL403 = (
    "You instructed us in relation to your application to vary/extend/discharge "
    "(state whichever the source actually shows, not all three) the existing "
    "<order type(s)> against the Respondent, <name>."
)

_APPLICATION_HEADING_C100 = "C100 APPLICATION UNDER THE CHILDREN ACT 1989"
_APPLICATION_HEADING_C1A = "C1A ALLEGATIONS OF HARM AND DOMESTIC VIOLENCE (SUPPLEMENT TO THE C100)"
_APPLICATION_INSTRUCTION_C100 = (
    "You instructed us in relation to <order type(s)> under the Children Act 1989 against the Respondent, <name>."
)
_APPLICATION_HEADINGS = {
    "FL401": _APPLICATION_HEADING_FL401,
    "FL403": _APPLICATION_HEADING_FL403,
    "C100": _APPLICATION_HEADING_C100,
    "C1A": _APPLICATION_HEADING_C1A,
}
_APPLICATION_INSTRUCTIONS = {
    "FL401": _APPLICATION_INSTRUCTION_FL401,
    "FL403": _APPLICATION_INSTRUCTION_FL403,
    "C100": _APPLICATION_INSTRUCTION_C100,
}
_CHILDREN_NOTE = (
    "\nThe sources include a C100, an application about a child or children under the Children Act 1989. "
    "A C100's printed text lists every order it can ask for, so take \"order_types\" from what the witness "
    "statement and the application's own answers say was applied for{recorded}. In paragraphs 3 and 4, where the "
    "sources describe no pattern of abuse, summarise instead what they say about the child or children and the "
    "concern that led to the application, including any allegations of harm in the C1A.\n"
)


def _application_prompt_parts(facts: dict[str, Any]) -> dict[str, str]:
    "What the drafting prompt says about the application(s), by ``facts[\"application_type\"]`` and"
    kind = str(facts.get("application_type") or "FL401")
    sources = facts.get("application_sources") or [{"form": kind, "text": facts["fl401_text"]}]
    text = sources[0]["text"][: APPLICATION_PROMPT_CHARS.get(sources[0]["form"], 4000)]
    for source in sources[1:]:
        heading = _APPLICATION_HEADINGS.get(source["form"], source["form"])
        text += f"\n\n--- {heading} ---\n{source['text'][: APPLICATION_PROMPT_CHARS.get(source['form'], 4000)]}"
    note = ""
    if any(source["form"] == "C100" for source in sources):
        recorded = [ORDER_LABELS[c] for c in facts.get("recorded_orders") or () if c in CHILDREN_ORDER_CODES]
        said = f" (the matter record names: {', '.join(recorded)})" if recorded else ""
        note = _CHILDREN_NOTE.format(recorded=said)
    return {
        "heading": _APPLICATION_HEADINGS.get(kind, _APPLICATION_HEADING_FL401),
        "text": text,
        "instruction": _APPLICATION_INSTRUCTIONS.get(kind, _APPLICATION_INSTRUCTION_FL401),
        "note": note,
    }




def _escalation_model() -> str:
    "The model a failed draft is redone on: the ``ccl_escalation`` role (``CASEFORGE_MODEL_CCL_ESCALATION``)."
    return model_backend.model_for_role(model_backend.ROLE_CCL_ESCALATION, backend="openrouter")


_PROMPT_ECHO_RE = re.compile(
    r"^\s*paragraph\s*\d\s*:|with any crime/CAD reference the source gives|a concise summary \(\d-\d sentences\)|the latest incident in the brief above", re.IGNORECASE
)


def _echoes_the_prompt(text: str) -> bool:
    "True when a drafted paragraph is the prompt's own placeholder (\"paragraph 2: the latest dated incident...\"),"
    return bool(_PROMPT_ECHO_RE.search(text))


_MISSING_REFERENCE_REMARK_RE = re.compile(
    r"\s*[;,]?\s*(?:but\s+)?(?:there\s+(?:is|was)\s+)?no\s+(?:crime|CAD|police)(?:\s*/\s*CAD)?\s+(?:reference|ref)\b[^.;]*(?=[.;]|$)",
    re.IGNORECASE,
)


def _without_missing_reference_remark(text: str) -> str:
    "A reference the papers do not give is left out of the letter without comment: a"
    return _MISSING_REFERENCE_REMARK_RE.sub("", text)


_EXHIBIT_LABEL_RE = re.compile(r"\s*\((?:exhibits?\s+)?[A-Z]{2,3}/?\d{1,2}\)")


def _invented_numbers(drafted: str, prompt: str, source_refs: set[str]) -> list[str]:
    "Reference-like numbers (five digits or more, however spaced or joined) that the letter states and the papers do"
    squash = lambda text: re.sub(r"[^a-z0-9]", "", text.lower())
    known = squash(prompt) + " " + " ".join(squash(ref) for ref in source_refs)
    found = re.findall(r"(?<![\w£])[A-Za-z]{0,4}\d[\dA-Za-z/-]*(?:\s\d[\dA-Za-z/-]*)*", drafted)
    return sorted({t for t in found if len(re.sub(r"\D", "", t)) >= 5 and squash(t) not in known})


def _attempt_draft(prompt: str, source_refs: set[str], *, model: str | None) -> dict[str, Any]:
    "One generate-and-validate cycle. Raises GatherError on any failure --"
    result = model_backend.run_model(
        model_backend.ROLE_CCL_DRAFT, prompt, backend="openrouter", timeout=90, model=model
    )
    if not result.ok:
        raise GatherError(f"Draft model call failed: {result.attempts[-1].error if result.attempts else 'unknown'}")
    text = result.text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.MULTILINE).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GatherError(f"Draft model did not return valid JSON: {exc}. Raw: {text[:500]!r}") from exc
    order_types = [o for o in parsed.get("order_types", []) if o in ORDER_BLOCK_HEADINGS]
    instructions = parsed.get("client_instructions", [])
    if order_types and isinstance(instructions, list) and instructions:
        order_types += [
            code for code, label in ORDER_LABELS.items()
            if code in ORDER_BLOCK_HEADINGS and code not in order_types and label.lower() in str(instructions[0]).lower()
        ]
    if not order_types or len(instructions) != 4 or not all(instructions):
        raise GatherError(f"Draft model output incomplete: order_types={order_types}, instructions={instructions}")

    instructions = [_EXHIBIT_LABEL_RE.sub("", _without_missing_reference_remark(str(text))) for text in instructions]
    if any(_echoes_the_prompt(str(text)) for text in instructions):
        raise GatherError("Draft gave back the prompt's placeholder instructions, not paragraphs of a letter")

    drafted_text = " ".join(instructions)
    if invented := _invented_numbers(drafted_text, prompt, source_refs):
        raise GatherError(f"Draft states reference(s) that are in none of the client's papers: {invented}")
    dropped_refs = sorted(ref for ref in source_refs if ref not in drafted_text)
    soft: list[str] = []
    if dropped_refs:
        soft.append(f"Draft dropped crime/CAD reference(s) the source states: {dropped_refs}")

    latest_ref = str(parsed.get("latest_incident_reference") or "").strip()
    latest_ref = next((ref for ref in sorted(source_refs, key=len, reverse=True) if latest_ref.startswith(ref)), latest_ref)
    if latest_ref:
        if latest_ref not in source_refs and latest_ref not in _invented_numbers(latest_ref, prompt, source_refs):
            if latest_ref not in instructions[1]:
                soft.append(f"Draft's latest_incident_reference {latest_ref!r} does not appear in paragraph 2")
        elif latest_ref not in source_refs:
            if latest_ref in drafted_text:
                raise GatherError(
                    f"Draft's latest_incident_reference {latest_ref!r} is not a reference the source actually states"
                )
            soft.append(f"Draft named latest_incident_reference {latest_ref!r}, which the source does not state; left out")
        elif latest_ref not in instructions[1]:
            soft.append(f"Draft's latest_incident_reference {latest_ref!r} does not appear in paragraph 2")

    result = {
        "order_types": order_types,
        "respondent_name": parsed.get("respondent_name", ""),
        "client_instructions": instructions,
        "omitted_references": dropped_refs,
    }
    if soft:
        raise ReferenceNotKept("; ".join(soft), result)
    return result


def _draft_with_escalation(prompt: str, source_refs: set[str]) -> dict[str, Any]:
    "The configured model, then the escalation model. A reference one of them dropped never stops the letter:"
    kept: ReferenceNotKept | None = None
    try:
        return _attempt_draft(prompt, source_refs, model=None)
    except ReferenceNotKept as exc:
        kept, primary_error = exc, exc
    except GatherError as exc:
        primary_error = exc
    try:
        return _attempt_draft(prompt, source_refs, model=_escalation_model())
    except ReferenceNotKept as exc:
        return exc.parsed
    except GatherError as escalation_error:
        if kept is not None:
            return kept.parsed
        raise GatherError(
            f"Draft failed on the configured model ({primary_error}) and on the "
            f"escalation model {_escalation_model()} ({escalation_error})"
        ) from escalation_error


def draft_instructions_and_order_types(facts: dict[str, Any]) -> dict[str, Any]:
    application = _application_prompt_parts(facts)
    source_refs = _all_source_crime_references(facts)
    crime_ref_reminder = (
        (
            "\nThe source explicitly states these crime/CAD reference number(s): "
            + ", ".join(sorted(source_refs))
            + ". Wherever the incident each one belongs to is discussed -- paragraph "
            "2 if it is the latest incident, paragraph 3 if it is only mentioned as "
            "part of the wider pattern -- you MUST reproduce that reference verbatim, "
            "character-for-character, in whichever paragraph actually discusses it.\n"
        )
        if source_refs
        else ""
    )
    prompt = DRAFT_PROMPT_TEMPLATE.format(
        ws_text=facts["ws_text"][:8000],
        fl401_text=application["text"],
        referral_text=facts["referral_body_text"][:3000],
        application_heading=application["heading"],
        application_instruction=application["instruction"],
        crime_ref_reminder=application["note"] + crime_ref_reminder,
    )
    return _draft_with_escalation(prompt, source_refs)


DRAFT_PROMPT_TEMPLATE_BRIEF = """You are drafting the "Your Instructions" paragraphs of a Example Family Law \
Client Care Letter. Do not invent any fact not present in the sources below.

--- INCIDENT BRIEF (already extracted from the witness statement, most recent first) ---
{incident_brief}

--- {application_heading} ---
{fl401_text}

--- REFERRER REFERRAL EMAIL ---
{referral_text}

Reply with STRICT JSON only, no markdown fences, no commentary, matching \
exactly this shape:

{{
  "order_types": ["NMO"],
  "respondent_name": "Full Name",
  "client_instructions": [
    "paragraph 1: {application_instruction}",
    "paragraph 2: the latest incident in the brief above, with its crime/CAD reference if the brief gives one",
    "paragraph 3: a concise summary (3-4 sentences) of the pattern of abuse/control the brief describes -- in your own words, not a bare list of theme words, and not a restatement of every single incident; select and summarise, do not transcribe",
    "paragraph 4: a concise summary (2-3 sentences) of the wider pattern and the fear/impact, in your own words"
  ],
  "latest_incident_reference": "the exact crime/CAD reference number for the SAME incident described in paragraph 2 above, copied character-for-character from the brief -- empty string if the brief gives none for that specific incident"
}}
{crime_ref_reminder}
Rules: "order_types" values must be from NMO, PSO, CAO, OO, SIO only, matching what \
the sources actually show was applied for -- for a variation/extension/discharge, \
this is the type of the EXISTING order being varied, not a new one. Every \
instructions sentence must be past tense. Do not include witness-statement \
statement-of-truth or contempt-warning wording. If a crime/CAD reference is not \
given, just say the report was made -- do not add a caveat about it not being \
confirmed. "latest_incident_reference" must be the reference for paragraph 2's own \
incident specifically, not a different incident mentioned elsewhere in the brief -- \
leave it empty rather than guessing which one it belongs to. If you cannot \
determine a required fact from the sources, use an empty \
string for that field rather than inventing a value. Never state as a fact of your \
own (the firm's) that the client is at risk, in danger, or needs protection -- \
this is always the client's own reported account, not a finding of ours: write \
"you told us you..."/"you said you..."/"you were concerned that..." rather than \
"you are at risk" or "you need protection". Summarise in your own words -- do not \
closely reproduce the brief's own wording, and do not try to include every incident \
it describes; pick the incidents that best establish the pattern and leave the \
rest out. A client care letter records the substance of what was instructed, not a \
transcript."""


def build_incident_brief_text(incidents: list[dict[str, Any]]) -> str:
    "Render ``matter_incidents_extraction.extract_incidents()``'s structured"
    if not incidents:
        return "(no dated incidents extracted from the witness statement)"
    ordered = sorted(incidents, key=lambda i: i.get("incident_date") or "", reverse=True)
    lines = []
    for inc in ordered:
        bits = [inc.get("incident_date") or "undated", inc.get("incident_type") or inc.get("summary") or "incident"]
        if inc.get("crime_reference"):
            bits.append(f"crime/CAD reference: {inc['crime_reference']}")
        if inc.get("police_called") is True:
            bits.append("police were called")
        if inc.get("arrest_status"):
            bits.append(inc["arrest_status"])
        if inc.get("bail_status"):
            bits.append(inc["bail_status"])
        lines.append("- " + "; ".join(bits))
    return "\n".join(lines)


def draft_instructions_and_order_types_from_brief(facts: dict[str, Any]) -> dict[str, Any]:
    "Brief-first variant of :func:`draft_instructions_and_order_types` --"
    from matter_incidents_extraction import IncidentExtractionError, extract_incidents

    application = _application_prompt_parts(facts)
    try:
        incidents = extract_incidents(
            fl401_text=facts["fl401_text"], ws_text=facts["ws_text"], referral_text=facts["referral_body_text"]
        )
    except IncidentExtractionError as exc:
        raise GatherError(f"Incident brief extraction failed: {exc}") from exc
    incident_brief = build_incident_brief_text(incidents)
    source_refs = _all_source_crime_references(facts)
    crime_ref_reminder = (
        (
            "\nThe source explicitly states these crime/CAD reference number(s): "
            + ", ".join(sorted(source_refs))
            + ". Wherever the incident each one belongs to is discussed -- paragraph "
            "2 if it is the latest incident, paragraph 3 if it is only mentioned as "
            "part of the wider pattern -- you MUST reproduce that reference verbatim, "
            "character-for-character, in whichever paragraph actually discusses it.\n"
        )
        if source_refs
        else ""
    )
    prompt = DRAFT_PROMPT_TEMPLATE_BRIEF.format(
        incident_brief=incident_brief,
        fl401_text=application["text"],
        referral_text=facts["referral_body_text"][:3000],
        application_heading=application["heading"],
        application_instruction=application["instruction"],
        crime_ref_reminder=application["note"] + crime_ref_reminder,
    )
    return _draft_with_escalation(prompt, source_refs)


def _parse_advice_blocks() -> dict[str, str]:
    text = BLOCK_ADVICE_PATH.read_text(encoding="utf-8")
    blocks: dict[str, str] = {}
    for code, heading in ORDER_BLOCK_HEADINGS.items():
        match = re.search(re.escape(heading) + r"\s*```text\s*(.*?)```", text, re.DOTALL)
        if match:
            blocks[code] = match.group(1).strip()
    return blocks


def build_client_advice(order_types: list[str]) -> list[dict[str, Any]]:
    "Assemble ClientAdvice verbatim from the house block file -- never model-generated."
    blocks = _parse_advice_blocks()
    advice: list[dict[str, Any]] = []
    for code in order_types:
        block_text = blocks.get(code)
        if not block_text:
            raise GatherError(advice_missing_message([f"{ORDER_LABELS.get(code, code)} ({code})"]))
        lines = [ln for ln in block_text.splitlines() if ln.strip()]
        for line in lines:
            is_heading = line == lines[0] or bool(_ADVICE_HEADING_RE.match(line))
            advice.append({"text": line, "bold": bool(is_heading)})
    return advice


def _lexcel_docs_folder(client_name: str, folder: MatterFolder, access_token: str | None) -> str:
    "The client's ``Lexcel-Docs-SURNAME`` folder (full path), made when the client has none yet."
    at_front = replace(folder, source_path="")
    path = _subfolder_path(client_name, at_front, "lexcel_docs", "Lexcel-Docs", access_token or graph_files.token())
    try:
        graph_files.list_children(path, access_token)
    except Exception:
        parent, _, name = path.rpartition("/")
        graph_files.create_folder(parent, name, access_token)
    return path


def _save_pdf_beside(word_path: str, access_token: str | None) -> dict[str, str]:
    "The PDF of a Word letter already in OneDrive (Graph's own conversion), saved beside it. A PDF already"
    import tempfile
    import urllib.error

    pdf_path = word_path.rsplit(".", 1)[0] + ".pdf"
    with tempfile.TemporaryDirectory(prefix="caseforge-ccl-pdf-") as tmp:
        local = Path(tmp) / pdf_path.rsplit("/", 1)[-1]
        graph_files.convert_to_pdf(word_path, local, access_token)
        try:
            uploaded = graph_files.upload(local, pdf_path, access_token=access_token, conflict_behavior="fail")
        except urllib.error.HTTPError as exc:
            if exc.code != 409:
                raise
            return {"name": local.name, "path": pdf_path, "item_id": "", "web_url": "", "note": "already there"}
    return {"name": local.name, "path": pdf_path, "item_id": str(uploaded.get("id") or ""), "web_url": str(uploaded.get("webUrl") or "")}


def finalise_and_send_pack(
    *,
    client_name: str,
    client_email: str,
    respondent_name: str,
    uploaded_word_item: dict[str, Any],
    dest_path: str,
    matter_id: str = "",
    second_envelope: bool = False,
) -> dict[str, Any]:
    "PDF conversion + Documenso envelope + AI DRAFTED Outlook draft for a"
    if not ccl_finalise.documenso_envelopes.api_enabled():
        raise RuntimeError("DOCUMENSO_API_ENABLED is not set to 1 -- Documenso envelope creation is required for every CCL pack.")
    item = {
        "drive_id": ccl_finalise.clean_text((uploaded_word_item.get("parentReference") or {}).get("driveId")),
        "item_id": ccl_finalise.clean_text(uploaded_word_item.get("id")),
        "path": dest_path,
        "name": ccl_finalise.clean_text(uploaded_word_item.get("name")) or Path(dest_path).name,
    }
    access_token = graph_files.token()
    pdf_bytes = ccl_finalise.convert_word_pdf(item, access_token)
    ccl_pdf_name = ccl_finalise.safe_filename(re.sub(r"\.docx$", ".pdf", item["name"], flags=re.IGNORECASE))
    saved_pdf = ccl_finalise.save_pdf_copy(item, pdf_name=ccl_pdf_name, pdf_bytes=pdf_bytes, access_token=access_token)

    case_title = f"{client_name} v {respondent_name}" if respondent_name else client_name
    ccl_document = (re.sub(r"\.pdf$", "", ccl_pdf_name, flags=re.IGNORECASE), pdf_bytes)
    matter_id = str(matter_id or "").strip()
    if matter_id and not second_envelope:
        existing = ccl_finalise.documenso_envelopes.find_existing_envelope_by_matter(matter_id, "CCL")
        if existing:
            raise RuntimeError(
                f"A CCL Documenso envelope for this matter already exists on record "
                f"(status {existing.get('status')!r}, created {existing.get('created_utc')!r}); "
                "a second one is not made."
            )
    try:
        envelope = ccl_finalise.documenso_envelopes.create_multi_document_envelope(
            title=ccl_document[0],
            documents=[ccl_document],
            recipient_name=client_name,
            recipient_email=client_email,
            external_id=matter_id,
            document_type="CCL",
        )
        ccl_finalise.documenso_envelopes.record_open_envelopes([envelope])
    except Exception as exc:
        ccl_finalise.documenso_envelopes.record_failure_telemetry(exc, documents=1, stage="ccl-finalise")
        raise
    signing_links_html = ccl_finalise.documenso_envelopes.signing_links_paragraph_html([envelope])

    draft_payload = ccl_finalise.build_draft_payload(
        client_name=client_name,
        client_email=client_email,
        case_title=case_title,
        word_path=dest_path,
        signing_links_html=signing_links_html,
    )
    mail_client = ccl_finalise.graph_mail_client_from_env()
    created = post_draft_payload(mail_client, draft_payload, matter_id=matter_id, client_name=client_name, source="ccl")

    return {
        "draft_id": ccl_finalise.clean_text(created.get("id")),
        "draft_web_link": ccl_finalise.clean_text(created.get("webLink")),
        "subject": ccl_finalise.clean_text(draft_payload.get("subject")),
        "attachment_names": [ccl_finalise.clean_text(row.get("name")) for row in draft_payload.get("attachments") or []],
        "saved_pdf": saved_pdf,
        "documenso_envelopes": [envelope.summary()],
    }


STALE_REFERRAL_DAYS = 7


def _referral_age_days(facts: dict[str, Any]) -> float | None:
    "Days since the referrer referral, or None if undeterminable --"
    raw = str(facts.get("referral_received_utc") or "")
    if not raw:
        return None
    try:
        received = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if received.tzinfo is None:
        received = received.replace(tzinfo=dt.timezone.utc)
    return (dt.datetime.now(dt.timezone.utc) - received).total_seconds() / 86400


RECIPIENT_CHECK_MARKER = "client email address not confirmed"


def _confirmed_emails(matter_id: str) -> list[str]:
    "Addresses a person confirmed as this matter's client's own; none when unreadable."
    try:
        from onboarding.pipeline.email_confirmation import confirmed_addresses

        return confirmed_addresses(matter_id) if matter_id else []
    except Exception:
        return []


def build_and_save(
    client_name: str,
    *,
    dry_run: bool = False,
    force: bool = False,
    matter_id: str = "",
    recipient_confirmed: bool = False,
    folder: MatterFolder,
    save_as: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    "`folder`: the client's matter folder (`MatterFolder`, from the client care letter step)."
    facts = gather_client_facts(client_name, folder)

    if facts.get("application_type") != "FL403" and not force:
        age_days = _referral_age_days(facts)
        if age_days is not None and age_days > STALE_REFERRAL_DAYS:
            return {
                "status": "blocked",
                "reason": (
                    f"{client_name}: referral is {age_days:.1f} days old, over the "
                    f"{STALE_REFERRAL_DAYS}-day safe-to-send window -- needs a human "
                    "decision on whether this client is still current, not an "
                    "automatic send"
                ),
            }

    client_email, client_address = folder.client_email.strip(), folder.client_address.strip()
    if gap := matter_record_problem(folder):
        raise GatherError(f"{client_name}: {gap}")

    from recipient_identity import NEEDS_CONFIRMATION, REFUSE, check_client_recipient
    from clientdb_sql import client_email_owner_lookup

    address_check = check_client_recipient(
        expected_names=[client_name],
        addresses=[client_email],
        owner_lookup=client_email_owner_lookup([client_email]),
        expected_matter_id=str(folder.matter_id or ""),
        confirmed_addresses=_confirmed_emails(str(folder.matter_id or "")),
    )
    address_warning = (
        str(address_check.reason or "")
        if address_check.decision in (NEEDS_CONFIRMATION, REFUSE) and not recipient_confirmed
        else ""
    )

    forms = [source["form"] for source in facts.get("application_sources") or []] or [str(facts.get("application_type") or "FL401")]
    if missing := missing_advice_blocks(possible_order_types(forms, tuple(facts.get("recorded_orders") or ()))):
        raise GatherError(f"{client_name}: {advice_missing_message(missing)}")

    draft = draft_instructions_and_order_types(facts)
    client_advice = build_client_advice(draft["order_types"])

    address_lines = split_free_text_address(client_address)

    _arrival = None
    try:
        _ref = str(facts["our_ref"] or "").strip().upper()
        if field_shapes.looks_like_caseforge_company_reference(_ref):
            _arrival = dt.date(2000 + int(_ref[:2]), int(_ref[2:4]), int(_ref[4:6]))
    except (KeyError, ValueError):
        _arrival = None
    from documents.letters import dating as _dating

    _letter_on, _ = _dating.letter_date("opening", london_today(), arrival=_arrival)
    from onboarding.pipeline import letter_options as _letter_options

    _options = _letter_options.current()
    _chosen = _options.letter_date
    if _options.dated_today:
        _letter_on = london_today()
    elif _chosen is not None:
        try:
            _letter_on = _dating.chosen_date("opening", _chosen, london_today(), arrival=_arrival)
        except ValueError as exc:
            return {"status": "blocked", "reason": str(exc).rstrip(".")}
    data = {
        "ClientName": client_name,
        "ClientAddressLine1": address_lines[0],
        "ClientAddressLine2": address_lines[1],
        "ClientAddressLine3": address_lines[2],
        "ClientAddressLine4": address_lines[3],
        "ClientEmail": client_email,
        "ClientSalutation": letterhead.salutation_for_name(client_name),
        "InternalCaseReferenceNumber": facts["our_ref"],
        "CurrentDate": letterhead.current_london_date(_letter_on),
        "ClientInstructions": draft["client_instructions"],
        "ClientAdvice": client_advice,
    }

    out_dir = REPO_ROOT / "tmp" / "ccl-pipeline" / facts["surname"]
    raw = out_dir / "raw.docx"
    flat = out_dir / "flat.docx"
    populate_docx_template(str(CCL_TEMPLATE_PATH), str(raw), data)
    flatten_content_controls(raw, flat)
    post_process(flat)
    from documents import doc_properties

    doc_properties.stamp_file(flat, when=doc_properties.moment_on(_letter_on), created=True)

    lint_result = lint_file(flat, anchor_date=None if _options.dated_today else _arrival)
    if not lint_result.passed():
        return {"status": "blocked", "reason": "lint failed", "lint": lint_result.__dict__, "data": data}

    application_paths = [source["path"] for source in facts.get("application_sources") or []] or [facts["fl401_path"]]
    audit_result = run_audit(ccl_docx=flat, source_paths=[*application_paths, facts.get("ws_read_path") or facts["ws_path"]])
    issues = list(getattr(audit_result, "issues", []) or [])
    hard = [i for i in issues if i.severity == "blocker" and i.code not in UNVERIFIED_AUDIT_CODES]
    if hard:
        return {"status": "blocked", "reason": "audit found a blocker", "audit": audit_result.to_dict(), "data": data}
    audit_notes = [
        {"code": i.code, "message": i.message, "location": i.location}
        for i in issues
        if i.severity == "blocker" and i.code in UNVERIFIED_AUDIT_CODES
    ]

    if dry_run:
        return {"status": "dry-run-ok", "flat_path": str(flat), "data": data, **({"address_warning": address_warning} if address_warning else {})}

    file_name = f"Client Care Letter - Opening - {facts['surname']}.docx"
    leaf = save_as(file_name) if save_as else file_name
    dest = f"{_lexcel_docs_folder(client_name, folder, None)}/{leaf}"
    import urllib.error

    try:
        uploaded = graph_files.upload(flat, dest, conflict_behavior="fail")
    except urllib.error.HTTPError as exc:
        if exc.code != 409:
            raise
        return {"status": "blocked", "reason": "a client care letter with this name is already in the folder; it was not replaced", "saved_path": dest, "data": data}
    result: dict[str, Any] = {"status": "done", "saved_path": dest, "data": data}
    if audit_notes:
        result["audit_notes"] = audit_notes
    if address_warning:
        result["address_warning"] = address_warning

    try:
        result["finalise"] = {"saved_pdf": _save_pdf_beside(dest, None), "skipped": "no signing envelope and no email draft"}
    except Exception as exc:
        result["finalise"] = {"skipped": "no signing envelope and no email draft"}
        result["finalise_error"] = f"{type(exc).__name__}: {exc}"

    return result



CCL_EXCLUDED_CLIENTS_PATH = REPO_ROOT / "telemetry" / "ccl-pipeline" / "excluded-clients.json"


def _load_excluded_clients() -> dict[str, str]:
    "name -> reason. A deliberate, indefinite skip -- \"don't draft a CCL"
    if not CCL_EXCLUDED_CLIENTS_PATH.exists():
        return {}
    try:
        data = json.loads(CCL_EXCLUDED_CLIENTS_PATH.read_text(encoding="utf-8"))
        return dict(data.get("clients") or {})
    except (json.JSONDecodeError, OSError):
        return {}


def _save_excluded_clients(clients: dict[str, str]) -> None:
    CCL_EXCLUDED_CLIENTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    CCL_EXCLUDED_CLIENTS_PATH.write_text(
        json.dumps(
            {"clients": clients, "updated_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")},
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )


def exclude_client(client_name: str, *, reason: str) -> None:
    clients = _load_excluded_clients()
    clients[client_name] = reason
    _save_excluded_clients(clients)


def unexclude_client(client_name: str) -> None:
    clients = _load_excluded_clients()
    clients.pop(client_name, None)
    _save_excluded_clients(clients)


def _names_a_ccl(name: str) -> bool:
    lowered = str(name or "").lower()
    return ("care letter" in lowered or "ccl" in lowered) and "clos" not in lowered


def _ccl_in_matter_folder(folder: MatterFolder, access_token: str) -> bool:
    "``ccl_already_exists`` for a client in another Caseflow book."
    listing = graph_files.list_children(folder.path, access_token)
    if any(_names_a_ccl(it.get("name")) for it in listing.get("value", []) if not it.get("folder")):
        return True
    subs = [
        str(it.get("name") or "")
        for it in listing.get("value", [])
        if "folder" in it and graph_files.folder_kind(str(it.get("name") or ""), folder.surname).kind in ("clients_docs", "lexcel_docs")
    ]
    for sub in subs:
        try:
            items = graph_files.list_children(f"{folder.path}/{sub}", access_token).get("value", [])
        except Exception:
            continue
        if any(_names_a_ccl(it.get("name")) for it in items):
            return True
    return False


def ccl_already_exists(client_name: str, *, access_token: str, folder: MatterFolder) -> bool:
    "True if a CCL already exists anywhere it would realistically be filed: any file named as a care"
    return _ccl_in_matter_folder(folder, access_token)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reason", default="", help="With --exclude: why, for the audit trail")
    parser.add_argument("--exclude", metavar="CLIENT", help="Never draft a CCL for this client, indefinitely, until --unexclude")
    parser.add_argument("--unexclude", metavar="CLIENT", help="Remove a client from the exclude list")
    parser.add_argument("--list-excluded", action="store_true", help="Print the current exclude list")
    args = parser.parse_args(argv)

    if args.exclude:
        exclude_client(args.exclude, reason=args.reason or "excluded by operator")
        print(json.dumps({"excluded": args.exclude}, indent=2))
        return 0

    if args.unexclude:
        unexclude_client(args.unexclude)
        print(json.dumps({"unexcluded": args.unexclude}, indent=2))
        return 0

    if args.list_excluded:
        print(json.dumps(_load_excluded_clients(), indent=2, sort_keys=True))
        return 0

    parser.error("one of --exclude, --unexclude or --list-excluded is required; a letter is made through Caseflow's "
                 f"{step_ref('ccl')} (tools/onboarding/pipeline/make_ccl.py)")
    return 2


if __name__ == "__main__":
    sys.exit(main())
