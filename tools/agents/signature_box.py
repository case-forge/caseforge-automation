from __future__ import annotations

from typing import Any, Iterable

HEIGHT_PT = 42.0
GAP_PT = 2.0


def enlarged(box: dict[str, float], *, page_width: float, page_height: float, chars: Iterable[dict[str, Any]]) -> dict[str, float]:
    left = box["pageX"] / 100 * float(page_width)
    width = box["pageWidth"] / 100 * float(page_width) / 2
    top = box["pageY"] / 100 * float(page_height)
    bottom = top + box["pageHeight"] / 100 * float(page_height)
    above = max(
        (c["bottom"] for c in chars if c["text"].strip() and c["bottom"] <= top + 1.5 and c["x1"] > left and c["x0"] < left + width),
        default=0.0,
    )
    new_top = min(top, max(bottom - HEIGHT_PT, above + GAP_PT, 0.0))
    return {
        **box,
        "pageY": new_top / float(page_height) * 100,
        "pageWidth": width / float(page_width) * 100,
        "pageHeight": (bottom - new_top) / float(page_height) * 100,
    }
