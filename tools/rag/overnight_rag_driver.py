#!/usr/bin/env python3
"Overnight RAG driver. Extracts+embeds every matter_onedrive_roots matter"
import argparse
import datetime
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(_REPO_ROOT)
sys.path.insert(0, "tools")

os.environ.setdefault("CASEFORGE_QDRANT_URL", "http://127.0.0.1:6333")
os.environ.setdefault("CASEFORGE_OCR_FALLBACK", "1")

import ops_db

NOTES_DIR = "telemetry/overnight-rag-run"
NOTES_PATH = f"{NOTES_DIR}/notes.md"
DISK_FREE_GB_MIN = 20.0

FORCE_QUEUE_PATH = f"{NOTES_DIR}/force-queue.txt"
FORCE_QUEUE_TAKE = 25
from rag.matter_content_extractor import (
    EXTRACTABLE_SUFFIXES,
    item_key,
    read_state,
)
INGEST_RETRIES = 3
INGEST_RETRY_DELAY_S = 15


def log(msg: str) -> None:
    line = f"{datetime.datetime.now(datetime.timezone.utc).isoformat()} {msg}"
    os.makedirs(NOTES_DIR, exist_ok=True)
    with open(NOTES_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def matters_with_new_content(ok_matter_ids, *, db_path=None, state_path=None) -> set:
    "Which of the given (already-resolvable) matter ids have >=1"
    ok_ids = set(ok_matter_ids)
    state = read_state(state_path) if state_path else read_state()
    processed = set(state.get("processed_item_keys", []))
    needs_work: set = set()
    with ops_db.connect(db_path) as c:
        roots = c.execute(
            "SELECT matter_id, drive_id, folder_path FROM matter_onedrive_roots"
        ).fetchall()
        for matter_id, drive_id, folder_path in roots:
            matter_id = str(matter_id)
            if matter_id not in ok_ids or matter_id in needs_work:
                continue
            prefix = folder_path.rstrip("/") + "/"
            rows = c.execute(
                "SELECT item_id, path, modified_utc FROM onedrive_items WHERE drive_id = ? "
                "AND item_type='file' AND deleted_at_utc IS NULL AND path LIKE ?",
                (drive_id, prefix + "%"),
            ).fetchall()
            for item_id, path, modified_utc in rows:
                if not path.lower().endswith(EXTRACTABLE_SUFFIXES):
                    continue
                key = item_key({
                    "drive_id": drive_id, "item_id": item_id, "modified_utc": modified_utc,
                })
                if key not in processed:
                    needs_work.add(matter_id)
                    break
    return needs_work


def all_matter_ids() -> list:
    with ops_db.connect() as c:
        rows = c.execute("SELECT DISTINCT matter_id FROM matter_onedrive_roots").fetchall()
    return [str(r[0]) for r in rows]


def resolvable_matter_ids() -> tuple:
    "Cheap local-index pre-check: which matter_onedrive_roots rows actually"
    with ops_db.connect() as c:
        roots = c.execute(
            "SELECT matter_id, drive_id, folder_path FROM matter_onedrive_roots"
        ).fetchall()
        ok, stale = [], []
        for matter_id, drive_id, folder_path in roots:
            prefix = folder_path.rstrip("/") + "/"
            rows = c.execute(
                "SELECT path FROM onedrive_items WHERE drive_id = ? AND item_type='file' "
                "AND deleted_at_utc IS NULL AND path LIKE ?",
                (drive_id, prefix + "%"),
            ).fetchall()
            n = sum(1 for (p,) in rows if p.lower().endswith(EXTRACTABLE_SUFFIXES))
            (ok if n > 0 else stale).append(str(matter_id))
    return ok, stale


def disk_free_gb() -> float:
    from monitoring import disk_space

    return disk_space.free_bytes(Path(__file__).resolve().parents[2]) / 1e9


OPENROUTER_SPEND_CHECK_MAX_AGE_HOURS = 1.0 / 12


def openrouter_limit_remaining(*, state_path=None, refresh_fn=None) -> tuple[float | None, float | None]:
    "``(key_limit_remaining, key_limit)`` from the shared OpenRouter spend"
    try:
        if refresh_fn is None:
            from monitoring import openrouter_spend

            refresh_fn = openrouter_spend.refresh_if_stale
        kwargs = {"max_age_hours": OPENROUTER_SPEND_CHECK_MAX_AGE_HOURS}
        if state_path is not None:
            kwargs["state_path"] = state_path
        state = refresh_fn(**kwargs)
    except Exception:
        return None, None
    remaining = state.get("key_limit_remaining")
    limit = state.get("key_limit")
    if not isinstance(remaining, (int, float)) or not isinstance(limit, (int, float)):
        return None, None
    return float(remaining), float(limit)


def shard_of(matter_id: str, shards: int) -> int:
    "Stable partition independent of PYTHONHASHSEED, so concurrent driver"
    digest = hashlib.md5(matter_id.encode("utf-8")).hexdigest()
    return int(digest, 16) % shards


def _force_ids(cli_csv: str) -> list:
    "Matters to re-extract despite being already ragged: CLI list first,"
    if cli_csv:
        return [s.strip() for s in cli_csv.split(",") if s.strip()]
    try:
        lines = Path(FORCE_QUEUE_PATH).read_text(encoding="utf-8").split()
    except OSError:
        return []
    return lines[:FORCE_QUEUE_TAKE]


def _pop_force_queue(mid: str) -> None:
    try:
        lines = Path(FORCE_QUEUE_PATH).read_text(encoding="utf-8").split()
        lines = [l for l in lines if l != mid]
        Path(FORCE_QUEUE_PATH).write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    except OSError:
        pass


def select_todo(
    *,
    ok: list,
    stale: list,
    needs_work: set,
    shard: int,
    shards: int,
    force_csv: str,
    only_csv: str,
    force_ids_fn=_force_ids,
) -> dict:
    "Pure selection logic for what this run processes -- factored out of"
    todo = [m for m in ok if m in needs_work and shard_of(m, shards) == shard]

    only_ids = [s.strip() for s in only_csv.split(",") if s.strip()]
    only_set = set(only_ids) if only_ids else None
    if only_set:
        todo = [m for m in todo if m in only_set]

    forced = force_ids_fn(force_csv)
    refused: list = []
    unknown: list = []
    forcible: list = []
    if forced:
        ok_set, stale_set = set(ok), set(stale)
        refused = [m for m in forced if m in stale_set]
        unknown = [m for m in forced if m not in ok_set and m not in stale_set]
        forcible = [m for m in forced if m in ok_set and m not in todo]
        todo = todo + forcible
        if only_set and not force_csv:
            todo = [m for m in todo if m in only_set]

    return {
        "todo": todo,
        "forced": forced,
        "refused": refused,
        "unknown": unknown,
        "forcible": forcible,
        "only_ids": only_ids,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--force-matter-ids", default="",
        help="CSV of matter ids to re-extract even though already ragged (the "
             "#147 heal). Overrides the force queue file; shard split does not "
             "apply; stale/moved folders are still refused.",
    )
    ap.add_argument(
        "--only-matter-ids", default="",
        help="CSV of matter ids to restrict this run to -- everything else with "
             "new content is left for the next normal run. For a scoped manual "
             "backfill (e.g. a newly-seeded bucket) where sweeping every pending "
             "matter in the same run, under the same env (OCR fallback on/off, "
             "OpenRouter spend), is not what's wanted. Composes with "
             "--force-matter-ids (still applies its own already-ragged override) "
             "and with shard_of filtering; ignored if empty.",
    )
    args = ap.parse_args()

    shard = int(os.environ.get("RAG_DRIVER_SHARD", "0"))
    shards = int(os.environ.get("RAG_DRIVER_SHARDS", "1"))

    total = all_matter_ids()
    ok, stale = resolvable_matter_ids()
    needs_work = matters_with_new_content(ok)

    selection = select_todo(
        ok=ok, stale=stale, needs_work=needs_work, shard=shard, shards=shards,
        force_csv=args.force_matter_ids, only_csv=args.only_matter_ids,
    )
    todo = selection["todo"]
    forced = selection["forced"]
    if forced:
        if selection["refused"]:
            log(f"force list: {len(selection['refused'])} refused as stale/moved folder: {selection['refused']}")
        if selection["unknown"]:
            log(f"force list: {len(selection['unknown'])} have no seeded OneDrive root, skipped: {selection['unknown']}")
        log(f"force list: {len(selection['forcible'])} matters will be re-extracted (heal #147): {selection['forcible']}")
    forced_set = set(forced)
    log(
        f"=== overnight RAG run starting (shard {shard}/{shards}): {len(total)} matters "
        f"have a seeded OneDrive root; {len(ok)} of those currently resolve to >=1 "
        f"extractable file, {len(stale)} do not (stale/moved folder pointer — task #26, not attempted "
        f"here to avoid cross-client misattribution risk); {len(ok) - len(needs_work)} already "
        f"up to date (no unwatermarked file); {len(todo)} to do this run ==="
    )
    if stale:
        log(f"stale matter_ids (skipped, need task #26 fix first): {sorted(stale, key=lambda x: (len(x), x))}")
    log(f"disk free at start: {disk_free_gb():.1f} GB")

    completed = 0
    failed = 0
    empty_stale = 0
    spend_floor_pct = float(os.environ.get("CASEFORGE_OPENROUTER_LIMIT_REMAINING_FLOOR_PCT", "0.20"))
    for i, mid in enumerate(todo):
        free = disk_free_gb()
        if free < DISK_FREE_GB_MIN:
            log(f"ABORT: disk free {free:.1f}GB below {DISK_FREE_GB_MIN}GB threshold — stopping run")
            break

        remaining, limit = openrouter_limit_remaining()
        if remaining is not None and limit is not None and limit > 0:
            floor = limit * spend_floor_pct
            if remaining < floor:
                log(
                    f"ABORT: OpenRouter key_limit_remaining ${remaining:.2f} below "
                    f"${floor:.2f} floor ({spend_floor_pct:.0%} of ${limit:.2f} cap); "
                    "stopping run. This is a shared account-wide cap, not scoped to "
                    "this driver's own calls."
                )
                break

        log(f"[{i + 1}/{len(todo)}] matter {mid}: extracting{' (forced re-extract)' if mid in forced_set else ''}...")
        cmd = ["python3", "tools/rag/matter_content_extractor.py", "extract-batch", "--matter-id", mid]
        if mid in forced_set:
            cmd.append("--reprocess")
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        except subprocess.TimeoutExpired:
            log(f"  matter {mid}: EXTRACT FAILED: timed out after 1800s")
            failed += 1
            continue
        try:
            summary = json.loads(r.stdout)
        except Exception:
            log(f"  matter {mid}: EXTRACT FAILED: {r.stderr.strip()[:500]}")
            failed += 1
            continue
        log(f"  matter {mid}: extracted {summary}")

        batch = summary.get("batch")
        if not batch:
            log(
                f"  matter {mid}: 0 extractable files under its recorded folder_path — "
                f"likely a STALE/moved folder pointer (task #26 bug class), not a genuinely "
                f"empty matter. Not auto-healed (risk of cross-client misattribution); "
                f"needs the real live_matter_folder fix, then a re-run for this matter."
            )
            empty_stale += 1
            continue

        isummary = None
        last_stderr = ""
        for attempt in range(1, INGEST_RETRIES + 1):
            icmd = ["python3", "tools/rag/matter_content_indexer.py", "ingest-batch", batch, "--batch-size", "32"]
            if mid in forced_set:
                icmd.append("--reingest-duplicates")
            try:
                r2 = subprocess.run(icmd, capture_output=True, text=True, timeout=1800)
            except subprocess.TimeoutExpired:
                last_stderr = "timed out after 1800s"
                if attempt < INGEST_RETRIES:
                    log(f"  matter {mid}: ingest attempt {attempt}/{INGEST_RETRIES} timed out, retrying in {INGEST_RETRY_DELAY_S}s")
                    time.sleep(INGEST_RETRY_DELAY_S)
                continue
            try:
                isummary = json.loads(r2.stdout)
                break
            except Exception:
                last_stderr = r2.stderr.strip()[:500]
                if attempt < INGEST_RETRIES:
                    log(f"  matter {mid}: ingest attempt {attempt}/{INGEST_RETRIES} failed, retrying in {INGEST_RETRY_DELAY_S}s: {last_stderr[:200]}")
                    time.sleep(INGEST_RETRY_DELAY_S)
        if isummary is None:
            log(f"  matter {mid}: INGEST FAILED after {INGEST_RETRIES} attempts: {last_stderr}")
            failed += 1
            continue
        log(f"  matter {mid}: ingested {isummary}")
        completed += 1
        _pop_force_queue(mid)

    log(
        f"=== run finished: {completed} matters completed, {failed} failed, "
        f"{empty_stale} skipped as stale/moved-folder (task #26), "
        f"disk free now {disk_free_gb():.1f} GB ==="
    )


if __name__ == "__main__":
    main()
