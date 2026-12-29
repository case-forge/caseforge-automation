from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from .classifier import (
    DEFAULT_CONFIDENT_ENOUGH,
    JSON_OBJECT_RE,
    RouteDecision,
    _model_runner,
    _normalise_space,
    _safe_float,
    ai_decision_needed,
    ai_missing_field_policy,
    ai_prompt_payload,
    ai_prompt_preamble,
    ai_routing_policy,
    build_ai_prompt,
    build_escalation_prompt,
    escalation_needed,
    normalise_model_route,
    configured_ai_models,
    run_ai_decision,
    take_last_model_call,
)
from . import destinations

DEFAULT_BATCH_SIZE = 10
DEFAULT_IDLE_SECONDS = 0.0
DEFAULT_MAX_WAIT_SECONDS = 600.0
DEFAULT_URGENT_ROUTES: tuple[str, ...] = ()


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class BatchPolicy:

    max_size: int = DEFAULT_BATCH_SIZE
    idle_seconds: float = DEFAULT_IDLE_SECONDS
    max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS
    urgent_routes: frozenset[str] = frozenset(DEFAULT_URGENT_ROUTES)

    @classmethod
    def from_env(cls) -> "BatchPolicy":
        raw_routes = os.getenv("CASEFORGE_MAIL_INTAKE_BATCH_URGENT_ROUTES", "")
        routes = tuple(part.strip() for part in raw_routes.split(",") if part.strip()) or DEFAULT_URGENT_ROUTES
        return cls(
            max_size=max(1, _env_int("CASEFORGE_MAIL_INTAKE_BATCH_SIZE", DEFAULT_BATCH_SIZE)),
            idle_seconds=max(0.0, _env_float("CASEFORGE_MAIL_INTAKE_BATCH_IDLE_SECONDS", DEFAULT_IDLE_SECONDS)),
            max_wait_seconds=max(0.0, _env_float("CASEFORGE_MAIL_INTAKE_BATCH_MAX_WAIT_SECONDS", DEFAULT_MAX_WAIT_SECONDS)),
            urgent_routes=frozenset(routes),
        )

    def urgent_reason(self, deterministic: RouteDecision) -> str:
        route = str(getattr(deterministic, "route", "") or "")
        if route in self.urgent_routes:
            return f"urgent_route:{route}"
        return ""


@dataclass
class PendingItem:

    job_id: str
    message_id: str
    message: dict[str, Any]
    deterministic: RouteDecision
    added_at: float
    urgent_reason: str = ""
    phase_ms: dict[str, int] = field(default_factory=dict)


@dataclass
class Batch:

    policy: BatchPolicy = field(default_factory=BatchPolicy)
    items: list[PendingItem] = field(default_factory=list)
    _seen: set[str] = field(default_factory=set)

    def __len__(self) -> int:
        return len(self.items)

    def holds(self, job_id: str) -> bool:
        return str(job_id) in self._seen

    def add(self, item: PendingItem) -> bool:
        if self.holds(item.job_id):
            return False
        self.items.append(item)
        self._seen.add(str(item.job_id))
        return True

    def clear(self) -> None:
        self.items.clear()
        self._seen.clear()

    def flush_reason(self, now: float | None = None) -> str:
        if not self.items:
            return ""
        moment = time.monotonic() if now is None else now
        if any(item.urgent_reason for item in self.items):
            return "urgent"
        if len(self.items) >= self.policy.max_size:
            return "size"
        oldest = min(item.added_at for item in self.items)
        if self.policy.max_wait_seconds and moment - oldest >= self.policy.max_wait_seconds:
            return "max_wait"
        newest = max(item.added_at for item in self.items)
        if moment - newest >= self.policy.idle_seconds:
            return "idle"
        return ""

    def wait_seconds(self, now: float | None = None) -> float:
        if not self.items:
            return 0.0
        if self.flush_reason(now):
            return 0.0
        moment = time.monotonic() if now is None else now
        idle_left = self.policy.idle_seconds - (moment - max(i.added_at for i in self.items))
        wait_left = self.policy.max_wait_seconds - (moment - min(i.added_at for i in self.items))
        candidates = [value for value in (idle_left, wait_left) if value > 0]
        return min(candidates) if candidates else 0.0


def build_batch_prompt(items: Sequence[PendingItem]) -> str:
    allowed_routes = destinations.allowed_for_model()
    payloads = [
        dict(ai_prompt_payload(item.message, item.deterministic), index=index)
        for index, item in enumerate(items)
    ]
    return (
        f"{ai_prompt_preamble()}"
        f"You are classifying {len(payloads)} emails in one pass. They are unrelated to each "
        "other: classify each strictly on its own evidence, and never let one email's "
        "content influence another's route.\n"
        "Return exactly one JSON array and no markdown. The array must have one object per "
        "email, in the same order, each carrying the `index` it was given.\n"
        "Allowed JSON shape:\n"
        f'[{{"index":0,"route":"{allowed_routes}","confidence":0.0,'
        '"reason":"short evidence","other_text":"","missing":"","needs_escalation":false}]\n'
        f"{ai_missing_field_policy()}"
        f"{ai_routing_policy()}"
        "\n"
        f"Emails JSON:\n{json.dumps(payloads, ensure_ascii=False)}"
    )


def _strip_fences(text: str) -> str:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        lines = [line for line in raw.splitlines() if not line.strip().startswith("```")]
        raw = "\n".join(lines).strip()
    return raw


def parse_batch_response(text: str, count: int) -> dict[int, dict[str, Any]]:
    raw = _strip_fences(text)
    payload: Any = None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("["), raw.rfind("]")
        if start != -1 and end > start:
            try:
                payload = json.loads(raw[start : end + 1])
            except json.JSONDecodeError:
                payload = None
        if payload is None:
            match = JSON_OBJECT_RE.search(raw)
            if match:
                try:
                    payload = json.loads(match.group(0))
                except json.JSONDecodeError:
                    payload = None
    if isinstance(payload, dict):
        for key in ("results", "classifications", "emails", "items"):
            if isinstance(payload.get(key), list):
                payload = payload[key]
                break
        else:
            payload = [payload] if count == 1 else None
    if not isinstance(payload, list):
        return {}

    decisions: dict[int, dict[str, Any]] = {}
    for position, entry in enumerate(payload):
        if not isinstance(entry, dict):
            continue
        index = entry.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < count:
            index = position
        if not 0 <= index < count or index in decisions:
            continue
        route = normalise_model_route(entry.get("route") or entry.get("classification"))
        if not route:
            continue
        decisions[index] = {
            "route": route,
            "confidence": _safe_float(entry.get("confidence")),
            "reason": _normalise_space(entry.get("reason"), 300),
            "missing": _normalise_space(entry.get("missing"), 200),
            "needs_escalation": bool(entry.get("needs_escalation")),
        }
    return decisions


def _put_served(entry: dict[str, Any], served: dict[str, str], label: str) -> None:
    entry["model"] = served.get("model") or label
    if served:
        entry["model_role"] = served.get("role", "")
        entry["model_backend"] = served.get("backend", "")


def run_batch_ai_decision(
    items: Sequence[PendingItem],
    *,
    models: Sequence[str] | None = None,
    escalation_model: str = "",
    escalation_threshold: float = 0.75,
    escalate_on_review: bool = True,
    confident_enough: float = DEFAULT_CONFIDENT_ENOUGH,
    timeout_seconds: float = 90.0,
    runner: Callable[[str, str, float], str] | None = None,
    timings: dict[str, int] | None = None,
) -> dict[str, dict[str, Any]]:
    if not items:
        return {}
    runner = runner or _model_runner

    def _single(item: PendingItem, reason: str) -> dict[str, Any]:
        decision = run_ai_decision(
            item.message,
            item.deterministic,
            models=models,
            escalation_model=escalation_model,
            escalation_threshold=escalation_threshold,
            escalate_on_review=escalate_on_review,
            confident_enough=confident_enough,
            timeout_seconds=timeout_seconds,
            runner=runner,
        )
        decision["batch_fallback"] = reason
        return decision

    started = time.monotonic()

    def _record(name: str, since: float) -> None:
        if timings is not None:
            timings[name] = timings.get(name, 0) + int(round((time.monotonic() - since) * 1000))

    if len(items) == 1:
        single = _single(items[0], "single_item")
        _record("model_escalation" if isinstance(single.get("escalated_from"), dict) else "model_small", started)
        return {items[0].message_id: single}

    model = (tuple(models or configured_ai_models()) or ("",))[0]
    prompt = build_batch_prompt(items)
    try:
        raw_batch = runner(prompt, model, timeout_seconds)
        served = take_last_model_call()
        parsed = parse_batch_response(raw_batch, len(items))
    except Exception as exc:
        error = str(exc)[:400]
        fallback = {item.message_id: _single(item, f"batch_call_failed:{error}") for item in items}
        _record("model_small", started)
        return fallback

    decisions: dict[str, dict[str, Any]] = {}
    escalate: list[tuple[PendingItem, dict[str, Any]]] = []
    for index, item in enumerate(items):
        entry = parsed.get(index)
        if entry is None:
            decisions[item.message_id] = _single(item, "batch_entry_missing")
            continue
        entry = dict(entry)
        _put_served(entry, served, model)
        entry["batched"] = len(items)
        decisions[item.message_id] = entry
        if escalation_model and escalation_model != model and escalation_needed(
            entry,
            escalation_threshold=escalation_threshold,
            escalate_on_review=escalate_on_review,
            confident_enough=confident_enough,
        ):
            escalate.append((item, entry))

    _record("model_small", started)
    if escalate:
        escalation_started = time.monotonic()
        decisions.update(
            run_batch_escalation(
                escalate,
                first_pass_model=model,
                escalation_model=escalation_model,
                timeout_seconds=timeout_seconds,
                runner=runner,
            )
        )
        _record("model_escalation", escalation_started)
    return decisions


def run_batch_escalation(
    escalate: Sequence[tuple[PendingItem, dict[str, Any]]],
    *,
    first_pass_model: str,
    escalation_model: str,
    timeout_seconds: float = 90.0,
    runner: Callable[[str, str, float], str] | None = None,
) -> dict[str, dict[str, Any]]:
    runner = runner or _model_runner
    items = [item for item, _ in escalate]
    firsts = [first for _, first in escalate]

    def _keep_first(note: str) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for item, first in escalate:
            kept = dict(first)
            kept["escalation_failed"] = True
            kept["escalation_errors"] = [{"model": str(escalation_model), "error": note[:400]}]
            out[item.message_id] = kept
        return out

    if len(items) == 1:
        prompt = build_escalation_prompt(items[0].message, items[0].deterministic, firsts[0])
    else:
        prompt = build_batch_escalation_prompt(escalate)

    try:
        raw = runner(prompt, escalation_model, timeout_seconds)
        served = take_last_model_call()
    except Exception as exc:
        return _keep_first(str(exc))

    if len(items) == 1:
        try:
            from .classifier import _parse_model_json

            parsed_single = _parse_model_json(raw)
        except Exception as exc:
            return _keep_first(str(exc))
        parsed = {0: parsed_single}
    else:
        parsed = parse_batch_response(raw, len(items))

    out: dict[str, dict[str, Any]] = {}
    for index, (item, first) in enumerate(escalate):
        entry = parsed.get(index)
        if not entry:
            kept = dict(first)
            kept["escalation_failed"] = True
            kept["escalation_errors"] = [{"model": str(escalation_model), "error": "escalation_entry_missing"}]
            out[item.message_id] = kept
            continue
        escalated = dict(entry)
        _put_served(escalated, served, escalation_model)
        escalated["route"] = normalise_model_route(escalated.get("route") or escalated.get("classification"))
        escalated["confidence"] = _safe_float(escalated.get("confidence"))
        escalated["missing"] = _normalise_space(escalated.get("missing"), 200)
        escalated["batched"] = len(items)
        escalated["escalated_from"] = {
            "model": first.get("model") or first_pass_model,
            "route": first.get("route", ""),
            "confidence": first.get("confidence", 0.0),
            "reason": _normalise_space(first.get("reason"), 300),
            "missing": _normalise_space(first.get("missing"), 200),
        }
        out[item.message_id] = escalated
    return out


def build_batch_escalation_prompt(escalate: Sequence[tuple[PendingItem, dict[str, Any]]]) -> str:
    allowed_routes = destinations.allowed_for_model()
    payloads = []
    for index, (item, first) in enumerate(escalate):
        payload = dict(ai_prompt_payload(item.message, item.deterministic), index=index)
        payload["first_pass"] = {
            "route": first.get("route", ""),
            "confidence": first.get("confidence", 0.0),
            "reason": _normalise_space(first.get("reason"), 300),
            "missing": _normalise_space(first.get("missing"), 200),
        }
        payloads.append(payload)
    return (
        f"{ai_prompt_preamble()}"
        f"A faster model classified these {len(payloads)} emails and was not confident about "
        "any of them. Each carries its first-pass answer and the open question it could not "
        "settle. They are unrelated to each other: answer each strictly on its own evidence.\n"
        "Answer the open question where the email's own evidence settles it, and correct the "
        'route where it was wrong. Where the evidence genuinely does not settle it, return route '
        '"Other" with "missing" naming what a person must check -- an honest handover is a '
        "better answer than a guess.\n"
        "Return exactly one JSON array and no markdown, one object per email, in the same "
        "order, each carrying its `index`.\n"
        "Allowed JSON shape:\n"
        f'[{{"index":0,"route":"{allowed_routes}","confidence":0.0,'
        '"reason":"short evidence","other_text":"","missing":""}]\n'
        f"{ai_routing_policy()}"
        "\n"
        f"Emails JSON:\n{json.dumps(payloads, ensure_ascii=False)}"
    )
