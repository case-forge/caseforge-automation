#!/usr/bin/env python3
"What would re-driving each blocked mail-intake job do now? A read-only triage of the blocked pile."

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable

REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

JOB_TYPE = "mail-intake"

COMPLETE_FILED = "1a_would_complete_filed"
COMPLETE_NO_FILING = "1b_would_complete_without_filing"
REMAINS_BLOCKED_MATTER = "2_remains_blocked_matter"
NEEDS_HUMAN_ROUTE = "3_needs_human_route"
JUNK = "4_junk"
DUPLICATE_HANDLED = "5_duplicate_already_handled"
GONE_OR_MOVED = "6_gone_or_moved"
HUMAN_DECISION = "x_has_human_decision"
REFERRALPARTNER = "x_referralpartner_intake"
DOCUMENSO = "x_documenso_completion"
LOOKUP_FAILED = "x_lookup_failed"
REPLAY_ERROR = "x_replay_error"

OUTCOMES = (
    COMPLETE_FILED, COMPLETE_NO_FILING, REMAINS_BLOCKED_MATTER, NEEDS_HUMAN_ROUTE, JUNK, DUPLICATE_HANDLED,
    GONE_OR_MOVED, HUMAN_DECISION, REFERRALPARTNER, DOCUMENSO, LOOKUP_FAILED, REPLAY_ERROR,
)
REDRIVE_OUTCOMES = (COMPLETE_FILED, JUNK)

AGE_BANDS = ("0-1d", "2-7d", "8-14d", "15-30d", ">30d")
YOUNG_DAYS = 30

REFERRALPARTNER_REASONS = frozenset({"referralpartner_intake_route"})
DOCUMENSO_REASONS = frozenset({"documenso_completion_id_unresolved"})
ROUTE_REASONS = frozenset({"route_uncertain", "counsel_relationship_uncertain", "ai_junk_disputed", "ai_confidence_invalid"})
MATTER_REASONS = frozenset({"matter_unmatched", "matter_ambiguous", "matter_low_confidence", "matter_folder_not_found", "target_folder_missing"})
LOOKUP_REASONS = frozenset({"thread_root_lookup_failed", "onedrive_index_unavailable", "load_onedrive_index_failed"})
UNRELIABLE_STAGES = frozenset({"load_matters", "load_onedrive_index"})

REGISTER_JSONL = REPO_ROOT / "telemetry" / "email-print-archive" / "register.jsonl"
PRINT_STATE_JSON = REPO_ROOT / "telemetry" / "email-print-archive" / "state.json"


class GraphGone(Exception):
    "The message is no longer at that id in the mailbox."




def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""


def _parse_utc(text: str) -> dt.datetime | None:
    try:
        value = dt.datetime.fromisoformat(str(text or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def age_days(created_utc: str, now: dt.datetime) -> int | None:
    created = _parse_utc(created_utc)
    return None if created is None else max(0, (now - created).days)


def age_band(created_utc: str, now: dt.datetime) -> str:
    "The age band of a job; an unreadable created time is the oldest band, never the youngest."
    days = age_days(created_utc, now)
    if days is None or days > YOUNG_DAYS:
        return ">30d"
    if days <= 1:
        return "0-1d"
    if days <= 7:
        return "2-7d"
    if days <= 14:
        return "8-14d"
    return "15-30d"


def _json(text: Any) -> dict[str, Any]:
    try:
        value = json.loads(str(text or "{}"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def open_read_only(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{Path(db_path)}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn




def load_blocked(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    "Every blocked mail-intake job, newest first, with the facts the triage needs. No content."
    human = {
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT e.job_id FROM agent_job_events e JOIN agent_jobs j ON j.job_id = e.job_id "
            "WHERE j.job_type = ? AND j.status = 'blocked' AND e.event_type LIKE 'human_resolved%'",
            (JOB_TYPE,),
        )
    }
    jobs: list[dict[str, Any]] = []
    for row in conn.execute(
        "SELECT job_id, blocker_text, created_utc, payload_json, state_json FROM agent_jobs "
        "WHERE job_type = ? AND status = 'blocked' ORDER BY created_utc DESC, job_id",
        (JOB_TYPE,),
    ):
        state = _json(row["state_json"])
        message = state.get("message") if isinstance(state.get("message"), dict) else {}
        recommendation = state.get("recommendation") if isinstance(state.get("recommendation"), dict) else {}
        reason = (str(row["blocker_text"] or "").split(";")[0].strip()) or str(recommendation.get("manual_review_reason") or "") or "(empty)"
        route = str(((state.get("routing") or {}).get("applied_route") or {}).get("route") or (state.get("deterministic") or {}).get("route") or "")
        jobs.append(
            {
                "job_id": str(row["job_id"]),
                "created_utc": str(row["created_utc"] or ""),
                "reason": reason,
                "stored_route": route,
                "internet_hash": str(message.get("internet_message_id_hash") or ""),
                "payload": _json(row["payload_json"]),
                "human": str(row["job_id"]) in human,
            }
        )
    return jobs


def _done_internet_hashes(conn: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT json_extract(state_json, '$.message.internet_message_id_hash') FROM agent_jobs "
            "WHERE job_type = ? AND status = 'done' "
            "AND COALESCE(json_extract(state_json, '$.message.internet_message_id_hash'), '') <> ''",
            (JOB_TYPE,),
        )
    }


def _trigger_internet_hashes(conn: sqlite3.Connection) -> set[str]:
    try:
        rows = conn.execute("SELECT internet_message_id FROM pipeline_triggers WHERE internet_message_id <> ''").fetchall()
    except sqlite3.OperationalError:
        return set()
    return {_sha256(str(r[0]).strip()) for r in rows}


def load_register_hashes(path: Path = REGISTER_JSONL) -> set[str]:
    "The print register's ``message_key_hash`` values (sha1 of the internet id): hashes only."
    found: set[str] = set()
    try:
        handle = path.open("r", encoding="utf-8")
    except OSError:
        return found
    with handle:
        for line in handle:
            key = str(_json(line).get("message_key_hash") or "").strip()
            if key:
                found.add(key)
    return found


def load_state_hashes(path: Path = PRINT_STATE_JSON) -> set[str]:
    try:
        processed = json.loads(path.read_text(encoding="utf-8")).get("processed") or {}
    except (OSError, ValueError, AttributeError):
        return set()
    return {str(key) for key in processed} if isinstance(processed, dict) else set()




def reading(report: dict[str, Any]) -> tuple[str, str]:
    "(outcome, sub-label) for a replay report, before duplicate and mailbox evidence."
    for row in report.get("lookup_errors") or []:
        if str(row.get("stage") or "") in UNRELIABLE_STAGES:
            return LOOKUP_FAILED, str(row.get("stage"))
    action = str((report.get("recommendation") or {}).get("action") or "")
    holds = report.get("holds") or {}
    route = str(report.get("route") or "")
    if action == "ignore":
        return JUNK, str(report.get("route_source") or "")
    if action == "email_print_archive":
        if holds.get("filing_hold"):
            return COMPLETE_NO_FILING, f"filing_hold:{holds['filing_hold']}"
        return COMPLETE_FILED, ""
    if action == "processed_no_action":
        processed = str(holds.get("processed_reason") or "")
        if processed == "target_folder_missing":
            return REMAINS_BLOCKED_MATTER, processed
        if processed == "stale_graph_message_404":
            return GONE_OR_MOVED, "gone"
        return COMPLETE_NO_FILING, processed
    if action == "deferred_review":
        return COMPLETE_NO_FILING, f"deferred:{holds.get('deferred_review_reason', '')}"
    if action == "manual_review":
        reason = str(holds.get("manual_review_reason") or "")
        if route == "ReferralPartner":
            return REFERRALPARTNER, reason
        if reason in LOOKUP_REASONS:
            return LOOKUP_FAILED, reason
        if route == "Review" or reason in ROUTE_REASONS:
            return NEEDS_HUMAN_ROUTE, reason
        if reason in MATTER_REASONS:
            from mail_blocked_reasons import unsorted_bucket

            return REMAINS_BLOCKED_MATTER, unsorted_bucket(route, reason) or reason
        return NEEDS_HUMAN_ROUTE, reason or "unknown_hold"
    return REPLAY_ERROR, f"unknown_action:{action}"


def _evidence(job: dict[str, Any], keys: dict[str, str], sources: dict[str, Any]) -> list[str]:
    found: list[str] = []
    digest = job["internet_hash"]
    if digest and digest in sources["done"]:
        found.append("done_job")
    if digest and digest in sources["triggers"]:
        found.append("pipeline_trigger")
    for name in ("sha1_internet", "sha1_id"):
        key = str(keys.get(name) or "")
        if not key:
            continue
        if key in sources["register"] and "print_register" not in found:
            found.append("print_register")
        if key in sources["state"] and "print_state" not in found:
            found.append("print_state")
    return found




class MailboxProbe:
    "Is the message still where it arrived: the Inbox, or Sent Items for mail the firm sent? One GET per message"

    def __init__(self, client: Any) -> None:
        self._client = client
        self._inbox = ""
        self._sent: str | None = None

    def _inbox_id(self) -> str:
        if not self._inbox:
            data = self._client.graph("GET", self._client.mailbox_path("/mailFolders/inbox"), params={"$select": "id"})
            self._inbox = str((data or {}).get("id") or "")
        return self._inbox

    def _sent_id(self) -> str:
        "Sent Items' id, read once. A failed read is \"\" (not retried): a sent message then reads as ``elsewhere``,"
        if self._sent is None:
            try:
                data = self._client.graph("GET", self._client.mailbox_path("/mailFolders/sentitems"), params={"$select": "id"})
                self._sent = str((data or {}).get("id") or "")
            except Exception:
                self._sent = ""
        return self._sent

    def __call__(self, job: dict[str, Any]) -> str:
        message_id = str((job.get("payload") or {}).get("message_id") or "")
        if not message_id:
            return "unknown"
        try:
            inbox = self._inbox_id()
            data = self._client.graph(
                "GET", self._client.mailbox_path(f"/messages/{message_id}"), params={"$select": "id,parentFolderId"}
            )
        except GraphGone:
            return "gone"
        except Exception as exc:
            return "gone" if int(getattr(exc, "status", 0) or 0) == 404 else "unknown"
        parent = str((data or {}).get("parentFolderId") or "")
        if not parent or not inbox:
            return "unknown"
        if parent == inbox:
            return "inbox"
        return "sent" if parent == self._sent_id() else "elsewhere"




def _row_for(job: dict[str, Any], now: dt.datetime) -> dict[str, Any]:
    return {
        "job_id": job["job_id"],
        "band": age_band(job["created_utc"], now),
        "reason": job["reason"],
        "stored_route": job["stored_route"],
        "outcome": "",
        "sub": "",
        "underlying": "",
        "evidence": [],
        "mailbox": "",
        "source": "",
        "twin_blocked": False,
        "redrive_candidate": False,
    }


def _load_rows(path: Path | None) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    if path is None or not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        row = _json(line)
        if row.get("job_id"):
            rows[str(row["job_id"])] = row
    return rows


def run(
    *,
    db_path: str | Path,
    now: dt.datetime,
    replay_fn: Callable[..., dict[str, Any]],
    mailbox_fn: Callable[[dict[str, Any]], str],
    register_hashes: Iterable[str] | None = None,
    state_hashes: Iterable[str] | None = None,
    reasons: Iterable[str] = (),
    job_ids: Iterable[str] = (),
    limit: int = 0,
    live_sample: int = 0,
    rows_path: Path | None = None,
    progress: Callable[[int, int], None] | None = None,
    any_age: bool = False,
) -> dict[str, Any]:
    "Triage the blocked pile. ``replay_fn(job, live=False)`` returns a ``replay.summarise`` report."
    conn = open_read_only(db_path)
    try:
        jobs = load_blocked(conn)
        sources = {
            "done": _done_internet_hashes(conn),
            "triggers": _trigger_internet_hashes(conn),
            "register": set(register_hashes or ()),
            "state": set(state_hashes or ()),
        }
    finally:
        conn.close()

    wanted = set(reasons)
    only = set(job_ids)
    all_jobs = jobs
    jobs = [j for j in jobs if not only or j["job_id"] in only]
    done_rows = _load_rows(rows_path)
    todo = [j for j in jobs if (not wanted or j["reason"] in wanted) and j["job_id"] not in done_rows]
    if limit:
        todo = todo[: int(limit)]

    live_ids = _pick_live_sample(jobs, now, live_sample, set(done_rows)) if live_sample else set()
    out_handle = rows_path.open("a", encoding="utf-8") if rows_path is not None else None
    try:
        for index, job in enumerate(todo, 1):
            row = _triage_one(job, now, replay_fn, mailbox_fn, sources, live=job["job_id"] in live_ids)
            done_rows[row["job_id"]] = row
            if out_handle is not None:
                out_handle.write(json.dumps(row, sort_keys=True) + "\n")
                out_handle.flush()
            if progress:
                progress(index, len(todo))
    finally:
        if out_handle is not None:
            out_handle.close()

    in_scope = {j["job_id"]: j for j in jobs if not wanted or j["reason"] in wanted}
    rows = [done_rows[job_id] for job_id in in_scope if job_id in done_rows]
    _mark_twins_and_candidates(rows, {j["job_id"]: j for j in all_jobs}, any_age=any_age)
    return {"rows": rows, "summary": summarise(rows, blocked_total=len(in_scope))}


def _pick_live_sample(jobs: list[dict[str, Any]], now: dt.datetime, size: int, already: set[str]) -> set[str]:
    "A stable pick of young, replayable jobs: ordered by a hash of the job id, never by content."
    eligible = [
        j for j in jobs
        if j["job_id"] not in already and not j["human"]
        and j["reason"] not in REFERRALPARTNER_REASONS | DOCUMENSO_REASONS
        and (age_days(j["created_utc"], now) is not None and age_days(j["created_utc"], now) <= YOUNG_DAYS)
    ]
    eligible.sort(key=lambda j: _sha256(j["job_id"]))
    return {j["job_id"] for j in eligible[: int(size)]}


def _triage_one(job, now, replay_fn, mailbox_fn, sources, *, live: bool) -> dict[str, Any]:
    row = _row_for(job, now)
    if job["human"]:
        row["outcome"] = HUMAN_DECISION
        return row
    if job["reason"] in REFERRALPARTNER_REASONS:
        row["outcome"] = REFERRALPARTNER
        return row
    if job["reason"] in DOCUMENSO_REASONS:
        row["outcome"] = DOCUMENSO
        return row

    row["mailbox"] = _safe_mailbox(mailbox_fn, job)
    if row["mailbox"] == "gone":
        row["outcome"], row["sub"] = GONE_OR_MOVED, "gone"
        return row
    try:
        report = replay_fn(job, live=False)
    except Exception as exc:
        row["outcome"], row["sub"] = REPLAY_ERROR, type(exc).__name__
        return row
    replay_block = report.get("replay") or {}
    row["source"] = str(replay_block.get("source") or "")
    row["model_mode"] = str(replay_block.get("model_mode") or "")
    row["stored_model_answer"] = bool(replay_block.get("stored_route_answer"))
    underlying, sub = reading(report)
    row["underlying"], row["sub"] = underlying, sub
    row["evidence"] = _evidence(job, replay_block.get("handled_keys") or {}, sources)
    row["outcome"] = underlying
    if row["evidence"]:
        row["outcome"] = DUPLICATE_HANDLED
    elif row["mailbox"] == "elsewhere":
        row["outcome"], row["sub"] = GONE_OR_MOVED, "moved"
    if live:
        try:
            row["live"] = reading(replay_fn(job, live=True))[0]
        except Exception as exc:
            row["live"] = f"error:{type(exc).__name__}"
    return row


def _safe_mailbox(mailbox_fn, job) -> str:
    try:
        return str(mailbox_fn(job) or "unknown")
    except Exception:
        return "unknown"


def _mark_twins_and_candidates(rows: list[dict[str, Any]], jobs: dict[str, dict[str, Any]], *, any_age: bool = False) -> None:
    "``jobs`` is every blocked job, so the newest twin is the newest of all, not of the rows in hand."
    groups: dict[str, list[dict[str, Any]]] = {}
    for job in jobs.values():
        if job["internet_hash"]:
            groups.setdefault(job["internet_hash"], []).append(job)
    newest: dict[str, str] = {}
    size: dict[str, int] = {}
    for digest, members in groups.items():
        members.sort(key=lambda j: (j["created_utc"], j["job_id"]), reverse=True)
        newest[digest] = members[0]["job_id"]
        size[digest] = len(members)
    for row in rows:
        digest = jobs[row["job_id"]]["internet_hash"]
        row["twin_blocked"] = bool(digest) and size.get(digest, 0) > 1
        young = any_age or row["band"] != ">30d"
        is_newest = not digest or newest.get(digest) == row["job_id"]
        row["redrive_candidate"] = bool(row["outcome"] in REDRIVE_OUTCOMES and young and is_newest)


def candidate_ids(rows: dict[str, dict[str, Any]], *, any_age: bool = False) -> list[str]:
    "Job ids from an earlier rows file worth re-checking: a re-drive outcome and young. The flag stored in the"
    return [job_id for job_id, row in rows.items() if row.get("outcome") in REDRIVE_OUTCOMES and (any_age or row.get("band") != ">30d")]


def summarise(rows: list[dict[str, Any]], *, blocked_total: int | None = None) -> dict[str, Any]:
    cells = Counter((r["outcome"], r["band"], r["reason"]) for r in rows)
    by_band: dict[str, Counter] = {}
    for r in rows:
        by_band.setdefault(r["outcome"], Counter())[r["band"]] += 1
    replayed = [r for r in rows if r.get("source")]
    live = [r for r in rows if "live" in r]
    live_same = sum(1 for r in live if r["live"] == r["underlying"])
    return {
        "total": len(rows),
        "blocked_in_database": blocked_total if blocked_total is not None else len(rows),
        "cells": [
            {"outcome": o, "band": b, "reason": reason, "n": n}
            for (o, b, reason), n in sorted(cells.items(), key=lambda kv: (kv[0][0], AGE_BANDS.index(kv[0][1]), kv[0][2]))
        ],
        "outcome_by_band": {o: {b: c.get(b, 0) for b in AGE_BANDS} for o, c in sorted(by_band.items())},
        "outcome_totals": dict(sorted(Counter(r["outcome"] for r in rows).items())),
        "sub_labels": _sub_labels(rows),
        "evidence": dict(sorted(Counter(e for r in rows for e in r["evidence"]).items())),
        "underlying_of_duplicates": dict(sorted(Counter(r["underlying"] for r in rows if r["outcome"] == DUPLICATE_HANDLED).items())),
        "underlying_of_gone_or_moved": dict(sorted(Counter(f'{r["sub"]}/{r["underlying"] or "-"}' for r in rows if r["outcome"] == GONE_OR_MOVED).items())),
        "mailbox": dict(sorted(Counter(r["mailbox"] or "-" for r in rows).items())),
        "redrive_candidates": {o: sum(1 for r in rows if r["redrive_candidate"] and r["outcome"] == o) for o in REDRIVE_OUTCOMES},
        "twin_blocked_jobs": sum(1 for r in rows if r["twin_blocked"]),
        "sample": {
            "replayed": len(replayed),
            "source": dict(sorted(Counter(r["source"] for r in replayed).items())),
            "with_stored_model_answer": sum(1 for r in replayed if r.get("stored_model_answer")),
            "without_stored_model_answer": sum(1 for r in replayed if not r.get("stored_model_answer")),
            "errors": sum(1 for r in rows if r["outcome"] == REPLAY_ERROR),
            "live_sample": {"n": len(live), "same_outcome": live_same, "differs": len(live) - live_same} if live else {},
        },
    }


def _sub_labels(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    out: dict[str, Counter] = {}
    for r in rows:
        if r["sub"]:
            out.setdefault(r["outcome"], Counter())[r["sub"]] += 1
    return {o: dict(c.most_common()) for o, c in sorted(out.items())}



REDRIVEN_EVENT = "redriven_blocked_triage"


def select_batch(rows: list[dict[str, Any]], size: int) -> list[str]:
    "Job ids of the first ``size`` fresh re-drive candidates, in the rows' order (newest first)."
    return [r["job_id"] for r in rows if r.get("redrive_candidate")][: int(size)]


def redrive(*, db_path: str | Path, job_ids: Iterable[str], apply: bool = True) -> dict[str, Any]:
    "Put these blocked jobs back on the normal queue (``blocked`` -> ``queued``), nothing else."
    from tools.agents import job_queue

    requeued: list[str] = []
    skipped: dict[str, str] = {}
    with job_queue.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for job_id in list(dict.fromkeys(job_ids)):
            row = conn.execute(
                "SELECT status, blocker_text, job_type FROM agent_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if row is None or row["job_type"] != JOB_TYPE or row["status"] != "blocked":
                skipped[job_id] = "no_longer_blocked"
                continue
            reason = str(row["blocker_text"] or "").split(";")[0].strip()
            if reason in REFERRALPARTNER_REASONS | DOCUMENSO_REASONS:
                skipped[job_id] = "excluded_reason"
                continue
            human = conn.execute(
                "SELECT 1 FROM agent_job_events WHERE job_id = ? AND event_type LIKE 'human_resolved%' LIMIT 1", (job_id,)
            ).fetchone()
            if human:
                skipped[job_id] = "has_human_decision"
                continue
            if apply:
                conn.execute(
                    "UPDATE agent_jobs SET status = 'queued', blocker_text = '', error_text = '', locked_by = NULL, "
                    "locked_utc = NULL, finished_utc = NULL, updated_utc = ? WHERE job_id = ? AND status = 'blocked'",
                    (job_queue.utc_now_z(), job_id),
                )
                job_queue._insert_event(
                    conn, job_id, REDRIVEN_EVENT, "Re-queued: the blocked-pile triage found it would now complete or be ignored", {"reason": reason}
                )
            requeued.append(job_id)
        conn.commit()
    return {"requeued": requeued, "skipped": skipped, "applied": bool(apply)}




def render_text(summary: dict[str, Any]) -> str:
    lines = [f"blocked jobs triaged: {summary['total']} (of {summary['blocked_in_database']} blocked)"]
    header = f"{'outcome':36}" + "".join(f"{b:>8}" for b in AGE_BANDS) + f"{'total':>8}"
    lines += ["", header, "-" * len(header)]
    for outcome in OUTCOMES:
        bands = (summary["outcome_by_band"] or {}).get(outcome)
        if not bands:
            continue
        lines.append(f"{outcome:36}" + "".join(f"{bands[b]:>8}" for b in AGE_BANDS) + f"{sum(bands.values()):>8}")
    lines += ["", "by outcome and stored reason:"]
    for outcome in OUTCOMES:
        reasons = Counter()
        for cell in summary["cells"]:
            if cell["outcome"] == outcome:
                reasons[cell["reason"]] += cell["n"]
        if reasons:
            lines.append(f"  {outcome}: " + ", ".join(f"{k} {v}" for k, v in reasons.most_common()))
    for title, key in (("sub-labels", "sub_labels"), ("duplicate evidence", "evidence"), ("mailbox", "mailbox")):
        if summary[key]:
            lines += ["", f"{title}: {json.dumps(summary[key], sort_keys=True)}"]
    lines += ["", f"re-drive candidates (younger than {YOUNG_DAYS} days, newest twin only): {summary['redrive_candidates']}"]
    lines.append(f"sample: {json.dumps(summary['sample'], sort_keys=True)}")
    return "\n".join(lines)




def _matter_fingerprint(matters: Any) -> tuple:
    return tuple((str(m.matter_id), str(m.canonical_name), str(m.live_matter_folder)) for m in matters)


def memoise_matter_lookups(module: Any) -> None:
    "Make the classifier's matter loading and merging run once per triage, not once per job."
    load, merge = module._load_matters, module._merge_matters_prefer_onedrive
    loaded: dict[str, Any] = {}
    merged: dict[tuple, Any] = {}

    def cached_load(selected_client: str = "") -> Any:
        if selected_client not in loaded:
            loaded[selected_client] = load(selected_client)
        return loaded[selected_client]

    def cached_merge(folder_matters: Any, sql_matters: Any) -> Any:
        key = (_matter_fingerprint(folder_matters), _matter_fingerprint(sql_matters))
        if key not in merged:
            merged[key] = merge(folder_matters, sql_matters)
        return list(merged[key])

    module._load_matters = cached_load
    module._merge_matters_prefer_onedrive = cached_merge



def _live_wiring(args: argparse.Namespace):
    "The replay function and mailbox probe over a real, read-only Graph client."
    from tools.mail_intake import replay
    from tools.mail_intake.core import make_mail_client

    from tools.mail_intake import classifier

    memoise_matter_lookups(classifier)
    base = replay.build_parser().parse_args([])
    base.db_path = str(args.db_path or "")
    base.source = "auto"
    client = replay.ReadOnlyGraph(make_mail_client(replay._classifier_args(base, "", False)))

    def replay_fn(job: dict[str, Any], live: bool = False) -> dict[str, Any]:
        call = argparse.Namespace(**vars(base))
        call.job_id = job["job_id"]
        call.message_id = ""
        call.capture = ""
        call.model = "live" if live else "stored"
        try:
            classification = replay.replay(call, client=client)
        except SystemExit as exc:
            raise RuntimeError(f"replay refused: {exc}") from None
        return replay.summarise(classification)

    return replay_fn, MailboxProbe(client)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db-path", default="", help="Ops database (default: the usual one).")
    parser.add_argument("--out", default="", help="Append one JSON row per job here; a re-run resumes from it.")
    parser.add_argument("--reason", action="append", default=[], help="Only jobs blocked for this stored reason (repeatable).")
    parser.add_argument("--limit", type=int, default=0, help="Triage at most this many (newest first).")
    parser.add_argument("--live-sample", type=int, default=0, help="Ask the live model for this many young jobs, to measure drift (default 0: no model call).")
    parser.add_argument("--no-mailbox-check", action="store_true", help="Skip the one-GET-per-message Inbox check.")
    parser.add_argument("--json", action="store_true", help="Print the summary as JSON.")
    parser.add_argument("--redrive-from", default="", help="A rows file from an earlier run: re-check its re-drive candidates fresh and re-queue one batch of them.")
    parser.add_argument("--batch-size", type=int, default=25, help="How many candidates one --redrive-from call re-queues.")
    parser.add_argument("--apply", action="store_true", help="With --redrive-from: actually re-queue (default: say what would be).")
    parser.add_argument("--any-age", action="store_true", help=f"Let a job over {YOUNG_DAYS} days old be a re-drive candidate (default: young jobs only).")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from env_bootstrap import load_repo_secrets

    load_repo_secrets(repo_root=REPO_ROOT, required_keys=())
    from tools.agents import job_queue

    db_path = job_queue.resolve_db_path(args.db_path or None)
    replay_fn, probe = _live_wiring(args)
    if args.redrive_from:
        return _redrive_main(args, db_path, replay_fn, probe)
    result = run(
        db_path=db_path,
        now=dt.datetime.now(dt.timezone.utc),
        replay_fn=replay_fn,
        mailbox_fn=(lambda job: "unknown") if args.no_mailbox_check else probe,
        register_hashes=load_register_hashes(),
        state_hashes=load_state_hashes(),
        reasons=args.reason,
        limit=args.limit,
        live_sample=args.live_sample,
        rows_path=Path(args.out) if args.out else None,
        progress=lambda i, n: print(f"\r{i}/{n}", end="", file=sys.stderr) if i % 25 == 0 or i == n else None,
        any_age=args.any_age,
    )
    print(file=sys.stderr)
    print(json.dumps(result["summary"], indent=2, sort_keys=True) if args.json else render_text(result["summary"]))
    return 0


def _redrive_main(args: argparse.Namespace, db_path: Path, replay_fn: Any, probe: Any) -> int:
    earlier = _load_rows(Path(args.redrive_from))
    ids = candidate_ids(earlier, any_age=args.any_age)
    if not ids:
        print(json.dumps({"earlier_candidates": 0, "requeued": 0}))
        return 0
    fresh = run(
        db_path=db_path, now=dt.datetime.now(dt.timezone.utc), replay_fn=replay_fn, mailbox_fn=probe,
        register_hashes=load_register_hashes(), state_hashes=load_state_hashes(), job_ids=ids,
        any_age=args.any_age,
    )
    batch = select_batch(fresh["rows"], args.batch_size)
    outcome = redrive(db_path=db_path, job_ids=batch, apply=args.apply)
    report = {
        "earlier_candidates": len(ids),
        "still_blocked_and_rechecked": len(fresh["rows"]),
        "fresh_outcomes": fresh["summary"]["outcome_totals"],
        "fresh_candidates": sum(1 for r in fresh["rows"] if r["redrive_candidate"]),
        "batch": len(batch),
        "requeued": len(outcome["requeued"]) if args.apply else 0,
        "would_requeue": 0 if args.apply else len(outcome["requeued"]),
        "skipped": outcome["skipped"],
        "applied": bool(args.apply),
        "job_ids": outcome["requeued"],
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
