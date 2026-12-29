
from __future__ import annotations

NEW_CLIENT_FORM = "New Client Form"
OPPONENT_FORM = "Opponent Info Form"
LEGAL_AID_FORM = "Legal Aid Info Form"

TITLES_BY_KIND: dict[str, tuple[str, ...]] = {
    "ncf": ("new client form",),
    "rif": ("opponent info form", "opponent information form", "respondent information form"),
    "laif": ("legal aid info form", "legal aid information form"),
}

PACK_KEY_BY_KIND = {"ncf": "ncf-loa", "rif": "respondent", "laif": "legal-aid"}

OPPONENT_PREFIXES = TITLES_BY_KIND["rif"]
LEGAL_AID_PREFIXES = TITLES_BY_KIND["laif"]


def form_kind(title: object) -> str:
    key = " ".join(str(title or "").split()).lower()
    for kind, prefixes in TITLES_BY_KIND.items():
        if key.startswith(prefixes):
            return kind
    return ""
