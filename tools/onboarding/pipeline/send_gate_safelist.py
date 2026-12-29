from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SETTING_KEY = "send_gate_safelist"
MAX_AUDIT = 50
POLICY_PATH = Path(__file__).resolve().parents[3] / "deploy" / "azure" / "mail-send-gate" / "policy.json"


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    tip: str
    trigger: str
    gate_classes: tuple[str, ...] = ()
    subjects: tuple[str, ...] = ()
    subject_pattern: str = ""
    drafts: tuple[tuple[str, str], ...] = ()
    default_on: bool = False


_STATEMENT = "statement-to-client"
_PACK = (
    "New Client Form & Letter of Authority for Signature & Approval",
    "New Client Form, Letter of Authority & Opponent Info Form for Signature & Approval",
    "New Client Form, Letter of Authority & Legal Aid Info Form for Signature & Approval",
    "New Client Form, Letter of Authority, Opponent Info Form & Legal Aid Info Form for Signature & Approval",
)
_P = "tools/onboarding/pipeline/"

INVENTORY: tuple[Kind, ...] = (
    Kind("new_client_pack", "New client forms pack", "The new client's forms to sign, when New client is pressed.", "press",
         ("new-client-pack",), _PACK, drafts=(("tools/onboarding/new_client_pack.py", "'new-client-pack'"),), default_on=True),
    Kind("statement_first", "First statement email", "The client's first statement and Letter of Authority to sign.", "auto",
         (_STATEMENT,), ("Letter of Authority & Statement for Signature",),
         drafts=((_P + "ws_signing.py", "SOURCE"), ("tools/amend_board/build.py", "'amend-page-draft'")), default_on=True),
    Kind("statement_signing", "Statement signing link", "The client's approved statement to sign, after they approve it.", "auto",
         (_STATEMENT,), ("Your Witness Statement for Signature",), drafts=((_P + "ws_signing.py", "SOURCE"),), default_on=True),
    Kind("statement_amended", "Amended statement", "The client's amended statement to sign, after each round.", "auto",
         (_STATEMENT, "amended-statement-for-signature"), ("Your Amended Statement for Signature",),
         drafts=((_P + "step_amend.py", "SOURCE"), ("tools/amend_board/build.py", "'amend-page-draft'")), default_on=True),
    Kind("signing_reminder", "Signing reminder", "A client who has not signed, an hour or days later.", "auto",
         ("unsigned-signature-reminder",),
         ("Please sign the documents I sent you", "A reminder to sign the documents I sent you", "Please sign your witness statement", "A reminder to sign your witness statement"),
         drafts=(("tools/amend_board/hour_nudges.py", "SOURCE"), ("tools/todos/client_nudge.py", "REMINDER_SOURCE")), default_on=True),
    Kind("statement_chase", "Statement reply chase", "A client who has not replied about their statement.", "auto",
         ("statement-reply-chase",), ("Your witness statement: have you had a chance to read it?",),
         drafts=(("tools/todos/client_nudge.py", "SOURCE"),), default_on=True),
    Kind("court_chaser", "Court update chaser", "The court, at 8am, about an application with no reply.", "auto",
         ("court-application-chaser",), subject_pattern=r"(?:[^|]+ \|\| )?[^|]+ \|\| Application of \d{1,2} [A-Z][a-z]+ \d{4} - Update Requested",
         drafts=((_P + "court_chaser.py", "'court-chaser'"),), default_on=True),
    Kind("court_email", "Application to the court", "The court, with the filed forms, once the statement is signed.", "auto",
         drafts=((_P + "step_court_email.py", "'caseflow-court-email'"),)),
    Kind("client_papers", "Court papers to the client", "The client, with the court's papers and hearing date.", "auto",
         drafts=((_P + "step_client_papers.py", "'caseflow-client-papers'"),)),
    Kind("serve_papers", "Papers for personal service", "The process server, with the court's papers to serve.", "auto",
         drafts=((_P + "step_serve.py", "draft_source()"),)),
    Kind("serve_other", "Papers for another recipient", "Another person added for service, with the court's papers.", "press",
         drafts=((_P + "step_serve_other.py", "'caseflow-serve-other'"),)),
    Kind("book_counsel", "Request for counsel", "Counsel's chambers, when the court lists a hearing.", "auto",
         drafts=((_P + "step_book_counsel.py", "'caseflow-book-counsel'"),)),
    Kind("counsel_followup", "Counsel follow-up", "Chambers, about a counsel request that has stalled.", "auto",
         drafts=(("tools/startup/startup_counsel_followup.py", ""),)),
    Kind("sos_to_court", "Statement of service to court", "The court, with the statement of service.", "auto",
         drafts=((_P + "step_sos_to_court.py", "'caseflow-sos-to-court'"), ("tools/agents/sos_to_court_draft.py", "'sos-to-court'"))),
    Kind("bundle_email", "Bundle to the court", "The court, with the finished bundle, before the hearing.", "press",
         drafts=((_P + "finished_papers.py", "f'caseflow-{step}-email'"),)),
    Kind("brief_email", "Brief to counsel", "Counsel's clerks, with the finished brief, before the hearing.", "press",
         drafts=((_P + "finished_papers.py", "f'caseflow-{step}-email'"),)),
    Kind("outcome_letter", "Outcome letter", "The client, with a hearing's outcome, once the order is filed.", "auto",
         drafts=((_P + "step_mid_letter.py", "'caseflow-outcome-letter'"),)),
    Kind("ccl_pack", "Client care letter", "The client, with the care letter to sign.", "auto",
         drafts=(("tools/agents/ccl_pipeline.py", "'ccl'"),)),
    Kind("legal_aid_declaration", "Legal aid declaration", "The client, with the legal aid declaration to sign.", "press",
         drafts=((_P + "legal_aid_declaration.py", "'legal-aid-declaration'"),)),
    Kind("hearing_request", "Hearing request to the court", "The court, asking to vacate or change a hearing.", "press",
         drafts=(("tools/hearing_calendar/hearing_requests.py", "'hearing-request'"),)),
    Kind("task_email", "Email client from a task", "The task's client, when Email client is pressed.", "press",
         drafts=(("tools/todos/todo_email.py", "SOURCE"),)),
    Kind("chat_draft", "Email drafted in chat", "Whoever the chat assistant is asked to write to.", "press",
         drafts=(("tools/mcp/documents_mcp_server.py", ""),)),
    Kind("switchboard_reply", "Switchboard reply", "A client's routine question, answered from our records.", "auto",
         drafts=(("tools/mail_intake/switchboard_reply.py", "SOURCE"),)),
)

BY_KEY = {k.key: k for k in INVENTORY}
RECORDED_AS: dict[str, tuple[str, ...]] = {
    "new_client_pack": ("new-client-pack",),
    "statement_first": ("caseflow-ws-signing", "statement-draft", "amend-page-draft"),
    "statement_signing": ("caseflow-ws-signing",),
    "statement_amended": ("caseflow-amend", "amend-page-draft"),
    "signing_reminder": ("unsigned-reminder", "board-nudge"),
    "statement_chase": ("client-nudge",),
    "court_chaser": ("court-chaser",),
    "court_email": ("caseflow-court-email",),
    "client_papers": ("caseflow-client-papers",),
    "serve_papers": ("caseflow-serve-*",),
    "serve_other": ("caseflow-serve-other",),
    "book_counsel": ("caseflow-book-counsel",),
    "counsel_followup": ("counsel chaser",),
    "sos_to_court": ("caseflow-sos-to-court", "sos-to-court"),
    "bundle_email": ("caseflow-bundle-email",),
    "brief_email": ("caseflow-brief-email",),
    "outcome_letter": ("caseflow-outcome-letter",),
    "ccl_pack": ("ccl",),
    "legal_aid_declaration": ("legal-aid-declaration",),
    "hearing_request": ("hearing-request",),
    "task_email": ("todo_email_client",),
    "chat_draft": (),
    "switchboard_reply": ("switchboard_reply",),
}

PLUMBING = ("tools/graph_mail_safe_ops.py", _P + "court_common.py")


def default_ticked() -> set[str]:
    return {k.key for k in INVENTORY if k.default_on}



def load(*, db_path: Any = None) -> dict[str, Any]:
    import ops_db

    out: dict[str, Any] = {"ticked": None, "_audit": []}
    try:
        with ops_db.connect(db_path) as conn:
            row = conn.execute("SELECT value FROM pipeline_settings WHERE key = ?", (SETTING_KEY,)).fetchone()
        data = json.loads(row[0]) if row else None
    except Exception as exc:
        ops_db.warn_store_unreadable_once("send_gate_safelist", exc, db_path)
        return out
    if isinstance(data, dict):
        if isinstance(data.get("ticked"), list):
            out["ticked"] = [str(x) for x in data["ticked"] if str(x) in BY_KEY]
        if isinstance(data.get("_audit"), list):
            out["_audit"] = [a for a in data["_audit"] if isinstance(a, dict)][-MAX_AUDIT:]
    return out


def ticked(*, db_path: Any = None) -> set[str]:
    stored = load(db_path=db_path)["ticked"]
    return default_ticked() if stored is None else set(stored)


def save(keys: Any, who: str, *, db_path: Any = None) -> dict[str, Any]:
    import ops_db

    if not isinstance(keys, (list, tuple, set)) or not all(isinstance(k, str) for k in keys):
        raise ValueError("send a list of kind keys")
    unknown = sorted(k for k in keys if k not in BY_KEY)
    if unknown:
        raise ValueError(f"{unknown[0]} is not a kind of email on the list")
    new = {k.key for k in INVENTORY if k.key in set(keys)}
    old = ticked(db_path=db_path)
    stamp = ops_db.utc_now_z()
    name = str(who or "").strip()[:80] or "unknown"
    on, off = sorted(new - old), sorted(old - new)
    summary = "; ".join(p for p in (f"ticked {', '.join(on)}" if on else "", f"unticked {', '.join(off)}" if off else "") if p) or "no change"
    audit = (load(db_path=db_path)["_audit"] + [{"who": name, "at": stamp, "summary": summary}])[-MAX_AUDIT:]
    value = {"ticked": sorted(new), "_audit": audit}
    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO pipeline_settings (key, value, updated_by, updated_utc) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_by = excluded.updated_by, updated_utc = excluded.updated_utc",
            (SETTING_KEY, json.dumps(value, sort_keys=True), name, stamp),
        )
        conn.commit()
    return value



def kinds_for(draft_class: str, subject: str = "") -> list[Kind]:
    hits = [k for k in INVENTORY if draft_class in k.gate_classes]
    if not subject.strip():
        return hits
    return [k for k in hits if subject.strip() in k.subjects or (k.subject_pattern and re.fullmatch(k.subject_pattern, subject.strip()))]


def allows(draft_class: str, subject: str = "", *, db_path: Any = None) -> bool:
    try:
        on = ticked(db_path=db_path)
        return any(k.key in on for k in kinds_for(draft_class, subject))
    except Exception:
        return False



def policy_kinds(keys: set[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in INVENTORY:
        if not k.gate_classes:
            continue
        row: dict[str, Any] = {"classes": list(k.gate_classes), "enabled": k.key in keys}
        if k.subjects:
            row["subjects"] = list(k.subjects)
        if k.subject_pattern:
            row["subject_pattern"] = k.subject_pattern
        out[k.key] = row
    return out


def published(policy_path: Path = POLICY_PATH) -> set[str]:
    try:
        block = json.loads(Path(policy_path).read_text(encoding="utf-8")).get("kinds") or {}
    except Exception:
        return set()
    return {k for k, v in block.items() if isinstance(v, dict) and v.get("enabled") is True}


def render(policy_path: Path = POLICY_PATH, *, db_path: Any = None) -> bool:
    path = Path(policy_path)
    policy = json.loads(path.read_text(encoding="utf-8"))
    policy["kinds"] = policy_kinds(ticked(db_path=db_path))
    text = json.dumps(policy, indent=2, ensure_ascii=False) + "\n"
    if path.read_text(encoding="utf-8") == text:
        return False
    path.write_text(text, encoding="utf-8")
    return True


def view(*, db_path: Any = None, policy_path: Path = POLICY_PATH) -> dict[str, Any]:
    on, live = ticked(db_path=db_path), published(policy_path)
    stored = load(db_path=db_path)
    items = []
    for k in INVENTORY:
        has_rule = bool(k.gate_classes)
        state = "off" if k.key not in on else ("no_rule" if not has_rule else ("live" if k.key in live else "waiting"))
        items.append({"key": k.key, "label": k.label, "tip": k.tip, "trigger": k.trigger, "ticked": k.key in on,
                      "has_rule": has_rule, "live": k.key in live, "state": state})
    return {"items": items, "audit": [{k: str(v) for k, v in a.items()} for a in stored["_audit"][-10:]]}



PREVIEW_TRIES = 5


def _recorded(kind: Kind, db_path: Any) -> list[tuple[str, str]]:
    import ops_db

    tags = RECORDED_AS[kind.key]
    if not tags:
        return []
    other = {t for key, names in RECORDED_AS.items() if key != kind.key for t in names if not t.endswith("*")}
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT template_used, title_or_subject, json_extract(metadata_json, '$.internet_message_id'), created_at "
            "FROM outputs WHERE artefact_type = 'draft_created' ORDER BY created_at DESC"
        ).fetchall()
    out = []
    for tag, subject, message_id, made in rows:
        mine = tag in tags or any(t.endswith("*") and str(tag).startswith(t[:-1]) and tag not in other for t in tags)
        if mine and message_id and (not kind.subjects or str(subject or "").strip() in kind.subjects):
            out.append((str(message_id), str(made or "")))
    return out


REAL = "real"


def preview(key: str, version: str = "", *, client: Any = None, db_path: Any = None) -> dict[str, Any]:
    from onboarding.pipeline import send_gate_samples

    kind = BY_KEY.get(str(key or ""))
    if kind is None:
        raise ValueError("that is not a kind of email on the list")
    made = send_gate_samples.samples(kind.key)
    versions = [{"id": str(i), "label": s["label"] or "As it goes out now"} for i, s in enumerate(made)] + [{"id": REAL, "label": "Last real one"}]
    version = version or versions[0]["id"]
    if version not in {v["id"] for v in versions}:
        raise ValueError("that is not a version of this email")
    if version == REAL:
        return {**latest_real(kind.key, client=client, db_path=db_path), "sample": False, "version": version, "versions": versions}
    sample = made[int(version)]
    return {
        "key": kind.key, "label": kind.label, "found": True, "made": "", "sent": False, "subject": sample["subject"], "to": sample["to"],
        "attachments": sample["attachments"], "html": sample["html"], "sample": True, "version": version, "versions": versions,
    }


def latest_real(key: str, *, client: Any = None, db_path: Any = None) -> dict[str, Any]:
    kind = BY_KEY.get(str(key or ""))
    if kind is None:
        raise ValueError("that is not a kind of email on the list")
    none = {"key": kind.key, "label": kind.label, "found": False, "made": "", "sent": False, "subject": "", "to": [], "attachments": [], "html": ""}
    recorded = _recorded(kind, db_path)
    if not recorded:
        return none
    if client is None:
        from onboarding.pending_new_clients import _mail_client

        client = _mail_client()
    if client is None:
        raise RuntimeError("no mailbox client")
    for message_id, made in recorded[:PREVIEW_TRIES]:
        quoted = message_id.replace("'", "''")
        found = client.graph("GET", client.mailbox_path("/messages"), params={
            "$filter": f"internetMessageId eq '{quoted}'", "$top": "1",
            "$select": "subject,toRecipients,body,isDraft,sentDateTime,hasAttachments", "$expand": "attachments($select=name,isInline)",
        }).get("value") or []
        if not found:
            continue
        mail = found[0]
        return {
            **none, "found": True, "sent": not mail.get("isDraft"),
            "made": made if mail.get("isDraft") else str(mail.get("sentDateTime") or made),
            "subject": str(mail.get("subject") or ""),
            "to": [str((r.get("emailAddress") or {}).get("address") or "") for r in mail.get("toRecipients") or []],
            "attachments": [str(a.get("name") or "") for a in mail.get("attachments") or [] if not a.get("isInline")],
            "html": str((mail.get("body") or {}).get("content") or ""),
        }
    return none


def main(argv: list[str]) -> int:
    if argv[:1] != ["render"]:
        print("usage: python3 -m onboarding.pipeline.send_gate_safelist render", file=sys.stderr)
        return 2
    print("policy.json changed: deploy the send gate Function to publish it." if render() else "policy.json already matches the setting.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
