#!/usr/bin/env python3

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

AGREE, DISAGREE, UNRESOLVED = "agree", "disagree", "unresolved"
PREFER_MODEL = "model"
MODEL, DETERMINISTIC, BOTH = "model", "deterministic", "both"
FAILED, EMPTY, UNRECOGNISED = "failed", "empty", "unrecognised"
_WHY = (FAILED, EMPTY, UNRECOGNISED)


@dataclass(frozen=True)
class Reading:

    value: Any = None
    why: str = ""
    detail: str = ""

    def __post_init__(self) -> None:
        if self.why and self.why not in _WHY:
            raise ValueError(f"Reading.why must be one of {_WHY}, not {self.why!r}")
        if self.why and self.value is not None:
            raise ValueError("a Reading with a reason has no value")

    @property
    def usable(self) -> bool:
        return self.value is not None and self.why == ""


def given(value: Any) -> Reading:
    return Reading(value)


def failed(detail: str = "") -> Reading:
    return Reading(None, FAILED, detail)


def empty(detail: str = "") -> Reading:
    return Reading(None, EMPTY, detail)


def unrecognised(detail: str = "") -> Reading:
    return Reading(None, UNRECOGNISED, detail)


@dataclass(frozen=True)
class Outcome:
    concept: str
    status: str
    value: Any = None
    model: Optional[Reading] = None
    deterministic: Optional[Reading] = None
    side: str = ""
    why: str = ""
    use: Any = None
    use_from: str = ""
    show: Optional[Callable[[Any], str]] = None

    @property
    def needs_human(self) -> bool:
        return self.status != AGREE

    @property
    def needs_flag(self) -> bool:
        return self.status != AGREE

    @property
    def flag_reason(self) -> str:
        base = self.review_reason
        if not base or self.show is None:
            return base
        parts = []
        for label, reading in (("model", self.model), ("rules", self.deterministic)):
            if reading is not None and reading.usable:
                parts.append(f"{label}: {self.show(reading.value)}")
        return f"{base} ({'; '.join(parts)})" if parts else base

    @property
    def review_reason(self) -> str:
        if self.status == AGREE:
            return ""
        if self.status == DISAGREE:
            return f"{self.concept}: the model and the fixed rules read it differently"
        what = {FAILED: "failed", EMPTY: "gave nothing", UNRECOGNISED: "did not recognise it"}[self.why]
        if self.side == BOTH:
            return f"{self.concept}: neither the model nor the fixed rules could read it ({what})"
        who = "the model" if self.side == MODEL else "the fixed rules"
        return f"{self.concept}: {who} {what}"


def _rank(reading: Reading) -> int:
    return {FAILED: 3, UNRECOGNISED: 2, EMPTY: 1}.get(reading.why, 0)


def crosscheck(
    concept: str,
    model: Reading,
    deterministic: Reading,
    *,
    normalise: Callable[[Any], Any] = lambda v: v,
    prefer: Optional[str] = None,
    show: Optional[Callable[[Any], str]] = None,
) -> Outcome:
    if prefer not in (None, PREFER_MODEL):
        raise ValueError(f"prefer must be None or {PREFER_MODEL!r}, not {prefer!r}")
    model_first = prefer == PREFER_MODEL
    m_ok, d_ok = model.usable, deterministic.usable
    if m_ok and d_ok:
        try:
            mv, dv = normalise(model.value), normalise(deterministic.value)
        except Exception:
            return Outcome(concept, UNRESOLVED, None, model, deterministic, BOTH, FAILED, show=show)
        if mv == dv:
            return Outcome(concept, AGREE, mv, model, deterministic, use=mv, use_from=BOTH, show=show)
        if model_first:
            return Outcome(concept, DISAGREE, None, model, deterministic, use=mv, use_from=MODEL, show=show)
        return Outcome(concept, DISAGREE, None, model, deterministic, show=show)
    if not m_ok and not d_ok:
        worse = model if _rank(model) >= _rank(deterministic) else deterministic
        return Outcome(concept, UNRESOLVED, None, model, deterministic, BOTH, worse.why or EMPTY, show=show)
    bad, side = (model, MODEL) if not m_ok else (deterministic, DETERMINISTIC)
    use, use_from = None, ""
    if model_first:
        good, use_from = (deterministic, DETERMINISTIC) if not m_ok else (model, MODEL)
        try:
            use = normalise(good.value)
        except Exception:
            use, use_from = None, ""
    return Outcome(concept, UNRESOLVED, None, model, deterministic, side, bad.why or EMPTY, use=use, use_from=use_from, show=show)
