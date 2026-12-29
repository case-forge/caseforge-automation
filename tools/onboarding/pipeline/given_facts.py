from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

STEPS = ("client_papers", "serve")
LOCAL = "given:"


@dataclass(frozen=True)
class Given:
    papers: tuple[str, ...]
    hearing_date: str
    hearing_time: str
    court: str
    orders: tuple[str, ...]
    case_ref: str = ""
    mode: str = ""
    respondent: dict[str, str] = field(default_factory=dict)

    def hearing(self) -> dict[str, Any]:
        return {
            "hearing_date": self.hearing_date,
            "hearing_time": self.hearing_time,
            "court": self.court,
            "mode": self.mode,
            "case_ref": self.case_ref,
        }


_CURRENT: contextvars.ContextVar[Given | None] = contextvars.ContextVar("caseflow_given_facts", default=None)


def current() -> Given | None:
    return _CURRENT.get()


@contextlib.contextmanager
def using(given: Given | None) -> Iterator[None]:
    token = _CURRENT.set(given)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def from_args(step: str, args: Any) -> Given | None:
    papers = list(args.paper or [])
    orders = [o.strip().upper() for o in (args.order or []) if o.strip()]
    respondent = {
        key: value.strip()
        for key, value in (("address", args.respondent_address), ("dob", args.respondent_dob), ("phone", args.respondent_phone))
        if value.strip()
    }
    needed = {"--paper": papers, "--hearing-date": args.hearing_date, "--hearing-time": args.hearing_time, "--court": args.court, "--order": orders}
    if not any([*needed.values(), args.case_ref, args.mode, respondent]):
        return None
    if step not in STEPS:
        raise ValueError(f"only {' and '.join(STEPS)} take facts on the command line")
    lacking = [flag for flag, value in needed.items() if not value]
    if lacking:
        raise ValueError(f"also needed: {', '.join(lacking)}")
    try:
        dt.date.fromisoformat(args.hearing_date)
    except ValueError:
        raise ValueError("--hearing-date is written YYYY-MM-DD") from None
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", args.hearing_time):
        raise ValueError("--hearing-time is written HH:MM, 24 hour")
    unknown = [o for o in orders if o not in ("NMO", "OO", "PSO", "CAO", "SIO")]
    if unknown:
        raise ValueError(f"--order is one of NMO, OO, PSO, CAO, SIO, not {', '.join(unknown)}")
    missing = [p for p in papers if not Path(p).is_file()]
    if missing:
        raise ValueError(f"no such file: {', '.join(missing)}")
    return Given(
        papers=tuple(LOCAL + str(Path(p).resolve()) for p in papers),
        hearing_date=args.hearing_date,
        hearing_time=args.hearing_time,
        court=args.court.strip(),
        orders=tuple(orders),
        case_ref=args.case_ref.strip(),
        mode=args.mode.strip(),
        respondent=respondent,
    )
