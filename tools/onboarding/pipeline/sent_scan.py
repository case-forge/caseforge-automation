"Did the firm email something to a matter's client, court or referrer? A reusable, read-only Sent Items scan."
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

RECIPIENTS = ("client", "court", "process-server")


def _is_court(address: str) -> bool:
    from email_sorter_common import COURT_DOMAINS, any_domain_match

    return "@" in address and any_domain_match([address], COURT_DOMAINS)


def _process_server() -> str:
    from agents.order_intake import DEFAULT_PROCESS_SERVER_EMAIL

    return str(DEFAULT_PROCESS_SERVER_EMAIL).strip().lower()


def addressed_to(to: str, addresses: set[str], client_email: str, process_server: str) -> bool:
    "Is one of this message's ``To`` addresses the chosen recipient: the client's recorded address, a court, or referrer."
    if to == "client":
        return bool(client_email) and client_email in addresses
    if to == "court":
        return any(_is_court(a) for a in addresses)
    if to == "process-server":
        return bool(process_server) and process_server in addresses
    raise ValueError(f"--to must be one of {', '.join(RECIPIENTS)}")


def scan_matter(
    ctx: Any,
    *,
    to: str,
    pattern: str | None = None,
    since: str = "",
    rows_of: Callable[[Any, str], list[dict[str, Any]] | None] | None = None,
    attachments: Callable[[Any, str], list[str]] | None = None,
) -> dict[str, Any]:
    "``{\"matter_id\", \"readable\", \"sent\": [{\"sent\", \"attachments\"}]}``, oldest first. ``readable`` is False when the search failed or its"
    from onboarding.pipeline import milestones as ms

    email = str(getattr(ctx, "email", "") or "").strip().lower()
    out: dict[str, Any] = {"matter_id": str(getattr(ctx, "matter_id", "")), "readable": True, "sent": []}
    if to == "client" and not email:
        out["readable"] = False
        out["note"] = "the matter has no client email on record"
        return out
    query = email if to == "client" else str(getattr(ctx, "surname", "") or "")
    rows = (rows_of or (lambda c, q: ms._sent_rows(c, q, None)))(ctx, query)
    if rows is None:
        out["readable"] = False
        out["note"] = "Sent Items could not be read, or the search page was full"
        return out
    wanted = re.compile(pattern, re.IGNORECASE) if pattern else None
    names_of = attachments or ms._attachment_names
    surname = str(getattr(ctx, "surname", "") or "").lower()
    process_server = _process_server() if to == "process-server" else ""
    for row in rows:
        sent = ms.normalise_time(row.get("sentDateTime"))
        if not sent or sent[:10] < since or ms.is_auto_reply(row):
            continue
        if not addressed_to(to, ms._to_addresses(row), email, process_server):
            continue
        names = list(names_of(ctx, str(row.get("id") or ""))) if row.get("hasAttachments") else []
        if to != "client" and surname and not any(surname in text.lower() for text in [str(row.get("subject") or ""), *names]):
            continue
        hits = [n for n in names if wanted.search(n)] if wanted else names
        if wanted and not hits:
            continue
        out["sent"].append({"sent": sent, "attachments": hits})
    out["sent"].sort(key=lambda item: item["sent"])
    return out


def render(results: list[dict[str, Any]], *, to: str, since: str) -> str:
    lines: list[str] = []
    for r in results:
        head = f"matter {r['matter_id']}"
        if not r["readable"]:
            lines.append(f"{head}: COULD NOT TELL ({r.get('note', '')})")
        elif not r["sent"]:
            lines.append(f"{head}: NOT FOUND, nothing sent to {to} since {since or 'the start'} that matches")
        else:
            lines.append(f"{head}: {len(r['sent'])} sent to {to}")
            lines.extend(f"    {s['sent'][:16]}  {'; '.join(s['attachments']) or '(no attachments)'}" for s in r["sent"])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--matter", action="append", required=True, help="matter id; repeat for several")
    parser.add_argument("--to", choices=RECIPIENTS, default="client")
    parser.add_argument("--attachment", help="regex an attachment name must match (case ignored); default any attachment")
    parser.add_argument("--since", default="", help="YYYY-MM-DD; ignore sends before it")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    from onboarding import pipeline as pl

    results = [scan_matter(pl.load_context(str(m)), to=args.to, pattern=args.attachment, since=args.since) for m in args.matter]
    print(json.dumps(results, indent=1) if args.json else render(results, to=args.to, since=args.since))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
