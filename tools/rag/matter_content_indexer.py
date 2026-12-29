#!/usr/bin/env python3
"matter_content_indexer.py — ingest, embed, and store matter document/email"
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_REPO_ROOT = Path(__file__).parent.parent.parent
_STATE_PATH = _REPO_ROOT / "telemetry" / "matter-content-indexer" / "state.json"

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rag.matter_content_common import RECORD_FIELDS, validate_record

COLLECTION = "matter_documents_v1"
EMBED_MODEL = "BAAI/bge-small-en-v1.5"
VECTOR_SIZE = 384
_UUID_NS = uuid.UUID("2f9c4e7a-1b3d-4a6e-9c2f-7d5b8e1a4c60")

TEMPLATE_FANOUT_THRESHOLD = int(os.environ.get("CASEFORGE_TEMPLATE_FANOUT_THRESHOLD", "5"))

RAG_MIN_SCORE = float(os.environ.get("CASEFORGE_RAG_MIN_SCORE", "0.75"))


def _utc_now_z() -> str:
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _qdrant_url() -> str:
    return os.environ.get("CASEFORGE_QDRANT_URL", "http://127.0.0.1:6333")


def _qdrant_api_key() -> str:
    return os.environ.get("CASEFORGE_QDRANT_API_KEY", "")


def _qdrant_readonly_api_key() -> str:
    return os.environ.get("CASEFORGE_QDRANT_READONLY_API_KEY", "") or _qdrant_api_key()


def _fastembed_cache_dir() -> str:
    "Persistent cache dir for model files (survives /tmp cleanup, unlike"
    default = str(Path.home() / ".cache" / "fastembed_cache")
    return os.environ.get("CASEFORGE_FASTEMBED_CACHE_DIR", default)



def point_id(matter_id: str, drive_id: str, item_id: str, chunk_index: int) -> str:
    "Deterministic UUID per chunk so re-ingesting a batch upserts, never duplicates."
    return str(uuid.uuid5(_UUID_NS, f"{matter_id}:{drive_id}:{item_id}:{chunk_index}"))


def build_payload(record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "matter_id": record.get("matter_id"),
        "drive_id": record.get("drive_id"),
        "item_id": record.get("item_id"),
        "path": record.get("path"),
        "doc_type": record.get("doc_type"),
        "modified_utc": record.get("modified_utc"),
        "chunk_index": record.get("chunk_index"),
        "c8_protected": bool(record.get("c8_protected")),
        "content_hash": content_hash(record),
        "text": compose_text(record),
    }


def compose_text(record: Dict[str, Any]) -> str:
    text = str(record.get("text") or "").replace("\x00", "")
    return text.encode("utf-8", "ignore").decode("utf-8")


def content_hash(record: Dict[str, Any]) -> str:
    "SHA256 of the composed chunk text — same text a byte-identical resend"
    return hashlib.sha256(compose_text(record).encode("utf-8")).hexdigest()


def parse_jsonl(raw: str) -> List[Dict[str, Any]]:
    records = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        record = json.loads(line)
        validate_record(record)
        records.append(record)
    return records


def read_batch(path_or_url: str) -> List[Dict[str, Any]]:
    if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
        with urllib.request.urlopen(path_or_url, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
    else:
        raw = Path(path_or_url).read_text(encoding="utf-8")
    return parse_jsonl(raw)


def batched(seq: List[Any], size: int):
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

    model = TextEmbedding(model_name=EMBED_MODEL, cache_dir=_fastembed_cache_dir())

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
            ("matter_id", models.PayloadSchemaType.KEYWORD),
            ("doc_type", models.PayloadSchemaType.KEYWORD),
            ("c8_protected", models.PayloadSchemaType.BOOL),
            ("content_hash", models.PayloadSchemaType.KEYWORD),
            ("likely_template", models.PayloadSchemaType.BOOL),
        ):
            client.create_payload_index(
                collection_name=COLLECTION, field_name=field, field_schema=schema
            )



def _existing_hashes_by_matter(client, matter_ids: set) -> Dict[str, set]:
    "{matter_id: {content_hash, ...}} for already-embedded chunks, scoped to"
    from qdrant_client import models

    seen: Dict[str, set] = {mid: set() for mid in matter_ids}
    if not matter_ids:
        return seen
    offset = None
    while True:
        points, offset = client.scroll(
            collection_name=COLLECTION,
            scroll_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="matter_id", match=models.MatchAny(any=list(matter_ids))
                    )
                ]
            ),
            with_payload=["matter_id", "content_hash"],
            limit=256,
            offset=offset,
        )
        for point in points:
            payload = point.payload or {}
            mid, chash = payload.get("matter_id"), payload.get("content_hash")
            if mid in seen and chash:
                seen[mid].add(chash)
        if not offset:
            break
    return seen


def _distinct_matters_for_hash(client, chash: str) -> set:
    "All distinct matter_ids across the whole collection that carry a chunk"
    from qdrant_client import models

    matters: set = set()
    offset = None
    while True:
        points, offset = client.scroll(
            collection_name=COLLECTION,
            scroll_filter=models.Filter(
                must=[models.FieldCondition(key="content_hash", match=models.MatchValue(value=chash))]
            ),
            with_payload=["matter_id"],
            limit=256,
            offset=offset,
        )
        for point in points:
            mid = (point.payload or {}).get("matter_id")
            if mid:
                matters.add(mid)
        if not offset:
            break
    return matters


def _flag_template_fanout(client, content_hashes: set, *, threshold: int) -> List[Dict[str, Any]]:
    from qdrant_client import models

    flagged: List[Dict[str, Any]] = []
    for chash in content_hashes:
        matters = _distinct_matters_for_hash(client, chash)
        if len(matters) < threshold:
            continue
        client.set_payload(
            collection_name=COLLECTION,
            payload={"likely_template": True},
            points=models.FilterSelector(
                filter=models.Filter(
                    must=[models.FieldCondition(key="content_hash", match=models.MatchValue(value=chash))]
                )
            ),
        )
        flagged.append({"content_hash": chash, "matter_count": len(matters)})
    return flagged


def run_ingest(
    batch: str,
    *,
    batch_size: int = 256,
    client=None,
    embedder: Optional[Callable[[List[str]], List[List[float]]]] = None,
    state_path: Path = _STATE_PATH,
    delete_local_batch_on_success: bool = True,
    reingest_duplicates: bool = False,
) -> Dict[str, Any]:
    from qdrant_client import models

    client = client or _make_client()
    embedder = embedder or _make_embedder()
    ensure_collection(client)

    records = read_batch(batch)
    matter_ids = {r["matter_id"] for r in records}
    seen_hashes = _existing_hashes_by_matter(client, matter_ids)

    to_embed: List[Dict[str, Any]] = []
    duplicates: List[Dict[str, Any]] = []
    for record in records:
        matter_id, chash = record["matter_id"], content_hash(record)
        matter_seen = seen_hashes.setdefault(matter_id, set())
        if chash in matter_seen and not reingest_duplicates:
            duplicates.append(
                {
                    "matter_id": matter_id,
                    "path": record.get("path"),
                    "item_id": record.get("item_id"),
                    "chunk_index": record.get("chunk_index"),
                }
            )
            continue
        matter_seen.add(chash)
        to_embed.append(record)

    upserted = 0
    for chunk in batched(to_embed, batch_size):
        vectors = embedder([compose_text(r) for r in chunk])
        points = [
            models.PointStruct(
                id=point_id(
                    r["matter_id"], r["drive_id"], r["item_id"], r["chunk_index"]
                ),
                vector=vec,
                payload=build_payload(r),
            )
            for r, vec in zip(chunk, vectors)
        ]
        client.upsert(collection_name=COLLECTION, points=points, wait=True)
        upserted += len(points)

    if duplicates:
        print(
            f"[matter_content_indexer] skipped {len(duplicates)} duplicate "
            f"chunk(s) (identical content already embedded for the same matter):",
            file=sys.stderr,
        )
        for dup in duplicates:
            print(
                f"  matter {dup['matter_id']}: {dup['path']} "
                f"(item {dup['item_id']}, chunk {dup['chunk_index']})",
                file=sys.stderr,
            )

    batch_hashes = {content_hash(r) for r in records}
    flagged_templates = _flag_template_fanout(client, batch_hashes, threshold=TEMPLATE_FANOUT_THRESHOLD)
    if flagged_templates:
        print(
            f"[matter_content_indexer] flagged {len(flagged_templates)} content hash(es) as "
            f"likely-template boilerplate (present in >= {TEMPLATE_FANOUT_THRESHOLD} distinct "
            f"matters — not deleted, just excluded from search by default):",
            file=sys.stderr,
        )
        for item in flagged_templates:
            print(
                f"  hash {item['content_hash'][:12]}... across {item['matter_count']} matters",
                file=sys.stderr,
            )

    write_state(
        {
            "last_ingest_utc": _utc_now_z(),
            "collection": COLLECTION,
            "model": EMBED_MODEL,
            "last_batch_count": upserted,
            "last_batch_duplicates": duplicates,
            "last_batch_templates_flagged": flagged_templates,
        },
        state_path,
    )

    summary = {
        "upserted": upserted,
        "duplicates_skipped": len(duplicates),
        "templates_flagged": len(flagged_templates),
    }
    _record_event("matter_content_indexer_ingest", summary, wrote_qdrant=True)

    if delete_local_batch_on_success and not (batch.startswith("http://") or batch.startswith("https://")):
        try:
            Path(batch).unlink()
        except OSError:
            pass

    return summary


def run_query(
    text: str,
    *,
    matter_id: Optional[str] = None,
    top: int = 10,
    include_templates: bool = False,
    client=None,
    embedder: Optional[Callable[[List[str]], List[List[float]]]] = None,
    min_score: float = RAG_MIN_SCORE,
) -> List[Dict[str, Any]]:
    from qdrant_client import models

    client = client or _make_readonly_client()
    embedder = embedder or _make_embedder()

    must = []
    if matter_id:
        must.append(models.FieldCondition(key="matter_id", match=models.MatchValue(value=matter_id)))
    must_not = []
    if not include_templates:
        must_not.append(models.FieldCondition(key="likely_template", match=models.MatchValue(value=True)))

    _t0 = time.monotonic()
    vector = embedder([text])[0]
    hits = client.query_points(
        collection_name=COLLECTION,
        query=vector,
        limit=top,
        query_filter=models.Filter(must=must, must_not=must_not) if (must or must_not) else None,
        with_payload=True,
        score_threshold=min_score,
    ).points

    results = [
        {"score": round(h.score, 4), **(h.payload or {})}
        for h in hits
    ]
    _record_event("matter_content_indexer_query", {"top": top, "hits": len(results)}, wrote_qdrant=False)
    try:
        from rag import rag_usage

        rag_usage.record_query(COLLECTION, len(results), scoped=bool(matter_id), elapsed_s=time.monotonic() - _t0)
    except Exception:
        pass
    return results


def run_status(*, client=None, state_path: Path = _STATE_PATH) -> Dict[str, Any]:
    client = client or _make_readonly_client()
    exists = client.collection_exists(COLLECTION)
    info: Dict[str, Any] = {"collection": COLLECTION, "exists": exists}
    if info["exists"]:
        info["points"] = client.count(collection_name=COLLECTION, exact=True).count
    info["state"] = read_state(state_path)
    return info


def _record_event(event_name: str, metrics: Dict[str, Any], *, wrote_qdrant: bool) -> None:
    "PII-safe runtime telemetry: counts and modes only, never matter ids/paths/text."
    try:
        sys.path.insert(0, str(_REPO_ROOT / "tools"))
        from telemetry_sqlite import record_runtime_event

        record_runtime_event(
            {
                "timestamp": _utc_now_z(),
                "event_name": event_name,
                "runtime_label": "matter-content-indexer",
                "model_label": EMBED_MODEL,
                "command": f"python3 tools/rag/matter_content_indexer.py {event_name.split('_')[-1]}",
                "files_read": ["matter-content-batch"] if event_name.endswith("ingest") else [],
                "files_written": (["qdrant:matter_documents_v1"] if wrote_qdrant else []),
                "sections_skipped": [],
                "metrics": metrics,
            }
        )
    except Exception:
        pass



def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ingest = sub.add_parser("ingest-batch", help="embed a JSONL chunk batch into Qdrant")
    p_ingest.add_argument("batch", help="local path or http(s) URL to a JSONL batch")
    p_ingest.add_argument("--batch-size", dest="batch_size", type=int, default=256)
    p_ingest.add_argument(
        "--keep-batch", action="store_true",
        help="don't delete the local batch file after a successful ingest (default: delete it -- "
        "see the batch-cleanup note in run_ingest for why)",
    )
    p_ingest.add_argument(
        "--reingest-duplicates", action="store_true",
        help="embed and upsert chunks whose content is already indexed for the same matter "
        "(the #147 heal: overwrites text-less points in place via the deterministic ids)",
    )

    p_query = sub.add_parser("query", help="semantic search over matter document/email content")
    p_query.add_argument("text")
    p_query.add_argument("--matter-id", dest="matter_id", default=None)
    p_query.add_argument("--top", type=int, default=10)
    p_query.add_argument("--json", action="store_true")
    p_query.add_argument(
        "--include-templates", action="store_true",
        help="include chunks flagged as likely-template boilerplate (excluded by default)",
    )

    sub.add_parser("status", help="collection point count and last-ingest state")

    args = ap.parse_args(argv)

    if args.cmd == "ingest-batch":
        summary = run_ingest(args.batch, batch_size=args.batch_size,
                             delete_local_batch_on_success=not args.keep_batch,
                             reingest_duplicates=args.reingest_duplicates)
        print(json.dumps(summary, indent=2))
        return 0
    if args.cmd == "query":
        results = run_query(
            args.text, matter_id=args.matter_id, top=args.top,
            include_templates=args.include_templates,
        )
        if args.json:
            print(json.dumps(results, indent=2))
        else:
            for r in results:
                print(f"{r['score']:>7}  {r.get('doc_type', '?'):<10}  {r.get('matter_id', '?'):<12}  {r.get('path', '')}")
        return 0
    if args.cmd == "status":
        print(json.dumps(run_status(), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
