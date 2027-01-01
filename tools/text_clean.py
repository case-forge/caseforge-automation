from __future__ import annotations

import re
from typing import Any


def squash_space(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def squash_space_re(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def squash_space_split(value: Any) -> str:
    return " ".join(str(value or "").strip().split())


def strip_text(value: Any) -> str:
    return str(value or "").strip()
