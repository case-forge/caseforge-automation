"One answer to \"what has this client signed?\": the statement and the Letter of Authority, each signed, pending, none or unknown."
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

SIGNED, PENDING, NONE, UNKNOWN = "signed", "pending", "none", "unknown"
BOTH, WS_ONLY, LOA_ONLY, NEITHER = "both", "ws_only", "loa_only", "neither"


@dataclass(frozen=True)
class DocState:
    state: str
    how: str = ""
    since: str = ""
    detail: str = ""


@dataclass(frozen=True)
class SigningState:
    ws: DocState
    loa: DocState

    @property
    def case(self) -> str:
        "``both``, ``ws_only`` (statement signed, Letter of Authority not), ``loa_only``, ``neither``, or ``unknown`` when either"
        if UNKNOWN in (self.ws.state, self.loa.state):
            return UNKNOWN
        ws, loa = self.ws.state == SIGNED, self.loa.state == SIGNED
        return BOTH if ws and loa else WS_ONLY if ws else LOA_ONLY if loa else NEITHER

    def as_dict(self) -> dict[str, Any]:
        return {"case": self.case, "statement": self.ws.__dict__, "letter_of_authority": self.loa.__dict__}


def _completed_at(envelope_id: str) -> str:
    "Documenso's completion time for an envelope, \"\" when it cannot be read or is not given."
    try:
        from agents import documenso_envelopes as denv

        stored = denv.read_envelope(envelope_id, token=denv.api_token())
        return str(stored.get("completedAt") or "").strip() if isinstance(stored, dict) else ""
    except Exception:
        return ""


def _filed_statement(ctx: Any) -> DocState | None:
    from onboarding.pipeline import court_common as cc, markers

    path = cc.signed_ws(ctx)
    if path:
        folder, name = path.rsplit("/", 1)
        item = next((i for i in cc.listing(ctx, folder) or [] if i.get("name") == name), {})
        return DocState(SIGNED, "filed-pdf", since=str(item.get("lastModifiedDateTime") or ""))
    try:
        if markers.on_record(ctx.matter_id, "initial_ws"):
            return DocState(SIGNED, "marker")
    except Exception:
        pass
    return None


def _statement_envelope(ctx: Any) -> DocState:
    from agents import documenso_envelopes as denv
    from onboarding.pipeline import events, ws_signing

    try:
        rows = denv.matter_envelope_records(ctx.matter_id, ws_signing.DRAFT_DOCUMENT_TYPE, strict=True)
    except Exception as exc:
        return DocState(UNKNOWN, detail=f"the record of envelopes could not be read ({type(exc).__name__})")
    newest = rows[-1] if rows else {}
    number = str(newest.get("envelope_id") or newest.get("document_id") or "").strip()
    if not number:
        words = re.compile(re.escape(ws_signing.DRAFT_ENVELOPE_WORDS) + r"([A-Za-z0-9_\-]{4,})")
        for e in events(ctx.matter_id, limit=1000):
            found = words.search(str(e.get("summary") or "")) if e.get("status") == "ok" else None
            if found:
                number = found.group(1)
                break
    if not number:
        return DocState(NONE)
    try:
        status = str(denv.envelope_signing_state(number).get("status") or "")
    except Exception as exc:
        return DocState(UNKNOWN, detail=f"Documenso could not be read ({type(exc).__name__})")
    if status == "COMPLETED":
        return DocState(SIGNED, "documenso", since=_completed_at(number))
    if status == "PENDING":
        return DocState(PENDING, "documenso")
    return DocState(UNKNOWN, detail=f"the statement envelope is {status or 'in no known state'}")


def _statement(ctx: Any) -> DocState:
    return _filed_statement(ctx) or _statement_envelope(ctx)


def _loa(ctx: Any) -> DocState:
    from onboarding.pipeline import ws_signing

    state, _link = ws_signing.loa_state(ctx)
    envelope_id = ws_signing.loa_envelope_id(ctx)
    if state == ws_signing.LOA_COMPLETED:
        return DocState(SIGNED, "documenso" if envelope_id else "marker", since=_completed_at(envelope_id) if envelope_id else "")
    if state == ws_signing.LOA_PENDING:
        return DocState(PENDING, "documenso")
    return DocState(UNKNOWN, detail="its envelope could not be read") if envelope_id else DocState(NONE)


def read(ctx: Any, *, statement: Callable[[Any], DocState] = _statement, loa: Callable[[Any], DocState] = _loa) -> SigningState:
    "The matter's signing state. Reads only: nothing is made, filed or changed."
    return SigningState(ws=statement(ctx), loa=loa(ctx))




def _word_copy(ctx: Any) -> tuple[str, dict[str, Any]] | None:
    "``(folder, item)`` of a ``WS.SURNAME.docx`` in Client's-Docs, else None."
    from onboarding.pipeline import court_common as cc, markers

    wanted = cc.signed_ws_name(ctx)[: -len(".pdf")].lower() + ".docx"
    for folder in markers.clients_docs_paths(ctx):
        for item in cc.listing(ctx, folder) or []:
            if "file" in item and str(item.get("name") or "").lower() == wanted:
                return folder, item
    return None


def file_returned_word(
    ctx: Any,
    *,
    convert: Callable[[str, str], None] | None = None,
    assess: Callable[[bytes], Any] | None = None,
    upload: Callable[..., dict[str, Any]] | None = None,
    record: Callable[..., Any] | None = None,
) -> dict[str, str]:
    "File a signed Word copy of the statement as ``WS.SURNAME.pdf``. Returns ``{\"done\": \"yes\"|\"no\", \"why\": ...}``."
    import graph_files
    from documents import pdf_signature
    from onboarding.pipeline import court_common as cc, markers

    convert = convert or (lambda path, out: graph_files.convert_to_pdf(path, Path(out), graph_files.token()))
    assess = assess or pdf_signature.assess
    upload = upload or graph_files.upload
    record = record or markers.record_filed
    if _filed_statement(ctx) is not None:
        return {"done": "no", "why": "a signed statement is already on file"}
    found = _word_copy(ctx)
    if found is None:
        return {"done": "no", "why": "no Word copy in Client's-Docs"}
    folder, item = found
    with tempfile.TemporaryDirectory() as tmp:
        pdf = Path(tmp) / cc.signed_ws_name(ctx)
        try:
            convert(f"{folder}/{item['name']}", str(pdf))
            verdict = assess(pdf.read_bytes())
        except Exception as exc:
            return {"done": "no", "why": f"the Word copy could not be read as signed or unsigned ({type(exc).__name__})"}
        if getattr(verdict, "status", "") != pdf_signature.SIGNED:
            return {"done": "no", "why": "the Word copy is not signed"}
        filed = upload(pdf, f"{folder}/{cc.signed_ws_name(ctx)}")
    record(ctx.matter_id, "initial_ws", filed, str(filed.get("webUrl") or ""))
    return {"done": "yes", "why": "the signed Word copy is filed as " + cc.signed_ws_name(ctx)}


def read_and_file(ctx: Any, *, filer: Callable[[Any], dict[str, str]] | None = None, reader: Callable[[Any], SigningState] | None = None) -> SigningState:
    "``read``, after filing a signed Word copy the client sent back: while the statement is not signed and can be read,"
    reader = reader or read
    state = reader(ctx)
    if state.ws.state in (SIGNED, UNKNOWN):
        return state
    try:
        done = (filer or file_returned_word)(ctx)
    except Exception:
        return state
    return reader(ctx) if done.get("done") == "yes" else state


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--matter-id", required=True)
    ap.add_argument("--file-returned", action="store_true", help="also file a signed Word copy as the signed statement")
    args = ap.parse_args(argv)
    from onboarding import pipeline as pl

    ctx = pl.load_context(str(args.matter_id))
    out: dict[str, Any] = {}
    if args.file_returned:
        out["returned_word"] = file_returned_word(ctx)
    out["state"] = read(ctx).as_dict()
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
