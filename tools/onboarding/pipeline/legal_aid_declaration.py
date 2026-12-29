#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import re
import sys
import urllib.parse
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ops_db
from onboarding import pipeline
from onboarding.pipeline import declaration_fields, email_button
import firm_pack

def is_laa_folder(name: str) -> bool:
    import graph_files

    return graph_files.folder_kind(name).kind == "correspondence_laa"

_INDEX_LIKE = "completed%application%legal%aid%.pdf"
EMAIL_TEMPLATE = firm_pack.path("templates", "Email Templates", "legal-aid-declaration-to-client.eml")
TITLE_PREFIX = "Legal Aid Declaration"
DOCUMENT_TYPE = "LAA_DECLARATION"
STEP = "legal_aid"
UNPLACED = "This application's signing boxes could not be found: place the fields by hand in Documenso"
MAX_PDF_BYTES = 25 * 1024 * 1024

_COLUMNS = (
    "benefits_decision", "app_item_id", "app_drive_id", "app_name", "app_path", "app_url", "app_found_utc",
    "envelope_id", "sent_utc", "sent_by", "signed_item_id", "signed_drive_id", "signed_name", "signed_url",
    "signed_utc", "problem",
)


def is_application(name: str) -> bool:
    stem, dot, ext = str(name or "").rpartition(".")
    if not dot or ext.lower() != "pdf":
        return False
    words = re.sub(r"[^a-z0-9]+", " ", stem.lower()).strip()
    return bool(re.match(r"completed application (for )?(civil )?legal aid\b", words)) and "signed" not in words.split()




def record(matter_id: Any, *, db_path: Any = None) -> dict[str, str]:
    with ops_db.connect(db_path) as conn:
        row = conn.execute(f"SELECT {', '.join(_COLUMNS)} FROM matter_legal_aid WHERE matter_id = ?", (str(matter_id),)).fetchone()
    return {c: (str(row[i] or "") if row else "") for i, c in enumerate(_COLUMNS)}


def matter_for_envelope(envelope_id: Any, *, db_path: Any = None) -> str:
    key = str(envelope_id or "").strip()
    if not key:
        return ""
    with ops_db.connect(db_path) as conn:
        rows = conn.execute("SELECT matter_id FROM matter_legal_aid WHERE envelope_id = ? AND signed_utc = ''", (key,)).fetchall()
    return str(rows[0][0]) if len(rows) == 1 else ""


def _store(matter_id: Any, values: dict[str, str], *, db_path: Any = None) -> None:
    unknown = set(values) - set(_COLUMNS)
    if unknown:
        raise ValueError(f"unknown legal aid column: {sorted(unknown)}")
    mid = str(matter_id)
    with ops_db.connect(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO matter_legal_aid (matter_id) VALUES (?)", (mid,))
        sets = ", ".join(f"{c} = ?" for c in values)
        conn.execute(f"UPDATE matter_legal_aid SET {sets}, updated_utc = ? WHERE matter_id = ?", (*values.values(), ops_db.utc_now_z(), mid))
        conn.commit()




def _live(path: str) -> str:
    cleaned = ops_db.normalise_graph_path(str(path or ""))
    return pipeline.live_path(cleaned) or cleaned


def index_candidates(*, db_path: Any = None) -> list[tuple[str, str, str, str, str]]:
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT item_id, drive_id, path, name, modified_utc FROM onedrive_items WHERE deleted_at_utc IS NULL "
            "AND item_type = 'file' AND name LIKE ?",
            (_INDEX_LIKE,),
        ).fetchall()
    return [(str(r[0]), str(r[1]), str(r[2] or ""), str(r[3] or ""), str(r[4] or "")) for r in rows]


def find_application(folder_path: str, *, rows: list[tuple[str, str, str, str, str]] | None = None, db_path: Any = None) -> dict[str, Any] | None:
    folder = _live(folder_path)
    if not folder:
        return None
    prefix = f"{folder}/".lower()
    hits = []
    for item_id, drive_id, path, name, modified in index_candidates(db_path=db_path) if rows is None else rows:
        live = _live(path)
        if not live.lower().startswith(prefix):
            continue
        parts = live[len(prefix):].split("/")
        if len(parts) == 2 and is_laa_folder(parts[0]) and is_application(str(name or "")):
            hits.append({"item_id": str(item_id), "drive_id": str(drive_id), "path": path, "name": str(name), "modified": str(modified or "")})
    if not hits:
        return None
    hits.sort(key=lambda h: h["modified"])
    return {**hits[-1], "count": len(hits)}


def scan_matter(
    matter_id: Any, *, folder_path: str | None = None, closed: bool | None = None, rows: list[tuple[str, str, str, str, str]] | None = None, db_path: Any = None
) -> dict[str, Any]:
    mid = str(matter_id)
    out = {"looked": False, "found": False, "new": False, "why": ""}
    row = record(mid, db_path=db_path)
    if row["signed_utc"]:
        return {**out, "found": bool(row["app_item_id"]), "why": "the signed declaration is on record"}
    if folder_path is None or closed is None:
        ctx = pipeline.load_context(mid)
        folder_path, closed = ctx.folder_path, ctx.closed
    if closed:
        return {**out, "why": "the matter is closed"}
    if not folder_path:
        return {**out, "why": "the matter has no recorded folder"}
    out["looked"] = True
    hit = find_application(folder_path, rows=rows, db_path=db_path)
    if hit is None:
        return {**out, "found": bool(row["app_item_id"]), "why": "no completed application in the LAA correspondence folder"}
    out["found"] = True
    if row["app_item_id"] == hit["item_id"] or row["sent_utc"]:
        return out
    first = not row["app_item_id"]
    values = {"app_item_id": hit["item_id"], "app_drive_id": hit["drive_id"], "app_name": hit["name"], "app_path": hit["path"], "app_url": "", "problem": ""}
    if first:
        values["app_found_utc"] = ops_db.utc_now_z()
    _store(mid, values, db_path=db_path)
    if first:
        out["new"] = True
    return out


def live_rows(folder_path: str) -> list[tuple[str, str, str, str, str]]:
    import graph_files

    rows: list[tuple[str, str, str, str, str]] = []
    token = graph_files.token()
    for folder in graph_files.list_children(folder_path, token).get("value", []):
        name = str(folder.get("name") or "")
        if "folder" not in folder or not is_laa_folder(name):
            continue
        listed = graph_files.list_children(f"{folder_path}/{name}", token)
        for item in listed.get("value", []):
            leaf = str(item.get("name") or "")
            if "file" in item and is_application(leaf):
                drive = str((item.get("parentReference") or {}).get("driveId") or listed.get("drive_id") or "")
                rows.append((str(item.get("id") or ""), drive, f"{folder_path}/{name}/{leaf}", leaf, str(item.get("lastModifiedDateTime") or "")))
    return rows


def scan_all(*, db_path: Any = None) -> dict[str, int]:
    import clientdb_sql

    counts = {"matters": 0, "looked": 0, "found": 0, "new": 0, "failed": 0}
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT matter_id, live_matter_folder FROM dbo.matters WHERE closed_at IS NULL ORDER BY matter_id")
        rows = [(str(r[0]), ops_db.normalise_graph_path(str(r[1] or ""))) for r in cur.fetchall()]
    candidates = index_candidates(db_path=db_path)
    for mid, folder in rows:
        counts["matters"] += 1
        try:
            seen = scan_matter(mid, folder_path=folder, closed=False, rows=candidates, db_path=db_path)
        except Exception as exc:
            counts["failed"] += 1
            print(f"legal aid scan: matter {mid} not scanned: {type(exc).__name__}", file=sys.stderr)
            continue
        for key in ("looked", "found", "new"):
            counts[key] += int(bool(seen[key]))
    return counts




def _benefits(matter_id: str, remembered: str) -> dict[str, str]:
    import clientdb_sql
    from todos import legal_aid as legal_aid_todos

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT benefits_canonical FROM dbo.matters WHERE matter_id = ?", (int(matter_id),))
        row = cur.fetchone()
    text = " ".join(str((row[0] if row else "") or "").split())
    decision = remembered or (legal_aid_todos.benefits_decision(text) if text else "")
    return {"text": text, "decision": decision}


def _link(row: dict[str, str], which: str, matter_id: str, db_path: Any) -> str:
    url = row[f"{which}_url"]
    if url.startswith("https://") or not row[f"{which}_item_id"] or not row[f"{which}_drive_id"]:
        return url if url.startswith("https://") else ""
    try:
        import graph_files

        item = {"id": row[f"{which}_item_id"], "name": row[f"{which}_name"], "parentReference": {"driveId": row[f"{which}_drive_id"]}}
        url = str(graph_files.short_link_for_item(item, access_token=graph_files.token()) or "")
    except Exception:
        return ""
    if url.startswith("https://"):
        _store(matter_id, {f"{which}_url": url}, db_path=db_path)
        return url
    return ""


def state(matter_id: Any, *, check: bool = True, db_path: Any = None) -> dict[str, Any]:
    mid = str(matter_id or "").strip()
    if not mid.isdigit():
        raise pipeline.PipelineError("matter_id must be a matter number")
    ctx = pipeline.load_context(mid)
    if check:
        try:
            seen = scan_matter(mid, folder_path=ctx.folder_path, closed=ctx.closed, db_path=db_path)
            if seen["looked"] and not seen["found"]:
                rows = live_rows(ctx.folder_path)
                if rows:
                    scan_matter(mid, folder_path=ctx.folder_path, closed=ctx.closed, rows=rows, db_path=db_path)
        except Exception as exc:
            print(f"legal aid: matter {mid} not checked: {type(exc).__name__}", file=sys.stderr)
    row = record(mid, db_path=db_path)
    benefits = _benefits(mid, row["benefits_decision"])
    found = bool(row["app_item_id"])
    application = {
        "status": "found" if found else "missing",
        "date": row["app_found_utc"],
        "name": row["app_name"],
        "url": _link(row, "app", mid, db_path) if found else "",
    }
    if row["signed_utc"]:
        signature = {"status": "signed", "date": row["signed_utc"], "by": "", "url": _link(row, "signed", mid, db_path)}
    elif row["sent_utc"]:
        signature = {"status": "drafted", "date": row["sent_utc"], "by": row["sent_by"], "url": ""}
    else:
        signature = {"status": "not_sent" if found else "none", "date": "", "by": "", "url": ""}
    return {
        "matter_id": mid,
        "benefits": {**benefits, "todos": "none"},
        "application": application,
        "signature": signature,
        "can_send": signature["status"] == "not_sent" and not ctx.closed,
        "problem": row["problem"],
    }




def _refuse(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "code": code, "message": message}


def download_application(row: dict[str, str]) -> bytes:
    import graph_files

    url = (
        f"{graph_files.GRAPH}/drives/{urllib.parse.quote(row['app_drive_id'], safe='')}"
        f"/items/{urllib.parse.quote(row['app_item_id'], safe='')}/content"
    )
    return graph_files.graph_bytes(url, graph_files.token())


def load_email() -> tuple[str, str]:
    message = BytesParser(policy=policy.default).parsebytes(EMAIL_TEMPLATE.read_bytes())
    subject = " ".join(str(message.get("Subject") or "").split())
    body = str(message.get_content())
    if not subject or "<html" not in body:
        raise RuntimeError("The email template is missing a subject or HTML body.")
    return subject, body[body.index("<html"):]


def email_body(client_name: str, signing_url: str) -> tuple[str, str]:
    if not signing_url.startswith("https://"):
        raise ValueError("The signing link must be an https URL.")
    subject, body = load_email()
    first = (client_name.split() or [""])[0].title()
    body = body.replace("{{CLIENT_SALUTATION}}", html.escape(first))
    body = body.replace("{{SIGNING_LINK_PARAGRAPH}}", email_button.button(signing_url, "Sign your legal aid application"))
    if "{{" in body or "}}" in body:
        raise RuntimeError("An unfilled placeholder was left in the email.")
    return subject, body


def send(matter_id: Any, by: str, *, address_checked: bool = False, db_path: Any = None) -> dict[str, Any]:
    from agents import documenso_envelopes as denv
    from onboarding.pipeline import court_common, step_email

    mid = str(matter_id or "").strip()
    who = str(by or "").strip()[:60]
    if not mid.isdigit():
        return _refuse("matter", "matter_id must be a matter number.")
    if not who:
        return _refuse("name", "Type your name first.")
    ctx = pipeline.load_context(mid)
    if ctx.closed:
        return _refuse("closed", "This matter is closed.")
    try:
        with pipeline.step_claim(mid, STEP, who, db_path=db_path):
            return _send_claimed(ctx, mid, who, address_checked=address_checked, db_path=db_path)
    except pipeline.PipelineError:
        return _refuse("busy", "The application is already being sent for signing. Wait a moment and look again.")


def _send_claimed(ctx: Any, mid: str, who: str, *, address_checked: bool, db_path: Any) -> dict[str, Any]:
    from agents import documenso_envelopes as denv
    from onboarding.pipeline import court_common, step_email

    row = record(mid, db_path=db_path)
    if row["signed_utc"]:
        return _refuse("signed", "The signed declaration is already on file.")
    if row["sent_utc"]:
        return _refuse("sent", "The application has already been sent for signing.")
    if not row["app_item_id"]:
        return _refuse("no_application", "No completed application is on record for this client.")
    if not denv.api_enabled():
        return _refuse("documenso_off", "Documenso is switched off here, so nothing was made.")
    if not ctx.email:
        return _refuse("no_email", "The client has no email address on record.")
    warning = step_email.address_warning(ctx)
    try:
        pdf = download_application(row)
    except Exception as exc:
        return _refuse("download", f"The application could not be opened ({type(exc).__name__}). Nothing was made.")
    if not pdf.startswith(b"%PDF-") or len(pdf) > MAX_PDF_BYTES:
        return _refuse("download", "The application is not a PDF this can send. Nothing was made.")
    try:
        fields = declaration_fields.find_fields(pdf)
    except declaration_fields.PlacementError as exc:
        _store(mid, {"problem": UNPLACED}, db_path=db_path)
        pipeline.log_event(mid, STEP, "failed", f"{UNPLACED} ({exc}).", who, "manual", db_path=db_path)
        return _refuse("unplaced", f"{UNPLACED}.")

    title = f"{TITLE_PREFIX} - {ctx.surname}"
    try:
        envelope = denv.create_envelope(
            title=title,
            label="Legal aid application",
            pdf_bytes=pdf,
            recipient_name=ctx.client_name,
            recipient_email=ctx.email,
            external_id=mid,
            document_type=DOCUMENT_TYPE,
            fields=[{k: v for k, v in f.items() if k != "label"} for f in fields],
        )
    except Exception as exc:
        denv.record_failure_telemetry(exc, documents=1, stage="legal_aid_declaration")
        problem = "Documenso did not make the envelope: look in Documenso for a half-made one before pressing again"
        pipeline.log_event(mid, STEP, "failed", f"{problem} ({type(exc).__name__}).", who, "manual", db_path=db_path)
        return _refuse("documenso", f"{problem}.")
    denv.record_open_envelopes([envelope])
    _store(mid, {"envelope_id": str(envelope.envelope_id or envelope.document_id), "sent_utc": ops_db.utc_now_z(), "sent_by": who, "problem": ""}, db_path=db_path)
    made = f"Documenso envelope {envelope.envelope_id or envelope.document_id} made for the legal aid declaration ({len(fields) // 2} signing line(s))"
    try:
        subject, body = email_body(ctx.client_name, envelope.signing_url)
        court_common.make_draft(ctx, subject=subject, html_body=body, to=[ctx.email], files=[], source="legal-aid-declaration")
    except Exception as exc:
        problem = "The Documenso envelope was made but the email to the client was not drafted: copy the signing link from Documenso"
        _store(mid, {"problem": problem}, db_path=db_path)
        pipeline.log_event(mid, STEP, "failed", f"{made}. {problem} ({type(exc).__name__}).", who, "manual", db_path=db_path)
        return _refuse("draft", f"{problem}.")
    summary = f"{made}. The email to the client is in Drafts, marked AI DRAFTED: read it and send it."
    if warning:
        summary += f" Check the address before sending: {warning}"
    pipeline.log_event(mid, STEP, "ok", summary, who, "manual", db_path=db_path)
    return {"ok": True, "code": "drafted", "message": summary}


def _envelope_problems(envelope_id: str, matter_id: str) -> str:
    from agents import documenso_envelopes as denv

    try:
        stored = denv.read_envelope(envelope_id, token=denv.api_token())
    except Exception as exc:
        return f"it could not be read back from Documenso ({type(exc).__name__}), so it was not checked."
    problems = denv.envelope_problems(stored, external_id=matter_id)
    if str(stored.get("status") or "").upper() == "COMPLETED":
        problems = [p for p in problems if p.startswith("externalId")]
    if not problems:
        return ""
    return "; ".join(problems) + ". Fix it in Documenso (or make it again with the button) first."


def adopt_envelope(matter_id: Any, envelope_id: Any, by: str, *, db_path: Any = None) -> dict[str, Any]:
    mid = str(matter_id or "").strip()
    who = str(by or "").strip()[:60]
    envelope = str(envelope_id or "").strip()
    if not mid.isdigit() or not who or not envelope:
        return {"ok": False, "message": "A matter number, the envelope's id and a name are needed."}
    ctx = pipeline.load_context(mid)
    seen = scan_matter(mid, folder_path=ctx.folder_path, closed=ctx.closed, db_path=db_path)
    if seen["looked"] and not seen["found"]:
        rows = live_rows(ctx.folder_path)
        if rows:
            scan_matter(mid, folder_path=ctx.folder_path, closed=ctx.closed, rows=rows, db_path=db_path)
    row = record(mid, db_path=db_path)
    if row["signed_utc"] or row["sent_utc"]:
        return {"ok": False, "message": "A declaration is already recorded as sent or signed for this matter."}
    if not row["app_item_id"]:
        return {"ok": False, "message": "No completed application is on record for this matter."}
    problems = _envelope_problems(envelope, mid)
    if problems:
        return {"ok": False, "message": f"Documenso envelope {envelope} was not recorded: {problems}"}
    _store(mid, {"envelope_id": envelope, "sent_utc": ops_db.utc_now_z(), "sent_by": who, "problem": ""}, db_path=db_path)
    summary = f"Documenso envelope {envelope}, made outside the button, recorded as the legal aid declaration out for signing."
    pipeline.log_event(mid, STEP, "ok", summary, who, "manual", db_path=db_path)
    return {"ok": True, "message": summary}


def forget_sent(matter_id: Any, by: str, *, db_path: Any = None) -> bool:
    mid = str(matter_id)
    row = record(mid, db_path=db_path)
    if not row["sent_utc"] or row["signed_utc"] or not str(by or "").strip():
        return False
    _store(mid, {"envelope_id": "", "sent_utc": "", "sent_by": "", "problem": ""}, db_path=db_path)
    pipeline.log_event(mid, STEP, "reset", f"Sent for signing forgotten (envelope {row['envelope_id']} is left as it is).", str(by).strip()[:60], "manual", db_path=db_path)
    return True




def record_signed(matter_id: Any, item: dict[str, Any] | None, url: str = "", *, filename: str = "", db_path: Any = None) -> bool:
    mid = str(matter_id or "").strip()
    if not mid:
        return False
    item = dict(item or {})
    _store(
        mid,
        {
            "signed_item_id": str(item.get("id") or ""),
            "signed_drive_id": str((item.get("parentReference") or {}).get("driveId") or ""),
            "signed_name": str(item.get("name") or filename or ""),
            "signed_url": url if str(url or "").startswith("https://") else "",
            "signed_utc": ops_db.utc_now_z(),
            "problem": "",
        },
        db_path=db_path,
    )
    pipeline.log_event(mid, STEP, "ok", f"The signed legal aid declaration came back and was filed as {filename or 'a PDF'}.", pipeline.FOUND_BY, "manual", db_path=db_path)
    return True




def check(matter_id: str) -> int:
    ctx = pipeline.load_context(matter_id)
    row = record(matter_id)
    print(f"matter {ctx.matter_id}: {'closed' if ctx.closed else 'open'}, "
          f"folder {'recorded' if ctx.folder_path else 'NOT recorded'}")
    print(f"on record: application {'found ' + row['app_found_utc'] if row['app_item_id'] else 'none'}; "
          f"sent {row['sent_utc'] or 'no'}; signed {row['signed_utc'] or 'no'}")
    hit = find_application(ctx.folder_path) if ctx.folder_path else None
    if hit is None:
        print("index: no completed application in the LAA correspondence folder.")
        return 1
    folder, name = hit["path"].rsplit("/", 2)[-2:]
    print(f"index: {name} in {folder} (modified {hit['modified'] or 'unknown'}; {hit['count']} matching file(s))")
    would = "would" if not ctx.closed and not row["signed_utc"] else "would NOT"
    print(f"the scanner {would} look at this matter.")
    try:
        pdf = download_application({"app_drive_id": hit["drive_id"], "app_item_id": hit["item_id"]})
    except Exception as exc:
        print(f"the PDF could not be downloaded: {type(exc).__name__}")
        return 1
    return _print_fields(pdf)


def _print_fields(pdf: bytes) -> int:
    try:
        read = declaration_fields.read_anchors(pdf)
        fields = declaration_fields.find_fields(pdf)
    except declaration_fields.PlacementError as exc:
        print(f"fields: NOT placed, {exc}. The button would refuse: \"{UNPLACED}\".")
        return 1
    heading = ", ".join(str(p) for p in read["heading_pages"]) or "not seen"
    print(f"pages: {read['pages']}; \"Client declaration\" heading on page: {heading}")
    for line in declaration_fields.describe(fields):
        print(f"  {line}")
    print("Dry run: no envelope, no email, nothing stored.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Legal aid: the completed application and its signed declaration")
    sub = parser.add_subparsers(dest="command", required=True)
    chk = sub.add_parser("check", help="dry run: what the scanner sees and where the fields would go")
    chk.add_argument("--matter-id")
    chk.add_argument("--pdf", help="a local PDF: placement only")
    sub.add_parser("scan", help="scan every open matter (counts only)")
    adp = sub.add_parser("adopt", help="record an envelope made outside the button as out for signing")
    adp.add_argument("--matter-id", required=True)
    adp.add_argument("--envelope-id", required=True)
    adp.add_argument("--by", required=True)
    fgt = sub.add_parser("forget-sent", help="show the button again for one matter")
    fgt.add_argument("--matter-id", required=True)
    fgt.add_argument("--by", required=True)
    args = parser.parse_args(argv)

    if args.command == "check" and args.pdf:
        return _print_fields(Path(args.pdf).read_bytes())
    try:
        from env_bootstrap import load_repo_secrets

        load_repo_secrets()
    except Exception:
        pass
    if args.command == "check":
        if not args.matter_id:
            parser.error("check needs --matter-id or --pdf")
        return check(args.matter_id)
    if args.command == "scan":
        counts = scan_all()
        print(", ".join(f"{k} {v}" for k, v in counts.items()))
        return 0
    if args.command == "adopt":
        out = adopt_envelope(args.matter_id, args.envelope_id, args.by)
        print(out["message"])
        return 0 if out["ok"] else 1
    done = forget_sent(args.matter_id, args.by)
    print("Forgotten: the button shows again." if done else "Nothing to forget.")
    return 0 if done else 1


if __name__ == "__main__":
    raise SystemExit(main())
