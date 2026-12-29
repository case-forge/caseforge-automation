#!/usr/bin/env python3

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

TOOLS_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import graph_files
import matter_orders
from field_shapes import known_value
from documents.docx_template_fill import populate_docx_template
from documents import doc_properties
from vergil.crn import (
    CrnGenerationError,
    ensure_company_reference as _crn_ensure_company_reference,
    normalise_company_reference,
)
import firm_pack


TEMPLATE_PATH = firm_pack.path("templates", "Client Care Letter Template", "Notice of Acting.docx")
GRAPH = graph_files.GRAPH
FAMILY_CODES = {"NMO", "OO"}
CHILDREN_CODES = {"CAO", "PSO", "SIO"}


class NoticeOfActingError(RuntimeError):
    pass


class MissingFieldError(NoticeOfActingError):
    pass


@dataclass
class ClientResolution:
    status: str
    row: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    query_used: str = ""
    source: str = ""


@dataclass
class FolderLocation:
    drive_id: str
    folder_id: str
    path: str = ""
    name: str = ""


class GraphNoticeClient:

    def __init__(self, token: str | None = None) -> None:
        self.token = token or graph_files.token()

    def shared_drive_id(self) -> str:
        return graph_files.shared_drive_id(self.token)

    def metadata_by_path(self, drive_id: str, path: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(path.strip("/"), safe="/")
        return graph_files.graph_json(f"{GRAPH}/drives/{drive_id}/root:/{encoded}", self.token)

    def list_children_by_id(self, drive_id: str, folder_id: str) -> list[dict[str, Any]]:
        url = f"{GRAPH}/drives/{drive_id}/items/{folder_id}/children?$top=999"
        return self._paged_children(url)

    def list_children_by_path(self, drive_id: str, path: str) -> list[dict[str, Any]]:
        encoded = urllib.parse.quote(path.strip("/"), safe="/")
        url = f"{GRAPH}/drives/{drive_id}/root:/{encoded}:/children?$top=999"
        return self._paged_children(url)

    def upload_content_by_folder_id(self, drive_id: str, folder_id: str, filename: str, content: bytes) -> dict[str, Any]:
        encoded_name = urllib.parse.quote(filename, safe="")
        url = (
            f"{GRAPH}/drives/{drive_id}/items/{folder_id}:/{encoded_name}:/content"
            "?@microsoft.graph.conflictBehavior=fail"
        )
        return graph_files.graph_json(url, self.token, method="PUT", body=content)

    def _paged_children(self, url: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        while url:
            payload = graph_files.graph_json(url, self.token)
            items.extend(payload.get("value") or [])
            url = str(payload.get("@odata.nextLink") or "")
        return items


def clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def known_text(value: Any) -> str:
    return clean_text(known_value(value))


def safe_filename(value: str) -> str:
    cleaned = "".join(ch for ch in str(value or "") if ch not in '<>:"/\\|?*').strip()
    return cleaned or "Notice of Acting.docx"


def client_surname(client_name: str) -> str:
    parts = clean_text(client_name).split()
    return parts[-1].upper() if parts else "CLIENT"


def notice_filename(client_name: str) -> str:
    return safe_filename(f"Notice-of-Acting-{client_surname(client_name)}.docx")


def looks_like_notice_request(prompt: str) -> bool:
    text = clean_text(prompt).lower()
    return bool(re.search(r"\b(?:notice of acting|noa)\b", text)) and bool(
        re.search(r"\b(create|make|generate|prepare|draft|upload|save)\b", text)
    )


def extract_client_query(prompt: str) -> str:
    text = clean_text(prompt)
    patterns = [
        r"(?:create|make|generate|prepare|draft|upload|save)\s+(?:a\s+)?(?:notice of acting|noa)\s+(?:for|on|re|regarding)\s+(.+)$",
        r"(?:notice of acting|noa)\s+(?:for|on|re|regarding)\s+(.+)$",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            query = match.group(1).strip(" .:-")
            query = re.sub(r"\b(?:please|thanks?)\b", "", query, flags=re.IGNORECASE).strip(" .:-")
            if query.upper() == "CLIENTNAME":
                return ""
            return query
    return ""


def candidate_label(row: Mapping[str, Any]) -> str:
    name = clean_text(row.get("client_name") or row.get("matter_name") or "Unknown")
    ref = clean_text(row.get("company_reference") or row.get("case_reference"))
    matter_id = clean_text(row.get("matter_id"))
    bits = [name]
    if ref:
        bits.append(f"ref {ref}")
    elif matter_id:
        bits.append(f"matter {matter_id}")
    return " - ".join(bits)


def _dedupe_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        key = clean_text(item.get("matter_id"))
        if not key:
            key = "|".join(
                clean_text(item.get(field)).lower()
                for field in ("client_name", "matter_name", "company_reference", "case_reference")
            )
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def select_single_client(rows: Sequence[Mapping[str, Any]], query: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    unique = _dedupe_rows(rows)
    if len(unique) == 1:
        return unique[0], []
    if not unique:
        return None, []

    q = clean_text(query).lower()
    exact = [
        row for row in unique
        if q in {
            clean_text(row.get("client_name")).lower(),
            clean_text(row.get("matter_name")).lower(),
            clean_text(row.get("company_reference")).lower(),
            clean_text(row.get("case_reference")).lower(),
        }
    ]
    if len(exact) == 1:
        return exact[0], []
    return None, unique


def _default_search_clients(query: str, limit: int) -> list[dict[str, Any]]:
    import agwu

    return [m.row for m in agwu.resolve_client(query, limit=limit, caller="notice_of_acting._default_search_clients").matches]


def _default_fuzzy_suggestions(query: str) -> list[str]:
    try:
        import agwu

        result = agwu.resolve_client(query, caller="notice_of_acting._default_fuzzy_suggestions")
        suggestions: list[str] = []
        for match in result.matches:
            name = clean_text(match.row.get("client_name") or match.row.get("matter_name"))
            if name and name not in suggestions:
                suggestions.append(name)
        return suggestions
    except Exception:
        return []


def _parse_spark_query(stdout: str) -> str:
    text = str(stdout or "").strip()
    for match in reversed(list(re.finditer(r"\{.*?\}", text, flags=re.DOTALL))):
        try:
            payload = json.loads(match.group(0))
        except Exception:
            continue
        query = clean_text(payload.get("query") if isinstance(payload, dict) else "")
        if _safe_suggested_query(query):
            return query
    first_line = clean_text(text.splitlines()[0] if text else "")
    return first_line if _safe_suggested_query(first_line) else ""


def _safe_suggested_query(query: str) -> bool:
    if not query or len(query) > 80:
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9' .@+\-/]+", query))


def spark_corrected_query(query: str, runner: Callable[..., Any] | None = None) -> str:
    prompt = (
        "You are correcting a CaseForge client database lookup query only. "
        "Return exactly one JSON object in the form {\"query\":\"corrected query\"}. "
        "If no safe correction is obvious, return {\"query\":\"\"}. "
        "Correct only obvious spelling, spacing, or email/name transcription errors from the lookup query itself. "
        "Do not infer a different person, expand initials into names, add case details, or include explanation/client details/any other text.\n\n"
        f"Lookup query: {query}"
    )
    if runner is None:
        import model_backend

        text = model_backend.run_single_shot(
            model_backend.ROLE_NOTICE_OF_ACTING,
            prompt,
            reasoning="medium",
            timeout=45,
            route_reason="noa-query-correct",
        )
        return _parse_spark_query(text)
    command = [
        "codex",
        "exec",
        "-c",
        'model_reasoning_effort="medium"',
        prompt,
    ]
    try:
        result = runner(command, capture_output=True, text=True, timeout=45, check=False)
    except Exception:
        return ""
    if getattr(result, "returncode", 1) != 0:
        return ""
    return _parse_spark_query(str(getattr(result, "stdout", "") or ""))


def resolve_client(
    query: str,
    *,
    search_clients: Callable[[str, int], list[dict[str, Any]]] | None = None,
    fuzzy_suggestions: Callable[[str], list[str]] | None = None,
    spark_suggester: Callable[[str], str] | None = None,
    limit: int = 5,
) -> ClientResolution:
    clean_query = clean_text(query)
    if len(clean_query) < 2:
        return ClientResolution(status="no_match", query_used=clean_query, source="input")

    search = search_clients or _default_search_clients
    rows = search(clean_query, limit)
    if rows:
        selected, candidates = select_single_client(rows, clean_query)
        if selected:
            return ClientResolution(status="ok", row=selected, query_used=clean_query, source="sql")
        return ClientResolution(status="ambiguous", candidates=candidates, query_used=clean_query, source="sql")

    for suggestion in (fuzzy_suggestions or _default_fuzzy_suggestions)(clean_query):
        if not suggestion or suggestion == clean_query:
            continue
        rows = search(suggestion, limit)
        if rows:
            selected, candidates = select_single_client(rows, suggestion)
            if selected:
                return ClientResolution(status="ok", row=selected, query_used=suggestion, source="fuzzy")
            return ClientResolution(status="ambiguous", candidates=candidates, query_used=suggestion, source="fuzzy")

    spark_query = (spark_suggester or spark_corrected_query)(clean_query)
    if spark_query and spark_query != clean_query:
        rows = search(spark_query, limit)
        if rows:
            selected, candidates = select_single_client(rows, spark_query)
            if selected:
                return ClientResolution(status="ok", row=selected, query_used=spark_query, source="spark")
            return ClientResolution(status="ambiguous", candidates=candidates, query_used=spark_query, source="spark")

    return ClientResolution(status="no_match", query_used=clean_query, source="sql")


def normalise_order_codes(details: Mapping[str, Any]) -> set[str]:
    raw_codes = details.get("order_codes") or details.get("order_type_codes") or []
    if isinstance(raw_codes, str):
        raw_codes = re.split(r"[,/|; ]+", raw_codes)
    raw_codes = [clean_text(c).upper() for c in raw_codes or []]
    valid = [c for c in raw_codes if c in FAMILY_CODES | CHILDREN_CODES]
    stray = " ".join(c for c in raw_codes if c and c not in valid)
    text = known_text(details.get("order_requested_text") or details.get("matter") or details.get("orders")).lower()
    text = f"{text} {stray.lower()}".strip()
    resolved = matter_orders.resolve_orders(text, details.get("order_type_tags"), valid)
    codes = {c for c in resolved.codes if c in FAMILY_CODES | CHILDREN_CODES}
    if not resolved.structured and (resolved.reading.children_form or "children act" in text):
        codes.add("CAO")
    return codes


_CHILD_DETAIL_RE = re.compile(r"\s*\([^)]*\)|\s+-\s+(?:Gender|PR|DOB|Age)\b.*$", re.I)


def child_names(children_summary: str) -> list[str]:
    names = []
    for piece in re.split(r"\s*(?:;|\n|\|)\s*", str(children_summary or "")):
        name = re.sub(r"\s+", " ", _CHILD_DETAIL_RE.sub("", piece)).strip(" ,-")
        words = re.findall(r"[A-Za-z][A-Za-z'\u2019-]*", name)
        if name and any(w.lower() not in _NOT_A_CHILD_NAME for w in words):
            names.append(name.upper())
    return names


_NOT_A_CHILD_NAME = {"child", "children", "pr", "son", "sons", "daughter", "daughters", "unnamed", "minor", "minors", "both", "na", "yes", "no"}


def minors_line(children_summary: str) -> str:
    from documents.court_heading import minors_text

    return minors_text(child_names(children_summary))


def proper_child_name(name: str) -> str:
    return " ".join(w.capitalize() if w.islower() else w for w in re.sub(r"\s+", " ", str(name or "")).strip().split())


def children_summary_for_heading(details: Mapping[str, Any]) -> str:
    names = [proper_child_name(n) for n in details.get("child_names") or [] if clean_text(n)]
    if names:
        return "; ".join(names)
    return known_text(details.get("children_summary"))


def build_family_matters(details: Mapping[str, Any]) -> str:
    codes = normalise_order_codes(details)
    has_family = bool(codes & FAMILY_CODES)
    has_children = bool(codes & CHILDREN_CODES)
    children_summary = children_summary_for_heading(details)

    if has_children and not children_summary:
        raise MissingFieldError("Children Act wording needs matters.children_summary / child names before creating the Notice of Acting.")

    from documents.court_heading import matter_lines

    lines = matter_lines(codes, minors_line(children_summary))
    if not lines:
        raise MissingFieldError("The order wording names no order that could be read; check it before creating the Notice of Acting.")
    return "\n".join(lines)


def _row_to_dict(cursor, row) -> dict[str, Any]:
    cols = [col[0] for col in cursor.description]
    return dict(zip(cols, row))


def fetch_matter_details(matter_id: str, base_row: Mapping[str, Any] | None = None) -> dict[str, Any]:
    from clientdb_sql import get_connection

    details = dict(base_row or {})
    if not clean_text(matter_id):
        return details
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT
                m.matter_id,
                p.canonical_name AS client_name,
                m.canonical_name AS matter_name,
                m.client_role,
                m.company_reference,
                m.has_c8,
                m.order_requested_text,
                m.children_summary,
                m.live_matter_folder,
                m.referral_sent_at,
                m.source_email_sent_at,
                m.created_utc
            FROM matters m
            LEFT JOIN people p ON p.person_id = m.primary_person_id
            WHERE m.matter_id = ?
            """,
            (matter_id,),
        )
        row = cursor.fetchone()
        if row is not None:
            details.update({k: v for k, v in _row_to_dict(cursor, row).items() if v is not None})

        try:
            cursor.execute(
                "SELECT role, display_name FROM matter_parties WHERE matter_id = ? ORDER BY matter_party_id",
                (matter_id,),
            )
            parties = [_row_to_dict(cursor, item) for item in cursor.fetchall()]
        except Exception:
            parties = []
        if parties:
            details["parties"] = parties
            respondent = next(
                (
                    known_text(p.get("display_name"))
                    for p in parties
                    if clean_text(p.get("role")).lower() in {"respondent", "respondant", "other party"}
                    and known_text(p.get("display_name"))
                ),
                "",
            )
            if respondent and not known_text(details.get("respondent_name")):
                details["respondent_name"] = respondent

        try:
            cursor.execute("SELECT child_name FROM matter_children WHERE matter_id = ? AND LOWER(COALESCE(child_name, '')) NOT LIKE 'unnamed child%' ORDER BY child_id", (matter_id,))
            child_names = [clean_text(item[0]) for item in cursor.fetchall() if clean_text(item[0])]
        except Exception:
            child_names = []
        if child_names:
            details["child_names"] = child_names

        stored_tags, order_codes = matter_orders.load_structured(matter_id)
        if stored_tags:
            details["order_type_tags"] = stored_tags
        if order_codes:
            details["order_codes"] = [clean_text(c).upper() for c in order_codes if clean_text(c)]
    return details


def ensure_company_reference(details: Mapping[str, Any]) -> str:
    try:
        return _crn_ensure_company_reference(details)
    except CrnGenerationError as exc:
        raise MissingFieldError(str(exc)) from exc


def _recorded_court(matter_id: str) -> str:
    if not matter_id:
        return ""
    try:
        from documents.court_of_record import get_court

        row = get_court(matter_id)
    except Exception:
        return ""
    return clean_text((row or {}).get("court"))


def client_party_role(details: Mapping[str, Any]) -> tuple[str, str | None]:
    raw = known_text(details.get("client_role")).strip().lower()
    if raw in ("", "applicant"):
        return "Applicant", None
    if raw == "respondent":
        return "Respondent", None
    return "Applicant", f"The client's role {raw!r} is not Applicant or Respondent: the Notice reads Applicant; check it."


def build_notice_data(details: Mapping[str, Any], *, today: dt.date | None = None) -> tuple[dict[str, Any], list[str]]:
    client_name = known_text(details.get("client_name") or details.get("matter_name"))
    if not client_name:
        raise MissingFieldError("ClientName is missing.")
    family_matters = build_family_matters(details)
    internal_ref = ensure_company_reference(details)
    if isinstance(details, dict):
        details["company_reference"] = internal_ref
    current_date = today or dt.datetime.now(ZoneInfo("Europe/London")).date()
    respondent = known_text(details.get("respondent_name") or details.get("respondent"))
    court = known_text(details.get("court_name") or details.get("court") or details.get("court_location"))
    if not court:
        court = _recorded_court(clean_text(details.get("matter_id")))
    from documents.family_court_names import printable_court

    court = printable_court(court)
    client_role, role_warning = client_party_role(details)
    warnings: list[str] = [role_warning] if role_warning else []
    if not respondent:
        warnings.append("RespondentName was not available and has been left blank.")
    if not court:
        warnings.append("CourtName was not available and has been left blank.")
    data = {
        "ClientName": client_name,
        "ClientRole": client_role,
        "RespondentName": respondent,
        "CourtName": court,
        "CourtLabel": re.sub(r"(?i)\s*\bfamily court\s*$", "", court).strip(),
        "CurrentDate": f"{current_date.day} {current_date.strftime('%B %Y')}",
        "InternalCaseReferenceNumber": internal_ref,
        "FamilyMatters": family_matters,
        "OrderCodes": ",".join(sorted(normalise_order_codes(details))),
        "ChildNames": "; ".join(child_names(children_summary_for_heading(details))),
    }
    return data, warnings


def _court_heading(path: Path, data: Mapping[str, Any]) -> None:
    from docx import Document
    from docx.oxml.ns import qn

    from documents.court_heading import build_court_heading

    doc = Document(str(path))
    body = doc.element.body
    blocks = [el for el in body.iterchildren() if el.tag != qn("w:sectPr")]
    start = next((i for i, el in enumerate(blocks) if "TAKE NOTICE" in "".join(el.itertext()).upper()), None)
    if start is None:
        raise MissingFieldError("The Notice of Acting template has no TAKE NOTICE paragraph.")
    for el in blocks[:start]:
        body.remove(el)
    client_role = str(data.get("ClientRole") or "Applicant")
    other_role = "Applicant" if client_role == "Respondent" else "Respondent"
    parties = [(str(data.get("ClientName") or ""), client_role)]
    if data.get("RespondentName"):
        parties.append((str(data["RespondentName"]), other_role))
    build_court_heading(
        doc,
        court=str(data.get("CourtName") or ""),
        order_codes=[c for c in str(data.get("OrderCodes") or "").split(",") if c],
        minors=[n for n in str(data.get("ChildNames") or "").split(";") if n.strip()],
        parties=parties,
        title="Notice of Acting",
        before=doc.paragraphs[0],
    )
    doc_properties.stamp(doc, created=True)
    doc.save(str(path))


def populate_notice_docx(output_path: Path, details: Mapping[str, Any], *, today: dt.date | None = None) -> tuple[Path, list[str]]:
    data, warnings = build_notice_data(details, today=today)
    path = populate_docx_template(TEMPLATE_PATH, output_path, data)
    _court_heading(Path(path), data)
    if data.get("ClientRole") == "Respondent":
        _solicitors_for(Path(path), "Respondent")
    return path, warnings


def _solicitors_for(path: Path, role: str) -> None:
    from docx import Document

    doc = Document(str(path))
    for paragraph in doc.paragraphs:
        if "solicitors for the Applicant" not in paragraph.text:
            continue
        seen = ""
        for run in paragraph.runs:
            if ("Applicant" in run.text and seen.rstrip().endswith("solicitors for the")) or "solicitors for the Applicant" in run.text:
                run.text = run.text.replace("Applicant", role, 1)
                break
            seen += run.text
    doc_properties.stamp(doc)
    doc.save(str(path))


def _ops_item_to_location(item: Mapping[str, Any]) -> FolderLocation:
    return FolderLocation(
        drive_id=clean_text(item.get("drive_id") or (item.get("parentReference") or {}).get("driveId")),
        folder_id=clean_text(item.get("item_id") or item.get("id")),
        path=clean_text(item.get("path") or item.get("_caseforge_path")),
        name=clean_text(item.get("name")),
    )


def _item_is_folder(item: Mapping[str, Any]) -> bool:
    return bool(item.get("folder")) or clean_text(item.get("type")).lower() == "folder"


def _normalise_prelim_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def _is_preliminary_folder(item: Mapping[str, Any]) -> bool:
    if not _item_is_folder(item):
        return False
    name = _normalise_prelim_name(clean_text(item.get("name")))
    return "preliminary" in name and ("doc" in name or name.startswith("preliminary"))


def _choose_folder(items: Sequence[Mapping[str, Any]], *, surname: str = "") -> Mapping[str, Any] | None:
    folders = [item for item in items if _is_preliminary_folder(item)]
    if not folders:
        return None
    if surname:
        surname_norm = _normalise_prelim_name(surname)
        surname_match = [item for item in folders if surname_norm in _normalise_prelim_name(clean_text(item.get("name")))]
        if len(surname_match) == 1:
            return surname_match[0]
    return folders[0]


def locate_matter_root(details: Mapping[str, Any], graph_client: GraphNoticeClient) -> FolderLocation:
    matter_id = clean_text(details.get("matter_id"))
    client_name = clean_text(details.get("client_name") or details.get("matter_name"))
    matter_path = clean_text(details.get("live_matter_folder")).replace("\\", "/").strip("/")

    def _from_resolution(resolution: Any) -> FolderLocation | None:
        if resolution is None or resolution.status == "not_found":
            return None
        folder_id = clean_text(resolution.matter_folder_id)
        path = clean_text(resolution.matter_folder_path)
        if not folder_id and not path:
            return None
        return FolderLocation(
            drive_id=clean_text(getattr(resolution, "drive_id", "")),
            folder_id=folder_id,
            path=path,
            name="",
        )

    def _resolve_folder(key: str, *, live: bool) -> Any:
        try:
            import agwu

            return agwu.resolve_folder(
                key, allow_live_fallback=live, caller="notice_of_acting.locate_matter_root"
            )
        except Exception:
            return None

    if matter_id:
        located = _from_resolution(_resolve_folder(matter_id, live=False))
        if located is not None:
            return located

    if matter_path:
        try:
            import ops_db

            item = ops_db.get_onedrive_item_by_path(matter_path)
            if item:
                return _ops_item_to_location(item)
        except Exception:
            pass

    if client_name:
        located = _from_resolution(_resolve_folder(client_name, live=True))
        if located is not None:
            return located

    drive_id = clean_text(details.get("drive_id")) or graph_client.shared_drive_id()
    if matter_path:
        meta = graph_client.metadata_by_path(drive_id, matter_path)
        return FolderLocation(
            drive_id=drive_id,
            folder_id=clean_text(meta.get("id")),
            path=matter_path,
            name=clean_text(meta.get("name")),
        )
    raise MissingFieldError("Live matter folder was not found in SQL or the local OneDrive index.")


def locate_preliminary_folder(details: Mapping[str, Any], graph_client: GraphNoticeClient) -> FolderLocation:
    root = locate_matter_root(details, graph_client)
    surname = client_surname(clean_text(details.get("client_name") or details.get("matter_name")))

    try:
        import ops_db

        cached_children = []
        if root.folder_id:
            cached_children = ops_db.list_onedrive_children(parent_item_id=root.folder_id, item_type="folder")
        elif root.path:
            cached_children = ops_db.list_onedrive_children(parent_path=root.path, item_type="folder")
        cached = _choose_folder(cached_children, surname=surname)
        if cached:
            location = _ops_item_to_location(cached)
            if location.drive_id and location.folder_id:
                return location
            if location.path:
                drive_id = location.drive_id or root.drive_id or graph_client.shared_drive_id()
                meta = graph_client.metadata_by_path(drive_id, location.path)
                return FolderLocation(
                    drive_id=drive_id,
                    folder_id=clean_text(meta.get("id")),
                    path=location.path,
                    name=clean_text(meta.get("name")) or location.name,
                )
    except Exception:
        pass

    drive_id = root.drive_id or graph_client.shared_drive_id()
    if root.folder_id:
        children = graph_client.list_children_by_id(drive_id, root.folder_id)
    elif root.path:
        children = graph_client.list_children_by_path(drive_id, root.path)
    else:
        raise MissingFieldError("Live matter folder id/path is missing.")
    chosen = _choose_folder(children, surname=surname)
    if not chosen:
        names = ", ".join(clean_text(item.get("name")) for item in children[:12])
        raise MissingFieldError(f"No Preliminary Docs folder found in the live matter folder. Visible folders: {names}")
    return FolderLocation(
        drive_id=drive_id,
        folder_id=clean_text(chosen.get("id") or chosen.get("item_id")),
        path=clean_text(chosen.get("path") or chosen.get("_caseforge_path")),
        name=clean_text(chosen.get("name")) or "Preliminary Docs",
    )


def find_existing_notice(children: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    matches = [
        dict(item) for item in children
        if "notice" in clean_text(item.get("name")).lower()
        and "acting" in clean_text(item.get("name")).lower()
    ]
    if not matches:
        return None
    matches.sort(key=lambda item: (0 if clean_text(item.get("name")).lower().endswith(".docx") else 1, clean_text(item.get("name")).lower()))
    return matches[0]


def upload_notice_no_overwrite(
    graph_client: GraphNoticeClient,
    preliminary: FolderLocation,
    filename: str,
    content: bytes,
) -> dict[str, Any]:
    if not preliminary.drive_id or not preliminary.folder_id:
        raise MissingFieldError("Preliminary Docs folder id was not available for upload.")
    children = graph_client.list_children_by_id(preliminary.drive_id, preliminary.folder_id)
    existing = find_existing_notice(children)
    if existing:
        return {"status": "exists", "item": existing, "uploaded": False}
    try:
        uploaded = graph_client.upload_content_by_folder_id(preliminary.drive_id, preliminary.folder_id, filename, content)
    except Exception:
        existing_after_conflict = find_existing_notice(
            graph_client.list_children_by_id(preliminary.drive_id, preliminary.folder_id)
        )
        if existing_after_conflict:
            return {"status": "exists", "item": existing_after_conflict, "uploaded": False}
        raise
    return {"status": "created", "item": uploaded, "uploaded": True}


def refuse_if_billed(details: Mapping[str, Any], username: str | None = None) -> None:
    from onboarding.pipeline import billed

    is_billed, why = billed.is_billed(clean_text(details.get("matter_id")))
    if is_billed:
        raise NoticeOfActingError(billed.refusal(why))


def record_notice_output(result: Mapping[str, Any], details: Mapping[str, Any], *, source: str) -> None:
    try:
        from usage.output_feedback import record_output

        item = result.get("item") if isinstance(result.get("item"), Mapping) else {}
        record_output(
            {
                "artefact_type": "notice_of_acting",
                "client_name": clean_text(details.get("client_name") or details.get("matter_name")),
                "matter_ref": clean_text(details.get("company_reference")),
                "path_or_message_id": clean_text(item.get("webUrl") or item.get("id")),
                "template_used": str(TEMPLATE_PATH.relative_to(REPO_ROOT)),
                "title_or_subject": clean_text(item.get("name") or "Notice of Acting"),
                "prompt_summary": source[:500],
                "agent_version": "caseforge-chat",
                "metadata": {
                    "matter_id": clean_text(details.get("matter_id")),
                    "uploaded": bool(result.get("uploaded")),
                    "source": "caseforge-chat-notice-of-acting",
                },
            }
        )
    except Exception:
        pass


def record_runtime_event(status: str, details: Mapping[str, Any], *, files_read: Sequence[str], files_written: Sequence[str]) -> None:
    try:
        from telemetry_sqlite import record_runtime_event as _record, utc_now_z

        _record(
            {
                "timestamp": utc_now_z(),
                "event_name": "notice_of_acting",
                "runtime_label": os.environ.get("CASEFORGE_RUNTIME_LABEL", ""),
                "model_label": os.environ.get("CASEFORGE_MODEL_LABEL", ""),
                "command": "tools.notice_of_acting.create_notice_of_acting",
                "files_read": list(files_read),
                "files_written": list(files_written),
                "metrics": {
                    "status": status,
                    "matter_id": clean_text(details.get("matter_id")),
                },
            }
        )
    except Exception:
        pass


def create_notice_of_acting(
    client_query: str,
    *,
    username: str | None = None,
    graph_client: GraphNoticeClient | None = None,
    search_clients: Callable[[str, int], list[dict[str, Any]]] | None = None,
    fuzzy_suggestions: Callable[[str], list[str]] | None = None,
    spark_suggester: Callable[[str], str] | None = None,
    details_loader: Callable[[str, Mapping[str, Any]], dict[str, Any]] | None = None,
    authorizer: Callable[[Mapping[str, Any], str | None], None] | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    resolution = resolve_client(
        client_query,
        search_clients=search_clients,
        fuzzy_suggestions=fuzzy_suggestions,
        spark_suggester=spark_suggester,
    )
    if resolution.status == "ambiguous":
        return {"status": "ambiguous", "candidates": resolution.candidates, "query_used": resolution.query_used}
    if resolution.status != "ok" or not resolution.row:
        return {"status": "no_match", "query_used": resolution.query_used}

    matter_id = clean_text(resolution.row.get("matter_id"))
    loader = details_loader or fetch_matter_details
    details = loader(matter_id, resolution.row) if matter_id else dict(resolution.row)
    auth = authorizer or refuse_if_billed
    auth(details, username)

    graph = graph_client or GraphNoticeClient()
    preliminary = locate_preliminary_folder(details, graph)
    live_children = graph.list_children_by_id(preliminary.drive_id, preliminary.folder_id)
    existing = find_existing_notice(live_children)
    if existing:
        result = {"status": "exists", "item": existing, "folder": preliminary.__dict__, "warnings": []}
        record_runtime_event(
            "exists",
            details,
            files_read=[str(TEMPLATE_PATH.relative_to(REPO_ROOT))],
            files_written=[],
        )
        return result

    with tempfile.TemporaryDirectory(prefix="caseforge-noa-") as tmp:
        output = Path(tmp) / notice_filename(clean_text(details.get("client_name") or details.get("matter_name")))
        path, warnings = populate_notice_docx(output, details, today=today)
        filename = output.name
        upload_result = upload_notice_no_overwrite(graph, preliminary, filename, path.read_bytes())
    item = upload_result.get("item") if isinstance(upload_result.get("item"), Mapping) else {}
    if clean_text(item.get("name")):
        filename = clean_text(item.get("name"))
    details["company_reference"] = normalise_company_reference(details.get("company_reference")) or normalise_company_reference(item.get("company_reference"))
    result = {
        "status": upload_result["status"],
        "item": dict(item),
        "filename": filename,
        "folder": preliminary.__dict__,
        "warnings": warnings,
        "client_name": clean_text(details.get("client_name") or details.get("matter_name")),
        "company_reference": clean_text(details.get("company_reference")),
    }
    record_notice_output(result, details, source=client_query)
    record_runtime_event(
        str(upload_result["status"]),
        details,
        files_read=[str(TEMPLATE_PATH.relative_to(REPO_ROOT))],
        files_written=[clean_text(item.get("webUrl") or item.get("id") or filename)],
    )
    return result


def missing_notice_facts(details: Mapping[str, Any], court: str) -> list[str]:
    from onboarding.pipeline import step_ref

    missing: list[str] = []
    if not known_text(details.get("client_name") or details.get("matter_name")):
        missing.append("the client's name")
    if not normalise_company_reference(details.get("company_reference")):
        missing.append(f"the CaseForge reference ({step_ref('record')} records it)")
    if not known_text(details.get("respondent_name") or details.get("respondent")):
        missing.append("the respondent's name")
    if not clean_text(court):
        missing.append("the court (record it from the papers or the court finder)")
    has_order = bool(normalise_order_codes(details))
    if not has_order:
        missing.append("the orders applied for")
    elif normalise_order_codes(details) & CHILDREN_CODES and not children_summary_for_heading(details):
        missing.append("the children's names for the Children Act wording")
    return missing


def make_notice_for_matter(
    matter_id: str,
    *,
    dry_run: bool = False,
    graph_client: GraphNoticeClient | None = None,
    details_loader: Callable[[str, Mapping[str, Any]], dict[str, Any]] | None = None,
    court_loader: Callable[[str], str] | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    mid = clean_text(matter_id)
    if not mid:
        return {"status": "refused", "reason": "No matter number was given. Nothing was made."}
    loader = details_loader or fetch_matter_details
    try:
        details = loader(mid, {"matter_id": mid})
    except Exception as exc:
        return {"status": "failed", "reason": f"The matter record could not be read ({type(exc).__name__}). Nothing was made."}
    details = dict(details or {})
    details.setdefault("matter_id", mid)
    if not clean_text(details.get("client_name") or details.get("matter_name")):
        return {"status": "refused", "reason": f"Matter {mid} was not found in caseforge-clientdb. Nothing was made."}

    court = clean_text(details.get("court_name") or details.get("court"))
    if not court:
        court = clean_text((court_loader or _recorded_court)(mid))
    missing = missing_notice_facts(details, court)
    if missing:
        return {
            "status": "refused",
            "reason": "The Notice of Acting needs " + ", ".join(missing) + ", which the matter record does not give. Nothing was made.",
            "missing": missing,
        }
    details["court_name"] = court

    try:
        graph = graph_client or GraphNoticeClient()
        preliminary = locate_preliminary_folder(details, graph)
        existing = find_existing_notice(graph.list_children_by_id(preliminary.drive_id, preliminary.folder_id))
        if existing:
            record_runtime_event("exists", details, files_read=[str(TEMPLATE_PATH.relative_to(REPO_ROOT))], files_written=[])
            return {
                "status": "exists",
                "reason": "A Notice of Acting is already in the matter's Preliminary-Docs folder; it was left as it is.",
                "item": existing,
                "filename": clean_text(existing.get("name")),
                "folder": preliminary.__dict__,
                "warnings": [],
            }
        filename = notice_filename(clean_text(details.get("client_name") or details.get("matter_name")))
        with tempfile.TemporaryDirectory(prefix="caseforge-noa-") as tmp:
            path, warnings = populate_notice_docx(Path(tmp) / filename, details, today=today)
            if dry_run:
                return {
                    "status": "would_create",
                    "reason": "Dry run: the Notice of Acting would be saved in the matter's Preliminary-Docs folder.",
                    "filename": filename,
                    "folder": preliminary.__dict__,
                    "warnings": warnings,
                }
            upload = upload_notice_no_overwrite(graph, preliminary, filename, path.read_bytes())
    except NoticeOfActingError as exc:
        return {"status": "refused", "reason": f"{exc} Nothing was made."}
    except Exception as exc:
        return {"status": "failed", "reason": f"The Notice of Acting could not be saved ({type(exc).__name__})."}

    item = dict(upload.get("item") or {})
    status = str(upload["status"])
    record_runtime_event(
        status,
        details,
        files_read=[str(TEMPLATE_PATH.relative_to(REPO_ROOT))],
        files_written=[clean_text(item.get("webUrl") or item.get("id") or filename)] if upload.get("uploaded") else [],
    )
    reason = (
        "Notice of Acting saved in the matter's Preliminary-Docs folder."
        if status == "created"
        else "A Notice of Acting appeared in the folder meanwhile; it was left as it is."
    )
    return {
        "status": status,
        "reason": reason,
        "item": item,
        "filename": clean_text(item.get("name")) or filename,
        "folder": preliminary.__dict__,
        "warnings": warnings,
    }


def format_result(result: Mapping[str, Any]) -> str:
    status = clean_text(result.get("status"))
    if status == "ambiguous":
        lines = ["I found more than one possible client. I have not created the Notice of Acting. Please include the CaseForge reference or pick one:"]
        for row in list(result.get("candidates") or [])[:6]:
            lines.append(f"- {candidate_label(row)}")
        return "\n".join(lines)
    if status == "no_match":
        return f"No local client DB match found for: {clean_text(result.get('query_used'))}"
    item = result.get("item") if isinstance(result.get("item"), Mapping) else {}
    name = clean_text(item.get("name") or result.get("filename") or "Notice of Acting")
    web_url = graph_files.short_link_for_item(item) if item else ""
    link = f"[{name}]({web_url})" if web_url else name
    folder = result.get("folder") if isinstance(result.get("folder"), Mapping) else {}
    folder_name = clean_text(folder.get("name")) or "Preliminary Docs"
    if status == "exists":
        text = f"Notice of Acting already exists in {folder_name}:\n\n{link}"
    else:
        ref = clean_text(result.get("company_reference"))
        client = clean_text(result.get("client_name"))
        label = f" for {client}" if client else ""
        ref_text = f" ({ref})" if ref else ""
        text = f"Created Notice of Acting{label}{ref_text} in {folder_name}:\n\n{link}"
    warnings = [clean_text(item) for item in result.get("warnings") or [] if clean_text(item)]
    if warnings:
        text += "\n\nWarnings:\n" + "\n".join(f"- {warning}" for warning in warnings)
    return text


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a Notice of Acting in a live matter Preliminary Docs folder.")
    parser.add_argument("client_query")
    parser.add_argument("--username", default="")
    args = parser.parse_args(argv)
    result = create_notice_of_acting(args.client_query, username=args.username or None)
    print(format_result(result))
    return 0 if clean_text(result.get("status")) in {"created", "exists"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
