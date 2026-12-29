from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import math
import re
import statistics
import sys
from pathlib import Path
from typing import Any, Callable

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

D1_DRAFT_RE = re.compile(r"(?<![a-z0-9])d1[\s_.-]*draft(?![a-z])", re.IGNORECASE)
FORM_RE = re.compile(r"(?<![a-z0-9])(c100|c1a)(?![a-z0-9])", re.IGNORECASE)
NOTICE_RE = re.compile(r"notice[\s_.-]*of[\s_.-]*acting", re.IGNORECASE)
DRAFT_ORDER_RE = re.compile(r"draft[\s_.-]*(order|nmo|oo|pso)", re.IGNORECASE)
STATEMENT_RE = re.compile(r"witness[\s_.-]*statement|(?<![a-z0-9])ws(?![a-z0-9])", re.IGNORECASE)

ESTIMATE_NOTE = "estimate from the page count of other d1 drafts"
PAGES_CATEGORY = "court_document_pages"
LETTER_CATEGORY = "routine_letter_out"


def classify(name: str) -> tuple[str, str]:
    base = str(name or "").rsplit("/", 1)[-1]
    if not base.lower().endswith(".pdf"):
        return "", ""
    if D1_DRAFT_RE.search(base):
        found = FORM_RE.search(base)
        return "d1_draft", found.group(1).upper() if found else ""
    if NOTICE_RE.search(base):
        return "notice_of_acting", ""
    if DRAFT_ORDER_RE.search(base):
        return "draft_order", ""
    if STATEMENT_RE.search(base):
        return "witness_statement", ""
    return "", ""


def recognise_d1_drafts(names: list[str]) -> list[dict[str, str]]:
    return [{"name": n, "form": f} for n, (k, f) in sorted((n, classify(n)) for n in names) if k == "d1_draft"]


def _measure(path: Path) -> dict[str, Any]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(path.read_bytes()))
    pages = len(reader.pages)
    try:
        chars = len(" ".join(" ".join((p.extract_text() or "") for p in reader.pages).split()))
    except Exception:
        chars = None
    return {"pages": pages, "chars": chars}


def _work_id(filing_key: str, kind: str, token: str) -> str:
    digest = hashlib.sha256(f"{filing_key}|{kind}|{token}".encode()).hexdigest()[:16]
    return f"portal:{kind[:10]}:{digest}"


def _line(kind: str, label: str, name: str, measured: dict[str, Any]) -> dict[str, Any]:
    from billing import rates

    pages, chars, limit = measured["pages"], measured["chars"], rates.RECEIVED_DOCUMENT_CHAR_LIMIT
    if pages and chars and limit is not None and chars <= limit:
        return {"category": LETTER_CATEGORY, "quantity": 1, "pages": pages, "chars": chars,
                "description": f"{label} (letter out: {chars:,} characters, at or under {limit:,})"}
    return {"category": PAGES_CATEGORY, "quantity": pages, "pages": pages, "chars": chars,
            "description": f"{label} ({pages} page{'' if pages == 1 else 's'}, per page)"}


def plan(
    files: list[Path], *, filing_key: str, expected_forms: tuple[str, ...] = ("",),
    other_d1_pages: Callable[[], list[int]] | None = None,
) -> dict[str, Any]:
    lines: list[dict[str, Any]] = []
    saved: list[dict[str, str]] = []
    for path in sorted(files, key=lambda p: p.name):
        kind, form = classify(path.name)
        if not kind:
            continue
        try:
            measured = _measure(path)
        except Exception:
            lines.append({"kind": kind, "name": path.name, "skipped": "its page count could not be read"})
            continue
        if kind == "d1_draft":
            saved.append({"name": path.name, "form": form})
        label = {"d1_draft": f"Application draft {form}".strip(), "draft_order": "Draft order",
                 "witness_statement": "Witness statement", "notice_of_acting": "Notice of Acting"}[kind]
        lines.append({"kind": kind, "name": path.name, "estimate": False,
                      "work_id": _work_id(filing_key, kind, path.name), **_line(kind, label, path.name, measured)})
    missing = list(expected_forms)
    for draft in saved:
        slot = draft["form"] if draft["form"] in missing else ("" if "" in missing else (missing[0] if missing else None))
        if slot is not None and slot in missing:
            missing.remove(slot)
    notices: list[str] = []
    if missing:
        counts = [int(n) for n in (other_d1_pages() if other_d1_pages else []) if int(n) > 0]
        if not counts:
            notices.append("No d1 draft is saved and there are no other d1 drafts to estimate from: nothing was estimated.")
        for form in missing:
            label = f"Application draft {form}".strip()
            if counts:
                pages = math.ceil(statistics.median(counts))
                lines.append({"kind": "d1_draft", "name": "", "estimate": True, "category": PAGES_CATEGORY, "quantity": pages,
                              "pages": pages, "chars": None, "work_id": _work_id(filing_key, "d1_estimate", form or "d1"),
                              "description": f"{label} ({pages} pages, ESTIMATE: {ESTIMATE_NOTE})"})
        notices.append("The d1 draft was not downloaded and saved: a person should download it, save it as d1-draft in the "
                       f"matter's folder{' (' + ', '.join(f for f in missing if f) + ')' if any(missing) else ''}, and check the estimate.")
    return {"lines": lines, "missing_drafts": missing, "notices": notices}


def robot_notice(matter_id: str, text: str) -> None:
    import robot_notices

    robot_notices.add("portal_d1_draft", "Portal filing: d1 draft not saved", text, matter_id=str(matter_id),
                      dedupe_key=f"portal_d1_draft:{matter_id}:{hashlib.sha256(text.encode()).hexdigest()[:12]}")


def bill(
    *, matter_id: str, filing_key: str, files: list[Path], client_name: str = "", item_date: str = "",
    expected_forms: tuple[str, ...] = ("",), other_d1_pages: Callable[[], list[int]] | None = None,
    folder_paths: tuple[str, ...] = (), apply: bool = False, db_path: Any = None,
    is_billed: Callable[..., tuple[bool, str]] | None = None, notify: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    if not str(matter_id or "").strip() or not str(filing_key or "").strip():
        return {"status": "refused", "reason": "a matter id and a filing key are required", "dry_run": not apply}
    if is_billed is None:
        from onboarding.pipeline import billed

        is_billed = billed.is_billed
    refused, why = is_billed(matter_id, *folder_paths)
    if refused:
        return {"status": "refused", "reason": why, "dry_run": not apply, "lines": [], "billed": [], "already": []}
    result = plan(files, filing_key=filing_key, expected_forms=expected_forms, other_d1_pages=other_d1_pages)
    out: dict[str, Any] = {"status": "planned" if not apply else "recorded", "dry_run": not apply, "billed": [], "already": [], **result}
    if not apply:
        return out
    from billing import billing_items

    estimate_exists = any(
        billing_items.item_id_for_work(matter_id, _work_id(filing_key, "d1_estimate", f or "d1"), PAGES_CATEGORY, db_path=db_path)
        for f in ("", "C100", "C1A")
    )
    import london_time

    date = item_date or london_time.london_today().isoformat()
    for line in result["lines"]:
        if line.get("skipped"):
            continue
        if billing_items.item_id_for_work(matter_id, line["work_id"], line["category"], db_path=db_path):
            out["already"].append(line["description"])
            continue
        if estimate_exists and line["kind"] == "d1_draft" and not line["estimate"]:
            out["notices"].append("An estimate for the d1 draft is already billed; a person must replace it with the saved draft's pages.")
            continue
        billing_items.record_item(
            matter_id=matter_id, item_date=date, category=line["category"], description=line["description"],
            quantity=line["quantity"], work_id=line["work_id"], source_file=line["name"], client_name=client_name,
            party="court", db_path=db_path,
        )
        out["billed"].append(line["description"])
    for text in result["notices"]:
        (notify or robot_notice)(matter_id, text)
    return out


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bill a portal-filed application as letters out. Dry run unless --apply.")
    parser.add_argument("--matter-id", required=True)
    parser.add_argument("--filing-key", required=True, help="one value per filing, e.g. the filing date")
    parser.add_argument("--dir", required=True, type=Path, help="local folder holding the court-bound PDFs")
    parser.add_argument("--cao", action="store_true", help="expect two drafts, C100 and C1A")
    parser.add_argument("--other-d1-pages", default="", help="comma-separated page counts of other d1 drafts, for the estimate")
    parser.add_argument("--apply", action="store_true", help="record the lines (default: print only, write nothing)")
    args = parser.parse_args(argv)
    counts = [int(x) for x in args.other_d1_pages.split(",") if x.strip().isdigit()]
    result = bill(
        matter_id=args.matter_id, filing_key=args.filing_key, files=sorted(args.dir.glob("*.pdf")),
        expected_forms=("C100", "C1A") if args.cao else ("",), other_d1_pages=lambda: counts, apply=args.apply,
    )
    print(f"{'DRY RUN (nothing written)' if result['dry_run'] else 'APPLIED'}: {result['status']}")
    if result.get("reason"):
        print("refused:", result["reason"])
    for line in result.get("lines", []):
        print(" -", line.get("description") or f"{line['name']}: {line.get('skipped')}", f"[{line.get('category', '')}]")
    for text in result.get("notices", []):
        print("NOTICE:", text)
    return 1 if result["status"] == "refused" else 0


if __name__ == "__main__":
    raise SystemExit(_main())
