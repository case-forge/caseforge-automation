#!/usr/bin/env python3

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

try:
    from . import job_queue
except ImportError:
    import job_queue


MatterLookup = Callable[[str, dict[str, Any]], list[dict[str, Any]]]
DraftAdapter = Callable[[dict[str, Any]], dict[str, Any]]
DEFAULT_PROCESS_SERVER_EMAIL = "support@referrer.example"


@dataclass(frozen=True)
class WorkflowResult:
    status: str
    state: dict[str, Any]
    blocker_text: str = ""
    error_text: str = ""



def _process_server_name() -> str:
    import firm_profile

    return firm_profile.load_profile().process_server.name or "the process server"

def normalise_text(value: str) -> str:
    return " ".join(str(value or "").lower().split())


def classify_order(text: str) -> str:
    body = normalise_text(text)
    if not body:
        return "unknown"
    if any(term in body for term in ("hearing notice", "notice of hearing", "listed for hearing")):
        return "hearing_notice"
    if any(term in body for term in ("directions order", "case management order", "directions on")):
        return "directions_order"
    if "next hearing" in body or "listed on" in body or "listed at" in body:
        return "directions_order"
    if any(term in body for term in ("interim order", "sealed order", "without notice order", "return hearing")):
        return "interim_order"
    if any(term in body for term in ("final order", "final non-molestation order", "final child arrangements order")):
        return "final_order"
    if "non-molestation order" in body and not any(term in body for term in ("interim", "return hearing")):
        return "final_order"
    return "unknown"


def missing_required_facts(payload: dict[str, Any], classification: str) -> list[str]:
    missing: list[str] = []
    if classification == "unknown":
        missing.append("order type or document text")
    for key, label in (
        ("client_email", "client email"),
        ("order_file", "order document"),
    ):
        if not str(payload.get(key, "") or "").strip():
            missing.append(label)
    if classification in {"interim_order", "directions_order", "hearing_notice"}:
        if not str(payload.get("hearing_date", "") or "").strip():
            missing.append("next hearing date")
    if payload.get("needs_service", True):
        for key, label in (
            ("respondent_name", "respondent name"),
            ("service_address", "service address or safe service instructions"),
        ):
            if not str(payload.get(key, "") or "").strip():
                missing.append(label)
    return missing


def lookup_matter_sql(hint: str, _payload: dict[str, Any]) -> list[dict[str, Any]]:
    hint = str(hint or "").strip()
    if not hint:
        return []
    try:
        import sys

        tools_dir = str(Path(__file__).resolve().parents[1])
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        from clientdb_sql import get_connection
    except Exception:
        return []

    like = f"%{hint}%"
    queries = [
        (
            """
            SELECT TOP 5
                CAST(m.matter_id AS nvarchar(128)) AS matter_id,
                COALESCE(CAST(m.matter_ref AS nvarchar(128)), CAST(m.reference AS nvarchar(128)), '') AS matter_ref,
                COALESCE(CAST(p.full_name AS nvarchar(256)), CAST(p.name AS nvarchar(256)), '') AS client_name
            FROM matters m
            LEFT JOIN people p ON p.person_id = m.client_person_id
            WHERE CAST(m.matter_id AS nvarchar(128)) = ?
               OR CAST(m.matter_ref AS nvarchar(128)) LIKE ?
               OR CAST(m.reference AS nvarchar(128)) LIKE ?
               OR p.full_name LIKE ?
               OR p.name LIKE ?
            ORDER BY m.matter_id
            """,
            (hint, like, like, like, like),
        ),
        (
            """
            SELECT TOP 5
                CAST(m.matter_id AS nvarchar(128)) AS matter_id,
                COALESCE(CAST(m.matter_ref AS nvarchar(128)), CAST(m.reference AS nvarchar(128)), '') AS matter_ref,
                COALESCE(CAST(a.canonical_name AS nvarchar(256)), CAST(a.person_name AS nvarchar(256)), '') AS client_name
            FROM person_aliases a
            JOIN matters m ON m.client_person_id = a.person_id
            WHERE a.alias_name LIKE ? OR a.alias LIKE ?
            ORDER BY m.matter_id
            """,
            (like, like),
        ),
    ]
    matches: list[dict[str, Any]] = []
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            for query, params in queries:
                try:
                    cur.execute(query, params)
                    columns = [str(col[0]) for col in cur.description or []]
                    for row in cur.fetchall():
                        record = {columns[i]: row[i] for i in range(len(columns))}
                        matches.append({k: "" if v is None else str(v) for k, v in record.items()})
                except Exception:
                    continue
    except Exception:
        return []
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for item in matches:
        key = str(item.get("matter_id") or item.get("matter_ref") or item)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def lookup_matter_graph(hint: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    _ = hint
    matches = payload.get("graph_matches", [])
    return [dict(item) for item in matches if isinstance(item, dict)]


def resolve_matter(
    payload: dict[str, Any],
    *,
    sql_lookup: MatterLookup = lookup_matter_sql,
    graph_lookup: MatterLookup = lookup_matter_graph,
) -> tuple[dict[str, Any] | None, str, str]:
    exact_id = str(payload.get("matter_id") or payload.get("exact_matter_id") or "").strip()
    exact_ref = str(payload.get("matter_ref") or payload.get("exact_matter_ref") or "").strip()
    exact_folder = str(payload.get("matter_folder") or payload.get("exact_matter_folder") or "").strip()
    if exact_id or exact_ref or exact_folder:
        return (
            {
                "matter_id": exact_id or exact_ref or exact_folder,
                "matter_ref": exact_ref,
                "folder": exact_folder,
                "source": "explicit",
            },
            "explicit",
            "",
        )

    hint = str(payload.get("matter_hint") or payload.get("client_hint") or "").strip()
    if not hint:
        return None, "none", "missing exact matter or client/matter hint"

    sql_matches = sql_lookup(hint, payload)
    if len(sql_matches) == 1:
        match = dict(sql_matches[0])
        match["source"] = "azure_sql"
        return match, "azure_sql", ""
    if len(sql_matches) > 1:
        return None, "azure_sql", f"ambiguous client database matter match ({len(sql_matches)} matches)"

    graph_matches = graph_lookup(hint, payload)
    if len(graph_matches) == 1:
        match = dict(graph_matches[0])
        match["source"] = "graph"
        return match, "graph", ""
    if len(graph_matches) > 1:
        return None, "graph", f"ambiguous Graph folder match ({len(graph_matches)} matches)"
    return None, "none", "no unambiguous matter match"


def _artifact_payload(kind: str, payload: dict[str, Any], matter: dict[str, Any], classification: str) -> dict[str, Any]:
    artifact = {
        "kind": kind,
        "draft_only": True,
        "matter": matter,
        "classification": classification,
        "source_ids": payload.get("source_ids", []),
        "order_file": payload.get("order_file", ""),
        "hearing_date": payload.get("hearing_date", ""),
    }
    if kind == "process_server_service_email_draft":
        artifact.update(
            {
                "process_server_email": str(payload.get("process_server_email") or DEFAULT_PROCESS_SERVER_EMAIL),
                "attachment_policy": "attach_each_document_separately_never_zip",
                "required_documents": [
                    "sealed order",
                    "application",
                    "witness statement",
                    "notice of acting",
                    "respondent information",
                ],
                "statement_of_service_owner": f"{_process_server_name()} / process server",
            }
        )
    if kind == "counsel_follow_up_task":
        artifact.update(
            {
                "papers_policy": "do_not_attach_papers_until_counsel_accepts",
                "hearing_label_policy": "use generic hearing label; do not describe as non-molestation order in request",
            }
        )
    return artifact


def _safe_create_draft(adapter: DraftAdapter | None, artifact: dict[str, Any]) -> dict[str, Any]:
    if adapter is None:
        return {"created": False, "stored_as": "job_artifact", "draft_only": True}
    return adapter(dict(artifact))


LiveStatusWriter = Callable[..., dict[str, Any]]
BilledCheck = Callable[[Any], bool]


def _default_live_status_writer(matter_id: Any, **fields: Any) -> dict[str, Any]:
    try:
        from clientdb_sql import upsert_matter_live_status
    except ImportError:
        from tools.clientdb_sql import upsert_matter_live_status
    return upsert_matter_live_status(matter_id, **fields)


def _default_billed_check(matter_id: Any) -> bool:
    from onboarding.pipeline import billed

    return billed.is_billed(str(matter_id))[0]


def live_status_fields(
    payload: dict[str, Any], classification: str, obligation_tokens: list[str]
) -> dict[str, Any]:
    fields: dict[str, Any] = {}

    order_status = str(payload.get("order_status") or "").strip()
    if not order_status:
        received = str(payload.get("order_date") or payload.get("order_received_date") or "").strip()
        order_status = f"{classification} received {received}".strip() if received else classification
    if order_status:
        fields["order_status"] = order_status

    hearing_date = str(payload.get("hearing_date") or payload.get("next_hearing") or "").strip()
    court = str(payload.get("court") or payload.get("hearing_court") or "").strip()
    if hearing_date:
        fields["next_hearing_text"] = f"{hearing_date} | {court}" if court else hearing_date

    service_status = str(payload.get("service_status") or "").strip()
    if service_status:
        fields["service_status"] = service_status

    if obligation_tokens:
        fields["awaiting_next_step"] = ", ".join(dict.fromkeys(obligation_tokens))
    fields["latest_live_status"] = (
        f"Order intake ({classification}); awaiting: " + (", ".join(obligation_tokens) or "none")
    )
    return fields


def _write_live_status(
    matter_id: Any, fields: dict[str, Any], writer: LiveStatusWriter
) -> dict[str, Any]:
    if matter_id in (None, ""):
        return {"ok": False, "error": "no matter_id"}
    try:
        result = writer(matter_id, **fields)
        return {"ok": True, "result": result}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


def run_order_intake(
    job: dict[str, Any],
    *,
    db_path: str | Path | None = None,
    sql_lookup: MatterLookup = lookup_matter_sql,
    graph_lookup: MatterLookup = lookup_matter_graph,
    draft_adapter: DraftAdapter | None = None,
    live_status_writer: LiveStatusWriter | None = None,
    billed_check: BilledCheck | None = None,
) -> WorkflowResult:
    payload = dict(job.get("payload") or {})
    state = dict(job.get("state") or {})
    job_id = str(job["job_id"])

    matter, matter_source, matter_blocker = resolve_matter(
        payload,
        sql_lookup=sql_lookup,
        graph_lookup=graph_lookup,
    )
    state["matter_resolution"] = {"source": matter_source, "matter": matter or {}, "blocker": matter_blocker}
    if matter is None:
        blocker = f"Matter not resolved: {matter_blocker}"
        job_queue.update_job(
            job_id,
            status="blocked",
            state=state,
            blocker_text=blocker,
            event_type="blocked",
            event_message=blocker,
            db_path=db_path,
        )
        return WorkflowResult("blocked", state, blocker_text=blocker)

    text_parts = [
        str(payload.get("document_text") or ""),
        str(payload.get("message_text") or ""),
        str(payload.get("subject") or ""),
    ]
    classification = str(payload.get("order_type") or "").strip() or classify_order("\n".join(text_parts))
    state["classification"] = classification
    state["draft_only"] = True
    missing = missing_required_facts(payload, classification)
    state["missing_facts"] = missing
    if missing:
        blocker = "Missing required facts: " + ", ".join(missing)
        job_queue.update_job(
            job_id,
            status="blocked",
            state=state,
            matter_id=str(matter.get("matter_id") or ""),
            blocker_text=blocker,
            event_type="blocked",
            event_message=blocker,
            event_payload={"missing_facts": missing},
            db_path=db_path,
        )
        return WorkflowResult("blocked", state, blocker_text=blocker)

    drafted: list[str] = []
    skipped: list[str] = []
    obligation_tokens: list[str] = []

    client_artifact = _artifact_payload("client_order_email_draft", payload, matter, classification)
    _safe_create_draft(draft_adapter, client_artifact)
    job_queue.add_artifact(job_id, "email_draft", "Client order email draft", client_artifact, db_path=db_path)
    drafted.append("client order email draft")
    obligation_tokens.append("send_to_client")

    if payload.get("needs_service", True):
        service_artifact = _artifact_payload("process_server_service_email_draft", payload, matter, classification)
        _safe_create_draft(draft_adapter, service_artifact)
        job_queue.add_artifact(job_id, "email_draft", "Process-server service email draft", service_artifact, db_path=db_path)
        drafted.append("process-server service email draft")
        obligation_tokens.append("arrange_service")
    else:
        skipped.append("process-server draft: service not required")

    if classification != "final_order":
        counsel_artifact = _artifact_payload("counsel_follow_up_task", payload, matter, classification)
        job_queue.add_artifact(job_id, "task_draft", "Counsel follow-up task draft", counsel_artifact, db_path=db_path)
        drafted.append("counsel follow-up task draft")
        obligation_tokens.append("book_counsel")
        bundle_artifact = _artifact_payload("bundle_preparation_task", payload, matter, classification)
        job_queue.add_artifact(job_id, "task_draft", "Bundle preparation task draft", bundle_artifact, db_path=db_path)
        drafted.append("bundle preparation task draft")
        obligation_tokens.append("prepare_bundle")
    else:
        skipped.append("counsel/bundle follow-up: final order")

    matter_id = matter.get("matter_id")
    live_fields = live_status_fields(payload, classification, obligation_tokens)
    check = billed_check or _default_billed_check
    permitted = False
    if matter_id not in (None, ""):
        try:
            permitted = check(matter_id) is False
        except Exception:
            permitted = False
    if permitted:
        live_result = _write_live_status(
            matter_id, live_fields, live_status_writer or _default_live_status_writer
        )
    else:
        live_result = {"ok": False, "error": "matter is billed"}
    state["live_status"] = {"fields": live_fields, "result": live_result}

    state["done"] = ["matter resolved", f"classified as {classification}"]
    state["drafted"] = drafted
    state["skipped"] = skipped
    state["blocked"] = []
    state["status_report"] = {
        "done": state["done"],
        "drafted": drafted,
        "skipped": skipped,
        "blocked": [],
        "live_status_written": bool(live_result.get("ok")),
    }
    job_queue.update_job(
        job_id,
        status="done",
        state=state,
        matter_id=str(matter.get("matter_id") or ""),
        event_type="completed",
        event_message="Order intake completed as draft-only workflow",
        event_payload=state["status_report"],
        db_path=db_path,
    )
    return WorkflowResult("done", state)
