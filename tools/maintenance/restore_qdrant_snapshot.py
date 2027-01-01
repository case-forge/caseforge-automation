#!/usr/bin/env python3
"Restore a `matter_documents_v1` Qdrant snapshot from OneDrive into a live instance."
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import firm_profile

COLLECTION = "matter_documents_v1"
DEFAULT_QDRANT = "http://127.0.0.1:6333"
DEFAULT_BACKUP_FOLDER = firm_profile.load_profile().backup_folder

SNAPSHOT_DATE_RE = re.compile(r"(?P<stamp>\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})\.snapshot(?:\.age)?$")
AGE_SUFFIX = ".age"


class QdrantUnreachable(RuntimeError):
    "Qdrant did not answer, or answered with an error other than 404: the state is unknown, not absent."


def _onedrive_folder() -> str:
    return os.environ.get("CASEFORGE_BACKUP_ONEDRIVE_FOLDER", DEFAULT_BACKUP_FOLDER)


def _qdrant_url() -> str:
    return os.environ.get("CASEFORGE_QDRANT_URL", DEFAULT_QDRANT)


def _qdrant_headers() -> dict:
    api_key = os.environ.get("CASEFORGE_QDRANT_API_KEY", "")
    return {"api-key": api_key} if api_key else {}


def _get_json(url: str, timeout: int = 20) -> dict | None:
    "GET a Qdrant URL: the JSON on success, None on a 404, and ``QdrantUnreachable`` on anything else."
    header_args = [x for k, v in _qdrant_headers().items() for x in ("-H", f"{k}: {v}")]
    try:
        result = subprocess.run(
            ["curl", "-sS", "--max-time", str(timeout), "-w", "\n%{http_code}", url, *header_args],
            capture_output=True, text=True, check=False,
            timeout=timeout + 15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise QdrantUnreachable(f"{url}: {exc}") from exc
    body, _, code = result.stdout.rpartition("\n")
    if result.returncode != 0:
        raise QdrantUnreachable(f"{url}: curl exit {result.returncode}: {result.stderr.strip()[:200]}")
    if code.strip() == "404":
        return None
    if not code.strip().startswith("2"):
        raise QdrantUnreachable(f"{url}: HTTP {code.strip()}")
    try:
        return json.loads(body)
    except ValueError as exc:
        raise QdrantUnreachable(f"{url}: not JSON") from exc


def collection_state(qdrant: str, collection: str) -> dict | None:
    "Current point count for `collection`, or None if it does not exist (a 404)."
    payload = _get_json(f"{qdrant}/collections/{collection}")
    if payload is None:
        return None
    return payload.get("result") or {}


def upload_snapshot(qdrant: str, collection: str, snapshot: Path, *, max_time: int) -> tuple[bool, str]:
    "POST a snapshot file into ``collection``: (True, Qdrant's answer) only on a 2xx with ``\"status\": \"ok\"``."
    api_key = os.environ.get("CASEFORGE_QDRANT_API_KEY", "")
    auth_header = ["-H", f"api-key: {api_key}"] if api_key else []
    try:
        result = subprocess.run(
            ["curl", "-sS", "--max-time", str(max_time), "-w", "\n%{http_code}", "-X", "POST",
             f"{qdrant}/collections/{collection}/snapshots/upload?priority=snapshot",
             *auth_header,
             "-H", "Content-Type: multipart/form-data",
             "-F", f"snapshot=@{snapshot}"],
            capture_output=True, text=True, check=False,
            timeout=max_time + 60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"upload call failed: {exc}"
    if result.returncode != 0:
        return False, f"upload call failed: curl exit {result.returncode}: {result.stderr.strip()[:300]}"
    body, _, code = result.stdout.rpartition("\n")
    code = code.strip()
    if not code.startswith("2"):
        return False, f"Qdrant refused the upload: HTTP {code}: {body.strip()[:300]}"
    try:
        status = json.loads(body).get("status")
    except (ValueError, AttributeError):
        status = None
    if status != "ok":
        return False, f"Qdrant did not confirm the upload: {body.strip()[:300]}"
    return True, body.strip()


def is_encrypted(name: str) -> bool:
    return str(name).endswith(AGE_SUFFIX)


def plain_snapshot(local: Path, identity: Path | None) -> Path:
    "The snapshot file to upload: ``local`` itself, or its decryption beside it when it is ``.age``."
    if not is_encrypted(local.name):
        return local
    if identity is None:
        raise ValueError(f"{local.name} is encrypted; pass --identity <age private key file>")
    import backup_crypto

    return backup_crypto.decrypt_file(local, identity, local.with_name(local.name[: -len(AGE_SUFFIX)]))


def remove_copy(path: Path, what: str) -> None:
    "Delete one of this run's own copies and say so. A copy that will not go is said out loud, never passed over."
    try:
        size = path.stat().st_size
        path.unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        print(f"[WARNING] could not delete the {what} at {path}: {exc}. Delete it by hand: it holds client text.")
        return
    print(f"[clean] deleted the {what} at {path} ({size / 1e6:.1f} MB)")


def restore_and_clean(qdrant: str, collection: str, local: Path, identity: Path | None, *, keep: bool, fetched: bool) -> int:
    "Decrypt if needed and upload ``local``: 0 once Qdrant has confirmed it, else the exit code. No decrypted copy is"
    decrypted = local.with_name(local.name[: -len(AGE_SUFFIX)]) if is_encrypted(local.name) else None
    try:
        try:
            upload = plain_snapshot(local, identity)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print(f"[fail] could not decrypt {local.name}: {exc}")
            return 4
        if upload != local:
            print(f"[decrypt] {upload.stat().st_size / 1e6:.1f} MB decrypted to {upload}")
        print("[restore] uploading into the live instance ...")
        ok, detail = upload_snapshot(qdrant, collection, upload, max_time=1800)
    finally:
        if decrypted is not None:
            remove_copy(decrypted, "decrypted copy")
    if not ok:
        print(f"[fail] {detail}")
        print(f"[keep] the download is still at {local}")
        return 4
    print(f"[restore] qdrant said: {detail}")
    if keep or not fetched:
        print(f"[keep] the download is still at {local}")
    else:
        remove_copy(local, "download")
    return 0


def newest_snapshot(items: list[dict]) -> dict | None:
    "Newest snapshot BY EMBEDDED DATE. See the module docstring for why."
    dated = [i for i in items if SNAPSHOT_DATE_RE.search(i.get("name", ""))]
    if not dated:
        return None
    dated.sort(key=lambda i: SNAPSHOT_DATE_RE.search(i["name"]).group("stamp"))
    return dated[-1]


def snapshot_point_estimate(item: dict) -> int | None:
    "Rough point count for a snapshot, inferred from its size."
    size = item.get("size")
    if not size:
        return None
    return int(size / 685_500_000 * 105_185)


def is_rollback(snapshot_points: int | None, live_points: int, stamp: str,
                today: str | None = None) -> bool:
    "Is restoring this snapshot a rollback rather than a refresh?"
    if snapshot_points is None or not live_points:
        return False
    if snapshot_points >= live_points * 0.95:
        return False
    today = today or datetime.date.today().isoformat()
    return not stamp.startswith(today)


def container_storage_is_encrypted(container: str, luks_mount: str) -> tuple[bool, str]:
    "Confirm a CONTAINERISED Qdrant bind-mounts /qdrant/storage under the LUKS mount."
    try:
        probe = subprocess.run(
            ["docker", "inspect", "-f", "{{range .Mounts}}{{.Destination}}={{.Source}};{{end}}", container],
            capture_output=True, text=True, check=False,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return False, f"container '{container}' not inspectable: docker inspect timed out"
    if probe.returncode != 0:
        return False, f"container '{container}' not inspectable: {probe.stderr.strip()}"
    for entry in probe.stdout.strip().split(";"):
        if not entry or "=" not in entry:
            continue
        dest, src = entry.split("=", 1)
        if dest.rstrip("/") == "/qdrant/storage":
            if src.startswith(luks_mount.rstrip("/") + "/"):
                return True, src
            return False, f"/qdrant/storage is bind-mounted from {src}, not under {luks_mount}"
    return False, f"container '{container}' has no bind mount at /qdrant/storage (named volume?)"


def storage_is_encrypted(qdrant_config_path: Path, luks_mount: str) -> tuple[bool, str]:
    "Confirm the instance stores under the LUKS mount before we write to it."
    if not qdrant_config_path.exists():
        return False, f"config not found at {qdrant_config_path}"
    text = qdrant_config_path.read_text()
    match = re.search(r"^\s*storage_path:\s*(\S+)", text, re.MULTILINE)
    if not match:
        return False, f"no storage_path in {qdrant_config_path}"
    path = match.group(1)
    if not path.startswith(luks_mount.rstrip("/") + "/"):
        return False, f"storage_path is {path}, which is not under {luks_mount}"
    return True, path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--restore-live", action="store_true",
                    help="actually restore into the live instance (default is to report only)")
    ap.add_argument("--force", action="store_true",
                    help="allow overwriting a collection that already holds points")
    ap.add_argument("--collection", default=COLLECTION)
    ap.add_argument("--qdrant", default=None, help="defaults to $CASEFORGE_QDRANT_URL or 127.0.0.1:6333")
    ap.add_argument("--luks-mount", default="/mnt/encrypted-data")
    ap.add_argument("--qdrant-config", default=os.path.expanduser("~/.local/share/qdrant/config/config.yaml"),
                    help="native install: path to the instance's own config.yaml")
    ap.add_argument("--container", default=None,
                    help="containerised install: container name to inspect for the /qdrant/storage bind mount "
                         "(use this instead of --qdrant-config, e.g. --container caseforge-qdrant)")
    ap.add_argument("--identity", type=Path, default=None,
                    help="age private key file, needed to restore an encrypted (.snapshot.age) backup")
    ap.add_argument("--keep", action="store_true",
                    help="keep the downloaded snapshot after a restore that worked (the decrypted copy always goes)")
    ap.add_argument("--dest-dir", default=None,
                    help="where to stage the download; defaults to <luks-mount>/restore")
    args = ap.parse_args()

    qdrant = args.qdrant or _qdrant_url()
    dest_dir = Path(args.dest_dir or (Path(args.luks_mount) / "restore"))

    import graph_files

    try:
        existing = collection_state(qdrant, args.collection)
    except QdrantUnreachable as exc:
        print(f"[fail] cannot read the target collection, so it is not treated as empty: {exc}")
        return 7
    if existing is None:
        print(f"[state] collection '{args.collection}' does not exist on {qdrant}")
        existing_points = 0
    else:
        existing_points = existing.get("points_count", 0)
        print(f"[state] collection '{args.collection}': {existing_points} points, status={existing.get('status')}")

    folder = _onedrive_folder()
    items = graph_files.list_children(folder).get("value", [])
    latest = newest_snapshot(items)
    if latest is None:
        print(f"[fail] no snapshots matching the expected name pattern in {folder}")
        return 1

    stamp = SNAPSHOT_DATE_RE.search(latest["name"]).group("stamp")
    size_mb = latest.get("size", 0) / 1e6
    print(f"[snapshot] newest by date is {latest['name']} ({size_mb:.1f} MB, {stamp})")
    encrypted = is_encrypted(latest["name"])
    if encrypted:
        print("[snapshot] it is age-encrypted; --restore-live needs --identity <private key file>")

    if not args.restore_live:
        print("[list] report only. Re-run with --restore-live to restore.")
        return 0

    if encrypted and (args.identity is None or not args.identity.is_file()):
        print("[refuse] the snapshot is encrypted and no readable --identity key file was given.")
        return 8

    if args.container:
        ok, detail = container_storage_is_encrypted(args.container, args.luks_mount)
    else:
        ok, detail = storage_is_encrypted(Path(args.qdrant_config), args.luks_mount)
    if not ok:
        print(f"[refuse] target storage is not confirmed encrypted: {detail}")
        print("[refuse] restoring the whole RAG corpus onto unencrypted disk defeats roles/luks_data_volume.")
        return 2
    print(f"[ok] target stores on {detail} (under {args.luks_mount})")

    if existing_points > 0 and not args.force:
        print(f"[refuse] '{args.collection}' already holds {existing_points} points and a restore REPLACES it.")
        print("[refuse] pass --force if overwriting is genuinely what you want.")
        return 3

    snapshot_points = snapshot_point_estimate(latest)
    if is_rollback(snapshot_points, existing_points, stamp):
        print(f"[WARNING] this snapshot is BOTH older than today and smaller than the "
              f"live collection (~{snapshot_points} vs {existing_points}).")
        print("[WARNING] that combination is a ROLLBACK, not a refresh -- check the date.")

    dest_dir.mkdir(parents=True, exist_ok=True)

    need = int(latest.get("size", 0)) * (4 if encrypted else 3)
    free = shutil.disk_usage(dest_dir).free
    if free < need:
        print(f"[refuse] need ~{need/1e9:.1f} GB free for a safe restore "
              f"(snapshot x{4 if encrypted else 3}), only {free/1e9:.1f} GB available on {dest_dir}")
        return 6
    print(f"[ok] {free/1e9:.1f} GB free, need ~{need/1e9:.1f} GB")

    local = dest_dir / latest["name"]
    fetched = not (local.exists() and local.stat().st_size == latest.get("size"))
    if not fetched:
        print(f"[download] already present at {local}")
    else:
        print(f"[download] fetching to {local} ...")
        graph_files.download(f"{folder}/{latest['name']}", local)
    print(f"[download] {local.stat().st_size / 1e6:.1f} MB on disk")

    code = restore_and_clean(qdrant, args.collection, local, args.identity, keep=args.keep, fetched=fetched)
    if code:
        return code

    try:
        after = collection_state(qdrant, args.collection)
    except QdrantUnreachable as exc:
        print(f"[fail] cannot read the collection after the restore: {exc}")
        return 5
    if after is None:
        print("[fail] collection missing after restore")
        return 5
    print(f"[verify] now {after.get('points_count')} points, status={after.get('status')}")
    print("[verify] 'yellow' immediately after a restore is normal -- the optimizer is still")
    print("[verify] building; re-check for 'green' shortly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
