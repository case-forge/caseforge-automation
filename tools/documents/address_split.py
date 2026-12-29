from __future__ import annotations

import re

from documents.lint_opening_letter import _POSTCODE_RE

_COUNTRY_SUFFIX_RE = re.compile(r"\b(?:UK|U\.K\.|United Kingdom)\s*$", re.IGNORECASE)


def split_free_text_address(address: str) -> list[str]:
    address = address.strip()
    match = _POSTCODE_RE.search(address)
    if not match:
        return [address, "", "", ""]
    before = address[: match.start()].rstrip(" ,")
    after = address[match.end() :].strip(" ,")
    after = _COUNTRY_SUFFIX_RE.sub("", after).strip(" ,")
    postcode_line = match.group(0) + (f", {after}" if after else "")

    parts = [p.strip() for p in before.split(",") if p.strip()]
    lines = ["", "", ""]
    if len(parts) <= 3:
        for i, part in enumerate(parts):
            lines[i] = part
    else:
        lines[0], lines[1] = parts[0], parts[1]
        lines[2] = ", ".join(parts[2:])
    lines.append(postcode_line)
    return lines
