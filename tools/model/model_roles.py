#!/usr/bin/env python3
"Show or change which model serves each role (``runtime-data/model-roles.env``)."
from __future__ import annotations

import argparse
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import model_registry


def _row(role: str) -> tuple[str, str, str]:
    try:
        model, source = model_registry.resolve(role, model_registry.OPENROUTER)
    except model_registry.ModelRoleError:
        return role, "", "MISSING"
    return role, model, source


def cmd_list() -> int:
    rows = [_row(role) for role in model_registry.ROLES]
    width = max(len(role) for role, _, _ in rows)
    for role, model, source in rows:
        print(f"{role:<{width}}  {model or '-':<44}  {source}")
    return 1 if any(source == "MISSING" for _, _, source in rows) else 0


def cmd_get(role: str) -> int:
    if role not in model_registry.ROLE_TIERS:
        print(f"unknown role {role!r}; run `list` for the roles", file=sys.stderr)
        return 2
    _, model, source = _row(role)
    print(f"{role}  {model or '-'}  {source}")
    return 0 if model else 1


def cmd_set(role: str, model: str) -> int:
    try:
        path = model_registry.set_role(role, model)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"{role} -> {model.strip()}  ({path})")
    _, effective, source = _row(role)
    if source.startswith("env:"):
        print(f"note: {source} is set in this environment and overrides the file for processes that have it", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="every role with its effective model and source")
    p_get = sub.add_parser("get", help="one role's effective model and source")
    p_get.add_argument("role")
    p_set = sub.add_parser("set", help="write a role's model into the registry file")
    p_set.add_argument("role")
    p_set.add_argument("model")
    args = parser.parse_args(argv)
    if args.cmd == "list":
        return cmd_list()
    if args.cmd == "get":
        return cmd_get(args.role)
    return cmd_set(args.role, args.model)


if __name__ == "__main__":
    raise SystemExit(main())
