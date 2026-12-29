from __future__ import annotations

import re


def _normalise_space(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def derive_surname(client_name: str) -> str:
    parts = [part.strip(" .-'") for part in re.split(r"\s+", _normalise_space(client_name)) if part.strip(" .-'")]
    if not parts:
        return ""
    return parts[-1].upper()


def surname_of(client_name: str) -> str:
    parts = [p for p in re.split(r"\s+", client_name.strip()) if p]
    return parts[-1].upper() if parts else client_name.upper()


def folder_surname(client_name: str) -> str:
    return derive_surname(client_name) or surname_of(client_name)
