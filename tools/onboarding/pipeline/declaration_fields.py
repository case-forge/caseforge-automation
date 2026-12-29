"Where a client signs and dates a printed form: the Documenso fields for its signing lines."
from __future__ import annotations

import io
import re
import sys
from dataclasses import dataclass
from typing import Any

SIGN_RE = re.compile(
    r"(?<![a-z])(?:(?:client|applicant)(?:'s|’s)?\s+)?(?:signature|signed)"
    r"(?:\s+(?:of|by)\s+(?:the\s+)?(?:client|applicant))?\s*:",
    re.I,
)
DATE_RE = re.compile(r"(?<![a-z])date(?:d|\s+signed|\s+of\s+signature)?\s*:", re.I)
HEADING_RE = re.compile(r"client\s*declaration", re.I)
SIGN_GLUED_RE = re.compile(SIGN_RE.pattern.replace(r"\s+", r"\s*"), re.I)
DATE_GLUED_RE = re.compile(DATE_RE.pattern.replace(r"\s+", r"\s*"), re.I)

CHAR_WIDTH = 0.55
GAP = 6.0
SIGNATURE_WIDTH = 180.0
DATE_WIDTH = 120.0
MIN_WIDTH = 60.0
FIELD_HEIGHT = 22.0
MIN_HEIGHT = 12.0
RIGHT_MARGIN = 36.0
LINE_TOLERANCE = 3.0
MAX_PAIRS = 4
PAIR_REACH = 160.0
SPLIT_FOOT = 160.0
SPLIT_HEAD = 200.0


class PlacementError(ValueError):
    "The signing lines could not be found for certain; ``str(exc)`` says why."


@dataclass
class Chunk:
    page: int
    x: float
    y: float
    size: float
    text: str
    glued: bool = False


@dataclass
class Anchor:
    kind: str
    page: int
    x_end: float
    y: float
    size: float
    label: str
    room_to: float
    page_width: float
    page_height: float


def _chunks(page: Any, number: int) -> tuple[list[Chunk], float, float]:
    "Every piece of text on one page with where it starts, and the page's width and height."
    box = page.cropbox
    left, bottom = float(box.left), float(box.bottom)
    width, height = float(box.width), float(box.height)
    found: list[Chunk] = []

    def visit(text: str, cm: Any, tm: Any, _font: Any, font_size: Any) -> None:
        if not str(text or "").strip():
            return
        x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        scale = abs(float(tm[3] or 1.0)) * abs(float(cm[3] or 1.0))
        size = float(font_size or 0.0) * (scale or 1.0)
        if not 4.0 <= size <= 40.0:
            size = 11.0
        first = str(text).strip("\n").split("\n")[0]
        if first.strip():
            found.append(Chunk(number, float(x) - left, float(y) - bottom, size, first))

    page.extract_text(visitor_text=visit)
    return found, width, height


def _lines(chunks: list[Chunk]) -> list[list[Chunk]]:
    "The chunks as lines, top of the page first, each line left to right."
    lines: list[list[Chunk]] = []
    for chunk in sorted(chunks, key=lambda c: (-c.y, c.x)):
        if lines and abs(lines[-1][0].y - chunk.y) <= LINE_TOLERANCE:
            lines[-1].append(chunk)
        else:
            lines.append([chunk])
    return [_glue(sorted(line, key=lambda c: c.x)) for line in lines]


def _glue(line: list[Chunk]) -> list[Chunk]:
    "A line that arrived letter by letter, joined back into runs. A new run starts where the next"
    if len(line) < 4 or sum(len(c.text.strip()) for c in line) > 2 * len(line):
        return line
    runs: list[Chunk] = []
    last_x = 0.0
    for chunk in line:
        if runs and chunk.x - last_x <= 2.0 * chunk.size:
            runs[-1].text += chunk.text.strip()
        else:
            runs.append(Chunk(chunk.page, chunk.x, chunk.y, chunk.size, chunk.text.strip(), True))
        last_x = chunk.x
    return runs


def _filler(text: str) -> bool:
    "True for what a blank line is drawn with: underscores, dots, dashes, spaces."
    return not re.sub(r"[\s_.\-–—…]+", "", text)


def _line_anchors(line: list[Chunk], width: float, height: float) -> list[Anchor]:
    "The signing and date labels on one line, left to right, each with the room to its right."
    hits: list[tuple[float, float, Chunk, str, str, str]] = []
    for chunk in line:
        per_char = chunk.size * CHAR_WIDTH
        sign_re, date_re = (SIGN_GLUED_RE, DATE_GLUED_RE) if chunk.glued else (SIGN_RE, DATE_RE)
        for kind, pattern in (("sign", sign_re), ("date", date_re)):
            for m in pattern.finditer(chunk.text):
                if kind == "sign" and any(d.start() <= m.start() and d.end() >= m.end() for d in date_re.finditer(chunk.text)):
                    continue
                hits.append((chunk.x + m.start() * per_char, chunk.x + m.end() * per_char, chunk, kind, m.group(0).strip(), chunk.text[m.end():]))
    hits.sort(key=lambda h: h[0])
    anchors: list[Anchor] = []
    for i, (_start, x_end, chunk, kind, label, rest) in enumerate(hits):
        later_labels = [h[0] for h in hits[i + 1 :]]
        room_to = min([width - RIGHT_MARGIN, *[x - GAP for x in later_labels]])
        next_x = later_labels[0] if later_labels else float("inf")
        own_tail = rest if not any(h[2] is chunk for h in hits[i + 1 :]) else rest[: max(0, int((next_x - x_end) / (chunk.size * CHAR_WIDTH)))]
        following = [c.text for c in line if c.x > chunk.x and c.x < next_x and c is not chunk]
        filled = not _filler(own_tail) or any(not _filler(t) for t in following)
        anchors.append(Anchor(kind if not filled else f"{kind}-filled", chunk.page, x_end, chunk.y, chunk.size, label, room_to, width, height))
    return anchors


def _box(anchor: Anchor, kind: str, height: float) -> dict[str, Any]:
    wanted = SIGNATURE_WIDTH if kind == "SIGNATURE" else DATE_WIDTH
    x = anchor.x_end + GAP
    width = min(wanted, anchor.room_to - x)
    if width < MIN_WIDTH:
        raise PlacementError(f"there is no room to the right of \"{anchor.label}\" on page {anchor.page}")
    foot = anchor.y - 0.25 * anchor.size
    top = min(anchor.page_height, foot + height)
    return {
        "type": kind,
        "pageNumber": anchor.page,
        "pageX": round(x / anchor.page_width * 100, 3),
        "pageY": round((anchor.page_height - top) / anchor.page_height * 100, 3),
        "pageWidth": round(width / anchor.page_width * 100, 3),
        "pageHeight": round((top - foot) / anchor.page_height * 100, 3),
        "label": anchor.label,
    }


def _date_for(sign: Anchor, index: int, ordered: list[Anchor], used: set[int]) -> int | None:
    "The date label that belongs to one signing label: the first unused one after it and before"
    for j in range(index + 1, len(ordered)):
        other = ordered[j]
        if other.kind.startswith("sign"):
            return None
        if other.kind != "date" or j in used:
            continue
        if other.page == sign.page and 0 <= sign.y - other.y <= PAIR_REACH:
            return j
        if other.page == sign.page + 1 and sign.y <= SPLIT_FOOT and other.page_height - other.y <= SPLIT_HEAD:
            return j
        return None
    return None


def read_anchors(pdf_bytes: bytes) -> dict[str, Any]:
    "``{\"pages\", \"has_text\", \"heading_pages\", \"anchors\"}``: every label found, in reading order."
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        pages = list(reader.pages)
    except Exception as exc:
        raise PlacementError(f"the PDF could not be read ({type(exc).__name__})") from exc
    anchors: list[Anchor] = []
    heading_pages: list[int] = []
    has_text = False
    for number, page in enumerate(pages, start=1):
        try:
            chunks, width, height = _chunks(page, number)
        except Exception as exc:
            raise PlacementError(f"page {number} could not be read ({type(exc).__name__})") from exc
        if not chunks:
            continue
        has_text = True
        rotated = int(page.get("/Rotate") or 0) % 360 != 0
        page_anchors: list[Anchor] = []
        for line in _lines(chunks):
            if HEADING_RE.search(" ".join(c.text for c in line)):
                heading_pages.append(number)
            page_anchors += _line_anchors(line, width, height)
        if page_anchors and rotated:
            raise PlacementError(f"page {number} is rotated")
        anchors += page_anchors
    return {"pages": len(pages), "has_text": has_text, "heading_pages": heading_pages, "anchors": anchors}


def find_fields(pdf_bytes: bytes) -> list[dict[str, Any]]:
    "One SIGNATURE and one DATE box per signing line, in reading order. Raises ``PlacementError``."
    read = read_anchors(pdf_bytes)
    if not read["pages"]:
        raise PlacementError("the PDF has no pages")
    if not read["has_text"]:
        raise PlacementError("the PDF has no text to read (it looks like a scan)")
    ordered: list[Anchor] = read["anchors"]
    signs = [i for i, a in enumerate(ordered) if a.kind.startswith("sign")]
    if not signs:
        raise PlacementError("no signing line was found")
    if len(signs) > MAX_PAIRS:
        raise PlacementError(f"{len(signs)} signing lines were found, more than a declaration has")
    used: set[int] = set()
    fields: list[dict[str, Any]] = []
    for i in signs:
        sign = ordered[i]
        if sign.kind != "sign":
            raise PlacementError(f"the line \"{sign.label}\" on page {sign.page} is already filled in")
        j = _date_for(sign, i, ordered, used)
        if j is None:
            raise PlacementError(f"no date line goes with \"{sign.label}\" on page {sign.page}")
        used.add(j)
        date = ordered[j]
        stacked = date.page == sign.page and sign.y - date.y > LINE_TOLERANCE
        height = FIELD_HEIGHT if not stacked else min(FIELD_HEIGHT, sign.y - date.y - 2.0)
        if height < MIN_HEIGHT:
            raise PlacementError(f"the lines \"{sign.label}\" and \"{date.label}\" on page {sign.page} are too close together")
        fields += [_box(sign, "SIGNATURE", height), _box(date, "DATE", height)]
    return fields


def describe(fields: list[dict[str, Any]]) -> list[str]:
    "One plain line per field, for a person checking the placement."
    return [
        f"{f['type'].lower()} field on page {f['pageNumber']}, right of \"{f.get('label', '')}\": "
        f"{f['pageX']:.1f}% from the left, {f['pageY']:.1f}% from the top, "
        f"{f['pageWidth']:.1f}% wide, {f['pageHeight']:.1f}% high"
        for f in fields
    ]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print(__doc__.strip().splitlines()[-1].strip())
        return 2
    with open(args[0], "rb") as handle:
        data = handle.read()
    try:
        fields = find_fields(data)
    except PlacementError as exc:
        print(f"Not placed: {exc}.")
        return 1
    print("\n".join(describe(fields)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
