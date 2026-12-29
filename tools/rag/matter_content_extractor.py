#!/usr/bin/env python3
"matter_content_extractor.py — extraction half of the matter-content RAG"
from __future__ import annotations

import argparse
import datetime
import html
import io
import json
import os
import re
import sys
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

_REPO_ROOT = Path(__file__).parent.parent.parent
_TOOLS_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(_TOOLS_DIR))

import document_ocr
import ops_db
import clientdb_sql
import graph_files
from zip_safe import check_members
from rag.matter_content_common import chunk_text, infer_doc_type, validate_record
from rag.ocr_failures import failures_path

BATCH_DIR = _REPO_ROOT / "artifacts" / "matter-content-batches"
OCR_FALLBACK_ENABLED = document_ocr.OCR_FALLBACK_ENABLED
_TESSERACT_AVAILABLE = document_ocr.TESSERACT_AVAILABLE
OCR_MIN_CHARS = document_ocr.OCR_MIN_CHARS
OCR_MIN_MEAN_CONF = document_ocr.OCR_MIN_MEAN_CONF
OCR_MIN_WORDS = document_ocr.OCR_MIN_WORDS
OCR_MAX_LOW_CONF_RATIO = document_ocr.OCR_MAX_LOW_CONF_RATIO
OCR_LOW_CONF_WORD = document_ocr.OCR_LOW_CONF_WORD
TesseractResult = document_ocr.TesseractResult


parse_tesseract_tsv = document_ocr.parse_tesseract_tsv
_OCR_TRANSCRIBE_PROMPT = document_ocr.OCR_TRANSCRIBE_PROMPT
_STATE_PATH = _REPO_ROOT / "telemetry" / "matter-content-extractor" / "state.json"
EXTRACTABLE_SUFFIXES = (".docx", ".pdf", ".txt", ".md", ".rtf", ".eml", ".msg", ".xlsx", ".odt")
DEFAULT_CONCURRENCY = 8


def _utc_now_z() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")



def _read_docx_text(data: bytes) -> str:
    try:
        from docx import Document
    except ImportError as exc:
        raise RuntimeError("python-docx is required to read .docx files") from exc
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        check_members(archive)
    doc = Document(io.BytesIO(data))
    return "\n\n".join(p.text for p in doc.paragraphs if p.text.strip())


def _is_near_empty_text(text: str, *, min_chars: int = OCR_MIN_CHARS) -> bool:
    return document_ocr.is_near_empty_text(text, min_chars=min_chars)


def _rasterize_pdf_page(data: bytes, page_number: int, *, dpi: int = 200) -> bytes:
    return document_ocr.rasterize_pdf_page(data, page_number, dpi=dpi)


def _ocr_page_via_tesseract(image_bytes: bytes) -> "TesseractResult":
    return document_ocr.ocr_page_via_tesseract(image_bytes)


def _ocr_page(image_bytes: bytes) -> str:
    "Two-tier OCR for one rasterised page: cheap tesseract first, escalating"
    text = ""
    escalate = True
    detail = "tesseract unavailable"
    if _TESSERACT_AVAILABLE:
        try:
            scored = _ocr_page_via_tesseract(image_bytes)
            text = scored.text
            escalate = scored.needs_escalation
            detail = (
                f"mean_conf={scored.mean_conf:.1f} words={scored.word_count} "
                f"low_conf_ratio={scored.low_conf_ratio:.2f}"
            )
        except Exception as exc:
            print(f"[matter_content_extractor] tesseract OCR failed: {exc}", file=sys.stderr)
            record_ocr_failure(f"tesseract failed: {exc}")
            detail = f"tesseract raised: {exc}"

    if not escalate:
        return text

    if not OCR_FALLBACK_ENABLED:
        record_ocr_failure(f"low-quality OCR, escalation disabled ({detail})")
        return text
    try:
        return _ocr_page_via_model(image_bytes)
    except Exception as exc:
        print(f"[matter_content_extractor] OCR fallback failed: {exc}", file=sys.stderr)
        record_ocr_failure(f"escalation failed after {detail}: {exc}")
        return text


def _ocr_page_via_model(image_bytes: bytes) -> str:
    return document_ocr.ocr_page_via_model(image_bytes, _OCR_TRANSCRIBE_PROMPT)


_ocr_context_local = threading.local()



def is_transient_ocr_failure(reason: str) -> bool:
    text = str(reason)
    return (
        text.startswith(("tesseract failed", "escalation failed", "Command '["))
        or "timed out" in text.lower()
    )


MAX_TRANSIENT_ATTEMPTS = 3


def record_ocr_failure(reason: str, *, page_number: int | None = None) -> None:
    "Persist an OCR failure with matter/document context, if any is set."
    ctx = getattr(_ocr_context_local, "ctx", None) or {}
    if ctx and is_transient_ocr_failure(reason):
        ctx["transient_failures"] = ctx.get("transient_failures", 0) + 1
    entry = {
        "matter_id": ctx.get("matter_id"),
        "path": ctx.get("path"),
        "page_number": page_number,
        "reason": str(reason)[:300],
        "logged_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    try:
        log_path = failures_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError as exc:
        print(f"[matter_content_extractor] could not persist OCR failure log: {exc}", file=sys.stderr)


def _read_pdf_text(data: bytes) -> str:
    "Delegates wholesale to document_ocr.read_pdf_text_with_ocr_fallback --"
    def _on_failure(reason: str, page_number: int) -> None:
        if "produced no usable text" not in reason:
            print(f"[matter_content_extractor] OCR rasterize failed for page {page_number}: {reason}", file=sys.stderr)
        record_ocr_failure(reason, page_number=page_number)

    text, _used_ocr = document_ocr.read_pdf_text_with_ocr_fallback(data, on_failure=_on_failure)
    return text


def _read_plaintext_text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _read_rtf_text(data: bytes) -> str:
    try:
        from striprtf.striprtf import rtf_to_text
    except ImportError as exc:
        raise RuntimeError("striprtf is required to read .rtf files") from exc
    return rtf_to_text(data.decode("utf-8", errors="replace"))


def _read_eml_text(data: bytes) -> str:
    import email
    from email import policy

    message = email.message_from_bytes(data, policy=policy.default)
    body = message.get_body(preferencelist=("plain", "html"))
    if body is None:
        return ""
    return str(body.get_content())


_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_DROP_RE = re.compile(r"<(script|style)\b.*?</\1>", re.DOTALL | re.IGNORECASE)


def _strip_html(markup: str) -> str:
    "Plain text from HTML, for a .msg with no plain-text body."
    text = _HTML_DROP_RE.sub(" ", markup or "")
    text = _HTML_TAG_RE.sub(" ", text)
    return " ".join(html.unescape(text).split())


MSG_SUBJECT_PROP = "0037"
MSG_BODY_PROP = "1000"
MSG_HTML_PROP = "1013"
MSG_BODY_PROPS = (MSG_BODY_PROP, MSG_HTML_PROP)


def _msg_stream_name(prop_id: str, type_code: str) -> str:
    return f"__substg1.0_{prop_id.upper()}{type_code.upper()}"


def _decode_msg_property(prop_id: str, streams: Mapping[str, bytes]) -> str:
    "Decode one MAPI property from a name -> bytes mapping of .msg streams."
    unicode_bytes = streams.get(_msg_stream_name(prop_id, "001F"))
    if unicode_bytes:
        return unicode_bytes.decode("utf-16-le", errors="replace").rstrip("\x00").strip()
    ansi_bytes = streams.get(_msg_stream_name(prop_id, "001E"))
    if ansi_bytes:
        return ansi_bytes.decode("cp1252", errors="replace").rstrip("\x00").strip()
    binary_bytes = streams.get(_msg_stream_name(prop_id, "0102"))
    if binary_bytes:
        return binary_bytes.decode("utf-8", errors="replace").rstrip("\x00").strip()
    return ""


def _msg_text_from_streams(streams: Mapping[str, bytes]) -> str:
    "Subject + best available body, from a mapping of .msg property streams."
    subject = _decode_msg_property(MSG_SUBJECT_PROP, streams)
    body = ""
    for prop_id in MSG_BODY_PROPS:
        body = _decode_msg_property(prop_id, streams)
        if body:
            if prop_id == MSG_HTML_PROP:
                body = _strip_html(body)
            break
    return "\n\n".join(part for part in (subject, body) if part)


def _read_msg_text(data: bytes) -> str:
    try:
        import olefile
    except ImportError as exc:
        raise RuntimeError("olefile is required to read .msg files") from exc
    if not olefile.isOleFile(io.BytesIO(data)):
        raise RuntimeError(".msg file is not a valid OLE compound document")
    wanted = {
        _msg_stream_name(prop_id, type_code)
        for prop_id in (MSG_SUBJECT_PROP, *MSG_BODY_PROPS)
        for type_code in ("001F", "001E", "0102")
    }
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        streams: dict[str, bytes] = {}
        for entry in ole.listdir(streams=True, storages=False):
            if len(entry) != 1 or entry[0] not in wanted:
                continue
            with ole.openstream(entry) as handle:
                streams[entry[0]] = handle.read()
        return _msg_text_from_streams(streams)
    finally:
        ole.close()


def _read_xlsx_text(data: bytes) -> str:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError("openpyxl is required to read .xlsx files") from exc
    workbook = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    try:
        cells = []
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows():
                for cell in row:
                    if cell.value is not None:
                        cells.append(str(cell.value))
        return "\n".join(cells)
    finally:
        workbook.close()


def _read_odt_text(data: bytes) -> str:
    import zipfile

    try:
        from defusedxml import ElementTree
    except ImportError as exc:
        raise RuntimeError("defusedxml is required to read .odt files") from exc

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        with archive.open("content.xml") as fh:
            root = ElementTree.parse(fh).getroot()
    return "".join(root.itertext())


_READER_NAMES: Dict[str, str] = {
    ".docx": "_read_docx_text",
    ".pdf": "_read_pdf_text",
    ".txt": "_read_plaintext_text",
    ".md": "_read_plaintext_text",
    ".rtf": "_read_rtf_text",
    ".eml": "_read_eml_text",
    ".msg": "_read_msg_text",
    ".xlsx": "_read_xlsx_text",
    ".odt": "_read_odt_text",
}


def extract_text_from_bytes(suffix: str, data: bytes) -> str:
    suffix = suffix.lower()
    reader_name = _READER_NAMES.get(suffix)
    if reader_name is None:
        raise ValueError(f"unsupported suffix: {suffix}")
    text = globals()[reader_name](data)
    text = text.replace("\x00", "")
    return text.encode("utf-8", "ignore").decode("utf-8")



def c8_flags() -> Dict[str, bool]:
    "matter_id -> has_c8, one query for all matters. Empty dict on failure"
    try:
        with clientdb_sql.get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT matter_id, has_c8 FROM matters")
            return {str(r[0]): bool(r[1]) for r in cur.fetchall()}
    except Exception:
        return {}


def list_matter_roots(matter_id: Optional[str] = None, *, db_path=None) -> List[Dict[str, Any]]:
    with ops_db.connect(db_path) as conn:
        if matter_id:
            rows = conn.execute(
                "SELECT matter_id, drive_id, folder_path FROM matter_onedrive_roots WHERE matter_id = ?",
                (matter_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT matter_id, drive_id, folder_path FROM matter_onedrive_roots"
            ).fetchall()
        return [{"matter_id": r[0], "drive_id": r[1], "folder_path": r[2]} for r in rows]


def _is_in_case_file_summary_folder(path: str) -> bool:
    "True if path's immediate parent is a Case-File-Summary folder (either"
    parent = path.rsplit("/", 1)[0].rsplit("/", 1)[-1] if "/" in path else ""
    return parent.startswith("Case-File-Summary-") or parent.startswith("Case File Summary - ")


def _escape_like_prefix(value: str, *, escape_char: str = "\\") -> str:
    "Escape a literal string for safe use as a SQL LIKE prefix, folder"
    return (
        value.replace(escape_char, escape_char * 2)
        .replace("%", escape_char + "%")
        .replace("_", escape_char + "_")
    )


def list_extractable_files(root_path: str, drive_id: str, *, db_path=None) -> List[Dict[str, Any]]:
    "Files under root_path (this drive only) with an extractable suffix."
    prefix = root_path.rstrip("/") + "/"
    like_pattern = _escape_like_prefix(prefix) + "%"
    with ops_db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT item_id, drive_id, path, modified_utc FROM onedrive_items "
            "WHERE drive_id = ? AND item_type = 'file' AND deleted_at_utc IS NULL "
            "AND path LIKE ? ESCAPE '\\' COLLATE NOCASE",
            (drive_id, like_pattern),
        ).fetchall()
    return [
        {"item_id": r[0], "drive_id": r[1], "path": r[2], "modified_utc": r[3]}
        for r in rows
        if r[2].lower().endswith(EXTRACTABLE_SUFFIXES)
        and not _is_in_case_file_summary_folder(r[2])
    ]


def fetch_bytes(path: str) -> bytes:
    "Download a OneDrive file straight into memory — no disk write."
    access_token = graph_files.token()
    graph_path = graph_files.normalise_onedrive_path(path)
    drive_id = graph_files.drive_id_for(graph_path, access_token)
    url = graph_files.item_url(drive_id, graph_path.relative_path) + ":/content"
    return graph_files.graph_bytes(url, access_token)


def item_key(item: Dict[str, Any]) -> str:
    return f"{item['drive_id']}:{item['item_id']}:{item['modified_utc']}"


def build_records(item: Dict[str, Any], matter_id: str, c8_protected: bool, text: str) -> List[Dict[str, Any]]:
    records = []
    for idx, chunk in enumerate(chunk_text(text)):
        record = {
            "matter_id": matter_id,
            "drive_id": item["drive_id"],
            "item_id": item["item_id"],
            "path": item["path"],
            "doc_type": infer_doc_type(item["path"]),
            "modified_utc": item["modified_utc"],
            "chunk_index": idx,
            "text": chunk,
            "c8_protected": c8_protected,
        }
        validate_record(record)
        records.append(record)
    return records



def read_state(path: Path = _STATE_PATH) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def write_state(state: Dict[str, Any], path: Path = _STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".json.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def commit_state_changes(
    state_path: Path,
    *,
    processed_added: "set[str]",
    processed_removed: "set[str]" = frozenset(),
    zero_yield_set: Dict[str, str],
    zero_yield_removed: "set[str]",
    partial_set: Dict[str, int],
    partial_removed: "set[str]",
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    "Apply one run's changes to the watermark under an exclusive lock, on"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:
        fcntl = None
    with state_path.with_suffix(".lock").open("w") as lock:
        if fcntl is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        fresh = read_state(state_path)
        processed = (set(fresh.get("processed_item_keys", [])) | processed_added) - set(processed_removed)
        zero_yield = dict(fresh.get("zero_yield_items", {}) or {})
        zero_yield.update(zero_yield_set)
        for key in zero_yield_removed:
            zero_yield.pop(key, None)
        partial = dict(fresh.get("partial_items", {}) or {})
        partial.update(partial_set)
        for key in partial_removed:
            partial.pop(key, None)
        merged = dict(fresh)
        merged.update(
            {
                "processed_item_keys": sorted(processed),
                "zero_yield_items": dict(sorted(zero_yield.items())),
                "partial_items": dict(sorted(partial.items())),
                "last_run_utc": _utc_now_z(),
            }
        )
        if extra:
            merged.update(extra)
        write_state(merged, state_path)



def _fetch_and_build(
    item: Dict[str, Any],
    matter_id: str,
    c8_protected: bool,
    fetcher: Callable[[str], bytes],
) -> List[Dict[str, Any]]:
    data = fetcher(item["path"])
    suffix = Path(item["path"]).suffix.lower()
    ctx = {"matter_id": matter_id, "path": item["path"], "transient_failures": 0}
    _ocr_context_local.ctx = ctx
    try:
        text = extract_text_from_bytes(suffix, data)
    finally:
        _ocr_context_local.ctx = None
    item["_transient_page_failures"] = ctx["transient_failures"]
    return build_records(item, matter_id, c8_protected, text)


def run_extract_batch(
    *,
    matter_id: Optional[str] = None,
    limit: Optional[int] = None,
    out_dir: Path = BATCH_DIR,
    fetcher: Optional[Callable[[str], bytes]] = None,
    state_path: Path = _STATE_PATH,
    concurrency: int = DEFAULT_CONCURRENCY,
    reprocess: bool = False,
) -> Dict[str, Any]:
    fetcher = fetcher or fetch_bytes
    out_dir.mkdir(parents=True, exist_ok=True)

    c8_map = c8_flags()
    roots = list_matter_roots(matter_id)
    state = read_state(state_path)
    processed = set(state.get("processed_item_keys", []))
    if reprocess:
        skip_view = set()
    else:
        skip_view = processed
    capability = f"ocr={'on' if OCR_FALLBACK_ENABLED else 'off'}"
    zero_yield_raw = state.get("zero_yield_items", {})
    zero_yield: Dict[str, str] = (
        dict(zero_yield_raw) if isinstance(zero_yield_raw, dict) else {}
    )
    zero_yield_skippable = {k for k, v in zero_yield.items() if v == capability}
    partial_raw = state.get("partial_items", {})
    partial: Dict[str, int] = dict(partial_raw) if isinstance(partial_raw, dict) else {}
    partial_new = 0
    partial_gave_up = 0
    processed_at_start = set(processed)
    zero_yield_at_start = dict(zero_yield)
    partial_at_start = dict(partial)

    batch_path = out_dir / f"batch-{_utc_now_z().replace(':', '').replace('-', '')}.jsonl"
    written = 0
    skipped = 0
    errors = 0
    error_samples: List[str] = []
    zero_yield_new = 0
    zero_yield_skipped = 0
    zero_yield_samples: List[str] = []

    tasks: List[Dict[str, Any]] = []
    for root in roots:
        if limit and len(tasks) >= limit:
            break
        for item in list_extractable_files(root["folder_path"], root["drive_id"]):
            if limit and len(tasks) >= limit:
                break
            key = item_key(item)
            if key in skip_view:
                skipped += 1
                continue
            if key in zero_yield_skippable:
                zero_yield_skipped += 1
                continue
            tasks.append({"root": root, "item": item, "key": key})

    with batch_path.open("w", encoding="utf-8") as fh:
        if tasks:
            with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
                future_map = {
                    pool.submit(
                        _fetch_and_build,
                        t["item"],
                        t["root"]["matter_id"],
                        c8_map.get(t["root"]["matter_id"], True),
                        fetcher,
                    ): t
                    for t in tasks
                }
                for future in as_completed(future_map):
                    task = future_map[future]
                    try:
                        records = future.result()
                    except Exception as exc:
                        errors += 1
                        if len(error_samples) < 5:
                            error_samples.append(f"{task['item'].get('path', '?')}: {exc!r}")
                        continue
                    transient = int(task["item"].get("_transient_page_failures", 0))
                    attempts = int(partial.get(task["key"], 0)) + 1
                    retry_later = transient > 0 and attempts < MAX_TRANSIENT_ATTEMPTS
                    if not records and retry_later:
                        partial[task["key"]] = attempts
                        partial_new += 1
                        continue
                    if not records:
                        zero_yield_new += 1
                        zero_yield[task["key"]] = capability
                        if partial.pop(task["key"], None) is not None:
                            partial_gave_up += 1
                        if len(zero_yield_samples) < 5:
                            zero_yield_samples.append(str(task["item"].get("path", "?")))
                        continue
                    for rec in records:
                        fh.write(json.dumps(rec) + "\n")
                    written += 1
                    zero_yield.pop(task["key"], None)
                    if retry_later:
                        partial[task["key"]] = attempts
                        partial_new += 1
                        continue
                    processed.add(task["key"])
                    if partial.pop(task["key"], None) is not None and transient > 0:
                        partial_gave_up += 1

    if written == 0 and batch_path.exists():
        batch_path.unlink()

    commit_state_changes(
        state_path,
        processed_added=processed - processed_at_start,
        zero_yield_set={k: v for k, v in zero_yield.items() if zero_yield_at_start.get(k) != v},
        zero_yield_removed=set(zero_yield_at_start) - set(zero_yield),
        partial_set={k: v for k, v in partial.items() if partial_at_start.get(k) != v},
        partial_removed=set(partial_at_start) - set(partial),
    )

    summary = {
        "batch": str(batch_path) if written else None,
        "docs_written": written,
        "docs_skipped": skipped,
        "errors": errors,
        "error_samples": error_samples,
        "zero_yield_new": zero_yield_new,
        "zero_yield_skipped": zero_yield_skipped,
        "zero_yield_total": len(zero_yield),
        "zero_yield_samples": zero_yield_samples,
        "extraction_capability": capability,
        "partial_new": partial_new,
        "partial_gave_up": partial_gave_up,
        "partial_total": len(partial),
    }
    _record_event(
        "matter_content_extractor_extract",
        {
            k: v
            for k, v in summary.items()
            if k not in ("batch", "error_samples", "zero_yield_samples")
        },
    )
    return summary


def requeue_transient_failures(
    *,
    log_path: Optional[Path] = None,
    state_path: Path = _STATE_PATH,
    db_path=None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    "Put files whose logged OCR failures were transient (timeouts, rasteriser"
    log_path = log_path or failures_path()
    state = read_state(state_path)
    cursor = str(state.get("requeue_cursor_utc") or "")
    newest = cursor
    wanted: set = set()
    rows_seen = 0
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        stamp = str(row.get("logged_utc") or "")
        if not stamp or stamp <= cursor:
            continue
        rows_seen += 1
        newest = max(newest, stamp)
        if row.get("path") and is_transient_ocr_failure(row.get("reason", "")):
            wanted.add(str(row["path"]))

    keys: set = set()
    paths = sorted(wanted)
    with ops_db.connect(db_path) as conn:
        for i in range(0, len(paths), 500):
            chunk = paths[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for drive_id, item_id, modified_utc in conn.execute(
                "SELECT drive_id, item_id, modified_utc FROM onedrive_items "
                f"WHERE item_type = 'file' AND deleted_at_utc IS NULL AND path IN ({marks})",
                chunk,
            ):
                keys.add(item_key({"drive_id": drive_id, "item_id": item_id, "modified_utc": modified_utc}))

    already = keys & set(state.get("partial_items", {}) or {})
    to_queue = keys - already
    if not dry_run:
        commit_state_changes(
            state_path,
            processed_added=set(),
            processed_removed=to_queue,
            zero_yield_set={},
            zero_yield_removed=to_queue,
            partial_set={k: 0 for k in to_queue},
            partial_removed=set(),
            extra={"requeue_cursor_utc": newest},
        )
    return {
        "log_rows_considered": rows_seen,
        "files_with_transient_failures": len(wanted),
        "files_resolved_in_index": len(keys),
        "already_queued": len(already),
        "newly_queued": len(to_queue),
        "dry_run": dry_run,
    }



def run_status(*, out_dir: Path = BATCH_DIR, state_path: Path = _STATE_PATH) -> Dict[str, Any]:
    batches = sorted(out_dir.glob("batch-*.jsonl")) if out_dir.exists() else []
    return {
        "batch_dir": str(out_dir),
        "batch_count": len(batches),
        "latest_batch": str(batches[-1]) if batches else None,
        "state": read_state(state_path),
    }


def _record_event(event_name: str, metrics: Dict[str, Any]) -> None:
    "PII-safe runtime telemetry: counts only, never matter ids/paths/text."
    try:
        sys.path.insert(0, str(_TOOLS_DIR))
        from telemetry_sqlite import record_runtime_event

        record_runtime_event(
            {
                "timestamp": _utc_now_z(),
                "event_name": event_name,
                "runtime_label": "matter-content-extractor",
                "command": f"python3 tools/rag/matter_content_extractor.py {event_name.split('_')[-1]}",
                "files_read": ["onedrive-live-matter-docs"] if "extract" in event_name else [],
                "files_written": ["matter-content-batch"] if "extract" in event_name else [],
                "sections_skipped": [],
                "metrics": metrics,
            }
        )
    except Exception:
        pass



def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_extract = sub.add_parser("extract-batch", help="extract + chunk Word/PDF docs into a JSONL batch")
    p_extract.add_argument("--matter-id", dest="matter_id", default=None)
    p_extract.add_argument("--limit", type=int, default=None, help="cap on documents processed this run")
    p_extract.add_argument(
        "--concurrency", type=int, default=DEFAULT_CONCURRENCY,
        help=f"parallel Graph fetches (default {DEFAULT_CONCURRENCY}); this step is "
        "round-trip-latency-bound, not CPU-bound, so concurrency is the effective lever",
    )
    p_extract.add_argument(
        "--reprocess", action="store_true",
        help="re-extract items already recorded as processed (the #147 heal: "
        "upserts text onto existing text-less points via the deterministic ids)",
    )

    p_requeue = sub.add_parser(
        "requeue-failed",
        help="put files whose logged OCR failures were transient back into the retry set",
    )
    p_requeue.add_argument("--dry-run", action="store_true", help="count only, change nothing")

    sub.add_parser("status", help="batch count and last-run state")

    args = ap.parse_args(argv)

    if args.cmd == "extract-batch":
        summary = run_extract_batch(matter_id=args.matter_id, limit=args.limit,
                                    concurrency=args.concurrency, reprocess=args.reprocess)
        print(json.dumps(summary, indent=2))
        return 0
    if args.cmd == "requeue-failed":
        print(json.dumps(requeue_transient_failures(dry_run=args.dry_run), indent=2))
        return 0
    if args.cmd == "status":
        print(json.dumps(run_status(), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
