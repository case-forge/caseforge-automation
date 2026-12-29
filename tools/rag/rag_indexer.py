#!/usr/bin/env python3
"rag_indexer.py — vectorise the OneDrive metadata index into Qdrant."
from __future__ import annotations

import argparse
import datetime
import json
import os
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

_REPO_ROOT = Path(__file__).parent.parent.parent
_TOOLS_DIR = _REPO_ROOT / "tools"
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import ops_db
import firm_profile

_STATE_PATH = _REPO_ROOT / "telemetry" / "rag-indexer" / "state.json"

COLLECTION = "onedrive_items_v1"
EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
VECTOR_SIZE = 384
_UUID_NS = uuid.UUID("6d1f3b52-9c1e-4c1a-8f7d-b8a4a2f0c9e1")

LIVE_BASE_PREFIX = f"{firm_profile.load_profile().library_root}/"


def _utc_now_z() -> str:
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _ops_db_path() -> Path:
    return ops_db.resolve_ops_db_path()


def _qdrant_url() -> str:
    return os.environ.get("CASEFORGE_QDRANT_URL", "http://127.0.0.1:6333")


def _qdrant_api_key() -> str:
    return os.environ.get("CASEFORGE_QDRANT_API_KEY", "")


def _qdrant_readonly_api_key() -> str:
    return os.environ.get("CASEFORGE_QDRANT_READONLY_API_KEY", "") or _qdrant_api_key()



def compose_text(row: Dict[str, Any]) -> str:
    "Text embedded for one onedrive_items row: the path relative to the"
    path = str(row.get("path") or "")
    if path.startswith(LIVE_BASE_PREFIX):
        path = path[len(LIVE_BASE_PREFIX):]
    name = str(row.get("name") or "")
    if not path:
        path = name
    return path


def point_id(drive_id: str, item_id: str) -> str:
    "Deterministic UUID per item so re-indexing upserts instead of duplicating."
    return str(uuid.uuid5(_UUID_NS, f"{drive_id}:{item_id}"))


def build_payload(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "drive_id": row.get("drive_id"),
        "item_id": row.get("item_id"),
        "root_name": row.get("root_name"),
        "path": row.get("path"),
        "name": row.get("name"),
        "item_type": row.get("item_type"),
        "modified_utc": row.get("modified_utc"),
        "size_bytes": row.get("size_bytes"),
    }


def load_rows(
    conn: sqlite3.Connection,
    *,
    since: Optional[str] = None,
    deleted: bool = False,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    "Live rows to (re-)embed, or deleted rows to prune."
    conn.row_factory = sqlite3.Row
    cols = (
        "drive_id, item_id, root_name, path, name, item_type, "
        "modified_utc, size_bytes, deleted_at_utc, last_seen_utc"
    )
    if deleted:
        sql = f"SELECT {cols} FROM onedrive_items WHERE deleted_at_utc IS NOT NULL"
        params: List[Any] = []
        if since:
            sql += " AND deleted_at_utc > ?"
            params.append(since)
    else:
        sql = f"SELECT {cols} FROM onedrive_items WHERE deleted_at_utc IS NULL"
        params = []
        if since:
            sql += " AND (last_seen_utc > ? OR modified_utc > ?)"
            params.extend([since, since])
    if limit:
        sql += " LIMIT ?"
        params.append(int(limit))
    return [dict(r) for r in conn.execute(sql, params)]


def batched(seq: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    for i in range(0, len(seq), size):
        yield seq[i : i + size]



def read_state(path: Path = _STATE_PATH) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def write_state(state: Dict[str, Any], path: Path = _STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".json.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, path)



def _make_client():
    from qdrant_client import QdrantClient

    return QdrantClient(
        url=_qdrant_url(), api_key=_qdrant_api_key() or None, prefer_grpc=True, timeout=60
    )


def _make_readonly_client():
    from qdrant_client import QdrantClient

    return QdrantClient(
        url=_qdrant_url(), api_key=_qdrant_readonly_api_key() or None, prefer_grpc=True, timeout=60
    )


def _make_embedder() -> Callable[[List[str]], List[List[float]]]:
    from fastembed import TextEmbedding

    model = TextEmbedding(model_name=EMBED_MODEL)

    def embed(texts: List[str]) -> List[List[float]]:
        return [v.tolist() for v in model.embed(texts, batch_size=256)]

    return embed


def ensure_collection(client) -> None:
    from qdrant_client import models

    existing_check = client.collection_exists(COLLECTION)
    if not existing_check:
        client.create_collection(
            collection_name=COLLECTION,
            vectors_config=models.VectorParams(
                size=VECTOR_SIZE,
                distance=models.Distance.COSINE,
                on_disk=True,
            ),
            quantization_config=models.ScalarQuantization(
                scalar=models.ScalarQuantizationConfig(
                    type=models.ScalarType.INT8, quantile=0.99, always_ram=True
                )
            ),
        )
        for field, schema in (
            ("root_name", models.PayloadSchemaType.KEYWORD),
            ("item_type", models.PayloadSchemaType.KEYWORD),
        ):
            client.create_payload_index(
                collection_name=COLLECTION, field_name=field, field_schema=schema
            )



def run_index(
    *,
    full: bool = False,
    limit: Optional[int] = None,
    batch: int = 512,
    client=None,
    embedder: Optional[Callable[[List[str]], List[List[float]]]] = None,
    db_path: Optional[Path] = None,
    state_path: Path = _STATE_PATH,
) -> Dict[str, Any]:
    from qdrant_client import models

    client = client or _make_client()
    embedder = embedder or _make_embedder()
    ensure_collection(client)

    state = read_state(state_path)
    since = None if full else state.get("last_run_utc")
    run_started = _utc_now_z()

    with sqlite3.connect(db_path or _ops_db_path()) as conn:
        rows = load_rows(conn, since=since, limit=limit)
        deleted_rows = load_rows(conn, since=since, deleted=True)

    upserted = 0
    for chunk in batched(rows, batch):
        vectors = embedder([compose_text(r) for r in chunk])
        points = [
            models.PointStruct(
                id=point_id(r["drive_id"], r["item_id"]),
                vector=vec,
                payload=build_payload(r),
            )
            for r, vec in zip(chunk, vectors)
        ]
        client.upsert(collection_name=COLLECTION, points=points, wait=True)
        upserted += len(points)

    pruned = 0
    for chunk in batched(deleted_rows, 1000):
        ids = [point_id(r["drive_id"], r["item_id"]) for r in chunk]
        client.delete(
            collection_name=COLLECTION,
            points_selector=models.PointIdsList(points=ids),
            wait=True,
        )
        pruned += len(ids)

    if not limit:
        write_state(
            {"last_run_utc": run_started, "collection": COLLECTION, "model": EMBED_MODEL},
            state_path,
        )

    summary = {
        "mode": "full" if full else "incremental",
        "since": since,
        "upserted": upserted,
        "pruned": pruned,
        "limited": bool(limit),
    }
    _record_event("rag_indexer_index", summary, wrote_qdrant=True)
    return summary


def run_query(
    text: str,
    *,
    top: int = 10,
    root: Optional[str] = None,
    item_type: Optional[str] = None,
    client=None,
    embedder: Optional[Callable[[List[str]], List[List[float]]]] = None,
) -> List[Dict[str, Any]]:
    from qdrant_client import models

    client = client or _make_readonly_client()
    embedder = embedder or _make_embedder()

    must = []
    if root:
        must.append(models.FieldCondition(key="root_name", match=models.MatchValue(value=root)))
    if item_type:
        must.append(models.FieldCondition(key="item_type", match=models.MatchValue(value=item_type)))

    _t0 = time.monotonic()
    vector = embedder([text])[0]
    hits = client.query_points(
        collection_name=COLLECTION,
        query=vector,
        limit=top,
        query_filter=models.Filter(must=must) if must else None,
        with_payload=True,
    ).points

    results = [
        {"score": round(h.score, 4), **(h.payload or {})}
        for h in hits
    ]
    _record_event("rag_indexer_query", {"top": top, "hits": len(results)}, wrote_qdrant=False)
    try:
        from rag import rag_usage

        rag_usage.record_query(COLLECTION, len(results), scoped=bool(root or item_type), elapsed_s=time.monotonic() - _t0)
    except Exception:
        pass
    return results


def run_status(*, client=None, db_path: Optional[Path] = None) -> Dict[str, Any]:
    client = client or _make_readonly_client()
    exists = client.collection_exists(COLLECTION)
    info: Dict[str, Any] = {"collection": COLLECTION, "exists": exists}
    if info["exists"]:
        info["points"] = client.count(collection_name=COLLECTION, exact=True).count
    with sqlite3.connect(db_path or _ops_db_path()) as conn:
        info["sqlite_live_rows"] = conn.execute(
            "SELECT COUNT(*) FROM onedrive_items WHERE deleted_at_utc IS NULL"
        ).fetchone()[0]
    info["state"] = read_state()
    return info


def _record_event(event_name: str, metrics: Dict[str, Any], *, wrote_qdrant: bool) -> None:
    "PII-safe runtime telemetry: counts and modes only, never names/paths."
    try:
        sys.path.insert(0, str(_REPO_ROOT / "tools"))
        from telemetry_sqlite import record_runtime_event

        record_runtime_event(
            {
                "timestamp": _utc_now_z(),
                "event_name": event_name,
                "runtime_label": "rag-indexer",
                "model_label": EMBED_MODEL,
                "command": f"python3 tools/rag/rag_indexer.py {event_name.split('_')[-1]}",
                "files_read": ["ops/caseforge-ops.sqlite3"],
                "files_written": (["qdrant:onedrive_items_v1"] if wrote_qdrant else []),
                "sections_skipped": [],
                "metrics": metrics,
            }
        )
    except Exception:
        pass



def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_index = sub.add_parser("index", help="embed onedrive_items into Qdrant")
    p_index.add_argument("--full", action="store_true", help="re-embed everything, prune all deleted")
    p_index.add_argument("--limit", type=int, default=None, help="smoke-run cap (does not advance watermark)")
    p_index.add_argument("--batch", type=int, default=512)

    p_query = sub.add_parser("query", help="semantic search over folder/file names")
    p_query.add_argument("text")
    p_query.add_argument("--top", type=int, default=10)
    p_query.add_argument("--root", default=None, help="filter to one root, e.g. 'Clients - NMO-CAO'")
    p_query.add_argument("--type", dest="item_type", choices=["folder", "file"], default=None)
    p_query.add_argument("--json", action="store_true")

    sub.add_parser("status", help="collection vs sqlite row counts")

    args = ap.parse_args(argv)

    if args.cmd == "index":
        summary = run_index(full=args.full, limit=args.limit, batch=args.batch)
        print(json.dumps(summary, indent=2))
        return 0
    if args.cmd == "query":
        results = run_query(args.text, top=args.top, root=args.root, item_type=args.item_type)
        if args.json:
            print(json.dumps(results, indent=2))
        else:
            for r in results:
                path = str(r.get("path") or "")
                if path.startswith(LIVE_BASE_PREFIX):
                    path = path[len(LIVE_BASE_PREFIX):]
                print(f"{r['score']:>7}  {r.get('item_type', '?'):<6}  {path}")
        return 0
    if args.cmd == "status":
        print(json.dumps(run_status(), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
