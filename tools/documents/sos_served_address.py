from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

_POSTCODE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", re.I)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z])|\n\s*\n")
_SERVED = re.compile(r"\bserv(?:e|ed|ice)\b|\bhanded\b|\bdelivered\b", re.I)
_NOT_SERVICE = re.compile(
    r"\battempt(?:ed|s)?\b|\bunable\s+to\s+serve\b|\bfailed\s+to\s+serve\b|\bnot\s+(?:been\s+)?served\b|\bcould\s+not\s+(?:be\s+)?serve", re.I
)
_LEAD = re.compile(r"\b(?:at\s+the\s+address\s+of|the\s+address\s+of|the\s+property\s+known\s+as|known\s+as|at)\s+", re.I)
_TERMINATOR = re.compile(r"\s+(?:on|at|between|by|when|whereby|and|which|where|being|with)\s|\s*[;]|\.\s*$|\.\s+[A-Z]", re.I)
_TIME_OR_ORDINAL = re.compile(
    r"^(?:\d{1,2}\s*(?:[:.]\d{2}|am\b|pm\b|a\.m|p\.m|o'clock|st\b|nd\b|rd\b|th\b)|\d{3,4}\s*(?:hrs|hours|h)\b)", re.I
)
_ATTENDED = re.compile(r"\battended\b", re.I)
_FIELD_BLOCK = re.compile(r"^FORM FIELD (\S+): (.*?)(?=^FORM FIELD \S+: |\Z)", re.M | re.S)
_C9_LABEL = re.compile(r"address\s+of\s+p\s*erson\s+served", re.I)
C9_FIELD = "c9_service_field"
_STARTS_LIKE_ADDRESS = re.compile(r"^(?:\d+[a-z]?\b|(?:flat|apartment|apt|unit)\s+\w+)", re.I)


@dataclass(frozen=True)
class ServedAddress:
    address: str
    sentence: str
    source: str = "sentence"


def _tidy(address: str) -> str:
    text = re.sub(r"\s*,\s*", ", ", re.sub(r"\s+", " ", address)).strip(" ,.;:")
    return re.sub(r",\s*(?=[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}$)", ", ", text)


def _address_after(sentence: str) -> str | None:
    for lead in _LEAD.finditer(sentence):
        rest = sentence[lead.end():]
        if _TIME_OR_ORDINAL.match(rest) or not _STARTS_LIKE_ADDRESS.match(rest):
            continue
        window = rest[:220]
        post = _POSTCODE.search(window)
        stop = _TERMINATOR.search(window)
        if post and (not stop or post.end() <= stop.start() or stop.start() > post.start()):
            end = post.end()
        elif stop:
            end = stop.start()
        else:
            end = len(window)
        address = _tidy(window[:end])
        if re.search(r"[A-Za-z]{3,}", address):
            return address
    return None


def _c9_field_address(text: str) -> ServedAddress | None:
    if not _C9_LABEL.search(text):
        return None
    for name, value in _FIELD_BLOCK.findall(text):
        if name != "1" or not _POSTCODE.search(value):
            continue
        lines = [" ".join(x.split()) for x in value.splitlines() if x.strip()]
        start = next((i for i, x in enumerate(lines) if _STARTS_LIKE_ADDRESS.match(x)), None)
        if start is None:
            continue
        address = _tidy(", ".join(lines[start:]))
        post = _POSTCODE.search(address)
        if post:
            return ServedAddress(_tidy(address[: post.end()]), " ".join(value.split()), C9_FIELD)
    return None


def extract_served_address(text: str) -> ServedAddress | None:
    raw_text = str(text or "")
    if "FORM FIELD " in raw_text:
        raw_text = _FIELD_BLOCK.sub(lambda m: " " + " ".join(m.group(2).split()) + "\n\n", raw_text)
    flat = re.sub(r"[ \t]*\n[ \t]*(?!\n)", " ", raw_text)
    sentences = [" ".join(raw.split()) for raw in _SENTENCE_BREAK.split(flat)]
    found: dict[str, ServedAddress] = {}
    for i, sentence in enumerate(sentences):
        if not sentence or _NOT_SERVICE.search(sentence):
            continue
        if not _SERVED.search(sentence):
            if _ATTENDED.search(sentence) and any(_SERVED.search(n) and not _NOT_SERVICE.search(n) for n in sentences[i + 1 : i + 4]):
                address = _address_after(sentence)
                if address:
                    found.setdefault(re.sub(r"[^a-z0-9]", "", address.lower()), ServedAddress(address, sentence))
            continue
        address = _address_after(sentence)
        if address:
            found.setdefault(re.sub(r"[^a-z0-9]", "", address.lower()), ServedAddress(address, sentence))
    if len(found) == 1:
        return next(iter(found.values()))
    if found:
        return None
    return _c9_field_address(str(text or ""))


def prove_respondent_address(text: str, *, lookup: Callable[[str], tuple[str, Any]] | None = None) -> dict[str, Any]:
    got = extract_served_address(text)
    if got is None:
        return {"proved": False, "address": "Unknown", "postcode": "Unknown", "sentence": "", "postcode_source": ""}
    address, source = got.address, got.source if got.source == C9_FIELD else "statement of service"
    match = _POSTCODE.search(address)
    if not match:
        if lookup is None:
            from documents import postcode_lookup

            lookup = postcode_lookup.complete if postcode_lookup.enabled() else None
        if lookup is not None:
            completed, found = lookup(address)
            if found is not None:
                address, source = completed, "OpenStreetMap"
                match = _POSTCODE.search(address)
    postcode = re.sub(r"\s+", "", match.group(0)).upper() if match else "Unknown"
    if match:
        postcode = f"{postcode[:-3]} {postcode[-3:]}"
    return {"proved": True, "address": address, "postcode": postcode, "sentence": got.sentence,
            "postcode_source": source if match else ""}
