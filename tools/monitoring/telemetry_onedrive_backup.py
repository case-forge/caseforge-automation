#!/usr/bin/env python3
"Back up this host's telemetry/ directory to OneDrive."
import argparse
import datetime
import json
import socket
import sys
import tarfile
import tempfile
import time
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import backup_crypto
import graph_files
from rag.qdrant_snapshot_backup import _onedrive_folder, ensure_onedrive_folder

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _utc_stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def tar_telemetry(dest: Path, telemetry_dir: Path | None = None) -> None:
    source = (telemetry_dir or REPO_ROOT / "telemetry").resolve()
    with tarfile.open(dest, "w:gz") as tf:
        tf.add(source, arcname="telemetry")


def run() -> dict:
    folder = _onedrive_folder()
    hostname = socket.gethostname()
    with tempfile.TemporaryDirectory(prefix="caseforge-telemetry-backup-") as tmp:
        tmp_path = Path(tmp)
        stamp = _utc_stamp()

        archive = tmp_path / f"telemetry-{hostname}-{stamp}.tar.gz"
        tar_telemetry(archive)

        plain_bytes = archive.stat().st_size
        encrypted = backup_crypto.encrypt_file(archive)

        ensure_onedrive_folder(folder)
        graph_files.upload(encrypted, f"{folder}/{encrypted.name}", conflict_behavior="replace")

        return {
            "ok": True,
            "hostname": hostname,
            "archive": encrypted.name,
            "archive_bytes": plain_bytes,
            "onedrive_folder": folder,
            "utc": stamp,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    t0 = time.time()
    result = run()
    result["elapsed_seconds"] = round(time.time() - t0, 1)
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
