from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Iterable

from documents import virtual_scanner as vp

log = logging.getLogger(__name__)

PREVIEW_WIDTH = 900
JPEG_OPTIONS = "quality=65,optimize=y,progressive=y"
RENDER_TIMEOUT_SECONDS = 30
MEDIA_TYPE = "image/jpeg"

_warm_lock = threading.Lock()
_warming: dict[str, threading.Thread] = {}


def cache_dir() -> Path:
    configured = os.environ.get("SCANNER_PREVIEW_DIR", "").strip()
    return Path(configured) if configured else Path.home() / ".cache" / "caseforge-automation" / "virtual-scanner-previews"


def cache_path(doc: dict[str, Any]) -> Path:
    basis = str(doc.get("content_hash") or "") or f"id:{doc.get('document_id') or ''}"
    return cache_dir() / f"{hashlib.sha256(basis.encode('utf-8')).hexdigest()[:40]}.jpg"


def render_first_page(data: bytes) -> bytes:
    with tempfile.TemporaryDirectory(prefix="vscan-preview-") as tmp:
        source = Path(tmp) / "stock.pdf"
        source.write_bytes(data)
        prefix = Path(tmp) / "page"
        command = [
            "pdftoppm", "-jpeg", "-jpegopt", JPEG_OPTIONS, "-f", "1", "-l", "1", "-singlefile",
            "-scale-to-x", str(PREVIEW_WIDTH), "-scale-to-y", "-1", str(source), str(prefix),
        ]
        result = subprocess.run(command, capture_output=True, timeout=RENDER_TIMEOUT_SECONDS, check=False)
        out = prefix.with_suffix(".jpg")
        if result.returncode != 0 or not out.exists():
            raise RuntimeError(f"pdftoppm failed ({result.returncode})")
        return out.read_bytes()


def _store(path: Path, image: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(image)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _rendered(doc: dict[str, Any]) -> bytes:
    path = cache_path(doc)
    if path.is_file():
        return path.read_bytes()
    image = render_first_page(vp.download_stock(doc["file_name"]))
    _store(path, image)
    return image


def find_document(document_id: str) -> dict[str, Any]:
    ident = str(document_id or "").strip()
    if ident.startswith(vp.TITLE_PREFIX):
        raise vp.VirtualScanError("There is no stock copy of this document yet, so there is nothing to scan or view.")
    for doc in vp.catalogue()["documents"]:
        if doc["document_id"] == ident and doc["has_file"]:
            return doc
    return vp.stock_document(ident)


def preview(document_id: str) -> tuple[str, bytes]:
    doc = find_document(document_id)
    return doc["file_name"], _rendered(doc)


def missing(documents: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [d for d in documents if d.get("has_file") and d.get("file_name") and not cache_path(d).is_file()]


def _warm(documents: list[dict[str, Any]]) -> None:
    for doc in documents:
        try:
            _rendered(doc)
        except Exception as exc:
            log.warning("virtual scanner preview not rendered: %s", type(exc).__name__)


def warm_async(documents: Iterable[dict[str, Any]]) -> threading.Thread | None:
    try:
        todo = missing(documents)
    except Exception:
        return None
    if not todo:
        return None
    with _warm_lock:
        running = _warming.get("thread")
        if running is not None and running.is_alive():
            return None
        thread = threading.Thread(target=_warm, args=(todo,), name="vscan-preview-warm", daemon=True)
        _warming["thread"] = thread
        thread.start()
    return thread
