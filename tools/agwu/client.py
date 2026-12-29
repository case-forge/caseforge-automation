#!/usr/bin/env python3
from __future__ import annotations

import sys
from dataclasses import dataclass, field
import re
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from clientdb_sql import search_clients
from sql.client_name_resolver import (
    build_candidates,
    classify_confidence,
    classify_query_kind,
    rank_candidates,
)


@dataclass
class Candidate:
    row: dict[str, Any]
    score: int
    margin: int
    match_sources: list[str] = field(default_factory=list)
    support_signals: list[str] = field(default_factory=list)


@dataclass
class ClientResolution:
    status: str
    matches: list[Candidate]
    display_query: str

    @property
    def top(self) -> Candidate | None:
        return self.matches[0] if self.matches else None


def _classify(query: str, query_kind: str, ranked) -> str:
    confidence, auto_resolve_safe, _hint = classify_confidence(query, query_kind, ranked)

    if auto_resolve_safe:
        return "resolved"
    if auto_resolve_safe is False and confidence != "low":
        return "ambiguous"
    return "not_found"


def _row_named(rows: list[dict], name: str) -> dict:

    def _norm(value: object) -> str:
        return " ".join(str(value or "").lower().split())

    wanted = _norm(name)
    for row in rows:
        if _norm(row.get("client_name")) == wanted:
            return row
    return rows[0]


def _finish(status: str, matches: list[Candidate], display_query: str, clean_query: str, caller: str) -> ClientResolution:
    if matches:
        from onboarding import client_removal

        kept = client_removal.visible_rows(matches, matter_id_of=lambda c: c.row.get("matter_id"))
        if len(kept) != len(matches):
            top_removed = not kept or kept[0] is not matches[0]
            matches = kept
            if not matches:
                status = "not_found"
            elif status == "resolved" and top_removed:
                status = "ambiguous"
    resolution = ClientResolution(status=status, matches=matches, display_query=display_query)
    from agwu.telemetry import log_client_resolution

    log_client_resolution(clean_query, resolution, caller=caller)
    return resolution


def _ranked_candidates(clean_query: str, query_kind: str) -> list:
    if query_kind != "name":
        return []
    try:
        candidates, alias_conflicts = build_candidates()
        return rank_candidates(clean_query, query_kind, candidates, alias_conflicts)
    except Exception:
        return []


def _reorder_rows_by_ranking(rows: list[dict], ranked: list) -> list[dict]:
    if not rows or not ranked:
        return list(rows)
    rank_index: dict[str, int] = {}
    for position, candidate in enumerate(ranked):
        name = str(getattr(candidate, "canonical_name", "") or "").strip().lower()
        if name and name not in rank_index:
            rank_index[name] = position
    if not rank_index:
        return list(rows)
    unranked = len(rank_index)
    return sorted(
        rows,
        key=lambda row: rank_index.get(
            str(row.get("client_name") or row.get("matter_name") or "").strip().lower(),
            unranked,
        ),
    )


def _fuzzy_extras(ranked: list, exact_rows: list[dict], limit: int) -> list[Candidate]:
    seen_names = {str(row.get("client_name") or "").strip().lower() for row in exact_rows}
    seen_matters = {str(row.get("matter_id")) for row in exact_rows if row.get("matter_id") is not None}
    extras: list[Candidate] = []
    for position, candidate in enumerate(ranked):
        if len(extras) >= limit:
            break
        name = str(getattr(candidate, "canonical_name", "") or "")
        if not name or name.strip().lower() in seen_names:
            continue
        rows = search_clients(name, limit=4)
        if not rows:
            continue
        row = _row_named(rows, name)
        matter_key = "" if row.get("matter_id") is None else str(row.get("matter_id"))
        if matter_key and matter_key in seen_matters:
            continue
        if matter_key:
            seen_matters.add(matter_key)
        next_score = ranked[position + 1].score if position + 1 < len(ranked) else -999
        extras.append(
            Candidate(
                row=row,
                score=candidate.score,
                margin=candidate.score - next_score,
                match_sources=list(getattr(candidate, "match_sources", [])),
                support_signals=list(getattr(candidate, "support_signals", [])),
            )
        )
    return extras


def _court_reference_key(query: str) -> str:
    try:
        from vergil.client_search import court_reference_from_query

        return str(court_reference_from_query(query) or "").strip()
    except Exception:
        return ""


def _startup_cache_rows(query: str, limit: int) -> tuple[list[dict], str]:
    try:
        from vergil.client_search import search_clients_from_cache

        rows, display = search_clients_from_cache(query, search_clients, limit)
        return list(rows or []), str(display or "")
    except Exception:
        return [], ""


_POSSESSIVE_RE = re.compile(r"(?<=[A-Za-z])['\u2019]s\b", re.IGNORECASE)
_MONTHS = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
_DATE_PHRASE_RE = re.compile(
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{_MONTHS})\b|\b(?:{_MONTHS})\s+\d{{1,2}}(?:st|nd|rd|th)?\b",
    re.IGNORECASE,
)
_MAX_NAME_WORDS = 6


def strip_possessive(query: str) -> str:
    return " ".join(_POSSESSIVE_RE.sub("", str(query or "")).split())


def names_no_client(query: str) -> bool:
    text = str(query or "")
    return bool(_DATE_PHRASE_RE.search(text)) or len(text.split()) > _MAX_NAME_WORDS


def _row_carries_name(row: dict, query: str) -> bool:
    import name_match

    return name_match.any_carries_name([row.get("client_name"), row.get("matter_name")], query)


def resolve_client(query: str, *, limit: int = 6, caller: str = "") -> ClientResolution:
    clean_query = strip_possessive(query)
    if not clean_query:
        return _finish("not_found", [], clean_query, clean_query, caller)
    if classify_query_kind(clean_query) == "name" and names_no_client(clean_query):
        return _finish("not_found", [], clean_query, clean_query, caller)

    probe_limit = max(int(limit or 0), 2)
    exact_rows = search_clients(clean_query, limit=probe_limit)
    query_kind = classify_query_kind(clean_query)

    if len(exact_rows) == 1 and (query_kind != "name" or _row_carries_name(exact_rows[0], clean_query)):
        matches = [
            Candidate(row=exact_rows[0], score=100, margin=100, match_sources=["exact_search"], support_signals=[])
        ]
        return _finish("resolved", matches, clean_query, clean_query, caller)

    ranked = _ranked_candidates(clean_query, query_kind)

    if exact_rows:
        ordered = _reorder_rows_by_ranking(exact_rows, ranked)
        matches = [
            Candidate(row=row, score=0, margin=0, match_sources=["exact_search_multiple"], support_signals=[])
            for row in ordered[:limit]
        ]
        matches.extend(_fuzzy_extras(ranked, ordered, limit))
        return _finish("ambiguous", matches, clean_query, clean_query, caller)

    status = _classify(clean_query, query_kind, ranked)

    matches = []
    seen_matter_ids: set[str] = set()
    top_ranked_survived = False
    for position, candidate in enumerate(ranked):
        rows = search_clients(candidate.canonical_name, limit=4)
        if not rows:
            continue
        row = _row_named(rows, candidate.canonical_name)
        matter_key = "" if row.get("matter_id") is None else str(row.get("matter_id"))
        if matter_key and matter_key in seen_matter_ids:
            continue
        if matter_key:
            seen_matter_ids.add(matter_key)
        next_score = ranked[position + 1].score if position + 1 < len(ranked) else -999
        matches.append(
            Candidate(
                row=row,
                score=candidate.score,
                margin=candidate.score - next_score,
                match_sources=list(getattr(candidate, "match_sources", [])),
                support_signals=list(getattr(candidate, "support_signals", [])),
            )
        )
        if position == 0:
            top_ranked_survived = True
        if len(matches) >= limit:
            break

    if matches:
        if status == "resolved" and not top_ranked_survived:
            status = "ambiguous"
        return _finish(status, matches, clean_query, clean_query, caller)

    ref_query = _court_reference_key(clean_query)
    if ref_query and ref_query != clean_query:
        ref_rows = search_clients(ref_query, limit=probe_limit)
        if ref_rows:
            display = f"{clean_query} -> {ref_query}"
            if len(ref_rows) == 1:
                matches = [
                    Candidate(
                        row=ref_rows[0],
                        score=100,
                        margin=100,
                        match_sources=["exact_search", "court_reference"],
                        support_signals=[],
                    )
                ]
                return _finish("resolved", matches, display, clean_query, caller)
            matches = [
                Candidate(
                    row=row,
                    score=0,
                    margin=0,
                    match_sources=["exact_search_multiple", "court_reference"],
                    support_signals=[],
                )
                for row in ref_rows[:limit]
            ]
            return _finish("ambiguous", matches, display, clean_query, caller)

    cache_rows, cache_display = _startup_cache_rows(clean_query, limit)
    if cache_rows:
        matches = [
            Candidate(row=row, score=0, margin=0, match_sources=["startup_cache"], support_signals=[])
            for row in cache_rows[:limit]
        ]
        return _finish("ambiguous", matches, cache_display or clean_query, clean_query, caller)

    return _finish("not_found", [], clean_query, clean_query, caller)
