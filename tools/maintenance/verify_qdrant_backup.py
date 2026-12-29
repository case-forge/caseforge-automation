#!/usr/bin/env python3
"Prove the nightly Qdrant backup is actually restorable."
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import firm_profile
try:
    import restore_qdrant_snapshot as rqs
except ImportError:
    from maintenance import restore_qdrant_snapshot as rqs

COLLECTION = "matter_documents_v1"
DEFAULT_BACKUP_FOLDER = firm_profile.load_profile().backup_folder

VERIFY_HTTP_PORT = 6433
VERIFY_CONTAINER = "caseforge-qdrant-verify"
VERIFY_VOLUME = "caseforge-qdrant-verify-storage"

MIN_COMPLETENESS = 0.90


def evaluate_restore(source: dict, restored: dict) -> dict:
    "Decide whether a restored snapshot proves the backup is usable."
    restored_count = restored.get("points_count") or 0
    source_count = source.get("points_count") or 0
    vectors_match = restored.get("vectors") == source.get("vectors")

    completeness = (restored_count / source_count) if source_count else 0.0
    points_plausible = restored_count > 0 and completeness >= MIN_COMPLETENESS
    points_exceed_source = restored_count > source_count

    return {
        "completeness": round(completeness, 4),
        "min_completeness": MIN_COMPLETENESS,
        "points_plausible": points_plausible,
        "points_exceed_source": points_exceed_source,
        "vectors_match": vectors_match,
        "ok": bool(points_plausible and vectors_match and not points_exceed_source),
    }

VERIFY_IMAGE = "qdrant/qdrant:v1.18.3"


def _onedrive_folder() -> str:
    import os

    return os.environ.get("CASEFORGE_BACKUP_ONEDRIVE_FOLDER", DEFAULT_BACKUP_FOLDER)


def latest_snapshot(folder: str) -> dict:
    "Newest snapshot (``.snapshot`` or encrypted ``.snapshot.age``) in the backup folder, by OneDrive's own mtime."
    import graph_files

    listing = graph_files.list_children(folder)
    entries = [
        item
        for item in listing.get("value", [])
        if item.get("name", "").endswith((".snapshot", ".snapshot" + rqs.AGE_SUFFIX))
    ]
    if not entries:
        raise SystemExit(
            f"No .snapshot files found in OneDrive folder {folder!r}. "
            "That is itself a finding: the nightly backup reports success, so "
            "either it is writing somewhere else or it is not writing at all."
        )
    entries.sort(key=lambda item: item.get("lastModifiedDateTime", ""), reverse=True)
    return entries[0]


def source_fingerprint(qdrant_url: str) -> dict:
    "Point count + vector config of the LIVE collection, for comparison."
    import os

    api_key = os.environ.get("CASEFORGE_QDRANT_API_KEY", "")
    header_args = ["-H", f"api-key: {api_key}"] if api_key else []
    run = subprocess.run(
        ["curl", "-sf", "--max-time", "15", f"{qdrant_url}/collections/{COLLECTION}", *header_args],
        capture_output=True, text=True, check=True,
        timeout=30,
    )
    result = json.loads(run.stdout)["result"]
    return {
        "points_count": result.get("points_count"),
        "vectors": result.get("config", {}).get("params", {}).get("vectors"),
    }


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def _wait_ready(url: str, attempts: int = 40) -> None:
    for _ in range(attempts):
        try:
            subprocess.run(
                ["curl", "-sf", "--max-time", "3", f"{url}/collections"],
                capture_output=True, check=True,
                timeout=10,
            )
            return
        except Exception:
            pass
        time.sleep(2)
    raise SystemExit(f"Throwaway Qdrant at {url} never became ready.")


def teardown() -> None:
    "Remove the throwaway container and its volume. Safe to call twice."
    _run(["docker", "rm", "-f", VERIFY_CONTAINER])
    _run(["docker", "volume", "rm", "-f", VERIFY_VOLUME])


def verify(source_qdrant_url: str, keep: bool = False, identity: Path | None = None) -> dict:
    import graph_files

    folder = _onedrive_folder()
    newest = latest_snapshot(folder)
    size_mb = (newest.get("size") or 0) / (1024 * 1024)
    print(f"latest snapshot : {newest['name']} ({size_mb:.0f}MB)")
    if rqs.is_encrypted(newest["name"]) and (identity is None or not identity.is_file()):
        raise SystemExit(
            f"{newest['name']} is encrypted: pass --identity <age private key file>. "
            "An older plain snapshot is not checked instead; that would pass on a stale backup."
        )

    source = source_fingerprint(source_qdrant_url)
    print(f"source          : {source['points_count']} points, {source['vectors']}")

    verify_url = f"http://127.0.0.1:{VERIFY_HTTP_PORT}"

    with tempfile.TemporaryDirectory(prefix="qdrant-verify-") as tmp:
        local = Path(tmp) / newest["name"]
        print("downloading snapshot from OneDrive ...")
        graph_files.download(f"{folder}/{newest['name']}", local)
        print(f"downloaded      : {local.stat().st_size / (1024 * 1024):.0f}MB")
        upload = rqs.plain_snapshot(local, identity)
        if upload != local:
            local.unlink()
            print(f"decrypted       : {upload.stat().st_size / (1024 * 1024):.0f}MB")

        try:
            teardown()
            print("starting throwaway qdrant ...")
            started = _run(
                [
                    "docker", "run", "-d",
                    "--name", VERIFY_CONTAINER,
                    "-v", f"{VERIFY_VOLUME}:/qdrant/storage",
                    "-p", f"127.0.0.1:{VERIFY_HTTP_PORT}:6333",
                    VERIFY_IMAGE,
                ]
            )
            if started.returncode != 0:
                raise SystemExit(f"could not start throwaway qdrant: {started.stderr.strip()}")

            _wait_ready(verify_url)

            print("restoring snapshot ...")
            ok, detail = rqs.upload_snapshot(verify_url, COLLECTION, upload, max_time=900)
            if not ok:
                raise SystemExit(f"restore call failed: {detail}")

            restored_fp = source_fingerprint(verify_url)
            print(f"restored        : {restored_fp['points_count']} points, {restored_fp['vectors']}")

            verdict = evaluate_restore(source, restored_fp)
            return {
                "snapshot": newest["name"],
                "snapshot_size_mb": round(size_mb),
                "source": source,
                "restored": restored_fp,
                **verdict,
            }
        finally:
            if keep:
                print(
                    f"--keep given: leaving {VERIFY_CONTAINER} up on port "
                    f"{VERIFY_HTTP_PORT}. Remove it yourself when done."
                )
            else:
                teardown()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-qdrant",
        default="http://127.0.0.1:6333",
        help="Live Qdrant to compare against (default: %(default)s).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what a real run would need and change nothing.",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="Leave the throwaway container up for inspection instead of removing it.",
    )
    parser.add_argument(
        "--identity",
        type=Path,
        default=None,
        help="age private key file, needed when the newest snapshot is encrypted (.snapshot.age).",
    )
    args = parser.parse_args()

    if args.dry_run:
        folder = _onedrive_folder()
        newest = latest_snapshot(folder)
        size_mb = (newest.get("size") or 0) / (1024 * 1024)
        print(f"latest snapshot : {newest['name']} ({size_mb:.0f}MB)")
        if rqs.is_encrypted(newest["name"]):
            print("encrypted       : yes; a real run needs --identity <age private key file>")
        print(f"would need      : ~{size_mb * 2 / 1024:.1f}GB free disk "
              f"(download + restored volume) and a {VERIFY_IMAGE} container")
        print(f"would bind      : 127.0.0.1:{VERIFY_HTTP_PORT} (never 6333)")
        print("nothing changed (--dry-run)")
        return

    result = verify(args.source_qdrant, keep=args.keep, identity=args.identity)
    print()
    print(json.dumps(result, indent=2))
    if not result["ok"]:
        raise SystemExit(
            "BACKUP VERIFICATION FAILED -- restored collection does not match source."
        )
    print("\nOK: backup restores and matches the live collection.")


if __name__ == "__main__":
    main()
