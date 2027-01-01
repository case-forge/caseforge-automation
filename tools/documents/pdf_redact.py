#!/usr/bin/env python3
"Truly redact a PDF on this machine: nothing is uploaded anywhere."
from __future__ import annotations

import argparse
import html
import logging
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("pdf_redact")

Box = tuple[float, float, float, float]


class RedactionError(RuntimeError):
    pass


@dataclass
class Word:
    text: str
    box: Box


@dataclass
class Page:
    width: float
    height: float
    words: list[Word] = field(default_factory=list)
    picture: float = 0.0


PICTURE_SHARE = 0.1

_PAGE_RE = re.compile(r'<page width="([\d.]+)" height="([\d.]+)">')
_WORD_RE = re.compile(
    r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>', re.S
)


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, capture_output=True, timeout=300)


def read_pages(pdf: Path) -> list[Page]:
    "Page sizes and word boxes from ``pdftotext -bbox``."
    out = _run(["pdftotext", "-bbox", str(pdf), "-"]).stdout.decode("utf-8", "replace")
    pages: list[Page] = []
    for chunk in out.split("<page ")[1:]:
        head = _PAGE_RE.search("<page " + chunk)
        if not head:
            raise RedactionError("could not read a page size")
        page = Page(float(head.group(1)), float(head.group(2)))
        for m in _WORD_RE.finditer(chunk):
            page.words.append(
                Word(html.unescape(m.group(5)), (float(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4))))
            )
        pages.append(page)
    for n, area in image_areas(_run(["pdfimages", "-list", str(pdf)]).stdout.decode("utf-8", "replace")).items():
        if 1 <= n <= len(pages) and pages[n - 1].width and pages[n - 1].height:
            pages[n - 1].picture = min(1.0, area / (pages[n - 1].width * pages[n - 1].height))
    return pages


def image_areas(listing: str) -> dict[int, float]:
    "Square points covered by images on each page, from ``pdfimages -list`` (pixels and the resolution they are drawn at)."
    areas: dict[int, float] = {}
    for line in listing.splitlines():
        cols = line.split()
        if len(cols) < 12 or not cols[0].isdigit() or cols[2] not in ("image", "stencil"):
            continue
        x_ppi, y_ppi = float(cols[-4]), float(cols[-3])
        if x_ppi > 0 and y_ppi > 0:
            page = int(cols[0])
            areas[page] = areas.get(page, 0.0) + (float(cols[3]) / x_ppi * 72) * (float(cols[4]) / y_ppi * 72)
    return areas


def parse_pages(spec: str | None, count: int) -> set[int]:
    "``1-3,5`` to a set of 1-based page numbers; None means every page."
    if not spec:
        return set(range(1, count + 1))
    out: set[int] = set()
    for part in spec.split(","):
        a, _, b = part.strip().partition("-")
        lo, hi = int(a), int(b or a)
        if lo < 1 or hi < lo:
            raise ValueError(f"bad page range {part!r}")
        out.update(range(lo, min(hi, count) + 1))
    return out


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def find_term_boxes(page: Page, term: str) -> list[Box]:
    "Boxes of every word the term touches on the page (spaces and case ignored)."
    needle = _squash(term)
    if not needle:
        return []
    joined, owner = "", []
    for i, w in enumerate(page.words):
        s = _squash(w.text)
        joined += s
        owner += [i] * len(s)
    boxes: list[Box] = []
    start = 0
    while (at := joined.find(needle, start)) != -1:
        for i in sorted(set(owner[at : at + len(needle)])):
            boxes.append(page.words[i].box)
        start = at + 1
    return boxes


def parse_region(spec: str) -> tuple[str, Box]:
    page, _, coords = spec.partition(":")
    nums = [float(x) for x in coords.split(",")]
    if len(nums) != 4 or nums[2] <= nums[0] or nums[3] <= nums[1]:
        raise ValueError(f"bad region {spec!r}: want PAGE:x0,y0,x1,y1 with x1>x0 and y1>y0")
    if page != "*" and not page.isdigit():
        raise ValueError(f"bad region page {page!r}")
    return page, (nums[0], nums[1], nums[2], nums[3])


def c8_terms(matter: dict) -> list[str]:
    "Optional: the C8 protected details of a matter mapping, as search terms."
    try:
        from documents.c8_protection import protected_values
    except ImportError:
        from tools.documents.c8_protection import protected_values

    values = protected_values(matter)
    return sorted({v for group in values.values() for v in group if v})


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def plan(pages: list[Page], terms: list[str], regions: list[tuple[str, Box]], only: set[int]) -> tuple[dict[int, list[Box]], list[str]]:
    "Boxes per page (1-based) and the squashed strings that must be gone from the output."
    boxes: dict[int, list[Box]] = {}
    must_vanish: set[str] = set(_squash(t) for t in terms if _squash(t))
    for n, page in enumerate(pages, 1):
        if n not in only:
            continue
        found: list[Box] = []
        for t in terms:
            found += find_term_boxes(page, t)
        for rp, rb in regions:
            if rp == "*" or int(rp) == n:
                found.append(rb)
                for w in page.words:
                    if _overlaps(w.box, rb) and len(_squash(w.text)) >= 3:
                        must_vanish.add(_squash(w.text))
        if found:
            boxes[n] = found
    return boxes, sorted(must_vanish)


def verify(pdf: Path, must_vanish: list[str]) -> None:
    "Fail loudly if any redacted string is still extractable from ``pdf``."
    text = _squash(_run(["pdftotext", str(pdf), "-"]).stdout.decode("utf-8", "replace"))
    leaked = sum(1 for s in must_vanish if s in text)
    if leaked:
        raise RedactionError(f"verification failed: {leaked} redacted string(s) still in the text layer")


def _render(pdf: Path, workdir: Path, dpi: int) -> list[Path]:
    _run(["pdftoppm", "-r", str(dpi), "-png", str(pdf), str(workdir / "p")])
    return sorted(workdir.glob("p-*.png"))


def unlocated(pages: list[Page], terms: list[str], regions: list[tuple[str, Box]], only: set[int], optional_terms: list[str] = ()) -> tuple[int, list[int]]:
    "What cannot be confirmed covered: how many required ``terms`` are found on no page searched, and the pages"
    searched = [n for n in sorted(only) if 1 <= n <= len(pages)]
    missing = sum(1 for t in terms if _squash(t) and not any(find_term_boxes(pages[n - 1], t) for n in searched))
    blind: list[int] = []
    if any(_squash(t) for t in [*terms, *optional_terms]):
        for n in searched:
            covered = any(rp == "*" or int(rp) == n for rp, _ in regions)
            if not pages[n - 1].words and not covered:
                blind.append(n)
    return missing, blind


def unseen(pages: list[Page], regions: list[tuple[str, Box]], only: set[int], optional_terms: list[str]) -> tuple[int, list[int]]:
    "What a person must look at: how many C8 details are found on no page searched, and the pages searched whose"
    searched = [n for n in sorted(only) if 1 <= n <= len(pages)]
    wanted = [t for t in optional_terms if _squash(t)]
    not_found = sum(1 for t in wanted if not any(find_term_boxes(pages[n - 1], t) for n in searched))
    if not wanted:
        return 0, []
    return not_found, [n for n in searched if pages[n - 1].picture >= PICTURE_SHARE and not any(rp == "*" or int(rp) == n for rp, _ in regions)]


def redact(
    pdf: Path, terms: list[str], regions: list[tuple[str, Box]], pages_spec: str | None, out: Path | None, dpi: int = 200,
    *, optional_terms: list[str] = (),
) -> dict:
    "Plan always; write ``out`` only when given. Returns counts. ``optional_terms`` (C8 details) are redacted where"
    from PIL import Image, ImageDraw

    pages = read_pages(pdf)
    only = parse_pages(pages_spec, len(pages))
    missing, blind = unlocated(pages, list(terms), regions, only, list(optional_terms))
    if missing or blind:
        why = []
        if missing:
            why.append(f"{missing} term(s) found on no page searched")
        if blind:
            why.append(f"page(s) {', '.join(map(str, blind))} have no text layer (a scan?) and no --region")
        raise RedactionError("cannot confirm the redaction: " + "; ".join(why) + ". Give --region boxes for what the text layer cannot locate.")
    boxes, must_vanish = plan(pages, [*terms, *optional_terms], regions, only)
    not_found, by_eye = unseen(pages, regions, only, list(optional_terms))
    counts = {"pages": len(pages), "pages_with_boxes": len(boxes), "boxes": sum(len(v) for v in boxes.values()), "written": False,
              "c8_not_found": not_found, "check_by_eye": by_eye}
    if out is None:
        log.info("dry run: %s", counts)
        return counts
    if out.exists():
        raise FileExistsError(f"{out} exists; refusing to overwrite")
    with tempfile.TemporaryDirectory() as tmp:
        images = _render(pdf, Path(tmp), dpi)
        if len(images) != len(pages):
            raise RedactionError("page count changed while rendering")
        flat = []
        for n, (path, page) in enumerate(zip(images, pages), 1):
            im = Image.open(path).convert("RGB")
            sx, sy = im.width / page.width, im.height / page.height
            draw = ImageDraw.Draw(im)
            for x0, y0, x1, y1 in boxes.get(n, []):
                pad = 1.5
                draw.rectangle([(x0 - pad) * sx, (y0 - pad) * sy, (x1 + pad) * sx, (y1 + pad) * sy], fill=(0, 0, 0))
            flat.append(im)
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name(out.name + ".part")
        flat[0].save(part, format="PDF", save_all=True, append_images=flat[1:], resolution=float(dpi))
        try:
            verify(part, must_vanish)
        except RedactionError:
            part.unlink(missing_ok=True)
            raise
        part.rename(out)
    counts["written"] = True
    log.info("written: %s", counts)
    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdf", type=Path)
    ap.add_argument("--term", action="append", default=[])
    ap.add_argument("--region", action="append", default=[])
    ap.add_argument("--pages")
    ap.add_argument("--c8-json", type=Path, help="matter JSON whose C8 protected details are added as terms")
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--out", type=Path, help="write here; without it the run is a dry run")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    terms = list(a.term)
    optional: list[str] = []
    if a.c8_json:
        import json

        optional = c8_terms(json.loads(a.c8_json.read_text()))
    if not terms and not optional and not a.region:
        ap.error("give at least one --term, --region or --c8-json")
    try:
        counts = redact(a.pdf, terms, [parse_region(r) for r in a.region], a.pages, a.out, a.dpi, optional_terms=optional)
    except (RedactionError, FileExistsError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}" if not isinstance(exc, subprocess.CalledProcessError) else "FAILED: poppler error", file=sys.stderr)
        return 1
    print(counts)
    if counts["c8_not_found"]:
        print(f"WARNING: {counts['c8_not_found']} C8 detail(s) were not found in the text. They may not be in this document, or "
              "may be on a page where the text cannot be read. Check the pages by eye.", file=sys.stderr)
    if counts["check_by_eye"]:
        print(f"WARNING: page(s) {', '.join(map(str, counts['check_by_eye']))} hold pictures, and writing in a picture is not searched. "
              "Check these pages by eye and give a --region for any protected detail.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
