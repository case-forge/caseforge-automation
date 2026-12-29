#!/usr/bin/env python3
"The order and form template registry: which template makes what, and how it is filled."
from __future__ import annotations

import argparse
import json
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

TOOLS_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

REGISTRY_PATH = REPO_ROOT / "runtime-data" / "order-templates.json"
_ORDER_FILE_RE = re.compile(r"^Order (?P<id>\d+(?:\.\d+)?) - (?P<title>.+)\.docx$")


@lru_cache(maxsize=1)
def load() -> dict[str, Any]:
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def _path(relative: str) -> Path:
    return REPO_ROOT / relative




def house_orders() -> dict[str, dict[str, Any]]:
    "Code (``NMO``, ``OO``, ``PSO``) to its record, with ``path`` resolved."
    return {rec["id"]: {**rec, "path": _path(rec["file"])} for rec in load()["house_orders"]}


def house_order_path(code: str) -> Path:
    try:
        return house_orders()[code]["path"]
    except KeyError:
        raise KeyError(f"no house order template for {code!r}; known: {', '.join(house_orders())}") from None


def fill_house_order(code: str, output: Path | str, data: Mapping[str, Any]) -> Path:
    "The house order ``code`` filled with ``data`` (``{{Tag}}`` name to value) and saved as ``output``."
    from documents import docx_template_fill

    return docx_template_fill.populate_docx_template(house_order_path(code), output, data)




@lru_cache(maxsize=1)
def _standard_orders() -> tuple[dict[str, Any], ...]:
    spec = load()["standard_orders"]
    root = _path(spec["root"])
    records = []
    for path in sorted(root.rglob("*.docx")):
        match = _ORDER_FILE_RE.match(path.name)
        if not match:
            continue
        records.append(
            {
                "id": match["id"],
                "title": match["title"],
                "volume": path.parent.name,
                "path": path,
                "file": path.relative_to(REPO_ROOT).as_posix(),
                "style": spec["style"],
            }
        )
    return tuple(records)


def standard_orders() -> list[dict[str, Any]]:
    "Every standard order that can be filled: id (``10.1``), title, volume, path."
    return [dict(rec) for rec in _standard_orders()]


def standard_order(order_id: str, volume: str = "") -> dict[str, Any]:
    "One standard order by number (``10.1``). A number held by both volumes (``5.6``) needs ``volume`` (``Volume-2``)."
    wanted = str(order_id).strip().lower().removeprefix("order").strip()
    found = [rec for rec in _standard_orders() if rec["id"] == wanted and volume.lower() in rec["volume"].lower()]
    if not found:
        raise KeyError(f"no standard order {order_id!r}")
    if len(found) > 1:
        raise KeyError(f"standard order {order_id!r} is in several volumes: {', '.join(r['volume'] for r in found)}")
    return dict(found[0])


def not_filled() -> dict[str, str]:
    "Standard-order files the filler cannot read, with the reason (old binary .doc files)."
    return dict(load()["standard_orders"].get("not_filled", {}))


def describe_standard_order(order_id: str, volume: str = "") -> dict[str, Any]:
    "The slots and instruction lines the order holds, and which the filler can fill."
    from documents import bracket_slots

    rec = standard_order(order_id, volume)
    found = bracket_slots.slots_of(rec["path"])
    fillable = {s for s in found["slots"] if s in bracket_slots.SLOT_FACTS or s == bracket_slots.PLURAL_CHILD}
    return {**{k: rec[k] for k in ("id", "title", "volume", "file")}, **found, "fillable": sorted(fillable)}


def slot_facts(facts: Mapping[str, Any], details: Mapping[str, Any], children: Any = ()) -> dict[str, Any]:
    "The facts ``bracket_slots`` fills from, for a matter: the same names, children, court place and respondent"
    from documents import draft_orders, fill_fl401_pdf
    import firm_profile

    data = draft_orders.order_template_data(facts, details, children)
    names = [str(c.get("child_name") or "").strip() for c in children or () if isinstance(c, Mapping)]
    address = data.get("RespondentAddress") or ""
    court = data.get("CourtName") or ""
    return {
        "applicant_name": f"{data.get('ApplicantFirstName', '')} {data.get('ApplicantLastName', '')}".strip(),
        "respondent_name": f"{data.get('RespondentFirstName', '')} {data.get('RespondentLastName', '')}".strip(),
        "respondent_address": "" if address == fill_fl401_pdf.ADDRESS_UNKNOWN else address,
        "respondent_dob": data.get("RespondentDOB") or "",
        "court_place": "" if court == "[court]" else court,
        "case_number": str(details.get("court_case_number") or "").strip(),
        "child_names": [n for n in names if n],
        "firm_name": firm_profile.load_profile().legal_rep_firm,
    }


def fill_standard_order(order_id: str, output: Path | str, facts: Mapping[str, Any], volume: str = "") -> dict[str, Any]:
    "The standard order ``order_id`` with every slot the ``facts`` settle filled; the report lists the rest."
    from documents import bracket_slots

    return bracket_slots.fill_document(standard_order(order_id, volume)["path"], output, facts)




def forms() -> dict[str, dict[str, Any]]:
    return {rec["id"]: {**rec, "path": _path(rec["file"])} for rec in load()["forms"]}


def form_blank(form: str) -> Path:
    try:
        return forms()[form]["path"]
    except KeyError:
        raise KeyError(f"no blank form {form!r}; known: {', '.join(forms())}") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    slots = sub.add_parser("slots")
    slots.add_argument("order_id")
    slots.add_argument("--volume", default="", help="Volume-1 or Volume-2, for a number both volumes hold")
    args = parser.parse_args(argv)
    if args.command == "list":
        for code, rec in house_orders().items():
            print(f"{code:6} house    {rec['title']}")
        for rec in standard_orders():
            print(f"{rec['id']:6} standard {rec['title']}  ({rec['volume']})")
        for form, rec in forms().items():
            print(f"{form:6} form     {rec['title']}")
        return 0
    print(json.dumps(describe_standard_order(args.order_id, args.volume), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
