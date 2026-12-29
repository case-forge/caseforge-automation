#!/usr/bin/env python3
"matter_duplicate_finder.py — flag files filed twice (or more) within the"
from __future__ import annotations

import argparse
import datetime
import glob
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_REPO_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rag.matter_content_common import validate_record

BATCH_DIR = _REPO_ROOT / "artifacts" / "matter-content-batches"
OUT_DIR = _REPO_ROOT / "artifacts" / "matter-duplicate-findings"
NEAR_DUP_THRESHOLD = 0.98


def _utc_now_z() -> str:
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )



def iter_batch_records(paths: List[str]):
    "Yield valid chunk records across batch files; skip unreadable lines"
    for p in paths:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                    validate_record(record)
                except (ValueError, json.JSONDecodeError):
                    continue
                yield record


def reconstruct_files(records) -> Dict[Tuple[str, str], Dict[str, Any]]:
    "Group chunk records by (matter_id, path) and reconstruct each file's"
    buckets: Dict[Tuple[str, str], Dict[int, str]] = {}
    meta: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for r in records:
        key = (r["matter_id"], r["path"])
        buckets.setdefault(key, {})[r["chunk_index"]] = r.get("text") or ""
        meta.setdefault(
            key, {"drive_id": r.get("drive_id"), "item_id": r.get("item_id")}
        )

    files: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for key, chunks in buckets.items():
        n = len(chunks)
        if n == 0 or set(chunks) != set(range(n)):
            continue
        text = "".join(chunks[i] for i in range(n))
        files[key] = {
            "matter_id": key[0],
            "path": key[1],
            "drive_id": meta[key]["drive_id"],
            "item_id": meta[key]["item_id"],
            "text": text,
        }
    return files


def sha256_of(text: str) -> str:
    cleaned = text.replace("\x00", "")
    cleaned = cleaned.encode("utf-8", "ignore").decode("utf-8")
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def exact_duplicate_groups(
    files: Dict[Tuple[str, str], Dict[str, Any]],
) -> List[Dict[str, Any]]:
    groups: Dict[Tuple[str, str], List[str]] = {}
    for (matter_id, path), rec in files.items():
        h = sha256_of(rec["text"])
        groups.setdefault((matter_id, h), []).append(path)

    return [
        {"matter_id": matter_id, "sha256": h, "paths": sorted(paths)}
        for (matter_id, h), paths in groups.items()
        if len(paths) >= 2
    ]


def cosine_similarity(a: List[float], b: List[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def near_duplicate_groups(
    vectors: Dict[Tuple[str, str], List[float]],
    *,
    threshold: float = NEAR_DUP_THRESHOLD,
) -> List[Dict[str, Any]]:
    "Pairwise cosine similarity within each matter_id. Callers should only"
    by_matter: Dict[str, List[Tuple[str, List[float]]]] = {}
    for (matter_id, path), vec in vectors.items():
        by_matter.setdefault(matter_id, []).append((path, vec))

    out = []
    for matter_id, items in by_matter.items():
        for i in range(len(items)):
            path_a, vec_a = items[i]
            for j in range(i + 1, len(items)):
                path_b, vec_b = items[j]
                sim = cosine_similarity(vec_a, vec_b)
                if sim >= threshold:
                    out.append(
                        {
                            "matter_id": matter_id,
                            "similarity": round(sim, 4),
                            "paths": sorted([path_a, path_b]),
                        }
                    )
    return out



def _make_client():
    from rag.matter_content_indexer import _make_client as _mci_make_client

    return _mci_make_client()


def fetch_chunk0_vectors(
    files: Dict[Tuple[str, str], Dict[str, Any]],
    *,
    client=None,
) -> Tuple[Dict[Tuple[str, str], List[float]], bool]:
    "Fetch each file's chunk-0 vector from Qdrant."
    from rag.matter_content_indexer import COLLECTION, point_id

    try:
        client = client or _make_client()
        client.get_collections()
    except Exception:
        return {}, True

    if not files:
        return {}, False

    id_to_key = {}
    ids = []
    for key, rec in files.items():
        pid = point_id(rec["matter_id"], rec["drive_id"], rec["item_id"], 0)
        ids.append(pid)
        id_to_key[pid] = key

    try:
        points = client.retrieve(collection_name=COLLECTION, ids=ids, with_vectors=True)
    except Exception:
        return {}, True

    vectors: Dict[Tuple[str, str], List[float]] = {}
    for p in points:
        key = id_to_key.get(p.id)
        if key is not None and p.vector is not None:
            vectors[key] = p.vector
    return vectors, False


def iter_qdrant_records(
    *, client=None, matter_id: Optional[str] = None, page_size: int = 256,
):
    "Yield chunk records straight from the live Qdrant collection, in the"
    from qdrant_client import models

    from rag.matter_content_indexer import COLLECTION

    client = client or _make_client()
    scroll_filter = None
    if matter_id:
        scroll_filter = models.Filter(
            must=[models.FieldCondition(key="matter_id", match=models.MatchValue(value=matter_id))]
        )
    offset = None
    while True:
        points, offset = client.scroll(
            collection_name=COLLECTION,
            scroll_filter=scroll_filter,
            with_payload=["matter_id", "path", "chunk_index", "text", "drive_id", "item_id"],
            limit=page_size,
            offset=offset,
        )
        for point in points:
            if point.payload:
                yield point.payload
        if not offset:
            break



def run_scan_qdrant(
    *, matter_id: Optional[str] = None, threshold: float = NEAR_DUP_THRESHOLD, client=None,
) -> Dict[str, Any]:
    "Same exact + near-duplicate audit as run_scan, sourced entirely from"
    client = client or _make_client()
    files = reconstruct_files(iter_qdrant_records(client=client, matter_id=matter_id))
    exact_groups = exact_duplicate_groups(files)

    exact_paths = {p for g in exact_groups for p in g["paths"]}
    remaining = {k: v for k, v in files.items() if v["path"] not in exact_paths}

    vectors, skipped = fetch_chunk0_vectors(remaining, client=client)
    near_groups = [] if skipped else near_duplicate_groups(vectors, threshold=threshold)

    matters_scanned = len({rec["matter_id"] for rec in files.values()})
    return {
        "generated_utc": _utc_now_z(),
        "source": "qdrant",
        "matters_scanned": matters_scanned,
        "files_considered": len(files),
        "exact_duplicate_groups": exact_groups,
        "near_duplicate_groups": near_groups,
        "near_duplicate_pass_skipped": skipped,
    }


def run_scan(
    batch_paths: List[str],
    *,
    matter_id: Optional[str] = None,
    threshold: float = NEAR_DUP_THRESHOLD,
    client=None,
) -> Dict[str, Any]:
    records = list(iter_batch_records(batch_paths))
    if matter_id:
        records = [r for r in records if r.get("matter_id") == matter_id]

    files = reconstruct_files(records)
    exact_groups = exact_duplicate_groups(files)

    exact_paths = {p for g in exact_groups for p in g["paths"]}
    remaining = {k: v for k, v in files.items() if v["path"] not in exact_paths}

    vectors, skipped = fetch_chunk0_vectors(remaining, client=client)
    near_groups = [] if skipped else near_duplicate_groups(vectors, threshold=threshold)

    matters_scanned = len({rec["matter_id"] for rec in files.values()})
    return {
        "generated_utc": _utc_now_z(),
        "matters_scanned": matters_scanned,
        "files_considered": len(files),
        "exact_duplicate_groups": exact_groups,
        "near_duplicate_groups": near_groups,
        "near_duplicate_pass_skipped": skipped,
    }


def write_report(summary: Dict[str, Any], out_path: Optional[Path] = None) -> Path:
    if out_path is None:
        stamp = _utc_now_z().replace(":", "").replace("-", "")
        out_path = OUT_DIR / f"duplicates-{stamp}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return out_path


def _record_event(summary: Dict[str, Any]) -> None:
    "PII-safe aggregate-count telemetry only — no paths, matter ids, or text."
    try:
        sys.path.insert(0, str(_REPO_ROOT / "tools"))
        from telemetry_sqlite import record_runtime_event

        source = summary.get("source", "batch")
        record_runtime_event(
            {
                "timestamp": _utc_now_z(),
                "event_name": "matter_duplicate_finder_run",
                "runtime_label": "matter-duplicate-finder",
                "model_label": "",
                "command": f"python3 tools/rag/matter_duplicate_finder.py {'scan-qdrant' if source == 'qdrant' else 'run'}",
                "files_read": ["qdrant:matter_documents_v1"] if source == "qdrant" else ["matter-content-batch"],
                "files_written": ["artifacts/matter-duplicate-findings"],
                "sections_skipped": [],
                "metrics": {
                    "matters_scanned": summary["matters_scanned"],
                    "files_considered": summary["files_considered"],
                    "exact_duplicate_groups": len(summary["exact_duplicate_groups"]),
                    "near_duplicate_groups": len(summary["near_duplicate_groups"]),
                    "near_duplicate_pass_skipped": summary["near_duplicate_pass_skipped"],
                },
            }
        )
    except Exception:
        pass



def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="scan ingested matter content for duplicate files")
    p_run.add_argument("--batches-dir", default=str(BATCH_DIR))
    p_run.add_argument("--matter-id", dest="matter_id", default=None)
    p_run.add_argument("--threshold", type=float, default=NEAR_DUP_THRESHOLD)
    p_run.add_argument("--out", default=None)

    p_qdrant = sub.add_parser(
        "scan-qdrant",
        help="same scan, sourced from the live Qdrant collection instead of local batch files",
    )
    p_qdrant.add_argument("--matter-id", dest="matter_id", default=None)
    p_qdrant.add_argument("--threshold", type=float, default=NEAR_DUP_THRESHOLD)
    p_qdrant.add_argument("--out", default=None)

    args = ap.parse_args(argv)

    if args.cmd == "run":
        batch_paths = sorted(glob.glob(str(Path(args.batches_dir) / "*.jsonl")))
        summary = run_scan(batch_paths, matter_id=args.matter_id, threshold=args.threshold)
        out_path = write_report(summary, Path(args.out) if args.out else None)
        _record_event(summary)
        print(json.dumps({**summary, "report_path": str(out_path)}, indent=2))
        return 0
    if args.cmd == "scan-qdrant":
        summary = run_scan_qdrant(matter_id=args.matter_id, threshold=args.threshold)
        out_path = write_report(summary, Path(args.out) if args.out else None)
        _record_event(summary)
        print(json.dumps({**summary, "report_path": str(out_path)}, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
