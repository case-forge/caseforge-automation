
from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
from collections.abc import Iterable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from agents import documenso_envelopes as denv
from agents import documenso_form_titles as form_titles
from agents import job_queue
from billing import billing_items
from billing import letter_notes
from vergil import client_edits
import graph_files
import monitoring.telegram_secretary_alert as telegram_secretary_alert
import ops_db

JOB_TYPE = "documenso-document-completed"
JOB_SCHEMA = "caseforge.documenso-document-completed.job.v1"


def idempotency_key(document_id: str) -> str:
    from mail_intake.core import sha256_hex

    return f"{JOB_TYPE}:{sha256_hex(document_id)}"


LEXCEL_FOLDER_TEMPLATE = "Lexcel-Docs-{surname}"

CLIENTS_DOCS_FOLDER_TEMPLATE = "Client's-Docs-{surname}"
PRELIM_FOLDER_TEMPLATE = "Preliminary-Docs-{surname}"
LOA_TITLE_PREFIX = "letter of authority"
WS_TITLE_PREFIX = "witness statement"
LAA_DECLARATION_TITLE_PREFIX = ("legal aid declaration", "legal aid application")
LAA_DECLARATION_FILENAME = "Signed-Legal-Aid-Declaration-{surname}.pdf"
LAA_FOLDER_FALLBACK_BASE = "Correspondence-with-LAA"
MAX_SAME_NAME = 50

CCL_TITLE_PREFIX = "client care letter"

OTHER_LEXCEL_TITLE_PREFIXES = ("terms of business", "privacy notice")


_WS_TITLE_RE = re.compile(r"^ws(?P<number>\d*)(?=[\s._-]|$)", re.I)
DOCUMENSO_MARK = "documenso"


def statement_number(title: str) -> str:
    found = _WS_TITLE_RE.match(str(title or "").strip())
    return found.group("number") if found else ""


def classify_completed_envelope(title: str) -> dict[str, Any]:
    key = str(title or "").strip().lower()
    if key.startswith(CCL_TITLE_PREFIX):
        return {
            "kind": "ccl",
            "destination": "lexcel",
            "flag": "ccl_filed",
            "bill_items": [
                ("Client Care Letter", "routine_letter_out"),
                ("Terms of Business", "routine_letter_out"),
                ("Privacy Notice", "routine_letter_out"),
            ],
        }
    if key.startswith(OTHER_LEXCEL_TITLE_PREFIXES):
        return {"kind": "other", "destination": "lexcel", "flag": None, "bill_items": []}
    if key.startswith(LOA_TITLE_PREFIX):
        return {"kind": "loa", "destination": "prelim", "flag": None, "bill_items": [("Letter of Authority", "routine_letter_in")]}
    if key.startswith(WS_TITLE_PREFIX):
        return {"kind": "ws", "destination": "clients_docs", "flag": None, "bill_items": [("Witness Statement", "routine_letter_in")]}
    ws_title = _WS_TITLE_RE.match(key)
    if ws_title:
        later = {"ws_number": ws_title.group("number")} if ws_title.group("number") else {}
        return {"kind": "ws", "destination": "clients_docs", "flag": None, "bill_items": [("Witness Statement", "routine_letter_in")], **later}
    form = form_titles.form_kind(key)
    if form == "ncf":
        return {"kind": "ncf", "destination": "clients_docs", "flag": None, "bill_items": [("New Client Form", "routine_letter_in")]}
    if form == "rif":
        return {"kind": "rif", "destination": "clients_docs", "flag": None, "bill_items": [(form_titles.OPPONENT_FORM, "routine_letter_in")]}
    if form == "laif":
        return {"kind": "laif", "destination": "clients_docs", "flag": None, "bill_items": [(form_titles.LEGAL_AID_FORM, "routine_letter_in")]}
    if key.startswith(LAA_DECLARATION_TITLE_PREFIX):
        return {"kind": "laa_declaration", "destination": "laa", "flag": None, "bill_items": [("Legal Aid Declaration", "routine_letter_in")]}
    label = str(title or "").strip().rsplit(".", 1)[0] or "document"
    return {"kind": "other", "destination": "clients_docs", "flag": None, "bill_items": [(label, "routine_letter_in")]}


CCL_WORK_ID = "ccl:opening"
_CCL_PACK_SUFFIXES = {"Client Care Letter": "", "Terms of Business": ":terms", "Privacy Notice": ":privacy"}


def billing_work_id(kind: str, doc_label: str, document_id: str, position: int) -> str:
    if kind == "ccl" and doc_label in _CCL_PACK_SUFFIXES:
        return f"{CCL_WORK_ID}{_CCL_PACK_SUFFIXES[doc_label]}"
    document = str(document_id or "").strip()
    return f"documenso:{document}:{position}"[:64] if document else ""


def _surname_for_folder(client_folder: str) -> str:
    from folder_surname import derive_surname

    return derive_surname(client_folder)


def resolve_client_folder_for_matter(matter_id: str, *, db_path: str | None = None) -> str:
    if db_path is None:
        import agwu

        result = agwu.resolve_folder(matter_id, caller="documenso_webhook_worker.resolve_client_folder_for_matter")
        if result.status == "not_found":
            return ""
        return ops_db.folder_name_from_path(result.matter_folder_path)
    roots = ops_db.find_matter_onedrive_roots(matter_id=matter_id, limit=1, db_path=db_path)
    if not roots:
        return ""
    return str(roots[0].get("matter_folder_name") or "")


NO_LIVE_FILING_BOOK = "no_live_filing_book"


class FilingRootBlocked(Exception):
    pass


def recorded_matter_folder(matter_id: str) -> str:
    from onboarding.pipeline import load_context

    try:
        return load_context(matter_id).folder_path
    except Exception as exc:
        print(f"[documenso-webhook-worker] matter record unreadable: {type(exc).__name__}", file=sys.stderr)
        return ""


def has_standard_structure(path: str, client_folder: str) -> bool:
    from onboarding.pipeline import live_path

    root = live_path(path)
    token = graph_files.token()
    leaf = existing_leaf(root, PRELIM_FOLDER_TEMPLATE, _surname_for_folder(client_folder), token)
    return _graph_path_exists(f"{root}/{leaf}", token)


def filing_book(path: str, client_folder: str) -> str:
    from onboarding.pipeline import live_relative

    parts = live_relative(path).split("/")
    if len(parts) != 2 or not parts[1]:
        return ""
    return parts[0] if has_standard_structure(path, client_folder) else ""


def filing_root_for_matter(matter_id: str, client_folder: str, *, db_path: str | None = None) -> str:
    from onboarding.pipeline import live_path, live_relative

    if db_path is None:
        import agwu

        path = agwu.resolve_folder(matter_id, caller="documenso_webhook_worker.filing_root_for_matter").matter_folder_path
    else:
        roots = ops_db.find_matter_onedrive_roots(matter_id=matter_id, limit=1, db_path=db_path)
        path = str(roots[0].get("matter_folder_path") or "") if roots else ""
    if not filing_book(path, client_folder):
        raise FilingRootBlocked(NO_LIVE_FILING_BOOK)
    recorded = live_relative(recorded_matter_folder(matter_id))
    if not recorded:
        raise FilingRootBlocked("matter_folder_not_recorded")
    if recorded != live_relative(path):
        raise FilingRootBlocked("matter_folder_mismatch")
    return live_path(path)


def _graph_path_exists(path: str, access_token: str) -> bool:
    try:
        graph_files.metadata(path, access_token=access_token)
        return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise
    except Exception as exc:
        text = str(exc).lower()
        if "404" in text or "notfound" in text or "itemnotfound" in text:
            return False
        raise


def _ensure_folder_path(folder_path: str, access_token: str) -> None:
    parent = ""
    for part in [segment for segment in folder_path.split("/") if segment]:
        current = f"{parent}/{part}" if parent else part
        if not _graph_path_exists(current, access_token):
            try:
                graph_files.create_folder(parent, part, access_token=access_token)
            except RuntimeError as exc:
                if "already exists" not in str(exc).lower():
                    raise
        parent = current


def looks_like_pdf(data: bytes) -> bool:
    return data.startswith(b"%PDF-") and b"%%EOF" in data[-2048:]


def _download_signed_items(document_id: str, token: str) -> bytes:
    from pypdf import PdfReader, PdfWriter

    envelope = denv.read_envelope(document_id, token=token)
    items = sorted(
        (row for row in envelope.get("envelopeItems") or [] if isinstance(row, dict) and row.get("id")),
        key=lambda row: int(row.get("order") or 0),
    )
    if not items:
        raise denv.DocumensoError("Documenso envelope has no items to download; nothing filed")
    writer = PdfWriter()
    for item in items:
        status, data = denv._http_request(
            "GET",
            f"{denv.base_url()}/api/v2/envelope/item/{item['id']}/download?version=signed",
            headers={"Authorization": f"Bearer {token}"},
            body=None,
            timeout=denv._timeout(),
        )
        if status >= 300:
            raise denv.DocumensoError(f"Documenso signed-PDF item download failed: HTTP {status}")
        if not looks_like_pdf(data):
            raise denv.DocumensoError(f"Documenso item download is not a complete PDF ({len(data)} bytes); nothing filed")
        for page in PdfReader(io.BytesIO(data)).pages:
            writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def download_signed_pdf(document_id: str, token: str) -> bytes:
    status, data = denv._http_request(
        "GET",
        f"{denv.base_url()}/api/v1/documents/{document_id}/download",
        headers={"Authorization": f"Bearer {token}"},
        body=None,
        timeout=denv._timeout(),
    )
    if status == 400 and b"does not support items" in (data or b""):
        return _download_signed_items(document_id, token)
    if status >= 300:
        raise denv.DocumensoError(f"Documenso signed-PDF download failed: HTTP {status}")
    if not looks_like_pdf(data):
        try:
            link = str(json.loads(data).get("downloadUrl") or "")
        except (ValueError, AttributeError):
            link = ""
        if not link or urllib.parse.urlparse(link).netloc != urllib.parse.urlparse(denv.base_url()).netloc:
            raise denv.DocumensoError("Documenso download returned neither a PDF nor a download link on its own host")
        status, data = denv._http_request("GET", link, headers={}, body=None, timeout=denv._timeout())
        if status >= 300:
            raise denv.DocumensoError(f"Documenso signed-PDF link download failed: HTTP {status}")
    if not looks_like_pdf(data):
        raise denv.DocumensoError(f"Documenso download is not a complete PDF ({len(data)} bytes); nothing filed")
    return data


def _add_signing_lines(path: Path) -> None:
    from documents import ws_cleanup

    try:
        ws_cleanup.add_signing_block(path, path)
    except ws_cleanup.CleanupError as exc:
        print(f"documenso_webhook_worker: signing lines not added to the Word copy: {exc}", file=sys.stderr)


def copy_approved_ws_docx(root: str, surname: str, access_token: str) -> bool:
    name = f"WS.{surname}.docx"
    source = f"{root}/{existing_leaf(root, PRELIM_FOLDER_TEMPLATE, surname, access_token)}/{name}"
    target = f"{root}/{existing_leaf(root, CLIENTS_DOCS_FOLDER_TEMPLATE, surname, access_token)}/{name}"
    tmp = Path(tempfile.mkdtemp()) / name
    try:
        graph_files.download(source, tmp, access_token)
        _add_signing_lines(tmp)
        graph_files.upload(tmp, target, access_token, conflict_behavior="fail")
        return True
    except Exception as exc:
        print(f"documenso_webhook_worker: Word statement not copied to Client's Docs: {type(exc).__name__}", file=sys.stderr)
        return False
    finally:
        tmp.unlink(missing_ok=True)


def _child_names(folder_path: str, access_token: str, *, folders: bool) -> list[str]:
    try:
        listing = graph_files.list_children(folder_path, access_token=access_token)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        raise
    kind = "folder" if folders else "file"
    return [str(i.get("name") or "") for i in (listing.get("value") or []) if kind in i]


def laa_folder_leaf(root: str, surname: str, access_token: str) -> str:
    children = _child_names(root, access_token, folders=True)
    names = graph_files.folders_of_kind(children, "correspondence_laa")
    own = [n for n in names if graph_files.folder_kind(n, surname).suffix]
    if own:
        return own[0]
    if len(names) == 1:
        return names[0]
    if names:
        raise FilingRootBlocked("laa_folder_ambiguous")
    return f"{LAA_FOLDER_FALLBACK_BASE}-{surname}"


_TEMPLATE_KINDS = {
    LEXCEL_FOLDER_TEMPLATE: "lexcel_docs",
    CLIENTS_DOCS_FOLDER_TEMPLATE: "clients_docs",
    PRELIM_FOLDER_TEMPLATE: "preliminary_docs",
}


def existing_leaf(root: str, template: str, surname: str, access_token: str) -> str:
    canonical = template.format(surname=surname)
    try:
        names = _child_names(root, access_token, folders=True)
    except Exception:
        return canonical
    return graph_files.folder_for_kind(names, _TEMPLATE_KINDS[template], surname, canonical)


def free_filename(folder_path: str, filename: str, access_token: str, *, avoid: Iterable[str] = ()) -> str:
    taken = {n.lower() for n in _child_names(folder_path, access_token, folders=False)} | {n.lower() for n in avoid}
    stem, dot, ext = filename.rpartition(".")
    if not dot:
        stem, ext = filename, ""
    suffix = f".{ext}" if ext else ""
    for n in range(0, MAX_SAME_NAME + 1):
        candidate = filename if n == 0 else f"{stem}-{DOCUMENSO_MARK}{'' if n == 1 else f'-{n}'}{suffix}"
        if candidate.lower() not in taken:
            return candidate
    raise FilingRootBlocked("too_many_signed_copies")


def write_signed_file(*, folder_path: str, filename: str, content_bytes: bytes, **kwargs: Any) -> dict[str, Any]:
    access_token = kwargs.get("access_token") or graph_files.token()
    conflict = str(kwargs.get("conflict_behavior") or "fail")
    _ensure_folder_path(folder_path, access_token)
    tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
    try:
        tmp.write(content_bytes)
        tmp.close()
        return graph_files.upload(Path(tmp.name), f"{folder_path}/{filename}", access_token, conflict_behavior=conflict) or {}
    finally:
        try:
            Path(tmp.name).unlink(missing_ok=True)
        except Exception:
            pass


def record_in_case_flow(
    matter_id: str, kind: str, destination_folder: str, filename: str, item: dict[str, Any] | None, share_link: str,
    *, db_path: str | None = None, signed_at: str = "",
) -> None:
    from onboarding import pipeline
    from onboarding.pipeline import markers

    if kind == "laa_declaration":
        from onboarding.pipeline import legal_aid_declaration

        legal_aid_declaration.record_signed(matter_id, item, share_link, filename=filename, db_path=db_path)
        return
    if kind in ("ws", "ws-later"):
        end_amendment_links(matter_id)
    if kind not in pipeline.FILED_STEPS:
        return
    leaf = destination_folder.rsplit("/", 1)[-1]
    pipeline.record_filed(matter_id, kind, f"{filename} in {leaf}", db_path=db_path)
    if kind == "loa":
        markers.record_filed(matter_id, "loa", item, share_link, db_path=db_path, signed_at=signed_at)
    elif kind == "ws":
        markers.record_filed(matter_id, "initial_ws", item, share_link, db_path=db_path, signed_at=signed_at)
        read_facts_after_filing(matter_id)


def end_amendment_links(matter_id: str) -> None:
    try:
        from amend_board import links

        ended = links.mark_signed(matter_id)
        print(f"[documenso-webhook-worker] matter {matter_id} signed: {ended} amendment link(s) ended", file=sys.stderr)
    except Exception as exc:
        print(f"[documenso-webhook-worker] amendment links not ended for matter {matter_id}: {type(exc).__name__}: {exc}", file=sys.stderr)


def read_facts_after_filing(matter_id: str) -> None:
    try:
        from onboarding import pipeline

        import matter_fact_extraction

        matter_fact_extraction.fact_sheet_for(pipeline.load_context(str(matter_id)))
    except Exception as exc:
        print(f"[documenso-webhook-worker] fact sheet not made for matter {matter_id}: {type(exc).__name__}", file=sys.stderr)


def _fetch_signed(document_id: str) -> tuple[str, bytes, dict[str, Any], str]:
    token = denv.api_token()
    document = denv._api("GET", f"/api/v1/documents/{document_id}", token=token)
    status = str(document.get("status") or "").upper()
    if status != "COMPLETED":
        raise denv.DocumensoError(f"Documenso document {document_id} is {status or 'of unknown status'}, not COMPLETED")
    pdf_bytes = download_signed_pdf(document_id, token)
    title = str(document.get("title") or f"{document_id}.pdf")
    return token, pdf_bytes, classify_completed_envelope(title), title


def wanted_filename(classification: dict[str, Any], title: str, client_folder: str) -> str:
    kind = classification["kind"]
    surname = _surname_for_folder(client_folder)
    if kind == "loa":
        return f"Letter-of-Authority-{surname}.pdf"
    if kind == "ws":
        return f"WS{statement_number(title)}.{surname}.pdf"
    if kind == "laa_declaration":
        return LAA_DECLARATION_FILENAME.format(surname=surname)
    filename = Path(title).name
    return filename if filename.lower().endswith(".pdf") else f"{filename}.pdf"


def _filed_before(job: dict[str, Any] | None) -> tuple[str, str, dict[str, Any]] | None:
    filed = dict((job or {}).get("state") or {}).get("filed")
    if isinstance(filed, dict) and filed.get("folder") and filed.get("filename"):
        return str(filed["folder"]), str(filed["filename"]), dict(filed.get("item") or {})
    return None


def _remember_filed(job: dict[str, Any] | None, folder: str, filename: str, item: dict[str, Any], db_path: str | None) -> None:
    job_id = str((job or {}).get("job_id") or "")
    if not job_id:
        return
    state = {**dict((job or {}).get("state") or {}), "filed": {"folder": folder, "filename": filename, "item": item}}
    job["state"] = state
    try:
        job_queue.update_job(
            job_id,
            state=state,
            event_type="filed",
            event_message=f"Filed signed PDF to {folder}/{filename}",
            db_path=db_path,
        )
    except Exception as exc:
        print(f"[documenso-webhook-worker] filing not recorded on job {job_id}: {type(exc).__name__}", file=sys.stderr)


def _file_signed(
    classification: dict[str, Any], title: str, pdf_bytes: bytes, client_folder: str, root: str, access_token: str,
    *, job: dict[str, Any] | None = None, db_path: str | None = None, matter_id: str = "", document_id: str = "",
) -> tuple[str, str, dict[str, Any]]:
    earlier = _filed_before(job)
    if earlier:
        return earlier

    destination_template = {
        "lexcel": LEXCEL_FOLDER_TEMPLATE,
        "prelim": PRELIM_FOLDER_TEMPLATE,
    }.get(classification["destination"], CLIENTS_DOCS_FOLDER_TEMPLATE)
    destination_folder = "{root}/{leaf}".format(
        root=root,
        leaf=existing_leaf(root, destination_template, _surname_for_folder(client_folder), access_token),
    )
    if classification["destination"] == "laa":
        destination_folder = f"{root}/{laa_folder_leaf(root, _surname_for_folder(client_folder), access_token)}"
    wanted = wanted_filename(classification, title, client_folder)

    refused: list[str] = []
    for _ in range(MAX_SAME_NAME + 1):
        filename = free_filename(destination_folder, wanted, access_token, avoid=refused)
        try:
            filed_item = write_signed_file(
                folder_path=destination_folder,
                filename=filename,
                content_bytes=pdf_bytes,
                access_token=access_token,
                conflict_behavior="fail",
            )
        except urllib.error.HTTPError as exc:
            if exc.code != 409:
                raise
            refused.append(filename)
            continue
        break
    else:
        raise FilingRootBlocked("too_many_signed_copies")
    _remember_filed(job, destination_folder, filename, filed_item, db_path)
    _record_provenance(matter_id, classification, document_id, filed_item, f"{destination_folder}/{filename}", pdf_bytes, db_path)
    if classification["kind"] == "ws" and not classification.get("ws_number"):
        copy_approved_ws_docx(root, _surname_for_folder(client_folder), access_token)
    return destination_folder, filename, filed_item


def _record_provenance(
    matter_id: str, classification: dict[str, Any], document_id: str, item: dict[str, Any] | None, path: str, pdf_bytes: bytes,
    db_path: str | None,
) -> None:
    try:
        from onboarding.pipeline import provenance

        number = str(classification.get("ws_number") or "")
        provenance.record_saved_file(
            matter_id, source=provenance.SOURCE_DOCUMENSO, kind=f"{classification['kind']}{number}",
            round_no=int(number) if number.isdigit() else 0, document_id=document_id, item=item, path=path,
            data=pdf_bytes, saved_by="documenso_webhook_worker", db_path=db_path,
        )
    except Exception as exc:
        print(f"[documenso-webhook-worker] provenance not recorded: {type(exc).__name__}", file=sys.stderr)


def _alert_filed(job_id: str, classification: dict[str, Any], destination_folder: str, filename: str, pointer: str, access_token: str) -> str:
    share_link = ""
    if classification["destination"] in ("clients_docs", "prelim", "laa"):
        try:
            share_link = graph_files.short_link_for_path(
                f"{destination_folder}/{filename}", access_token=access_token
            )
            what = {"loa": "Letter of Authority", "laa_declaration": "legal aid declaration"}.get(classification["kind"], "document")
            where = {"prelim": "Preliminary Docs", "laa": "the LAA correspondence folder"}.get(classification["destination"], "Client's-Docs")
            text = f"Documenso: signed {what} filed to {where} -- {pointer}."
            if share_link:
                text += f"\n{share_link}"
            telegram_secretary_alert.send_secretary_alert(text)
        except Exception as exc:
            print(
                f"[documenso-webhook-worker] completion alert not sent for job {job_id}: "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            denv.record_failure_telemetry(exc, documents=1, stage="documenso_webhook_worker_alert")
    return share_link


def _digest_returned_form(job_id: str, matter_id: str, kind: str, document_id: str, token: str) -> None:
    if kind not in ("ncf", "rif", "laif"):
        return
    try:
        from onboarding import new_client_digest

        answers = new_client_digest.answers_by_label(denv.read_envelope(document_id, token=token))
        digest = {
            "ncf": new_client_digest.digest_ncf,
            "rif": new_client_digest.digest_rif,
            "laif": new_client_digest.digest_laif,
        }[kind](matter_id, answers)
        print(f"[documenso-webhook-worker] {kind} digested for job {job_id}: {digest.get('updated')}", file=sys.stderr)
    except Exception as exc:
        print(
            f"[documenso-webhook-worker] {kind} answers not read into the record for job {job_id}: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        denv.record_failure_telemetry(exc, documents=1, stage="documenso_webhook_worker_digest")


def _digest_unfiled(job_id: str, matter_id: str, document_id: str) -> bool:
    if not matter_id:
        return False
    try:
        token = denv.api_token()
        document = denv._api("GET", f"/api/v1/documents/{document_id}", token=token)
        kind = classify_completed_envelope(str(document.get("title") or ""))["kind"]
    except Exception as exc:
        print(
            f"[documenso-webhook-worker] unfiled form not classified for job {job_id}: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return False
    if kind not in ("ncf", "rif", "laif"):
        return False
    _digest_returned_form(job_id, matter_id, kind, document_id, token)
    return True


def _signed_at(document_id: str) -> str:
    from onboarding.pipeline import documenso_signed

    return documenso_signed.completed_at_for_document(document_id)


def _attach_to_matter(
    job_id: str,
    matter_id: str,
    classification: dict[str, Any],
    *,
    document_id: str,
    destination_folder: str,
    filename: str,
    filed_item: dict[str, Any] | None,
    share_link: str,
    client_folder: str,
    token: str,
    db_path: str | None,
    pages: int | None = None,
    pdf_bytes: bytes | None = None,
) -> None:
    try:
        record_in_case_flow(
            matter_id, "ws-later" if classification.get("ws_number") else classification["kind"], destination_folder, filename,
            filed_item, share_link, db_path=db_path, signed_at=_signed_at(document_id),
        )
    except Exception as exc:
        print(
            f"[documenso-webhook-worker] Case flow not told of the filing for job {job_id}: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        denv.record_failure_telemetry(exc, documents=1, stage="documenso_webhook_worker_case_flow")

    if classification["kind"] == "ws" and not classification.get("ws_number") and pdf_bytes:
        try:
            from documents import court_of_record

            if court_of_record.record_court_from_signed_statement(matter_id, pdf_bytes).get("recorded"):
                job_queue.record_event(job_id, "court_recorded", f"Court of record set for matter {matter_id} from the signed statement's heading.", db_path=db_path)
        except Exception as exc:
            print(f"[documenso-webhook-worker] court not recorded for job {job_id}: {type(exc).__name__}", file=sys.stderr)

    _digest_returned_form(job_id, matter_id, classification["kind"], document_id, token)

    if classification["flag"]:
        try:
            client_edits.set_flag(
                matter_id=matter_id,
                flag_name=classification["flag"],
                is_set=True,
                set_by="documenso_webhook_worker",
                db_path=db_path,
            )
        except Exception as exc:
            print(
                f"[documenso-webhook-worker] {classification['flag']} flag not set for job {job_id}: "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            denv.record_failure_telemetry(exc, documents=1, stage="documenso_webhook_worker_flag")

    for position, (doc_label, category) in enumerate(classification["bill_items"]):
        try:
            work_id = billing_work_id(classification["kind"], doc_label, document_id, position)
            if billing_items.item_id_for_work(matter_id, work_id, category, db_path=db_path):
                continue
            row = billing_items.record_item(
                matter_id=matter_id,
                item_date=ops_db.utc_now_z()[:10],
                category=category,
                description=(
                    f"Signed {doc_label} returned and filed"
                    if doc_label == "Client Care Letter" or classification["kind"] != "ccl"
                    else f"{doc_label} sent with the client care letter"
                ),
                work_id=work_id,
                client_name=client_folder,
                source_file=filename,
                party="client",
                db_path=db_path,
            )
            letter_notes.record_for_letter_item(
                letter_item=row, direction="out" if category == "routine_letter_out" else "in", dedupe_key=work_id,
                pages=pages, party="client", client_name=client_folder, db_path=db_path,
            )
        except Exception as exc:
            print(
                f"[documenso-webhook-worker] billing item not recorded for job {job_id} "
                f"({doc_label}): {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            denv.record_failure_telemetry(exc, documents=1, stage="documenso_webhook_worker_billing")


def pending_filing_root(folder_path: str, client_folder: str) -> str:
    from onboarding.pipeline import live_path

    if filing_book(folder_path, client_folder):
        return live_path(folder_path)
    raise FilingRootBlocked(NO_LIVE_FILING_BOOK)


def _requeued(job: dict[str, Any], exc: BaseException, db_path: str | None) -> bool:
    try:
        return job_queue.requeue_transient(job, exc, db_path=db_path) is not None
    except Exception:
        return False


def run_pending_new_client_job(job: dict[str, Any], pending_id: int, *, db_path: str | None = None) -> dict[str, Any]:
    from onboarding import new_client_button
    from onboarding import pending_new_clients as pending

    payload = dict(job.get("payload") or {})
    document_id = str(payload.get("document_id") or "")
    job_id = str(job.get("job_id") or "")
    reference = pending.ref(pending_id)

    def _blocked(reason: str, matter_id: str = "") -> dict[str, Any]:
        job_queue.update_job(
            job_id, status="blocked", matter_id=matter_id or reference, blocker_text=reason,
            event_type="blocked", event_message=reason, db_path=db_path,
        )
        return {"status": "blocked", "manual_review_reason": reason}

    row = pending.get(pending_id, db_path=db_path)
    if not row:
        return _blocked("pending_new_client_not_found")
    if row["status"] == "cancelled":
        return _blocked("pending_new_client_cancelled")
    client_folder = ops_db.folder_name_from_path(row["folder_path"])
    matter_id = str(row.get("matter_id") or "") if row["status"] == "created" else ""
    made_now = False
    try:
        access_token = graph_files.token()
        root = pending_filing_root(row["folder_path"], client_folder)
        if not _graph_path_exists(root, access_token):
            _digest_unfiled(job_id, matter_id, document_id)
            return _blocked("matter_folder_missing")
        token, pdf_bytes, classification, title = _fetch_signed(document_id)
        if classification["kind"] == "ncf" and not matter_id:
            try:
                made = new_client_button.create_returned_client(pending_id, db_path=db_path)
            except new_client_button.NewClientError:
                return _blocked("pending_new_client_not_made")
            if not made.get("matter_id"):
                return _blocked("pending_new_client_being_created")
            matter_id, made_now = str(made["matter_id"]), bool(made.get("created"))
            try:
                from onboarding import matter_court

                matter_court.auto_detect_court(matter_id)
            except Exception:
                pass
        destination_folder, filename, filed_item = _file_signed(
            classification, title, pdf_bytes, client_folder, root, access_token, job=job, db_path=db_path,
            matter_id=matter_id or reference, document_id=document_id,
        )
    except FilingRootBlocked as exc:
        _digest_unfiled(job_id, matter_id, document_id)
        return _blocked(str(exc), matter_id)
    except Exception as exc:
        print(
            f"[documenso-webhook-worker] SIGNED PDF FETCH/FILE FAILURE for job {job_id}: "
            f"{type(exc).__name__}: {exc}. Routing to manual review.",
            file=sys.stderr,
        )
        denv.record_failure_telemetry(exc, documents=1, stage="documenso_webhook_worker")
        if _requeued(job, exc, db_path):
            return {"status": "queued", "retry": True}
        _digest_unfiled(job_id, matter_id, document_id)
        return _blocked("fetch_or_file_failed", matter_id)

    pointer = f"matter {matter_id}" if matter_id else "a new client still waiting for their New Client Form"
    share_link = _alert_filed(job_id, classification, destination_folder, filename, pointer, access_token)
    pending.add_returned(
        pending_id,
        {"document_id": document_id, "kind": classification["kind"], "title": title, "filename": filename,
         "folder": destination_folder, "attached": bool(matter_id)},
        db_path=db_path,
    )
    if matter_id:
        _attach_to_matter(
            job_id, matter_id, classification, document_id=document_id, destination_folder=destination_folder,
            filename=filename, filed_item=filed_item, share_link=share_link, client_folder=client_folder, token=token, db_path=db_path,
            pages=letter_notes.pages_of_pdf(pdf_bytes), pdf_bytes=pdf_bytes,
        )
        for earlier in pending.unattached(pending_id, db_path=db_path):
            _attach_to_matter(
                job_id, matter_id, classify_completed_envelope(str(earlier.get("title") or "")),
                document_id=str(earlier.get("document_id") or ""), destination_folder=str(earlier.get("folder") or ""),
                filename=str(earlier.get("filename") or ""), filed_item=None, share_link="", client_folder=client_folder,
                token=token, db_path=db_path,
            )
            pending.mark_attached(pending_id, earlier.get("document_id"), db_path=db_path)

    what = "Made the client and filed" if made_now else "Filed"
    job_queue.update_job(
        job_id,
        status="done",
        matter_id=matter_id or reference,
        event_type="done",
        event_message=f"{what} signed PDF to {destination_folder}/{filename}",
        db_path=db_path,
    )
    return {"status": "done", "matter_id": matter_id, "pending_id": pending_id, "created": made_now}


def client_records_for_email(email: str) -> list[dict[str, Any]]:
    import clientdb_sql

    return list(clientdb_sql.find_client_email_records([email]))


def _title_has_surname(title: str, owner_name: str) -> bool:
    parts = re.sub(r"[^A-Za-z' -]", " ", str(owner_name or "")).split()
    surname = parts[-1].strip("'-").lower() if parts else ""
    if len(surname) < 2:
        return False
    return surname in {w.strip("'-").lower() for w in re.split(r"[^A-Za-z'-]+", str(title or "")) if w}


def matter_for_unnumbered_envelope(document_id: str) -> str:
    try:
        token = denv.api_token()
        document = denv._api("GET", f"/api/v1/documents/{document_id}", token=token)
        title = str(document.get("title") or "")
        emails = {str(r.get("email") or "").strip().lower() for r in document.get("recipients") or [] if isinstance(r, dict)}
        emails.discard("")
        if len(emails) != 1:
            return ""
        records = client_records_for_email(next(iter(emails)))
    except Exception:
        return ""
    matters = {str(r.get("matter_id")) for r in records if r.get("matter_id") not in (None, "")}
    if len(matters) != 1:
        return ""
    matter = next(iter(matters))
    if not all(_title_has_surname(title, r.get("owner_name")) for r in records if str(r.get("matter_id")) == matter):
        return ""
    return matter


def run_documenso_webhook_worker_job(job: dict[str, Any], *, db_path: str | None = None) -> dict[str, Any]:
    payload = dict(job.get("payload") or {})
    document_id = str(payload.get("document_id") or "")
    external_id = str(payload.get("external_id") or "")
    job_id = str(job.get("job_id") or "")

    def _blocked(reason: str, *, unfiled: bool = False) -> dict[str, Any]:
        job_queue.update_job(
            job_id,
            status="blocked",
            matter_id=external_id,
            blocker_text=reason,
            event_type="blocked",
            event_message=f"{reason} (file not filed; the form's answers were still read into the record)" if unfiled else reason,
            db_path=db_path,
        )
        return {"status": "blocked", "manual_review_reason": reason}

    from onboarding.pending_new_clients import parse_ref

    pending_id = parse_ref(external_id)
    if pending_id is not None:
        return run_pending_new_client_job(job, pending_id, db_path=db_path)

    template_key = denv.is_template_key(external_id)
    if template_key:
        external_id = ""
    if not external_id:
        try:
            from onboarding.pipeline import legal_aid_declaration

            external_id = legal_aid_declaration.matter_for_envelope(document_id, db_path=db_path)
        except Exception:
            external_id = ""
    if not external_id and not template_key:
        external_id = matter_for_unnumbered_envelope(document_id)
        if external_id:
            job_queue.record_event(
                job_id, "matched", f"No matter number on the envelope: matched to matter {external_id} by signer email and title surname.", db_path=db_path
            )
    if not external_id:
        return _blocked("template_external_id" if template_key else "missing_external_id")

    client_folder = resolve_client_folder_for_matter(external_id, db_path=db_path)
    if not client_folder:
        return _blocked("matter_not_found")

    try:
        client_root = filing_root_for_matter(external_id, client_folder, db_path=db_path)
    except FilingRootBlocked as exc:
        return _blocked(str(exc))

    try:
        access_token = graph_files.token()
        if not _graph_path_exists(client_root, access_token):
            unfiled = _digest_unfiled(job_id, external_id, document_id)
            return _blocked("matter_folder_missing", unfiled=unfiled)
        token, pdf_bytes, classification, title = _fetch_signed(document_id)
        destination_folder, filename, filed_item = _file_signed(
            classification, title, pdf_bytes, client_folder, client_root, access_token, job=job, db_path=db_path,
            matter_id=external_id, document_id=document_id,
        )
    except FilingRootBlocked as exc:
        return _blocked(str(exc), unfiled=_digest_unfiled(job_id, external_id, document_id))
    except Exception as exc:
        print(
            f"[documenso-webhook-worker] SIGNED PDF FETCH/FILE FAILURE for job {job_id}: "
            f"{type(exc).__name__}: {exc}. Routing to manual review.",
            file=sys.stderr,
        )
        denv.record_failure_telemetry(exc, documents=1, stage="documenso_webhook_worker")
        if _requeued(job, exc, db_path):
            return {"status": "queued", "retry": True}
        return _blocked("fetch_or_file_failed", unfiled=_digest_unfiled(job_id, external_id, document_id))

    pointer = f"matter {external_id}" if external_id else "an unmatched sender"
    share_link = _alert_filed(job_id, classification, destination_folder, filename, pointer, access_token)
    _attach_to_matter(
        job_id, external_id, classification, document_id=document_id, destination_folder=destination_folder,
        filename=filename, filed_item=filed_item, share_link=share_link, client_folder=client_folder, token=token, db_path=db_path,
        pages=letter_notes.pages_of_pdf(pdf_bytes), pdf_bytes=pdf_bytes,
    )

    job_queue.update_job(
        job_id,
        status="done",
        matter_id=external_id,
        event_type="done",
        event_message=f"Filed signed PDF to {destination_folder}/{filename}",
        db_path=db_path,
    )
    return {"status": "done"}
