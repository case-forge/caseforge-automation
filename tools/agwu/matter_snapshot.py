#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from agwu import telemetry
from agwu.client import resolve_client
from agwu.folder import resolve_folder

MARKER_NAMES = ("loa", "initial_ws", "intro")


@dataclass
class MatterSnapshot:
    status: str
    query: str
    matter_id: str = ""
    client_name: str = ""
    closed: bool = False
    candidates: list[dict[str, str]] = field(default_factory=list)
    folder: dict[str, str] = field(default_factory=dict)
    markers: dict[str, dict[str, str]] = field(default_factory=dict)
    to_check: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _candidate(row: dict[str, Any]) -> dict[str, str]:
    return {
        "matter_id": str(row.get("matter_id") or ""),
        "client_name": str(row.get("client_name") or ""),
        "closed": "yes" if row.get("closed_at") else "no",
    }


def _folder_for(matter_id: str, snap: MatterSnapshot) -> None:
    res = resolve_folder(matter_id, allow_live_fallback=False, caller="agwu.matter_snapshot")
    if res is None or res.status == "not_found":
        snap.folder = {"status": "not_in_cache"}
        snap.notes.append("No folder pointer is cached for this matter id; a name-keyed live search is a separate, deliberate step.")
        return
    snap.folder = {"status": res.status, "path": res.matter_folder_path, "source": res.source}


def _markers_for(matter_id: str, snap: MatterSnapshot) -> None:
    from onboarding.pipeline import markers

    for name in MARKER_NAMES:
        row = markers._stored(matter_id, name, None)
        snap.markers[name] = (
            {"status": "stored", "date": row["date"], "checked_utc": row["checked_utc"]}
            if row else {"status": "none_stored"}
        )
    if matter_id in markers.matters_without_referral():
        snap.markers["intro"]["searched_none_found"] = "yes"
    reason = markers.unsearchable_reason(matter_id)
    if reason:
        snap.markers["intro"]["could_not_search"] = markers.UNSEARCHABLE_REASONS[reason]


def _to_check_for(matter_id: str, row: dict[str, Any], snap: MatterSnapshot) -> None:
    from vergil import missing_info

    gaps = missing_info.missing_fields(row)
    if gaps:
        snap.to_check.append("Missing: " + ", ".join(gaps))
    if snap.markers.get("intro", {}).get("searched_none_found") == "yes":
        snap.to_check.append("Missing referral form")
    if snap.markers.get("intro", {}).get("could_not_search"):
        snap.to_check.append(str(snap.markers["intro"]["could_not_search"]))


def matter_snapshot(query: str, *, caller: str = "") -> MatterSnapshot:
    text = " ".join(str(query or "").split())
    res = resolve_client(text, caller=caller or "agwu.matter_snapshot")
    if res.status == "not_found" or not res.top:
        snap = MatterSnapshot("not_found", text)
    elif "exact_search" not in res.top.match_sources:
        snap = MatterSnapshot("ambiguous", text, candidates=[_candidate(m.row) for m in res.matches[:6]])
        snap.notes.append("Not a single exact match: choose one by matter id and ask again.")
    else:
        row = res.top.row
        mid = str(row.get("matter_id") or "")
        snap = MatterSnapshot("matched", text, matter_id=mid, client_name=str(row.get("client_name") or ""), closed=bool(row.get("closed_at")))
        _folder_for(mid, snap)
        _markers_for(mid, snap)
        _to_check_for(mid, row, snap)
    telemetry._write_event("agwu_matter_snapshot", {"caller": caller, "status": snap.status, "matter_id": snap.matter_id})
    return snap
