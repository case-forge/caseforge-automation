#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))


def _fetch(names: list[str]) -> dict[str, str]:
    import load_kv_secrets as kv

    try:
        env = kv.build_env_map(kv.fetch_all_secrets(kv.DEFAULT_VAULT, use_cache=True))
    except SystemExit:
        print("[mcp_launch] a required Key Vault secret is missing; starting without it", file=sys.stderr)
        return {}
    return {name: env[name] for name in names if name in env}


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: mcp_launch.py <server file name> [args...]", file=sys.stderr)
        return 2
    server = Path(argv[0]).name
    script = HERE / server
    from vergil.child_env import MCP_SECRET_NEEDS, MCP_SECRETS_DIR_ENV, read_mcp_secrets

    if server not in MCP_SECRET_NEEDS or not script.is_file():
        print(f"[mcp_launch] unknown MCP server {server!r}", file=sys.stderr)
        return 2
    missing = [n for n in MCP_SECRET_NEEDS[server] if not os.environ.get(n)]
    secrets_dir = os.environ.get(MCP_SECRETS_DIR_ENV, "").strip()
    if missing and secrets_dir:
        found = read_mcp_secrets(secrets_dir, server)
        os.environ.update({n: found[n] for n in missing if n in found})
    elif missing:
        try:
            os.environ.update(_fetch(missing))
        except Exception as exc:
            print(f"[mcp_launch] Key Vault fetch failed ({type(exc).__name__}); starting anyway", file=sys.stderr)
    os.execv(sys.executable, [sys.executable, str(script), *argv[1:]])
    return 126


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
