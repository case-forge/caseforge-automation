from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any
import firm_pack

REPO_ROOT = Path(__file__).resolve().parents[2]
LIST_ENV_VAR = "OMNI_LIST_PATH"
POSTCODES_ENV_VAR = "OMNI_POSTCODES_PATH"
_LIST = firm_pack.path("runtime-data", "omni-list.json")
_POSTCODES = REPO_ROOT / "runtime-data" / "postcode-districts.json"

EARTH_RADIUS_MILES = 3958.8
_OUTCODE = re.compile(r"^[A-Z]{1,2}[0-9][A-Z0-9]?$")
_FULL = re.compile(r"^([A-Z]{1,2}[0-9][A-Z0-9]?)([0-9][A-Z]{2})$")
_HALF_INWARD = re.compile(r"^[0-9][A-Z]?$")
_NATIONS = {"E": "England", "W": "Wales"}
_OUTSIDE = {"S": "scotland", "N": "northern ireland", "J": "jersey", "G": "guernsey", "I": "the isle of man"}


class PostcodeError(ValueError):
    pass


class PostcodeInvalidError(PostcodeError):
    pass


class PostcodeUnknownError(PostcodeError):
    pass


class PostcodeOutsideEnglandWalesError(PostcodeError):
    pass


def list_path() -> Path:
    override = os.environ.get(LIST_ENV_VAR, "").strip()
    return Path(override).expanduser() if override else _LIST


def postcodes_path() -> Path:
    override = os.environ.get(POSTCODES_ENV_VAR, "").strip()
    return Path(override).expanduser() if override else _POSTCODES


def _read(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def load_omni_list() -> dict[str, Any] | None:
    return _read(list_path())


def court_rules(field: str, path: Path | None = None) -> list[dict[str, Any]] | None:
    data = _read(path or list_path())
    if not data or not isinstance(data.get("courts"), list):
        return None
    rows = []
    for court in data["courts"]:
        if not isinstance(court, dict) or not court.get(field):
            continue
        rule = court[field] if isinstance(court[field], dict) else {}
        rows.append({"name": court.get("rule_name") or court.get("name") or "", "match": court.get("match") or [], **rule})
    return rows


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    d_lat, d_lon = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(d_lat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon / 2) ** 2
    return EARTH_RADIUS_MILES * 2 * math.asin(math.sqrt(a))


def parse_postcode(raw: Any) -> tuple[str, str | None] | None:
    parts = str(raw or "").upper().split()
    if len(parts) == 2 and _OUTCODE.match(parts[0]) and _HALF_INWARD.match(parts[1]):
        return None
    text = "".join(parts)
    full = _FULL.match(text)
    if full:
        return full.group(1), f"{full.group(1)} {full.group(2)}"
    return (text, None) if _OUTCODE.match(text) else None


def locate_postcode(raw: Any, table: dict[str, Any]) -> dict[str, Any]:
    compact = "".join(str(raw or "").upper().split())
    if compact == "GIR0AA" or re.fullmatch(r"BFPO[0-9]{1,4}", compact):
        raise PostcodeInvalidError("This postcode belongs to no place, so a distance cannot be measured from it.")
    parsed = parse_postcode(raw)
    if not parsed:
        raise PostcodeInvalidError("That does not look like a UK postcode.")
    outcode, postcode = parsed
    districts = table.get("d") or {}
    if outcode in districts:
        lat, lon, label, nation = districts[outcode]
        return {"outcode": outcode, "postcode": postcode, "lat": lat, "lon": lon, "label": label,
                "nation": _NATIONS.get(nation, "")}
    outside = table.get("x") or {}
    area = re.match(r"[A-Z]+", outcode).group(0)
    code = outside.get(outcode) or outside.get(area)
    if code in _OUTSIDE:
        place = _OUTSIDE[code]
        raise PostcodeOutsideEnglandWalesError(f"{place[0].upper()}{place[1:]} is outside England and Wales.")
    raise PostcodeUnknownError("That postcode area was not recognised.")


def _round(value: float) -> float:
    return round(value, 2)


def _court_row(court: dict[str, Any], distance: float, rank: int) -> dict[str, Any]:
    return {"rank": rank, "id": court.get("id"), "name": court.get("name"), "location": court.get("location"),
            "lat": court.get("lat"), "lon": court.get("lon"), "distanceMiles": _round(distance)}


def rank_chambers(chambers: list[dict[str, Any]], lat: float, lon: float) -> list[dict[str, Any]]:
    rows = []
    for chambers_row in chambers:
        best = None
        for branch in chambers_row.get("branches") or []:
            try:
                distance = haversine(lat, lon, float(branch["lat"]), float(branch["lon"]))
            except (KeyError, TypeError, ValueError):
                continue
            if best is None or distance < best[0]:
                best = (distance, branch)
        if best:
            rows.append({"chambers": chambers_row, "distance": best[0], "branch": best[1]})
    rows.sort(key=lambda r: (r["distance"], str(r["chambers"].get("name") or "").lower()))
    return rows


def nearest(
    postcode: str,
    *,
    courts: int = 3,
    chambers: int = 5,
    radius_miles: float | None = None,
    court_id: str | None = None,
    measure_from: str = "court",
    data: dict[str, Any] | None = None,
    table: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data = data if data is not None else load_omni_list()
    table = table if table is not None else _read(postcodes_path())
    if not data or not table:
        raise LookupError("The court and chambers list or the postcode table could not be read.")
    place = locate_postcode(postcode, table)
    ordered = sorted(
        ((haversine(place["lat"], place["lon"], c["lat"], c["lon"]), c) for c in data.get("courts") or []),
        key=lambda pair: pair[0],
    )
    if not ordered:
        raise LookupError("The list has no courts.")
    if court_id:
        chosen = next((pair for pair in ordered if pair[1].get("id") == court_id), None)
        if not chosen:
            raise LookupError(f"No court has the id {court_id[:60]!r}.")
        source = "court_id"
    else:
        chosen, source = ordered[0], "nearest"
    origin = place if measure_from == "postcode" else chosen[1]
    ranked = rank_chambers(data.get("chambers") or [], origin["lat"], origin["lon"])
    within = [r for r in ranked if radius_miles is None or r["distance"] <= radius_miles]
    rows = []
    for index, row in enumerate(ranked[:chambers], start=1):
        branch = row["branch"]
        rows.append({
            "rank": index, "id": row["chambers"].get("id"), "name": row["chambers"].get("name"),
            "website": row["chambers"].get("website"), "email": row["chambers"].get("email"),
            "phone": row["chambers"].get("phone"), "distanceMiles": _round(row["distance"]),
            "distanceFromPostcodeMiles": _round(haversine(place["lat"], place["lon"], branch["lat"], branch["lon"])),
            "withinRadius": radius_miles is None or row["distance"] <= radius_miles,
            "branch": {k: branch.get(k) for k in ("name", "city", "address", "phone", "lat", "lon")},
        })
    return {
        "location": {"outcode": place["outcode"], "postcode": place["postcode"], "label": place["label"],
                     "nation": place["nation"], "lat": place["lat"], "lon": place["lon"]},
        "radiusMiles": radius_miles,
        "measureFrom": measure_from,
        "chosenCourt": {**_court_row(chosen[1], chosen[0], 1), "source": source},
        "courts": [_court_row(c, d, i) for i, (d, c) in enumerate(ordered[:courts], start=1)],
        "chambers": rows,
        "chambersWithinRadius": len(within),
        "chambersConsidered": len(ranked),
    }
