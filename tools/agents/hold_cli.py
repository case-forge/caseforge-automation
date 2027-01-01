from __future__ import annotations

import argparse
import json
from typing import Any, Callable


def run(
    argv: list[str] | None,
    doc: str,
    *,
    set_hold: Callable[..., dict[str, Any]],
    release: Callable[..., dict[str, Any]],
    is_held: Callable[[], tuple[bool, str]],
    hold_path: Callable[[], Any],
) -> int:
    parser = argparse.ArgumentParser(description=doc.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    hold = sub.add_parser("hold")
    hold.add_argument("--reason", required=True)
    sub.add_parser("release")
    args = parser.parse_args(argv)

    if args.command == "hold":
        print(json.dumps(set_hold(reason=args.reason), indent=2))
    elif args.command == "release":
        print(json.dumps(release(), indent=2))
    else:
        held, reason = is_held()
        print(json.dumps({"held": held, "reason": reason, "path": str(hold_path())}, indent=2))
    return 0
