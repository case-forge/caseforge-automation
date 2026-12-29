from __future__ import annotations

import hashlib
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from documents import postcode_lookup

FLAGGED_BY = "postcode sweep"
NOTE = "Postcode found by an OpenStreetMap lookup; check it before use."
NOT_FOUND_NOTE = "OpenStreetMap could not find this address's postcode. The lookup will not try again unless the address changes: find it by hand."
_FIELDS = {
    "applicant": ("address_postcode", "Postcode"),
    "respondent": ("respondent_address", "Respondent address"),
}


def sweep_key(address: str) -> str:
    normal = re.sub(r"\s+", " ", str(address or "").lower()).strip()
    return hashlib.sha256(f"{normal}|{postcode_lookup.LOOKUP_VERSION}".encode("utf-8")).hexdigest()


def run_sweep(
    parties: list[dict[str, Any]],
    state: dict[str, str],
    *,
    fetch: Callable[[str], list[dict[str, Any]]] | None = None,
    flag: Callable[..., Any],
    sleep: Callable[[float], Any] = time.sleep,
    pause: float = 1.1,
    max_consecutive_errors: int = 3,
    flag_unchanged: bool = False,
) -> dict[str, Any]:
    real_fetch = fetch or postcode_lookup._fetch_json
    counts = {"skipped": 0, "unchanged": 0, "looked_up": 0, "found": 0, "not_found": 0, "errors": 0}
    stopped_early = False
    consecutive_errors = 0
    for party in parties:
        address = str(party.get("address") or "").strip()
        party_id = party["party_id"]
        if not address or postcode_lookup.has_postcode(address):
            counts["skipped"] += 1
            continue
        key = sweep_key(address)
        if state.get(party_id) == key:
            counts["unchanged"] += 1
            if flag_unchanged:
                field_name, field_label = _FIELDS.get(str(party.get("role")), _FIELDS["respondent"])
                flag(matter_id=party.get("matter_id"), client_name=party.get("client_name"), field_name=field_name,
                     field_label=field_label, value_snapshot=address, flagged_by=FLAGGED_BY, note=NOT_FOUND_NOTE)
            continue
        failed = False

        def wrapped(url: str, _fetch=real_fetch) -> list[dict[str, Any]]:
            nonlocal failed
            try:
                return _fetch(url)
            except Exception:
                failed = True
                raise

        completed, found = postcode_lookup.complete(address, fetch=wrapped)
        if failed:
            counts["errors"] += 1
            consecutive_errors += 1
            sleep(pause)
            if consecutive_errors >= max_consecutive_errors:
                stopped_early = True
                break
            continue
        consecutive_errors = 0
        state[party_id] = key
        counts["looked_up"] += 1
        if found is not None:
            field_name, field_label = _FIELDS.get(str(party.get("role")), _FIELDS["respondent"])
            flag(
                matter_id=party.get("matter_id"),
                client_name=party.get("client_name"),
                field_name=field_name,
                field_label=field_label,
                value_snapshot=completed,
                flagged_by=FLAGGED_BY,
                note=NOTE,
            )
            counts["found"] += 1
        else:
            field_name, field_label = _FIELDS.get(str(party.get("role")), _FIELDS["respondent"])
            flag(
                matter_id=party.get("matter_id"), client_name=party.get("client_name"), field_name=field_name,
                field_label=field_label, value_snapshot=address, flagged_by=FLAGGED_BY, note=NOT_FOUND_NOTE,
            )
            counts["not_found"] += 1
        sleep(pause)
    return {**counts, "stopped_early": stopped_early, "state": state}
