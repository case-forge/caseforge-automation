from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

PERMANENT_REASONS = ("not found on record", "has no client_name on file")


@dataclass(frozen=True)
class Policy:
    name: str
    schedule: tuple[int, ...]
    permanent: tuple[str, ...] = PERMANENT_REASONS
    notify_after: int = 0

    @property
    def max_attempts(self) -> int:
        return len(self.schedule) + 1

    def delay_after(self, attempts: int) -> int:
        return self.schedule[min(max(int(attempts), 1), len(self.schedule)) - 1]

    def should_notify(self, attempts: int) -> bool:
        return self.notify_after > 0 and int(attempts) >= self.notify_after

    def is_permanent(self, reason: str) -> bool:
        return any(known in str(reason or "") for known in self.permanent)

    def next_try(self, failed_at_utc: str, attempts: int) -> dt.datetime | None:
        try:
            failed = dt.datetime.fromisoformat(str(failed_at_utc).replace("Z", "+00:00"))
        except ValueError:
            return None
        if failed.tzinfo is None:
            failed = failed.replace(tzinfo=dt.timezone.utc)
        return failed + dt.timedelta(seconds=self.delay_after(attempts))

    def wait_left(self, failed_at_utc: str, attempts: int, now: dt.datetime | None = None) -> dt.datetime | None:
        due = self.next_try(failed_at_utc, attempts)
        current = now or dt.datetime.now(dt.timezone.utc)
        return due if due is not None and due > current else None


SCHEDULE = (60, 300, 1800, 7200, 21600)
NOTIFY_AFTER = 5

ATTENDANCE_NOTES = Policy("attendance_notes", SCHEDULE, notify_after=NOTIFY_AFTER)

CASEFLOW_AUTO = Policy("caseflow_auto", SCHEDULE, notify_after=NOTIFY_AFTER)
