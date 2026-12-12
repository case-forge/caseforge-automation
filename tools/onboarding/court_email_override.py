
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Iterable

_TOOLS_DIR = str(Path(__file__).resolve().parents[1])
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

CONFIG_PATH: Path | None = None
_NUMBER = re.compile(r"^[A-Za-z]{2}\d{2}([FPfp])\d+")
CHILDREN_ORDERS = frozenset({"PSO", "CAO", "SIO"})


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", str(text or "").lower()) if w]


def load(path: Path | None = None) -> list[dict[str, Any]]:
    from counsel import omni_list

    rows = []
    for row in omni_list.court_rules("email", path or CONFIG_PATH) or []:
        if row.get("match") and row.get("default"):
            rows.append(row)
    return rows


def _entry(court_name: str, path: Path | None) -> dict[str, Any] | None:
    words = _words(court_name)
    for row in load(path):
        for wanted in row["match"]:
            n = len(wanted)
            if any(words[i : i + n] == wanted for i in range(len(words) - n + 1)):
                return row
    return None


def kinds(case_numbers: Iterable[str]) -> set[str]:
    found = set()
    for number in case_numbers:
        m = _NUMBER.match(str(number or "").strip())
        if m:
            found.add(m.group(1).upper())
    return found


def address_for(
    court_name: str,
    case_numbers: Iterable[str],
    order_codes: Iterable[str] | None = None,
    *,
    path: Path | None = None,
) -> tuple[str, str] | None:
    row = _entry(court_name, path)
    if not row:
        return None
    present = kinds(case_numbers)
    family_only = str(row.get("family_only") or "")
    if family_only and present == {"F"}:
        pick, why = family_only, "only a family law (F) case number"
    elif family_only and not present and order_codes is not None and set(order_codes) and not (set(order_codes) & CHILDREN_ORDERS):
        pick, why = family_only, "no case number yet, and the orders sought are domestic abuse orders only"
    else:
        pick, why = str(row["default"]), "the court's address for everything else"
    return pick, f"Court override for {row['name']} (since {row.get('since', '')}): {why}."


def main(argv: list[str] | None = None) -> int:
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        for row in load():
            print(f"{row['name']}: default {row['default']}" + (f", F only {row['family_only']}" if row.get("family_only") else ""))
        return 0
    found = address_for(args[0], args[1:])
    print(found[0] + "  " + found[1] if found else "no override")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
