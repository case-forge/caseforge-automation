from __future__ import annotations

import io
import re
from dataclasses import dataclass

DETAILS_PAGE_MARKER = "omitted contact details"
_ADDRESS_RE = re.compile(r"\baddress(?:es)?\b|\bpost ?code\b|\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", re.IGNORECASE)
_PHONE_RE = re.compile(r"phone|telephone|mobile|\btel\b|\bcontact number\b|(?:\+44|\b0)\s?\d{3,4}[\s-]?\d{3}[\s-]?\d{3,4}\b", re.IGNORECASE)
_EMAIL_RE = re.compile(r"e-?mail|@", re.IGNORECASE)


@dataclass(frozen=True)
class C8Reading:
    status: str
    address: bool = False
    phone: bool = False
    email: bool = False
    reason: str = ""

    @property
    def any(self) -> bool:
        return self.address or self.phone or self.email


def classify(text: str) -> C8Reading:
    text = " ".join(str(text or "").split())
    if not text:
        return C8Reading("blank", reason="The omitted contact details box is empty.")
    found = C8Reading("filled", address=bool(_ADDRESS_RE.search(text)), phone=bool(_PHONE_RE.search(text)), email=bool(_EMAIL_RE.search(text)))
    if not found.any:
        return C8Reading("unclassified", reason="The omitted contact details box has text that names no address, phone or email.")
    return found


def _widget_values(page) -> list[str]:
    values = []
    for annotation in page.get("/Annots") or []:
        widget = annotation.get_object()
        if widget.get("/Subtype") != "/Widget":
            continue
        parent = widget.get("/Parent")
        parent = parent.get_object() if parent is not None else {}
        kind = widget.get("/FT") or parent.get("/FT")
        if kind != "/Tx":
            continue
        value = widget.get("/V")
        value = parent.get("/V") if value is None else value
        values.append(str(value).strip() if value is not None else "")
    return values


def read_c8(data: bytes) -> C8Reading:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            return C8Reading("unreadable", reason="The form is password protected.")
        pages = list(reader.pages)
        has_fields = False
        for page in pages:
            if any(
                annotation.get_object().get("/Subtype") == "/Widget" for annotation in (page.get("/Annots") or [])
            ):
                has_fields = True
                break
        if not has_fields:
            return C8Reading("unreadable", reason="The form has no fillable fields (a scan or a flattened copy).")
        for page in pages:
            if DETAILS_PAGE_MARKER in (page.extract_text() or "").lower():
                return classify(" ".join(_widget_values(page)))
        return C8Reading("unreadable", reason="The omitted contact details page was not found on the form.")
    except Exception as exc:
        return C8Reading("unreadable", reason=f"The form could not be read ({type(exc).__name__}).")
