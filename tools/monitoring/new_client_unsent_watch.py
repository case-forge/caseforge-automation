#!/usr/bin/env python3

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from onboarding import pending_new_clients as pending

NOTICE_KEY_PREFIX = "new-client-pack-overdue:"
NOTICE_LABEL = "PACK NOT SENT"
STATE_WORDS = {
    pending.SENT: "sent",
    pending.IN_DRAFTS: "draft in Outlook",
    pending.DRAFT_GONE: "draft gone, nothing sent",
    pending.UNKNOWN: "Outlook not readable",
}


def _first_form_back(row: dict[str, Any]) -> dt.datetime | None:
    times = [t for t in (pending._parse_utc(i.get("filed_utc")) for i in row.get("returned") or []) if t]
    return min(times) if times else None


def form_back_without_matter(row: dict[str, Any], now: dt.datetime) -> bool:
    if not row.get("returned") or str(row.get("matter_id") or ""):
        return False
    came = _first_form_back(row)
    return came is not None and (now - came).total_seconds() >= pending.OVERDUE_MINUTES * 60


def reasons_for(row: dict[str, Any], now: dt.datetime) -> list[str]:
    out = []
    if row.get("email_state") != pending.SENT:
        out.append(f"email {STATE_WORDS.get(str(row.get('email_state')), 'not confirmed sent')}")
    if str(row.get("stage") or "done") != "done":
        out.append(f"press stopped at stage {row.get('stage')}")
    if form_back_without_matter(row, now):
        out.append("signed form back, no matter made")
    return out


def scan(rows: Iterable[dict[str, Any]], *, now: dt.datetime) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {"alert30": [], "alert60": [], "unresolved": []}
    for row in rows:
        if str(row.get("status") or "") not in ("pending", "creating"):
            continue
        minutes = pending.minutes_waiting(row, now)
        unsent = pending.pack_not_sent(row)
        stuck = form_back_without_matter(row, now)
        if unsent or stuck:
            out["unresolved"].append({"pending_id": int(row["pending_id"])})
        item = {
            "pending_id": int(row["pending_id"]), "minutes": minutes, "reasons": reasons_for(row, now),
            "state": str(row.get("email_state") or ""), "stage": str(row.get("stage") or ""),
            "first_alert_missed": not row.get("alert30_utc"),
        }
        if minutes >= pending.OVERDUE_MINUTES and (unsent or stuck) and not row.get("alert60_utc"):
            out["alert60"].append(item)
        elif minutes >= pending.ALERT_MINUTES and unsent and not row.get("alert30_utc") and not row.get("alert60_utc"):
            out["alert30"].append(item)
    return out


def alert30_text(item: dict[str, Any]) -> str:
    return (
        f"New client pack not sent: pending #{item['pending_id']} has waited {item['minutes']} minutes "
        f"({'; '.join(item['reasons']) or 'not confirmed sent'}). Open New client in the CRM and send or finish it."
    )


def notice_text(item: dict[str, Any]) -> tuple[str, str]:
    subject = f"New client pack not sent, pending #{item['pending_id']}"
    summary = f"Waiting {item['minutes']} minutes: {'; '.join(item['reasons']) or 'not confirmed sent'}. Open New client in the CRM."
    return subject, summary


class AttentionBoard:

    def raise_notice(self, pending_id: int, subject: str, summary: str) -> None:
        from vergil import attention_store

        attention_store.record(
            kind="update", message_key=f"{NOTICE_KEY_PREFIX}{pending_id}", subject=subject, summary=summary,
            importance="high", label=NOTICE_LABEL,
        )

    def open_notices(self) -> dict[int, str]:
        from vergil import attention_store

        found = {}
        for item in attention_store.list_open(kinds=("update",)):
            key = str(item.get("message_key") or "")
            if key.startswith(NOTICE_KEY_PREFIX) and key[len(NOTICE_KEY_PREFIX):].isdigit():
                found[int(key[len(NOTICE_KEY_PREFIX):])] = str(item["item_id"])
        return found

    def close(self, item_id: str) -> None:
        from vergil import attention_store

        attention_store.complete(item_id, "CaseForge")


def _stamp(column: str, pending_id: int, now: dt.datetime, db_path: Any) -> None:
    import ops_db

    if column not in ("alert30_utc", "alert60_utc"):
        raise ValueError(column)
    when = now.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    with ops_db.connect(db_path) as conn:
        conn.execute(f"UPDATE pending_new_clients SET {column} = ? WHERE pending_id = ?", (when, int(pending_id)))


def run(
    *,
    now: dt.datetime,
    mail_client: Any,
    send: Callable[[str], dict[str, Any]],
    board: Any,
    db_path: Any = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    rows = pending.with_mail_state(pending.waiting(db_path=db_path), mail_client, db_path=db_path)
    plan = scan(rows, now=now)
    report: dict[str, Any] = {"alert30": [], "alert60": [], "closed": [], "failed": []}
    if dry_run:
        return {**report, "alert30": plan["alert30"], "alert60": plan["alert60"]}
    for item in plan["alert30"]:
        result = send(alert30_text(item))
        if result.get("sent"):
            _stamp("alert30_utc", item["pending_id"], now, db_path)
            report["alert30"].append(item["pending_id"])
        else:
            report["failed"].append(item["pending_id"])
    for item in plan["alert60"]:
        subject, summary = notice_text(item)
        try:
            board.raise_notice(item["pending_id"], subject, summary)
        except Exception as exc:
            report["failed"].append(item["pending_id"])
            print(f"new-client-unsent-watch: board notice failed ({type(exc).__name__})", file=sys.stderr)
            continue
        _stamp("alert60_utc", item["pending_id"], now, db_path)
        if item["first_alert_missed"]:
            _stamp("alert30_utc", item["pending_id"], now, db_path)
        report["alert60"].append(item["pending_id"])
    still = {u["pending_id"] for u in plan["unresolved"]}
    for pending_id, item_id in board.open_notices().items():
        if pending_id not in still:
            board.close(item_id)
            report["closed"].append(pending_id)
    return report


CRASHES_BEFORE_FAILURE = 3


def _crash_file() -> Path:
    import os

    override = os.environ.get("NEW_CLIENT_UNSENT_WATCH_CRASH_FILE", "").strip()
    return Path(override) if override else Path(__file__).resolve().parents[2] / "telemetry" / "new-client-unsent-watch.crashes"


def _crashes(*, reset: bool) -> int:
    path = _crash_file()
    try:
        if reset:
            path.unlink(missing_ok=True)
            return 0
        try:
            count = int(path.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            count = 0
        count += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(count), encoding="utf-8")
        return count
    except OSError:
        return 0 if reset else CRASHES_BEFORE_FAILURE


def _ping(failed: bool, message: str) -> None:
    import os

    base = os.environ.get("CASEFORGE_HEALTHCHECKS_PING_BASE", "").strip().rstrip("/")
    if not base:
        return
    try:
        from monitoring.healthchecks_ping import ping

        ping(base, "new-client-unsent-watch", fail=failed, message=message)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Escalate new-client packs whose email has not gone out")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be done as JSON; change nothing")
    args = parser.parse_args(argv)
    from monitoring import telegram_secretary_alert

    try:
        report = run(
            now=dt.datetime.now(dt.timezone.utc),
            mail_client=pending._mail_client,
            send=lambda text: telegram_secretary_alert.send_ops_alert(text),
            board=AttentionBoard(),
            dry_run=args.dry_run,
        )
    except Exception as exc:
        crashes = _crashes(reset=False)
        print(f"new-client-unsent-watch: failed ({type(exc).__name__}), {crashes} in a row", file=sys.stderr)
        if args.dry_run or crashes >= CRASHES_BEFORE_FAILURE:
            _ping(True, type(exc).__name__)
            return 1
        return 0
    if not args.dry_run:
        _crashes(reset=True)
    print(json.dumps(report))
    if not args.dry_run:
        _ping(bool(report["failed"]), f"30m {len(report['alert30'])}, 60m {len(report['alert60'])}, failed {len(report['failed'])}")
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
