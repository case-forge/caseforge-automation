
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

MAX_COOLDOWN_SECONDS = 120.0


def stamp_path() -> Path:
    override = os.environ.get("CASEFORGE_GRAPH_COOLDOWN_FILE", "").strip()
    if override:
        return Path(override)
    return Path(tempfile.gettempdir()) / f"caseforge-graph-429-cooldown-{os.getuid()}"


def _read_until(path: Path) -> float:
    try:
        return float(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0.0


def record_429(retry_after_seconds: float | None, *, now: float | None = None) -> None:
    try:
        seconds = float(retry_after_seconds) if retry_after_seconds is not None else 0.0
    except (TypeError, ValueError):
        return
    seconds = min(max(0.0, seconds), MAX_COOLDOWN_SECONDS)
    if seconds <= 0:
        return
    until = (time.time() if now is None else now) + seconds
    path = stamp_path()
    try:
        until = max(until, _read_until(path))
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(f"{until:.3f}\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return


def remaining(*, now: float | None = None) -> float:
    current = time.time() if now is None else now
    left = _read_until(stamp_path()) - current
    return min(max(0.0, left), MAX_COOLDOWN_SECONDS)


def wait_for_cooldown() -> float:
    left = remaining()
    if left > 0:
        time.sleep(left)
    return left


RETRY_STATUSES = (429, 503, 504)
RETRY_IDEMPOTENT_STATUSES = (500, 502)
IDEMPOTENT_METHODS = ("GET", "HEAD", "PUT", "DELETE")


def should_retry(status: int, method: str, *, idempotent_5xx: bool = False) -> bool:
    verb = str(method or "").upper()
    if status in RETRY_STATUSES:
        return not (status == 504 and verb == "POST")
    return idempotent_5xx and status in RETRY_IDEMPOTENT_STATUSES and verb in IDEMPOTENT_METHODS


def parse_retry_after(value: object) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return min(max(0.0, float(text)), MAX_COOLDOWN_SECONDS)
    except ValueError:
        return None


def retry_delay(headers: object, status: int, attempt: int, base_seconds: float) -> float:
    retry_after = parse_retry_after(headers.get("Retry-After", "")) if headers else None
    delay = retry_after if retry_after is not None else base_seconds * (2**attempt)
    if status == 429:
        record_429(delay)
    return delay
