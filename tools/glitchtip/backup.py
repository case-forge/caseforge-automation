#!/usr/bin/env python3
"Back up GlitchTip's Postgres (error/exception history for caseforge-client-viewer,"
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import backup_crypto
import graph_files
from rag.qdrant_snapshot_backup import (
    _onedrive_folder,
    _utc_stamp,
    compose_dir_for,
    ensure_onedrive_folder,
)


def _compose_dir() -> Path:
    return compose_dir_for(
        override_env="CASEFORGE_GLITCHTIP_COMPOSE_DIR", container="glitchtip-postgres-1", fallback=Path("/opt/caseforge-glitchtip")
    )


def _compose(*args: str, stdout=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=_compose_dir(),
        stdout=stdout,
        check=True,
        timeout=1800,
    )


def dump_postgres(dest: Path) -> None:
    with dest.open("wb") as fh:
        _compose(
            "exec", "-T", "-u", "postgres", "postgres",
            "pg_dump", "-U", "glitchtip", "-d", "glitchtip", "--no-owner",
            stdout=fh,
        )


def run() -> dict:
    import tempfile

    folder = _onedrive_folder()
    with tempfile.TemporaryDirectory(prefix="caseforge-glitchtip-backup-") as tmp:
        tmp_path = Path(tmp)
        stamp = _utc_stamp()

        db_dump = tmp_path / f"glitchtip-pgdump-{stamp}.sql"
        dump_postgres(db_dump)

        plain_bytes = db_dump.stat().st_size
        encrypted = backup_crypto.encrypt_file(db_dump)

        ensure_onedrive_folder(folder)
        graph_files.upload(encrypted, f"{folder}/{encrypted.name}", conflict_behavior="replace")

        return {
            "ok": True,
            "pg_dump": encrypted.name,
            "pg_dump_bytes": plain_bytes,
            "onedrive_folder": folder,
            "utc": stamp,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    t0 = time.time()
    result = run()
    result["elapsed_s"] = round(time.time() - t0, 1)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
