#!/usr/bin/env python3
"Owner-facing switch for the local llama.cpp backend (MODEL_SMALL / MODEL_LARGE)."
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import model_backend

DEFAULT_ENV_FILE = REPO_ROOT / ".secrets" / "caseforge-env"
BLOCK_START = "# --- BEGIN model_switch (tools/model/model_switch.py) ---"
BLOCK_END = "# --- END model_switch ---"
ROLE_ENV_VARS = {
    "small": "CASEFORGE_MODEL_BACKEND_SMALL",
    "large": "CASEFORGE_MODEL_BACKEND_LARGE",
}
ROLES_ARG = {"small": "small", "large": "large"}


def _roles_for(arg: str) -> list[str]:
    if arg == "both":
        return ["small", "large"]
    return [ROLES_ARG[arg]]


def _read_env_file(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _current_override(text: str, env_var: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(f"export {env_var}="):
            return stripped.split("=", 1)[1].strip().strip("'\"")
    return ""


def _upsert_block(text: str, lines: list[str]) -> str:
    start = text.find(BLOCK_START)
    end = text.find(BLOCK_END)
    block = "\n".join([BLOCK_START, *lines, BLOCK_END])
    if start != -1 and end != -1:
        return text[:start] + block + text[end + len(BLOCK_END):]
    sep = "\n" if text and not text.endswith("\n") else ""
    return text + sep + "\n" + block + "\n"


def _remove_from_block(text: str, env_var: str) -> str:
    start = text.find(BLOCK_START)
    end = text.find(BLOCK_END)
    if start == -1 or end == -1:
        return text
    inner = text[start + len(BLOCK_START):end]
    kept = [
        line for line in inner.splitlines()
        if line.strip() and not line.strip().startswith(f"export {env_var}=")
    ]
    if not kept:
        return text[:start] + text[end + len(BLOCK_END):].lstrip("\n")
    block = "\n".join([BLOCK_START, *kept, BLOCK_END])
    return text[:start] + block + text[end + len(BLOCK_END):]


def status(env_file: Path) -> int:
    text = _read_env_file(env_file)
    print(f"Env file: {env_file} ({'exists' if env_file.exists() else 'missing'})")
    print(f"Primary backend (CASEFORGE_MODEL_BACKEND, process env): {model_backend.primary_backend()}")
    print()
    for role, env_var in ROLE_ENV_VARS.items():
        override = _current_override(text, env_var)
        effective = override or model_backend.primary_backend()
        model_id = model_backend.model_for_role(role, backend=effective)
        print(f"[{role}] {env_var}={override or '(unset)'} -> effective backend: {effective} ({model_id})")
    print()
    probe = model_backend.probe_llamacpp_backend()
    state = "reachable" if probe.get("reachable") else "unreachable"
    print(f"llamacpp host {probe.get('host')}: {state}" + (f" ({probe.get('error')})" if not probe.get("reachable") else ""))
    return 0


def enable(env_file: Path, roles: list[str]) -> int:
    probe = model_backend.probe_llamacpp_backend()
    if not probe.get("reachable"):
        print(
            f"WARNING: llamacpp host {probe.get('host')} is not reachable right now "
            f"({probe.get('error')}). Switching the override on anyway — calls will "
            "fail over to the fallback chain until the host is back.",
            file=sys.stderr,
        )
    print(
        "WARNING: llama.cpp (Qwen) is a local, smaller model. It may not be smart "
        "enough for the task you want — this is meant as explicit, owner-directed "
        "quota relief, not a general substitute for the hosted models.",
        file=sys.stderr,
    )
    text = _read_env_file(env_file)
    lines = [f"export {ROLE_ENV_VARS[role]}='llamacpp'" for role in roles]
    text = _upsert_block(text, lines)
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(text, encoding="utf-8")
    for role in roles:
        print(f"[{role}] {ROLE_ENV_VARS[role]}=llamacpp written to {env_file}")
    print(
        "This only takes effect for processes that source this file (cron/services) "
        "on their next run — restart the relevant service to pick it up now. It does "
        "not change this or any already-running interactive session."
    )
    return 0


def disable(env_file: Path, roles: list[str]) -> int:
    text = _read_env_file(env_file)
    for role in roles:
        text = _remove_from_block(text, ROLE_ENV_VARS[role])
    env_file.write_text(text, encoding="utf-8")
    for role in roles:
        print(f"[{role}] {ROLE_ENV_VARS[role]} override removed from {env_file} (reverts to CASEFORGE_MODEL_BACKEND / the default)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE), help="Env file to edit (default: .secrets/caseforge-env)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show effective backend per role and llamacpp reachability")
    p_on = sub.add_parser("enable", help="Switch a role to the local llamacpp backend")
    p_on.add_argument("role", choices=["small", "large", "both"])
    p_off = sub.add_parser("disable", help="Remove the local-backend override for a role (reverts to the default backend)")
    p_off.add_argument("role", choices=["small", "large", "both"])
    args = parser.parse_args(argv)

    env_file = Path(args.env_file)
    if args.cmd == "status":
        return status(env_file)
    if args.cmd == "enable":
        return enable(env_file, _roles_for(args.role))
    if args.cmd == "disable":
        return disable(env_file, _roles_for(args.role))
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
