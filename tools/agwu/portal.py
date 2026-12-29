from __future__ import annotations

from typing import Any


def check(matter_ids: list[str]) -> dict[str, dict[str, Any]]:
    from documents.court_of_record import hearing_courts_for_matters, recorded_courts_for_matters
    from onboarding.pipeline import portal_courts

    ids = [str(m).strip() for m in matter_ids if str(m).strip()]
    out: dict[str, dict[str, Any]] = {}
    for bad in [m for m in ids if not m.isdigit()]:
        out[bad] = {"portal": "unknown", "courts": [], "portal_court": "", "why": "give a matter id (a number); find it with: agwu client NAME"}
    ids = [m for m in ids if m.isdigit()]
    if not ids:
        return out
    try:
        recorded = recorded_courts_for_matters(ids)
        hearings = hearing_courts_for_matters(ids)
        portal_courts.load_strict()
    except Exception as exc:
        return {**out, **{m: {"portal": "unknown", "courts": [], "portal_court": "", "why": f"could not read ({type(exc).__name__})"} for m in ids}}
    for matter in ids:
        courts = sorted({c for c in [recorded.get(matter, "")] + sorted(hearings.get(matter, set())) if c})
        found = next((name for c in courts if (name := portal_courts.portal_court(c, strict=True))), "")
        if found:
            out[matter] = {"portal": "yes", "courts": courts, "portal_court": found}
        elif courts:
            out[matter] = {"portal": "no", "courts": courts, "portal_court": ""}
        else:
            out[matter] = {"portal": "unknown", "courts": [], "portal_court": "", "why": "no court on record and no live hearing names one"}
    return out
