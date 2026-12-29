#!/usr/bin/env python3
"Why did this email go there? Replay one stored email through the classifier, read-only."

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from tools.agents import job_queue
from tools.mail_intake import classifier, raw_capture
from tools.mail_intake.core import JOB_TYPE, default_escalation_model, sha256_hex

MODEL_MODES = ("auto", "stored", "live", "skip")
_CODE_RE = re.compile(r"^[a-z0-9_:-]{1,80}$")


class ReadOnlyGraph:
    "A Graph client that can only read: any method other than GET is refused before it"

    def __init__(self, client: Any) -> None:
        self._client = client

    def graph(self, method: str, path: str, **kwargs: Any) -> Any:
        if str(method or "").upper() != "GET":
            raise PermissionError(f"replay is read-only: {method} refused")
        return self._client.graph(method, path, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)


class OfflineGraph:
    "Stands in when no Graph credentials are available: every call fails, so a replay"

    mailbox_upn = ""

    def mailbox_path(self, suffix: str) -> str:
        return suffix

    def token(self) -> str:
        raise classifier.GraphError("offline replay: no Graph access")

    def graph(self, method: str, path: str, **_kwargs: Any) -> Any:
        raise classifier.GraphError(f"offline replay: {method} not available")




def _read_only_connection(db_path: str | Path | None) -> sqlite3.Connection | None:
    path = job_queue.resolve_db_path(db_path or None)
    if not path.exists():
        return None
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def stored_job(*, job_id: str = "", message_id: str = "", db_path: str | Path | None = None) -> dict[str, Any] | None:
    "The mail-intake job for this email, read with a read-only connection (``mode=ro``):"
    conn = _read_only_connection(db_path)
    if conn is None:
        return None
    try:
        if job_id:
            row = conn.execute("SELECT * FROM agent_jobs WHERE job_id = ?", (job_id,)).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM agent_jobs WHERE idempotency_key = ? AND job_type = ? LIMIT 1",
                (f"mail-intake-message:{sha256_hex(message_id)}", JOB_TYPE),
            ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if row is None:
        return None
    data = dict(row)
    data["state"] = job_queue.json_loads(str(data.pop("state_json", "{}") or "{}"), {})
    data["payload"] = job_queue.json_loads(str(data.pop("payload_json", "{}") or "{}"), {})
    return data


def load_capture(key_or_path: str, capture_root: Path | None = None) -> dict[str, Any] | None:
    "The message as the classifier saw it, from its Tier 1 raw capture, or None."
    value = str(key_or_path or "").strip()
    if not value:
        return None
    path = Path(value)
    if not path.suffix:
        root = capture_root if capture_root is not None else raw_capture.CAPTURE_ROOT
        path = root / f"{value}.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    message = data.get("message") if isinstance(data, dict) else None
    return message if isinstance(message, dict) and message.get("id") else None


def stored_model_answers(state: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    "The route answer and the matter answer a stored classification recorded, in the shape"
    ai = state.get("ai") if isinstance(state.get("ai"), dict) else None
    route_answer = None
    if ai:
        route_answer = {key: ai.get(key) for key in ("route", "confidence", "reason", "model", "missing") if key in ai}
        for key in ("escalated_from", "escalation_failed", "escalation_errors"):
            if key in ai:
                route_answer[key] = ai[key]
        if ai.get("confidence_invalid"):
            route_answer["confidence"] = math.nan
    matter = state.get("ai_matter") if isinstance(state.get("ai_matter"), dict) else None
    return route_answer, (dict(matter) if matter else None)




def _classifier_args(args: argparse.Namespace, message_id: str, run_ai: bool) -> argparse.Namespace:
    return argparse.Namespace(
        message_id=message_id,
        db_path=args.db_path,
        index_path=args.index_path,
        client="",
        run_ai=run_ai,
        models=args.models,
        ai_timeout_seconds=args.ai_timeout_seconds,
        escalation_model=args.escalation_model,
        escalation_threshold=args.escalation_threshold,
        confident_enough=args.confident_enough,
        no_escalate_on_review=args.no_escalate_on_review,
        allow_downstream_enqueue=False,
        allow_email_print_write=False,
        allow_raw_capture_sync=False,
        skip_sos_to_court_draft=True,
        tenant_id=args.tenant_id,
        client_id=args.client_id,
        client_secret=args.client_secret,
        mailbox_upn=args.mailbox_upn,
        max_retries=args.max_retries,
        retry_base_seconds=args.retry_base_seconds,
    )


def replay(args: argparse.Namespace, *, client: Any = None) -> dict[str, Any]:
    "Re-run one email through the classifier without writing anything. Returns the dry-run"
    job = None
    message: dict[str, Any] | None = None
    source = ""
    message_id = str(args.message_id or "").strip()
    if args.job_id:
        job = stored_job(job_id=args.job_id, db_path=args.db_path)
        if job is None:
            raise SystemExit(f"no job {args.job_id} in the ops database")
        message_id = str((job.get("payload") or {}).get("message_id") or "").strip()
        if not message_id:
            raise SystemExit("that job carries no message id")
    if args.capture:
        message = load_capture(args.capture)
        if message is None:
            raise SystemExit("no readable raw capture for that key")
        message_id = str(message["id"])
        source = "capture"
    if not message_id:
        raise SystemExit("give --message-id, --job-id or --capture")
    if job is None:
        job = stored_job(message_id=message_id, db_path=args.db_path)
    if message is None and args.source in {"auto", "capture"}:
        message = load_capture(raw_capture._message_key(message_id))
        if message is not None:
            source = "capture"
        elif args.source == "capture":
            raise SystemExit("no raw capture for that message")
    if message is None:
        source = "graph"

    state = (job or {}).get("state") if isinstance((job or {}).get("state"), dict) else {}
    route_answer, matter_answer = stored_model_answers(state)
    mode = args.model
    if mode == "auto":
        mode = "stored" if state else "skip"
    ai_decision: dict[str, Any] | None = None
    ai_matter_decision: dict[str, Any] | None = None
    if mode == "stored":
        ai_decision = route_answer if route_answer is not None else {}
        ai_matter_decision = matter_answer if matter_answer is not None else {}

    if client is None:
        if args.offline:
            client = OfflineGraph()
        else:
            from tools.mail_intake.core import make_mail_client

            try:
                client = make_mail_client(_classifier_args(args, message_id, False))
            except SystemExit:
                if source != "capture":
                    raise
                client = OfflineGraph()
    client = ReadOnlyGraph(client)
    if message is None:
        try:
            message = classifier.fetch_message_with_thread_root(client, message_id)
        except classifier.GraphError as exc:
            if int(getattr(exc, "status", 0) or 0) == 404:
                raise SystemExit("Graph no longer has a message at that id (moved or deleted); try --source capture") from None
            raise

    classification = classifier.classify_message_by_id(
        _classifier_args(args, message_id, mode in {"stored", "live"}),
        client=client,
        message=message,
        ai_decision=ai_decision,
        ai_matter_decision=ai_matter_decision,
        dry_run=True,
    )
    classification["replay"] = {
        "source": source,
        "model_mode": mode,
        "stored_route_answer": route_answer is not None,
        "stored_matter_answer": matter_answer is not None,
        "job_id": str((job or {}).get("job_id") or ""),
        "job_status": str((job or {}).get("status") or ""),
        "stored": _stored_outcome(state),
        "handled_keys": _handled_keys(message or {}),
    }
    if args.show_subject:
        classification["replay"]["_message"] = {
            "subject": str((message or {}).get("subject") or ""),
            "sender_domain": classifier.sender_domain(message or {}),
        }
    return classification


def _handled_keys(message: dict[str, Any]) -> dict[str, str]:
    "Hashes of the message's identity, for matching it against what has already been filed. Never the ids."
    import hashlib

    internet = str(message.get("internetMessageId") or "").strip()
    graph_id = str(message.get("id") or "").strip()
    return {
        "sha256": sha256_hex(internet) if internet else "",
        "sha1_internet": hashlib.sha1(internet.encode("utf-8")).hexdigest() if internet else "",
        "sha1_id": hashlib.sha1(graph_id.encode("utf-8")).hexdigest() if graph_id and not internet else "",
    }


def _stored_outcome(state: dict[str, Any]) -> dict[str, Any]:
    if not state:
        return {}
    recommendation = state.get("recommendation") or {}
    return {
        "route": str((state.get("routing") or {}).get("applied_route", {}).get("route") or (state.get("deterministic") or {}).get("route") or ""),
        "action": str(recommendation.get("action") or ""),
        "manual_review_reason": str(recommendation.get("manual_review_reason") or ""),
        "processed_reason": str(recommendation.get("processed_reason") or ""),
        "matter_id": str((state.get("matter") or {}).get("matter_id") or ""),
    }




def _error_text(error: Any, show: bool) -> str:
    text = str(error or "")
    if show or _CODE_RE.match(text):
        return text
    return "withheld (--show-subject shows it)"


def summarise(classification: dict[str, Any], *, show_subject: bool = False) -> dict[str, Any]:
    "The answer to \"why did this email go there\", PII-safe unless ``show_subject``."
    routing = classification.get("routing") or {}
    initial = routing.get("initial_deterministic") or classification.get("deterministic") or {}
    applied = routing.get("applied_route") or classification.get("deterministic") or {}
    recommendation = classification.get("recommendation") or {}
    matter = classification.get("matter") or {}
    filing = classification.get("filing") or {}
    ai = classification.get("ai") or {}
    ai_matter = classification.get("ai_matter") or {}
    downstream = classification.get("downstream") or {}
    trigger = classification.get("pipeline_trigger") or {}

    holds: dict[str, Any] = {}
    for key in ("manual_review_reason", "deferred_review_reason", "processed_reason"):
        if recommendation.get(key):
            holds[key] = recommendation[key]
    if downstream.get("reason") in {"casework_off", "too_old"}:
        holds["filing_hold"] = downstream["reason"]
        holds["filing_hold_worker"] = downstream.get("worker", "")
    if routing.get("ai_skipped"):
        holds["model_not_asked"] = routing["ai_skipped"]
    auto = (classification.get("automatic_reply") or {}).get("reasons") or []
    if auto:
        holds["automatic_reply"] = list(auto)

    model: dict[str, Any] = {}
    if ai:
        model = {
            "route": ai.get("route", ""),
            "confidence": ai.get("confidence"),
            "model": ai.get("model", ""),
            "applied": bool(routing.get("ai_applied")),
        }
        for key in ("confidence_invalid", "escalation_failed"):
            if ai.get(key):
                model[key] = True
        if isinstance(ai.get("escalated_from"), dict):
            model["escalated_from"] = {k: ai["escalated_from"].get(k) for k in ("route", "confidence", "model")}
        if show_subject:
            model["reason"] = ai.get("reason", "")
            model["missing"] = ai.get("missing", "")
    if ai_matter:
        model["matter"] = {
            "matter_id": str(ai_matter.get("matter_id") or ""),
            "confidence": ai_matter.get("confidence"),
            "model": ai_matter.get("model", ""),
            "applied": bool(ai_matter.get("applied")),
            "candidate_count": ai_matter.get("candidate_count", 0),
            "skipped": str(ai_matter.get("skipped") or ""),
        }

    report: dict[str, Any] = {
        "message_id_hash": str((classification.get("message") or {}).get("message_id_hash") or ""),
        "replay": {k: v for k, v in (classification.get("replay") or {}).items() if not k.startswith("_")},
        "route": str(applied.get("route") or ""),
        "route_source": str(routing.get("route_source") or ""),
        "recommendation": {
            "action": str(recommendation.get("action") or ""),
            "job_type": str(recommendation.get("recommended_job_type") or ""),
            "confidence": recommendation.get("confidence"),
        },
        "rules": {
            "initial_route": str(initial.get("route") or ""),
            "initial_confidence": initial.get("confidence"),
            "fired": list(initial.get("reasons") or []),
            "applied_route": str(applied.get("route") or ""),
            "applied_reasons": list(applied.get("reasons") or []),
        },
        "matter": {
            "matched": bool(matter.get("matched")),
            "matter_id": str(matter.get("matter_id") or ""),
            "how": [part for part in str(matter.get("match_reason") or "").split(",") if part],
            "score": matter.get("match_score", 0),
            "confidence": matter.get("match_confidence"),
            "book": str(matter.get("root_label") or ""),
            "target_folder_status": str(filing.get("target_folder_status") or ""),
            "candidates": list(classification.get("replay_candidates") or []),
        },
        "lookup_errors": [
            {"stage": str(row.get("stage") or ""), "error": _error_text(row.get("error"), show_subject)}
            for row in classification.get("lookup_errors") or []
        ],
        "lookup_warnings": [
            {"stage": str(row.get("stage") or ""), "error": _error_text(row.get("error"), show_subject)}
            for row in classification.get("lookup_warnings") or []
        ],
        "holds": holds,
        "model": model,
        "would_do": {
            "email_print": str(downstream.get("would_enqueue") or ""),
            "caseflow_trigger": str(trigger.get("kind") or "") if trigger.get("would_record") else "",
            "caseflow_trigger_reason": str(trigger.get("reason") or ""),
        },
    }
    stored = report["replay"].get("stored") or {}
    if stored:
        report["matches_stored"] = (
            stored.get("route") == report["route"]
            and stored.get("action") == report["recommendation"]["action"]
            and stored.get("matter_id") == report["matter"]["matter_id"]
        )
    if show_subject:
        report["detail"] = {
            **((classification.get("replay") or {}).get("_message") or {}),
            "client_name": str(matter.get("client_name") or ""),
            "matter_folder": str(filing.get("matter_folder") or ""),
            "target_folder": str(filing.get("target_folder") or ""),
        }
    return report


def render_text(report: dict[str, Any]) -> str:
    lines = [f"email {report['message_id_hash'][:12]}  (source {report['replay'].get('source', '')}, model {report['replay'].get('model_mode', '')})"]
    rec = report["recommendation"]
    lines.append(f"route:          {report['route']}  [{report['route_source']}]")
    lines.append(f"recommendation: {rec['action']}" + (f" -> {rec['job_type']}" if rec["job_type"] else "") + f"  (confidence {rec['confidence']})")
    rules = report["rules"]
    lines.append(f"rules:          {rules['initial_route']} {rules['initial_confidence']}: {', '.join(rules['fired']) or '(none)'}")
    if rules["applied_reasons"] != rules["fired"]:
        lines.append(f"  applied:      {rules['applied_route']}: {', '.join(rules['applied_reasons'])}")
    m = report["matter"]
    if m["matched"]:
        lines.append(f"matter:         {m['matter_id']} ({m['book']}) by {', '.join(m['how']) or '?'}  score {m['score']}, folder {m['target_folder_status'] or 'n/a'}")
    else:
        lines.append("matter:         none")
    for row in m["candidates"]:
        lines.append(f"  candidate     {row.get('matter_id')} score {row.get('score')}: {', '.join(row.get('reasons') or [])}")
    for row in report["lookup_errors"]:
        lines.append(f"lookup error:   {row['stage']}: {row['error']}")
    for row in report["lookup_warnings"]:
        lines.append(f"lookup warning: {row['stage']}: {row['error']}")
    for key, value in report["holds"].items():
        lines.append(f"hold:           {key} = {value}")
    model = report["model"]
    if model.get("route"):
        lines.append(f"model:          {model['route']} {model.get('confidence')} ({model.get('model')}){' applied' if model.get('applied') else ''}")
        if model.get("reason"):
            lines.append(f"  reason:       {model['reason']}")
    if model.get("matter"):
        mm = model["matter"]
        if mm.get("skipped"):
            lines.append(f"model matter:   not asked ({mm['skipped']})")
        else:
            lines.append(f"model matter:   {mm['matter_id'] or 'none'} {mm['confidence']} ({mm['model']}){' applied' if mm['applied'] else ''}")
    would = report["would_do"]
    trigger = would["caseflow_trigger"] or f"none ({would['caseflow_trigger_reason'] or 'not checked'})"
    lines.append(f"would queue:    {would['email_print'] or 'nothing'}; caseflow trigger: {trigger}")
    stored = report["replay"].get("stored") or {}
    if stored:
        lines.append(
            f"stored run:     {stored.get('route')} / {stored.get('action')} "
            f"{stored.get('manual_review_reason') or stored.get('processed_reason') or ''} "
            f"matter {stored.get('matter_id') or 'none'}  -> {'same' if report.get('matches_stored') else 'DIFFERS'}"
        )
    for key, value in (report.get("detail") or {}).items():
        lines.append(f"{key + ':':16}{value}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    which = parser.add_argument_group("which email (one)")
    which.add_argument("--message-id", default="", help="Graph message id.")
    which.add_argument("--job-id", default="", help="mail-intake queue job id.")
    which.add_argument("--capture", default="", help="Raw-capture key (24 hex) or path to its .json.")
    parser.add_argument("--source", choices=("auto", "capture", "graph"), default="auto",
                        help="Where to read the email: its raw capture (what the classifier saw), or Graph now. auto: capture if there is one.")
    parser.add_argument("--model", choices=MODEL_MODES, default="auto",
                        help="stored: reuse the stored model answers; live: ask the model again; skip: rules only. auto: stored when a stored run exists, else skip.")
    parser.add_argument("--show-subject", action="store_true", help="Owner's use: add subject, sender domain, client, folders, model reason and raw errors.")
    parser.add_argument("--json", action="store_true", help="Print the report as JSON.")
    parser.add_argument("--offline", action="store_true", help="No Graph at all (a capture replay without credentials).")
    parser.add_argument("--db-path", default="")
    parser.add_argument("--index-path", default=str(classifier.INDEX_PATH))
    parser.add_argument("--models", default=os.getenv("CASEFORGE_MAIL_INTAKE_CLASSIFIER_MODELS", ""))
    parser.add_argument("--ai-timeout-seconds", type=float, default=45.0)
    parser.add_argument("--escalation-model", default=default_escalation_model())
    parser.add_argument("--escalation-threshold", type=float, default=float(os.getenv("CASEFORGE_MAIL_INTAKE_ESCALATION_THRESHOLD", "0.75") or 0.75))
    parser.add_argument("--confident-enough", type=float, default=float(os.getenv("CASEFORGE_MAIL_INTAKE_CONFIDENT_ENOUGH", "0.9") or 0.9))
    parser.add_argument("--no-escalate-on-review", action="store_true")
    parser.add_argument("--tenant-id", default="")
    parser.add_argument("--client-id", default="")
    parser.add_argument("--client-secret", default="")
    parser.add_argument("--mailbox-upn", default=os.getenv("GRAPH_MAILBOX_UPN", ""))
    parser.add_argument("--max-retries", type=int, default=5)
    parser.add_argument("--retry-base-seconds", type=float, default=0.8)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if sum(bool(v) for v in (args.message_id, args.job_id, args.capture)) != 1:
        raise SystemExit("give exactly one of --message-id, --job-id, --capture")
    from env_bootstrap import load_repo_secrets

    load_repo_secrets(repo_root=REPO_ROOT, required_keys=())
    report = summarise(replay(args), show_subject=args.show_subject)
    print(json.dumps(report, indent=2, sort_keys=True, default=str) if args.json else render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
