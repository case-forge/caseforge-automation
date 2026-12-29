#!/usr/bin/env python3
"Back up the RAG corpus to OneDrive: a Qdrant collection snapshot"
import argparse
import datetime
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import backup_crypto
import graph_files
import ops_db

COLLECTION = "matter_documents_v1"


def _onedrive_folder() -> str:
    return os.environ.get("CASEFORGE_BACKUP_ONEDRIVE_FOLDER", "Company_Data/CaseForge-Auto-Backup")


def _qdrant_url() -> str:
    return os.environ.get("CASEFORGE_QDRANT_URL", "http://127.0.0.1:6333")


def compose_dir_for(*, override_env: str, container: str, fallback: "Path | None" = None) -> "Path":
    "The directory a backup runs `docker compose` from."
    from pathlib import Path

    override = os.environ.get(override_env, "").strip()
    if override:
        return Path(override)
    try:
        result = subprocess.run(
            ["docker", "inspect", container, "--format",
             '{{ index .Config.Labels "com.docker.compose.project.working_dir" }}'],
            capture_output=True, text=True, timeout=20, check=False,
        )
        found = result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        found = ""
    if found and Path(found).is_dir():
        return Path(found)
    if fallback is not None and Path(fallback).is_dir():
        return Path(fallback)
    raise RuntimeError(
        f"cannot find the compose project of container {container!r}: {override_env} is not set, "
        "the container is not running or has no compose label, and there is no fallback directory"
    )


def _utc_stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _qdrant_headers() -> dict:
    api_key = os.environ.get("CASEFORGE_QDRANT_API_KEY", "")
    return {"api-key": api_key} if api_key else {}


def _qdrant_curl_header_args() -> list:
    return [x for k, v in _qdrant_headers().items() for x in ("-H", f"{k}: {v}")]


def create_qdrant_snapshot() -> str:
    url = f"{_qdrant_url()}/collections/{COLLECTION}/snapshots"
    result = subprocess.run(
        ["curl", "-sf", "--max-time", "300", "-X", "POST", url, *_qdrant_curl_header_args()],
        capture_output=True, text=True, check=True,
        timeout=330,
    )
    return json.loads(result.stdout)["result"]["name"]


def download_qdrant_snapshot(name: str, dest: Path) -> None:
    url = f"{_qdrant_url()}/collections/{COLLECTION}/snapshots/{name}"
    subprocess.run(
        ["curl", "-sf", "--max-time", "300", "-o", str(dest), url, *_qdrant_curl_header_args()],
        check=True,
        timeout=330,
    )


def delete_qdrant_snapshot(name: str) -> None:
    url = f"{_qdrant_url()}/collections/{COLLECTION}/snapshots/{name}"
    subprocess.run(
        ["curl", "-sf", "--max-time", "60", "-X", "DELETE", url, *_qdrant_curl_header_args()],
        check=True,
        timeout=90,
    )


def backup_ops_db(dest: Path) -> None:
    "Safe copy of the whole local ops DB (onedrive_items, matter_onedrive_roots,"
    src_path = ops_db.resolve_ops_db_path()
    src = sqlite3.connect(str(src_path))
    dst = sqlite3.connect(str(dest))
    with dst:
        src.backup(dst)
    src.close()
    dst.close()


def ensure_onedrive_folder(folder: str) -> None:
    try:
        graph_files.list_children(folder)
    except Exception:
        parent, _, name = folder.rpartition("/")
        graph_files.create_folder(parent, name)


def _backup_ops_db(tmp_path: Path, folder: str, stamp: str) -> dict:
    local = tmp_path / f"ops-sqlite-{stamp}.sqlite3"
    backup_ops_db(local)
    plain_bytes = local.stat().st_size
    encrypted = backup_crypto.encrypt_file(local)
    ensure_onedrive_folder(folder)
    graph_files.upload(encrypted, f"{folder}/{encrypted.name}", conflict_behavior="replace")
    return {"ops_db_backup": encrypted.name, "ops_db_backup_bytes": plain_bytes}


def _backup_qdrant(tmp_path: Path, folder: str) -> dict:
    snapshot_name = create_qdrant_snapshot()
    local_snapshot = tmp_path / snapshot_name
    try:
        download_qdrant_snapshot(snapshot_name, local_snapshot)
    finally:
        delete_qdrant_snapshot(snapshot_name)
    plain_bytes = local_snapshot.stat().st_size
    encrypted = backup_crypto.encrypt_file(local_snapshot)
    ensure_onedrive_folder(folder)
    graph_files.upload(encrypted, f"{folder}/{encrypted.name}", conflict_behavior="replace")
    return {"qdrant_snapshot": encrypted.name, "qdrant_snapshot_bytes": plain_bytes}


def run() -> dict:
    "Back up the ops DB and the Qdrant collection as independent stores."
    folder = _onedrive_folder()
    result: dict = {"ok": False, "onedrive_folder": folder}
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="caseforge-qdrant-backup-") as tmp:
        tmp_path = Path(tmp)
        stamp = _utc_stamp()
        result["utc"] = stamp
        for store, step in (
            ("ops DB", lambda: _backup_ops_db(tmp_path, folder, stamp)),
        ):
            try:
                result.update(step())
            except Exception as exc:
                failures.append(f"{store}: {type(exc).__name__}: {exc}")
    if failures:
        raise RuntimeError("backup incomplete -- " + "; ".join(failures))
    result["ok"] = True
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    t0 = time.time()
    result = run()
    result["elapsed_s"] = round(time.time() - t0, 1)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
