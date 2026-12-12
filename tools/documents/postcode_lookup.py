"Find a missing postcode for a UK address, from a free address lookup, and never guess one."
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

DEFAULT_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "caseforge-postcode-lookup/1 (case management; contact via the firm)"
TIMEOUT_SECONDS = 8.0
SOURCE = "OpenStreetMap (Nominatim)"
LOOKUP_VERSION = "2"

_POSTCODE_FULL = re.compile(r"^[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}$", re.I)
_POSTCODE_IN_TEXT = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", re.I)
_NUMBER = re.compile(r"^(\d+[a-z]?)\b", re.I)
_STREET_WORDS = {
    "road": "rd", "rd": "rd", "street": "st", "st": "st", "avenue": "ave", "ave": "ave", "lane": "ln", "ln": "ln", "drive": "dr", "dr": "dr",
    "close": "cl", "cl": "cl", "crescent": "cres", "cres": "cres", "court": "ct", "ct": "ct", "gardens": "gdns", "gdns": "gdns",
    "terrace": "ter", "ter": "ter", "place": "pl", "pl": "pl", "way": "way", "grove": "gr", "gr": "gr", "square": "sq", "sq": "sq",
}
_TOWN_KEYS = ("city", "town", "village", "hamlet", "suburb", "municipality", "city_district", "neighbourhood", "county")
_LONDON_CODES = frozenset(
    "GB-" + c
    for c in (
        "BDG BNE BEX BEN BRY CMD CRY EAL ENF GRE HCK HMF HRY HRW HAV HIL HNS ISL KEC KTT LBH LEW LND MRT NWM RDB RIC SWK STN TWH WFT WND WSM"
    ).split()
)


@dataclass(frozen=True)
class Found:
    postcode: str
    source: str
    matched: str


def has_postcode(address: str) -> bool:
    return bool(_POSTCODE_IN_TEXT.search(str(address or "")))


def _words(text: str) -> list[str]:
    return [_STREET_WORDS.get(w, w) for w in re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower()).split()]


def _parts(address: str) -> list[str]:
    cleaned = re.sub(r"\b(?:UK|U\.K\.|United Kingdom)\b\.?", "", str(address or ""), flags=re.I)
    return [p.strip() for p in cleaned.split(",") if p.strip()]


def _house_and_street(first_line: str) -> tuple[str, list[str]]:
    "``(\"37a\", [\"sample\", \"rd\"])`` from \"37a Sample Road\"; ``(\"\", ...)`` when the line starts with no number."
    text = re.sub(r"^(?:flat|apartment|apt|unit)\s+\w+\s*,?\s*", "", first_line.strip(), flags=re.I)
    match = _NUMBER.match(text)
    if not match:
        return "", _words(text)
    return match.group(1).lower(), _words(text[match.end():])


def _query_of(parts: list[str]) -> str:
    return ", ".join([*parts, "United Kingdom"])


def _fetch_json(url: str) -> list[dict[str, Any]]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data if isinstance(data, list) else []


def lookup(address: str, *, fetch: Callable[[str], list[dict[str, Any]]] | None = None) -> Found | None:
    "The postcode of the exact house in ``address``, or None. Never raises."
    try:
        parts = _parts(address)
        if len(parts) < 2 or has_postcode(address):
            return None
        lines = [p for p in parts[:-1] if not re.match(r"^(?:flat|apartment|apt|unit)\b", p, flags=re.I)]
        if not lines:
            return None
        house, street = _house_and_street(lines[0])
        town_words = _words(parts[-1])
        if not house or not street or not town_words:
            return None
        base = os.environ.get("CASEFORGE_POSTCODE_LOOKUP_URL", "").strip() or DEFAULT_URL
        url = base + "?" + urllib.parse.urlencode({"q": _query_of(parts), "format": "jsonv2", "addressdetails": "1", "countrycodes": "gb", "limit": "5"})
        rows = (fetch or _fetch_json)(url)
        found: set[str] = set()
        for row in rows:
            detail = row.get("address") if isinstance(row, dict) else None
            if not isinstance(detail, dict):
                continue
            postcode = str(detail.get("postcode") or "").strip()
            if not _POSTCODE_FULL.match(postcode):
                continue
            road = detail.get("road") or detail.get("pedestrian") or detail.get("footway") or detail.get("path") or ""
            if _words(str(road)) != street:
                continue
            if str(detail.get("house_number") or "").strip().lower() != house:
                continue
            town_text = " ".join(_words(" ".join(str(detail.get(k) or "") for k in _TOWN_KEYS)))
            in_london = town_words == ["london"] and str(detail.get("ISO3166-2-lvl8") or "").upper() in _LONDON_CODES
            if " ".join(town_words) not in town_text and not in_london:
                continue
            found.add(re.sub(r"\s+", "", postcode).upper())
        if len(found) != 1:
            return None
        code = found.pop()
        return Found(postcode=f"{code[:-3]} {code[-3:]}", source=SOURCE, matched="house number, street and town")
    except Exception:
        return None


def enabled() -> bool:
    "The ``referral_postcode_lookup`` setting; one that cannot be read counts as off."
    try:
        import app_settings

        return app_settings.get_setting("referral_postcode_lookup") is True
    except Exception:
        return False


def complete(address: str, *, fetch: Callable[[str], list[dict[str, Any]]] | None = None) -> tuple[str, Found | None]:
    "``(address, found)``: the address with \", POSTCODE\" added when a postcode was found, else unchanged and None."
    text = str(address or "").strip()
    if not text or has_postcode(text):
        return text, None
    found = lookup(text, fetch=fetch)
    if found is None:
        return text, None
    return f"{text.rstrip(', ')}, {found.postcode}", found


def main(argv: list[str] | None = None) -> int:
    "``python3 tools/documents/postcode_lookup.py \"2 Sample Road, Testville\"``: try the lookup on one address and print what it"
    import argparse

    parser = argparse.ArgumentParser(description=main.__doc__.splitlines()[0])
    parser.add_argument("address", help="the address without a postcode, comma separated, house number first")
    args = parser.parse_args(argv)
    found = lookup(args.address)
    if found is None:
        print("no postcode found for that exact house")
        return 1
    print(f"{found.postcode}  ({found.source}; matched {found.matched})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
