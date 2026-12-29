
from __future__ import annotations

from typing import Any, Callable

FIELDS = (
    "hearing_id", "hearing_date", "hearing_time", "court", "case_ref", "hearing_type", "status", "review_state", "confidence",
    "counsel", "chambers", "source_kind", "source_subject", "source_received_utc", "updated_by",
)


def report(matter_ids: list[str], *, lister: Callable[..., list[dict[str, Any]]] | None = None) -> dict[str, list[dict[str, Any]]]:
    if lister is None:
        from hearing_calendar import hearing_store

        lister = hearing_store.list_hearings
    out: dict[str, list[dict[str, Any]]] = {}
    for raw in matter_ids:
        if not str(raw).strip().isdigit():
            raise ValueError(f"not a matter id: {raw!r}")
        rows = lister("2000-01-01", "2100-12-31", matter_id=int(raw), include_dismissed=True)
        rows = sorted(rows, key=lambda r: (str(r.get("hearing_date") or ""), str(r.get("hearing_time") or ""), str(r.get("hearing_id") or "")))
        out[str(int(raw))] = [{k: r.get(k) for k in FIELDS} for r in rows]
    return out
