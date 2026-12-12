from __future__ import annotations

import contextlib
import contextvars
import math
import time
from typing import Iterator

PHASES = ("graph_fetch", "rules", "matter_match", "model_small", "model_escalation", "downstream_enqueue", "total")

_current: contextvars.ContextVar["PhaseTimer | None"] = contextvars.ContextVar("mail_intake_phase_timer", default=None)


class PhaseTimer:
    def __init__(self, seed: dict[str, int] | None = None, clock=time.monotonic):
        self._clock = clock
        self._started = clock()
        self.ms: dict[str, int] = {k: int(v) for k, v in (seed or {}).items() if k in PHASES and k != "total"}
        self._carried = sum(self.ms.values())

    def add(self, name: str, seconds: float) -> None:
        self.ms[name] = self.ms.get(name, 0) + int(round(max(0.0, seconds) * 1000))

    def snapshot(self) -> dict[str, int]:
        out = dict(self.ms)
        out["total"] = int(round((self._clock() - self._started) * 1000)) + self._carried
        return out


@contextlib.contextmanager
def install(timer: PhaseTimer) -> Iterator[PhaseTimer]:
    token = _current.set(timer)
    try:
        yield timer
    finally:
        _current.reset(token)


@contextlib.contextmanager
def phase(name: str) -> Iterator[None]:
    timer = _current.get()
    if timer is None:
        yield
        return
    start = timer._clock()
    try:
        yield
    finally:
        timer.add(name, timer._clock() - start)


def add(name: str, seconds: float) -> None:
    timer = _current.get()
    if timer is not None:
        timer.add(name, seconds)


def percentiles(values: list[int]) -> tuple[int, int]:
    if not values:
        return 0, 0
    ordered = sorted(values)

    def rank(q: float) -> int:
        return ordered[min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))]

    return rank(0.50), rank(0.95)
