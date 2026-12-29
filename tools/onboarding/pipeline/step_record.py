from __future__ import annotations

import os
import urllib.parse
from typing import Any

from onboarding.pipeline import Context, result

REFERENCE_SEARCH_LIMIT = 10


def _missing(ctx: Context) -> list[str]:
    gaps = []
    if not ctx.company_reference:
        gaps.append("CaseForge reference")
    if not ctx.email:
        gaps.append("client email (needed to draft the email)")
    if not ctx.address and not ctx.has_c8:
        gaps.append("client address")
    if not ctx.respondent:
        gaps.append("respondent name")
    if not ctx.folder_path:
        gaps.append("matter folder path")
    return gaps


def status(ctx: Context) -> dict[str, Any]:
    gaps = _missing(ctx)
    detail = [f"Matter {ctx.matter_id}", f"CaseForge reference: {ctx.company_reference or 'none yet'}"]
    if ctx.order_text:
        detail.append(f"Order asked for: {ctx.order_text}")
    if gaps:
        detail.append("Missing: " + ", ".join(gaps))
        return result("attention", f"{ctx.client_name} is in the database; {len(gaps)} detail(s) missing.", detail, can_run=True, run_label="Check record")
    return result("done", f"{ctx.client_name} is in the database with reference {ctx.company_reference}.", detail, can_run=True, run_label="Check record")


def other_matters_with_reference(ctx: Context) -> list[str]:
    import clientdb_sql

    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT matter_id FROM dbo.matters WHERE company_reference = ? AND matter_id <> ?", (ctx.company_reference, int(ctx.matter_id)))
        return [str(r[0]) for r in cur.fetchall()]


def mailbox_mentions(reference: str) -> list[dict[str, str]]:
    from agents import onboarding_loa

    graph = onboarding_loa.graph_mail_client_from_env()
    upn = os.getenv("GRAPH_MAILBOX_UPN", "")
    payload = graph.graph(
        "GET",
        f"/users/{urllib.parse.quote(upn, safe='@')}/messages",
        params={"$top": str(REFERENCE_SEARCH_LIMIT), "$search": f'"{reference}"', "$select": "subject,from,receivedDateTime"},
        extra_headers={"ConsistencyLevel": "eventual"},
    )
    rows = []
    for row in payload.get("value", []) or []:
        sender = str(((row.get("from") or {}).get("emailAddress") or {}).get("address") or "")
        rows.append({"subject": str(row.get("subject") or "")[:80], "sender_domain": sender.rsplit("@", 1)[-1], "received": str(row.get("receivedDateTime") or "")[:10]})
    return rows


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    if not ctx.company_reference:
        return {"ok": False, "summary": "This matter has no CaseForge reference yet, so there is nothing to check."}
    others = other_matters_with_reference(ctx)
    if others:
        return {"ok": False, "summary": f"Reference {ctx.company_reference} is also held by matter {', '.join(others)}. It must be unique."}
    try:
        hits = mailbox_mentions(ctx.company_reference)
    except Exception as exc:
        return {"ok": False, "summary": f"Reference {ctx.company_reference} is unique in the database. The mailbox could not be searched ({type(exc).__name__})."}
    gaps = _missing(ctx)
    tail = f" Still missing: {', '.join(gaps)}." if gaps else ""
    if not hits:
        return {"ok": True, "summary": f"Reference {ctx.company_reference} is unique in the database and appears in no email.{tail}"}
    first = min(h["received"] for h in hits if h["received"]) if any(h["received"] for h in hits) else "an unknown date"
    return {
        "ok": True,
        "summary": f"Reference {ctx.company_reference} is unique in the database but appears in {len(hits)} email(s), the earliest on {first}. Check they belong to this client.{tail}",
    }
