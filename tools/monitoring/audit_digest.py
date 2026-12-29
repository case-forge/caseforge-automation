#!/usr/bin/env python3
"Amadioha: anchor our audit logs in a locked Azure blob container, as hash-chained digests."

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import socket
import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import atomic_json

REPO_ROOT = TOOLS_DIR.parent
DEFAULT_CONFIG = REPO_ROOT / "runtime-data" / "audit-digest.json"
GENESIS = "0" * 64
MAX_RECORD_BYTES = 64 * 1024
MAX_SOURCES = 64
MAX_FILE_BYTES_PER_RUN = 256 * 1024 * 1024
MAX_ROWS_PER_RUN = 100_000
_CHUNK = 1024 * 1024
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def record_hash(record: dict) -> str:
    return sha256_hex(canonical({k: v for k, v in record.items() if k != "hash"}))


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(when: dt.datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")




def _resolve_file(src: dict) -> Path:
    path = Path(str(src["path"]))
    return path if path.is_absolute() else REPO_ROOT / path


def _resolve_db(src: dict) -> Path | None:
    named = str(src.get("db", "ops"))
    if named != "ops":
        raise ValueError("only the ops database is supported")
    override = os.environ.get("AUDIT_DIGEST_DB", "").strip()
    if override:
        return Path(override)
    import ops_db

    return ops_db.configured_ops_db_path()


def hash_file_range(path: Path, start: int, end: int) -> tuple[str, int]:
    "SHA-256 of bytes [start, end) and the number of lines in them."
    digest = hashlib.sha256()
    lines = 0
    with open(path, "rb") as handle:
        handle.seek(start)
        left = end - start
        while left > 0:
            chunk = handle.read(min(_CHUNK, left))
            if not chunk:
                break
            digest.update(chunk)
            lines += chunk.count(b"\n")
            left -= len(chunk)
    return digest.hexdigest(), lines


def _complete_end(path: Path, start: int, size: int) -> int:
    "The end of the last whole line in [start, min(size, start + cap)): a half-written line waits for the next run."
    stop = min(size, start + MAX_FILE_BYTES_PER_RUN)
    end = start
    with open(path, "rb") as handle:
        handle.seek(start)
        pos = start
        while pos < stop:
            chunk = handle.read(min(_CHUNK, stop - pos))
            if not chunk:
                break
            cut = chunk.rfind(b"\n")
            if cut >= 0:
                end = pos + cut + 1
            pos += len(chunk)
    return end


def file_segment(src: dict, mark: dict) -> tuple[dict, dict] | None:
    path = _resolve_file(src)
    if not path.is_file():
        return None
    size = path.stat().st_size
    start = int(mark.get("to", 0))
    shrunk = size < start
    if shrunk:
        start = 0
    end = _complete_end(path, start, size)
    if end <= start and not shrunk:
        return None
    digest, lines = hash_file_range(path, start, end)
    segment = {"source": src["name"], "kind": "file", "from": start, "to": end, "count": lines, "sha256": digest}
    if shrunk:
        segment["shrunk"] = True
    return segment, {"to": end}


def _row_digest(rows, digest) -> tuple[int, int]:
    count = 0
    last = 0
    for key, values in rows:
        digest.update(str(key).encode() + b":" + canonical(values) + b"\n")
        count += 1
        last = key
    return count, last


def _table_rows(db: Path, table: str, after: int, upto: int | None, limit: int):
    if not _NAME_RE.match(table):
        raise ValueError("bad table name")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        if not conn.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone():
            return
        sql = f'select rowid as "__k", * from "{table}" where rowid > ?'
        args: list[Any] = [after]
        if upto is not None:
            sql += " and rowid <= ?"
            args.append(upto)
        sql += " order by rowid limit ?"
        args.append(limit)
        cursor = conn.execute(sql, args)
        names = [d[0] for d in cursor.description][1:]
        for row in cursor:
            yield row[0], dict(zip(names, row[1:]))
    finally:
        conn.close()


def hash_table_range(db: Path, table: str, after: int, upto: int) -> tuple[str, int]:
    digest = hashlib.sha256()
    count, _ = _row_digest(_table_rows(db, table, after, upto, MAX_ROWS_PER_RUN * 10), digest)
    return digest.hexdigest(), count


def table_segment(src: dict, mark: dict) -> tuple[dict, dict] | None:
    db = _resolve_db(src)
    if db is None or not Path(db).exists():
        return None
    after = int(mark.get("to", 0))
    digest = hashlib.sha256()
    count, last = _row_digest(_table_rows(Path(db), str(src["table"]), after, None, MAX_ROWS_PER_RUN), digest)
    if not count:
        return None
    segment = {"source": src["name"], "kind": "table", "from": after, "to": last, "count": count, "sha256": digest.hexdigest()}
    return segment, {"to": last}


SEGMENTS: dict[str, Callable[[dict, dict], tuple[dict, dict] | None]] = {"file": file_segment, "table": table_segment}




def load_config(path: Path | str = DEFAULT_CONFIG) -> dict:
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    sources = config.get("sources") or []
    if len(sources) > MAX_SOURCES:
        raise ValueError("too many sources")
    names = [s["name"] for s in sources]
    if len(set(names)) != len(names):
        raise ValueError("source names must be unique")
    for src in sources:
        if src.get("kind") not in SEGMENTS:
            raise ValueError(f"unknown source kind: {src.get('kind')}")
    return config


def load_state(path: Path) -> dict:
    state = atomic_json.read_json_strict(path, default=None)
    return state if isinstance(state, dict) else {"seq": 0, "head": GENESIS, "marks": {}, "last_upload_utc": None}


def blob_name(host: str, seq: int) -> str:
    return f"{host}/{seq:010d}.json"


def run(config: dict, state_path: Path, upload: Callable[[str, bytes], None], *, now: dt.datetime | None = None,
        host: str | None = None, dry_run: bool = False) -> dict:
    "One pass: hash what is new, upload one record if there is anything (or a heartbeat is due), then save state."
    now = now or utc_now()
    host = host or socket.gethostname()
    state = load_state(state_path)
    segments: list[dict] = []
    marks = dict(state.get("marks", {}))
    errors: list[str] = []
    for src in config["sources"]:
        try:
            found = SEGMENTS[src["kind"]](src, marks.get(src["name"], {}))
        except Exception as exc:
            errors.append(f"{src['name']}: {type(exc).__name__}")
            continue
        if found:
            segments.append(found[0])
            marks[src["name"]] = found[1]
    last = state.get("last_upload_utc")
    heartbeat_due = last is None or (now - dt.datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
                                     >= dt.timedelta(minutes=int(config.get("heartbeat_minutes", 60))))
    result: dict[str, Any] = {"segments": len(segments), "uploaded": 0, "errors": errors, "seq": state["seq"]}
    if not segments and not heartbeat_due:
        return result
    record = {"v": 1, "host": host, "seq": int(state["seq"]) + 1, "utc": _iso(now), "prev": state["head"], "segments": segments}
    record["hash"] = record_hash(record)
    body = canonical(record)
    if len(body) > MAX_RECORD_BYTES:
        raise ValueError("record too large; refusing to write to a locked container")
    if dry_run:
        result["would_write"] = blob_name(host, record["seq"])
        return result
    upload(blob_name(host, record["seq"]), body)
    atomic_json.atomic_write_json(state_path, {"seq": record["seq"], "head": record["hash"], "marks": marks, "last_upload_utc": record["utc"]})
    result.update(uploaded=1, seq=record["seq"])
    return result


def verify(config: dict, names: list[str], read: Callable[[str], bytes], *, check_local: bool = True) -> dict:
    "Check the stored chain is unbroken and, where the local sources are still there, that they still match it."
    sources = {s["name"]: s for s in config["sources"]}
    problems: list[str] = []
    prev_hash = None
    prev_seq = None
    checked = 0
    for name in sorted(names):
        record = json.loads(read(name))
        checked += 1
        seq = record.get("seq")
        if record_hash(record) != record.get("hash"):
            problems.append(f"seq {seq}: the record's own hash does not match its content")
        if prev_hash is not None and (record.get("prev") != prev_hash or seq != prev_seq + 1):
            problems.append(f"seq {seq}: does not follow the record before it (gap, reorder or removal)")
        prev_hash, prev_seq = record.get("hash"), seq
        if not check_local:
            continue
        for seg in record.get("segments", []):
            src = sources.get(seg.get("source"))
            if src is None or seg.get("shrunk"):
                continue
            try:
                if seg["kind"] == "file":
                    path = _resolve_file(src)
                    if not path.is_file() or path.stat().st_size < seg["to"]:
                        problems.append(f"seq {seq}: {seg['source']} is shorter than when it was recorded")
                        continue
                    digest, _ = hash_file_range(path, seg["from"], seg["to"])
                else:
                    db = _resolve_db(src)
                    digest, _ = hash_table_range(Path(db), str(src["table"]), seg["from"], seg["to"])
            except Exception as exc:
                problems.append(f"seq {seq}: {seg['source']} could not be re-read ({type(exc).__name__})")
                continue
            if digest != seg["sha256"]:
                problems.append(f"seq {seq}: {seg['source']} {seg['from']}-{seg['to']} no longer matches what was recorded")
    return {"records": checked, "problems": problems, "ok": not problems}




def _container_client(config: dict):
    from azure.identity import AzureCliCredential, ChainedTokenCredential, EnvironmentCredential
    from azure.storage.blob import BlobServiceClient

    credential = ChainedTokenCredential(EnvironmentCredential(), AzureCliCredential())
    return BlobServiceClient(config["account_url"], credential=credential).get_container_client(config["container"])


def azure_upload(config: dict) -> Callable[[str, bytes], None]:
    from azure.core.exceptions import ResourceExistsError
    from azure.storage.blob import ContentSettings

    container = _container_client(config)

    def upload(name: str, body: bytes) -> None:
        try:
            container.upload_blob(name, body, overwrite=False, content_settings=ContentSettings(content_type="application/json"))
        except ResourceExistsError as exc:
            raise RuntimeError("chain fork: a record with this sequence number already exists") from exc

    return upload


def azure_reader(config: dict, host: str) -> tuple[list[str], Callable[[str], bytes]]:
    container = _container_client(config)
    names = [b.name for b in container.list_blobs(name_starts_with=f"{host}/")]
    return names, lambda name: container.download_blob(name).readall()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=["run", "verify"])
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--state", default=os.environ.get("AUDIT_DIGEST_STATE") or str(REPO_ROOT / "telemetry" / "audit-digest-state.json"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    if args.command == "run":
        upload = (lambda name, body: None) if args.dry_run else azure_upload(config)
        result = run(config, Path(args.state), upload, dry_run=args.dry_run)
        print(json.dumps(result))
        return 1 if result["errors"] else 0
    names, read = azure_reader(config, socket.gethostname())
    result = verify(config, names, read)
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
