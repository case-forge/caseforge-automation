#!/usr/bin/env python3
"Run the postcode sweep over the client database: the nightly job behind ``ikenga-postcode-sweep.timer``."
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from documents import postcode_lookup, postcode_sweep

DEFAULT_LIMIT = 200
STATE_FILE = "postcode-sweep.json"


def default_state_path() -> Path:
    base = os.environ.get("CASEFORGE_STATE_DIR") or str(Path.home() / ".local" / "state" / "caseforge")
    return Path(base) / STATE_FILE


def load_state(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def save_state(path: Path, state: dict[str, str]) -> None:
    "Write the state atomically (``atomic_json``)."
    from atomic_json import atomic_write_json

    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, state)


def applicant_address(address_text: Any, lines: list[Any], stored_postcode: Any) -> str:
    "An applicant's address, with the stored ``people.address_postcode`` added when the text lacks a postcode."
    address = str(address_text or "").strip() or ", ".join(str(x).strip() for x in lines if x and str(x).strip())
    postcode = str(stored_postcode or "").strip()
    if address and postcode and not postcode_lookup.has_postcode(address):
        address = f"{address}, {postcode}"
    return address


def load_parties() -> list[dict[str, Any]]:
    "Every applicant and respondent as ``{party_id, matter_id, client_name, role, address}`` (read-only SQL)."
    import clientdb_sql

    parties: list[dict[str, Any]] = []
    with clientdb_sql.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT m.matter_id, m.canonical_name, p.address_text,
                   p.address_line1, p.address_line2, p.address_line3, p.address_line4,
                   p.address_postcode
            FROM matters m
            LEFT JOIN people p ON p.person_id = m.primary_person_id
            ORDER BY m.matter_id
            """
        )
        for matter_id, name, address_text, *lines, stored_postcode in cur.fetchall():
            address = applicant_address(address_text, lines, stored_postcode)
            parties.append(
                {"party_id": f"p:{matter_id}", "matter_id": str(matter_id), "client_name": name or "",
                 "role": "applicant", "address": address}
            )
        cur.execute(
            """
            SELECT mp.matter_id, m.canonical_name, mp.address_text
            FROM matter_parties mp
            JOIN matters m ON m.matter_id = mp.matter_id
            WHERE LOWER(mp.role) = 'respondent'
            ORDER BY mp.matter_id
            """
        )
        ordinals: dict[str, int] = {}
        for matter_id, name, address_text in cur.fetchall():
            key = str(matter_id)
            ordinals[key] = ordinals.get(key, 0) + 1
            parties.append(
                {"party_id": f"r:{key}:{ordinals[key]}", "matter_id": key, "client_name": name or "",
                 "role": "respondent", "address": str(address_text or "").strip()}
            )
    return parties


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="look up and flag (default: dry run, nothing written)")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="most parties looked up in one run")
    parser.add_argument("--flag-unchanged", action="store_true", help="once: also flag addresses looked up earlier that found nothing (they were never flagged)")
    parser.add_argument("--state", type=Path, default=None, help="state file (default: $CASEFORGE_STATE_DIR/postcode-sweep.json)")
    args = parser.parse_args(argv)

    if not postcode_lookup.enabled():
        print("postcode sweep off (referral_postcode_lookup setting)")
        return 0

    state_path = args.state or default_state_path()
    state = load_state(state_path)
    parties = load_parties()
    todo = [
        p for p in parties
        if str(p.get("address") or "").strip()
        and not postcode_lookup.has_postcode(str(p["address"]))
        and state.get(p["party_id"]) != postcode_sweep.sweep_key(str(p["address"]))
    ]
    limit = max(args.limit, 0)

    if not args.apply:
        print(f"postcode sweep dry run: parties read={len(parties)} would look up={min(len(todo), limit)} "
              f"(waiting beyond the limit={max(len(todo) - limit, 0)})")
        return 0

    from vergil import client_edits

    todo_ids = {p["party_id"] for p in todo[:limit]}
    all_todo_ids = {p["party_id"] for p in todo}
    batch = [p for p in parties if p["party_id"] in todo_ids or p["party_id"] not in all_todo_ids]
    result = postcode_sweep.run_sweep(batch, state, flag=client_edits.flag_field_for_review, flag_unchanged=args.flag_unchanged)
    save_state(state_path, state)
    counts = {k: v for k, v in result.items() if k != "state"}
    print("postcode sweep: " + " ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
