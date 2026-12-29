from __future__ import annotations

import datetime as dt
import io
import re
import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from onboarding.pipeline import Context
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import markers, step_statement

SETTING = "statement_draft_cleanup"
WINDOW_DAYS = 30
SIMILARITY_MIN = 0.6
MIN_SENTENCES = 3
MAX_DOCX_BYTES = step_statement.MAX_DOCX_BYTES
TELEMETRY_EVENT = "statement_draft_moved"

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_NON_WORD = re.compile(r"[^a-z0-9 ]+")


def soft_name(ctx: Context) -> str:
    return step_statement.output_name(ctx)


def is_draft_name(ctx: Context, name: str) -> bool:
    low = str(name or "").lower()
    if not low.endswith(".docx") or low.startswith("~$"):
        return False
    surname = re.escape(ctx.surname.lower())
    return bool(re.match(rf"^ws\d?[\s._-]*{surname}(?:[\s._-].*)?\.docx$", low))


def sentences(text: str) -> set[str]:
    out = set()
    for part in _SENTENCE_SPLIT.split(str(text or "")):
        clean = " ".join(_NON_WORD.sub(" ", part.lower()).split())
        if len(clean) >= 20:
            out.add(clean)
    return out


def similarity(a: str, b: str) -> float:
    one, two = sentences(a), sentences(b)
    if not one or not two:
        return 0.0
    return len(one & two) / len(one | two)


def docx_text(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


def _when(item: dict[str, Any], *keys: str) -> dt.datetime | None:
    for key in keys:
        raw = str(item.get(key) or "").strip()
        if raw:
            try:
                return dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
            except ValueError:
                continue
    return None


def signed_statement(ctx: Context) -> tuple[str, str]:
    from documents import pdf_signature

    found = False
    for folder in markers.clients_docs_paths(ctx):
        for item in cc.listing(ctx, folder) or []:
            if "file" not in item or str(item.get("name") or "").lower() not in set(cc.finished_name_aliases(cc.signed_ws_name(ctx))):
                continue
            found = True
            try:
                verdict = pdf_signature.assess(cc.download(f"{folder}/{item['name']}"))
            except Exception:
                continue
            if verdict.status == pdf_signature.SIGNED:
                return f"{folder}/{item['name']}", ""
    return "", ("the signed statement could not be confirmed as signed" if found else "no signed statement in Client's-Docs")


def soft_copy(ctx: Context) -> tuple[dict[str, Any] | None, str]:
    for folder in markers.clients_docs_paths(ctx):
        for item in cc.listing(ctx, folder) or []:
            if "file" in item and str(item.get("name") or "").lower() == soft_name(ctx).lower():
                return item, folder
    return None, ""


def report(ctx: Context) -> dict[str, Any]:
    out: dict[str, Any] = {"matter_id": str(ctx.matter_id), "signed": "", "soft_copy": "", "spare": [], "kept": [], "note": ""}
    from documents import virtual_scanner

    if ctx.closed:
        out["note"] = "the matter is closed"
        return out
    if virtual_scanner.move_blocked(ctx.folder_path) or cc.locked_folder(ctx):
        out["note"] = "the client's folder takes no move"
        return out
    signed, why = signed_statement(ctx)
    if not signed:
        out["note"] = why
        return out
    out["signed"] = signed
    soft, soft_folder = soft_copy(ctx)
    if soft is None:
        out["note"] = f"the soft copy {soft_name(ctx)} is not in Client's-Docs"
        return out
    out["soft_copy"] = f"{soft_folder}/{soft['name']}"
    anchor = _when(soft, "createdDateTime", "lastModifiedDateTime")
    if anchor is None:
        out["note"] = "the soft copy has no date"
        return out
    try:
        soft_text = docx_text(cc.download(out["soft_copy"]))
    except Exception:
        out["note"] = "the soft copy could not be read"
        return out
    docs, _files = step_statement.docx_candidates(ctx)
    for item in docs or []:
        name = str(item.get("name") or "")
        path = f"{item['_dir']}/{name}"
        kept = {"name": name, "path": path}
        if not is_draft_name(ctx, name):
            continue
        modified = _when(item, "lastModifiedDateTime", "createdDateTime")
        size = int(item.get("size") or 0)
        if modified is None or modified > anchor:
            out["kept"].append({**kept, "why": "newer than the soft copy or undated"})
            continue
        if anchor - modified > dt.timedelta(days=WINDOW_DAYS):
            out["kept"].append({**kept, "why": f"more than {WINDOW_DAYS} days before the soft copy"})
            continue
        if size > MAX_DOCX_BYTES:
            out["kept"].append({**kept, "why": "too large to compare"})
            continue
        try:
            draft_text = docx_text(cc.download(path))
        except Exception:
            out["kept"].append({**kept, "why": "could not be read"})
            continue
        if len(sentences(draft_text)) < MIN_SENTENCES:
            out["kept"].append({**kept, "why": "too short to compare"})
            continue
        score = similarity(draft_text, soft_text)
        if score < SIMILARITY_MIN:
            out["kept"].append({**kept, "why": f"text is not like the soft copy ({score:.2f})"})
            continue
        out["spare"].append({**kept, "size": size, "modified": modified.isoformat(), "similarity": round(score, 3)})
    return out


def _telemetry(ctx: Context, row: dict[str, Any], moved_to: str, soft: str) -> None:
    try:
        from telemetry_sqlite import record_runtime_event, utc_now_z

        record_runtime_event(
            {
                "timestamp": utc_now_z(),
                "event_name": TELEMETRY_EVENT,
                "command": "onboarding.pipeline.statement_draft_cleanup",
                "files_read": [soft],
                "files_written": [moved_to],
                "metrics": {
                    "matter_id": str(ctx.matter_id),
                    "file": row["name"],
                    "size": row["size"],
                    "modified": row["modified"],
                    "similarity": row["similarity"],
                    "moved_to": moved_to,
                },
            }
        )
    except Exception:
        pass


def clean(ctx: Context, *, apply: bool) -> dict[str, Any]:
    out = report(ctx)
    out["moved"] = []
    if not apply or not out["spare"]:
        return out
    from documents import virtual_scanner

    token = ctx.token()
    for row in out["spare"]:
        moved_to = virtual_scanner.move_into_removed(ctx, row["path"], token)
        out["moved"].append({"name": row["name"], "moved_to": moved_to})
        _telemetry(ctx, row, moved_to, out["soft_copy"])
    return out


def enabled() -> bool:
    try:
        import app_settings

        return app_settings.get_setting(SETTING) is True
    except Exception:
        return False


def auto_clean(ctx: Context) -> list[str]:
    if not enabled():
        return []
    try:
        return [m["name"] for m in clean(ctx, apply=True)["moved"]]
    except Exception:
        return []


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    from onboarding import pipeline as pl

    parser = argparse.ArgumentParser(description="Spare statement drafts: preview (the default) or move to 000 Removed.")
    parser.add_argument("--matter", help="one matter number (default: every open matter)")
    parser.add_argument("--apply", action="store_true", help="move the spare drafts (default is a dry run that only reports)")
    parser.add_argument("--max-matters", type=int, default=1, help="with --apply, stop after this many matters had a file moved (default 1)")
    parser.add_argument("--json", action="store_true", help="print JSON instead of lines")
    args = parser.parse_args(argv)
    ids = [args.matter] if args.matter else pl.open_matter_ids()
    rows, moved_matters = [], 0
    for mid in ids:
        if args.apply and moved_matters >= max(1, args.max_matters):
            break
        try:
            result = clean(pl.load_context(mid), apply=args.apply)
        except Exception:
            continue
        if result["spare"] or result["kept"]:
            rows.append(result)
        if result["moved"]:
            moved_matters += 1
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for r in rows:
            for s in r["spare"]:
                print(f"matter {r['matter_id']}: {'MOVED' if args.apply else 'would move'} {s['name']} ({s['size']} bytes, similarity {s['similarity']})")
            for k in r["kept"]:
                print(f"matter {r['matter_id']}: keep {k['name']}: {k['why']}")
        print(f"{sum(len(r['spare']) for r in rows)} spare draft(s) in {sum(1 for r in rows if r['spare'])} matter(s)" + ("" if args.apply else " (dry run: nothing moved)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
