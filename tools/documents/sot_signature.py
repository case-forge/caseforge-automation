#!/usr/bin/env python3

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

CONFIG_PATH = REPO_ROOT / "runtime-data" / "sot-signature.json"
SIGNATURE_FILE_ENV = "CASEFORGE_SOT_SIGNATURE_FILE"
SIGNATURE_CACHE_ENV = "CASEFORGE_SOT_SIGNATURE_CACHE"
SIGNATURE_FETCH_ENV = "CASEFORGE_SOT_SIGNATURE_FETCH"

FORMS = ("c100", "c1a", "fl401", "c2", "c8", "fp2")
MARGIN = 4.0
BOX_MIN_WIDTH, BOX_MAX_WIDTH = 100.0, 420.0
BOX_MIN_HEIGHT, BOX_MAX_HEIGHT = 15.0, 90.0
BELOW_GAP, RIGHT_GAP = 20.0, 60.0
LABELS = ("Signature", "Signed")

FALLBACK_BOXES: dict[str, dict[int, tuple[int, tuple[float, float, float, float]]]] = {
    "fl401": {22: (20, (58.7, 524.4, 313.9, 569.7))},
    "c100": {51: (46, (56.7, 576.9, 311.8, 622.2))},
    "c1a": {14: (6, (56.9, 539.5, 311.6, 584.4))},
    "c2": {10: (8, (71.8, 584.4, 326.9, 629.8))},
    "c8": {3: (2, (56.7, 493.6, 311.8, 538.9))},
    "fp2": {4: (2, (80.5, 294.0, 381.6, 315.6))},
}

_FILL_OPS = {"f", "F", "f*", "B", "B*", "b", "b*"}


@dataclass(frozen=True)
class Box:
    page: int
    rect: tuple[float, float, float, float]
    located_by: str




def _widget_rects(page: Any) -> list[tuple[float, float, float, float]]:
    rects = []
    for annot in page.obj.get("/Annots") or []:
        if annot.get("/Subtype") != "/Widget" or annot.get("/Rect") is None:
            continue
        x0, y0, x1, y1 = (float(v) for v in annot.Rect)
        rects.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
    return rects


def _box_sized(rect: tuple[float, float, float, float]) -> bool:
    width, height = rect[2] - rect[0], rect[3] - rect[1]
    return BOX_MIN_WIDTH <= width <= BOX_MAX_WIDTH and BOX_MIN_HEIGHT <= height <= BOX_MAX_HEIGHT


def _box_for_label(label: dict, boxes: list[tuple[float, float, float, float]], top_of_page: float):
    best = None
    for rect in boxes:
        top, bottom = top_of_page - rect[3], top_of_page - rect[1]
        below = -2 <= top - label["bottom"] <= BELOW_GAP and rect[0] < label["x1"] and rect[2] > label["x0"]
        right = -2 <= rect[0] - label["x1"] <= RIGHT_GAP and top < label["bottom"] and bottom > label["top"]
        if not (below or right):
            continue
        gap = (top - label["bottom"]) if below else (rect[0] - label["x1"])
        if best is None or gap < best[0]:
            best = (gap, rect)
    return best[1] if best else None


def find_box(data: bytes, form: str | None = None) -> Box | None:
    import pdfplumber
    import pikepdf

    with pikepdf.open(io.BytesIO(data)) as pdf, pdfplumber.open(io.BytesIO(data)) as plumb:
        for index, (page, ppage) in enumerate(zip(pdf.pages, plumb.pages)):
            text = (ppage.extract_text() or "").lower()
            if "statement of truth" not in text:
                continue
            labels = sorted(
                (w for w in ppage.extract_words() if w["text"].strip(":.*") in LABELS),
                key=lambda w: (w["top"], w["x0"]),
            )
            if not labels:
                continue
            mx0, _my0, _mx1, my1 = (float(v) for v in page.mediabox)
            drawn = [(mx0 + r["x0"], my1 - r["bottom"], mx0 + r["x1"], my1 - r["top"]) for r in ppage.rects]
            boxes = [r for r in drawn + _widget_rects(page) if _box_sized(r)]
            for label in labels:
                rect = _box_for_label(label, boxes, my1)
                if rect is not None:
                    return Box(index, tuple(round(v, 1) for v in rect), "label")
        fallback = FALLBACK_BOXES.get(form or "", {}).get(len(pdf.pages))
    if fallback:
        return Box(fallback[0], fallback[1], "fallback")
    return None




def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _fetch(onedrive_path: str, cache: Path) -> None:
    import graph_files

    graph_files.bootstrap_runtime_env()
    cache.parent.mkdir(parents=True, exist_ok=True)
    part = cache.with_name(cache.name + ".part")
    graph_files.download(onedrive_path, part)
    part.replace(cache)


def signature_file(config: dict[str, Any] | None = None) -> tuple[Path | None, str]:
    local = os.environ.get(SIGNATURE_FILE_ENV, "").strip()
    if local:
        path = Path(local).expanduser()
        return (path, "") if path.is_file() else (None, f"{SIGNATURE_FILE_ENV} names no file")
    try:
        config = config or load_config()
    except (OSError, ValueError) as exc:
        return None, f"the signature settings could not be read ({type(exc).__name__})"
    cache = Path(os.environ.get(SIGNATURE_CACHE_ENV, "").strip() or config["cache_file"]).expanduser()
    fresh = cache.is_file() and time.time() - cache.stat().st_mtime < float(config.get("refresh_hours", 24)) * 3600
    if fresh:
        return cache, ""
    if os.environ.get(SIGNATURE_FETCH_ENV, "").strip() == "0":
        return (cache, "") if cache.is_file() else (None, "the signature file is not on this box and fetching it is off")
    try:
        _fetch(config["onedrive_path"], cache)
    except Exception as exc:
        if cache.is_file():
            return cache, ""
        return None, f"the signature file could not be fetched from OneDrive ({type(exc).__name__})"
    return cache, ""


def opaque_reason(signature_pdf: Any) -> str:
    import pikepdf

    page = signature_pdf.pages[0]
    last_was_rect = False
    for operands, operator in pikepdf.parse_content_stream(page):
        op = str(operator)
        if op in _FILL_OPS and last_was_rect:
            return "the signature file draws a filled rectangle (an opaque background)"
        if op == "re":
            last_was_rect = True
        elif op not in ("re", "m", "l", "c", "v", "y", "h"):
            last_was_rect = False
    xobjects = (page.obj.get("/Resources") or {}).get("/XObject") or {}
    for xobject in xobjects.values():
        if xobject.get("/Subtype") == "/Image" and xobject.get("/SMask") is None and xobject.get("/Mask") is None:
            return "the signature file is an image with no transparency (it would cover the box)"
    return ""




def _overlap(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(w, 0) * max(h, 0)


def _drop_widgets_on_box(pdf: Any, page: Any, rect: tuple[float, float, float, float]) -> bool:
    import pikepdf

    annots = page.obj.get("/Annots")
    if annots is None:
        return False
    area = (rect[2] - rect[0]) * (rect[3] - rect[1])
    gone, border = [], False
    for annot in annots:
        if annot.get("/Subtype") != "/Widget" or annot.get("/Rect") is None:
            continue
        r = [float(v) for v in annot.Rect]
        r = (min(r[0], r[2]), min(r[1], r[3]), max(r[0], r[2]), max(r[1], r[3]))
        if _overlap(r, rect) >= 0.5 * area:
            gone.append(annot)
            border = border or bool(len((annot.get("/MK") or {}).get("/BC") or []))
    if not gone:
        return False
    gone_ids = {g.objgen for g in gone}
    page.obj.Annots = pikepdf.Array([a for a in annots if a.objgen not in gone_ids])
    acro = pdf.Root.get("/AcroForm")
    for widget in gone:
        parent = widget.get("/Parent")
        if parent is not None and len(parent.get("/Kids") or []) > 1:
            parent.Kids = pikepdf.Array([k for k in parent.Kids if k.objgen != widget.objgen])
            continue
        field = parent if parent is not None else widget
        if acro is not None and acro.get("/Fields") is not None:
            acro.Fields = pikepdf.Array([f for f in acro.Fields if f.objgen != field.objgen])
    return border


def placement(box: tuple[float, float, float, float], sig_width: float, sig_height: float) -> tuple[float, float, float, float]:
    room_w, room_h = box[2] - box[0] - 2 * MARGIN, box[3] - box[1] - 2 * MARGIN
    scale = min(room_w / sig_width, room_h / sig_height)
    width, height = sig_width * scale, sig_height * scale
    x0 = box[0] + MARGIN
    y0 = box[1] + (box[3] - box[1] - height) / 2
    return (x0, y0, x0 + width, y0 + height)


def stamp(data: bytes, signature: Path, form: str | None = None) -> tuple[bytes | None, dict[str, Any]]:
    import pikepdf

    report: dict[str, Any] = {"signed": False, "reason": "", "form": form or ""}
    box = find_box(data, form)
    if box is None:
        report["reason"] = "no statement-of-truth Signature box was found on the form"
        return None, report
    report.update(page=box.page + 1, box=list(box.rect), located_by=box.located_by)
    try:
        sig_pdf = pikepdf.open(signature)
    except Exception as exc:
        report["reason"] = f"the signature file could not be read ({type(exc).__name__})"
        return None, report
    with sig_pdf, pikepdf.open(io.BytesIO(data)) as pdf:
        if len(sig_pdf.pages) != 1:
            report["reason"] = "the signature file is not a single page"
            return None, report
        why = opaque_reason(sig_pdf)
        if why:
            report["reason"] = why
            return None, report
        sx0, sy0, sx1, sy1 = (float(v) for v in sig_pdf.pages[0].trimbox)
        if sx1 - sx0 <= 0 or sy1 - sy0 <= 0:
            report["reason"] = "the signature file has an empty page"
            return None, report
        page = pdf.pages[box.page]
        if _drop_widgets_on_box(pdf, page, box.rect):
            x0, y0, x1, y1 = box.rect
            page.contents_add(f"q 0.75 w 0 0 0 RG {x0:.2f} {y0:.2f} {x1 - x0:.2f} {y1 - y0:.2f} re S Q\n".encode(), prepend=False)
        place = placement(box.rect, sx1 - sx0, sy1 - sy0)
        formx = pdf.copy_foreign(sig_pdf.pages[0].as_form_xobject())
        page.add_overlay(formx, pikepdf.Rectangle(*place))
        report["placed"] = [round(v, 1) for v in place]
        out = io.BytesIO()
        pdf.save(out)
    report["signed"] = True
    return out.getvalue(), report


def sign_file(path: Path, form: str, *, output: Path | None = None, signature: Path | None = None) -> dict[str, Any]:
    if signature is not None:
        signature, reason = (signature, "") if Path(signature).is_file() else (None, "the signature file given does not exist")
    else:
        signature, reason = signature_file()
    if signature is None:
        return {"signed": False, "reason": reason, "form": form}
    try:
        signed, report = stamp(Path(path).read_bytes(), signature, form)
    except Exception as exc:
        return {"signed": False, "reason": f"the signature could not be drawn ({type(exc).__name__})", "form": form}
    if signed is not None:
        target = Path(output or path)
        part = target.with_name(target.name + ".part")
        part.write_bytes(signed)
        part.replace(target)
    return report


def unsigned_note(report: dict[str, Any] | None) -> str:
    if not report or report.get("signed") or not report.get("reason"):
        return ""
    return f"Not signed: {report['reason']}."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Draw the firm's signature into a form's statement-of-truth box.")
    parser.add_argument("--form", required=True, choices=FORMS)
    parser.add_argument("--signature", type=Path, help="Signature PDF to use instead of the OneDrive copy")
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = sign_file(args.input, args.form, output=args.output, signature=args.signature)
    print(json.dumps(report, indent=2))
    return 0 if report.get("signed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
