from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from atomic_json import atomic_write_json

REPO_ROOT = Path(__file__).resolve().parents[2]
INTAKE_SCRIPT = REPO_ROOT / "tools" / "onboarding" / "referralpartner-intake-check.py"
RECORDED = {"inserted", "already-in-sql", "returning-client-review"}
HANDLED_NO_MATTER = {"not-a-referral"}
EVENT = "operator"


def enabled() -> bool:
    return os.environ.get("IDEMILI", "1").strip().lower() not in {"0", "false", "no", "off"}


def _intake_module() -> Any:
    spec = importlib.util.spec_from_file_location("referralpartner_intake_check", INTAKE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_intake(row: dict[str, Any]) -> str:
    with tempfile.TemporaryDirectory(prefix="idemili-") as tmp:
        report = Path(tmp) / "report.json"
        atomic_write_json(report, {"rows": [row]})
        proc = subprocess.run(
            [sys.executable, str(INTAKE_SCRIPT), "--report-json", str(report)],
            capture_output=True, text=True, timeout=300, cwd=str(REPO_ROOT), check=False,
        )
    if proc.returncode != 0:
        return "intake-exited-nonzero"
    return _intake_module()._last_logged_status_by_message_id().get(str(row["message_id"]), "")


def _matter_for(message_id: str) -> str:
    module = _intake_module()
    matter = ""
    try:
        with module.INTAKE_LOG.open("r", encoding="utf-8") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if str(entry.get("message_id") or "") == message_id and entry.get("matter_id"):
                    matter = str(entry["matter_id"])
    except OSError:
        return ""
    return matter


def _onboard(job: dict[str, Any], *, client: Any, fetch: Callable[..., dict[str, Any]], intake: Callable[[dict[str, Any]], str],
             carry_on: Callable[[str], Any] | None) -> dict[str, Any]:
    message_id = str((job.get("payload") or {}).get("message_id") or "").strip()
    if not message_id:
        return {"done": False, "why": "the job has no message id"}
    message = fetch(client, message_id)
    row = {
        "message_id": message_id,
        "subject": str(message.get("subject") or ""),
        "received_utc": str(message.get("receivedDateTime") or ""),
        "has_attachments": bool(message.get("hasAttachments")),
        "web_url": str(message.get("webLink") or ""),
        "category": "ReferralPartner",
    }
    status = intake(row)
    if status not in RECORDED:
        return {"done": False, "why": f"intake ended '{status or 'with no result'}'; a person needs to look"}
    result: dict[str, Any] = {"done": True, "intake": status}
    matter = _matter_for(message_id)
    if matter and carry_on is not None:
        try:
            carry_on(matter)
            result["carried_on"] = True
        except Exception as exc:
            result["carried_on"] = False
            result["carry_on_error"] = type(exc).__name__
    return result


def after_classification(
    job: dict[str, Any],
    classification: dict[str, Any],
    *,
    client: Any,
    db_path: str | Path | None = None,
    fetch: Callable[..., dict[str, Any]] | None = None,
    intake: Callable[[dict[str, Any]], str] | None = None,
    carry_on: Callable[[str], Any] | None = None,
) -> dict[str, Any] | None:
    if not enabled():
        return None
    route = str((classification.get("deterministic") or {}).get("route") or "")
    reason = str((classification.get("recommendation") or {}).get("manual_review_reason") or "")
    if (route, reason) != ("ReferralPartner", "referralpartner_intake_route"):
        return None
    from agents import job_queue

    job_id = str(job["job_id"])
    try:
        if fetch is None:
            from .classifier import fetch_message as fetch
        if carry_on is None:
            from onboarding.pipeline import new_client

            carry_on = lambda matter: new_client.process(matter)
        result = _onboard(job, client=client, fetch=fetch, intake=intake or _run_intake, carry_on=carry_on)
    except Exception as exc:
        result = {"done": False, "why": f"the operator stopped: {type(exc).__name__}"}
    try:
        if result.get("done"):
            job_queue.update_job(job_id, status="done", blocker_text="", event_type=EVENT,
                                 event_message="Idemili onboarded the referral", event_payload=result, db_path=db_path)
        else:
            job_queue.update_job(job_id, event_type=EVENT, event_message="Idemili could not finish; left for a person",
                                 event_payload=result, db_path=db_path)
    except Exception as exc:
        print(f"Idemili: the outcome could not be recorded ({type(exc).__name__})", file=sys.stderr)
    return result
