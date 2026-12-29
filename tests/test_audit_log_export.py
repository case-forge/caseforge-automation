import csv
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("audit_log_export", ROOT / "tools" / "usage" / "audit_log_export.py")
audit_log_export = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = audit_log_export
SPEC.loader.exec_module(audit_log_export)


def make_db(path: Path) -> None:
    with sqlite3.connect(str(path)) as conn:
        conn.executescript(
            """
            CREATE TABLE graph_api_calls (
                event_id TEXT PRIMARY KEY,
                timestamp TEXT,
                call_type TEXT,
                method TEXT,
                url TEXT,
                status INTEGER,
                success INTEGER,
                duration_ms INTEGER,
                attempt INTEGER,
                retries INTEGER,
                request_id TEXT,
                client_request_id TEXT,
                runtime_label TEXT,
                model_label TEXT,
                payload_json TEXT,
                inserted_utc TEXT
            );
            CREATE TABLE runtime_activation_events (
                event_fingerprint TEXT PRIMARY KEY,
                timestamp TEXT,
                event_name TEXT,
                runtime_label TEXT,
                model_label TEXT,
                command_text TEXT,
                files_read_json TEXT,
                files_written_json TEXT,
                sections_skipped_json TEXT,
                metrics_json TEXT,
                inserted_utc TEXT
            );
            """
        )
        conn.execute(
            """
            INSERT INTO graph_api_calls
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "graph-1",
                "2026-05-20T10:00:00Z",
                "graph-file-http-call",
                "DELETE",
                "https://graph.microsoft.com/v1.0/drives/<drive-id>/items/<item-id>",
                0,
                0,
                0,
                1,
                0,
                "",
                "",
                "codex-cli",
                "GPT-5",
                json.dumps(
                    {
                        "phase": "blocked",
                        "failure_class": "blocked_destructive_graph_file_call",
                        "path_scope": "Clients - Riley",
                    }
                ),
                "2026-05-20T10:00:01Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO graph_api_calls
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "graph-2",
                "2026-05-20T10:02:00Z",
                "graph-file-http-call",
                "PUT",
                "https://graph.microsoft.com/v1.0/drives/<drive-id>/root:/<graph-path>:/content",
                201,
                1,
                123,
                1,
                0,
                "",
                "",
                "codex-cli",
                "GPT-5",
                json.dumps(
                    {
                        "phase": "response",
                        "method": "PUT",
                        "path_scope": "Clients - Protective-Orders",
                        "path_hash": "abc123def456",
                        "parent_path_hash": "parent123456789",
                        "item_kind": "file",
                        "item_name": "Order.pdf",
                        "graph_action": "upload_file",
                    }
                ),
                "2026-05-20T10:02:01Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO graph_api_calls
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "graph-3",
                "2026-05-20T10:03:00Z",
                "graph-http-call",
                "POST",
                "https://graph.microsoft.com/v1.0/users/<mailbox>/messages",
                201,
                1,
                99,
                1,
                0,
                "",
                "",
                "codex-cli",
                "GPT-5",
                json.dumps(
                    {
                        "method": "POST",
                        "target_ref": "message-111111111111",
                        "body_summary": {
                            "subject_ref": "subject-222222222222",
                            "to_count": 1,
                            "attachment_count": 2,
                        },
                    }
                ),
                "2026-05-20T10:03:01Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO runtime_activation_events
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "runtime-1",
                "2026-05-20T10:01:00Z",
                "graph_file_destructive_guard_tightened",
                "codex-cli",
                "GPT-5",
                "tightened graph_files telemetry",
                json.dumps(["tools/graph_files.py"]),
                json.dumps(["tools/graph_files.py"]),
                json.dumps([]),
                json.dumps({"status": "success"}),
                "2026-05-20T10:01:01Z",
            ),
        )


def test_exports_purview_style_rows(tmp_path):
    db = tmp_path / "telemetry.sqlite3"
    make_db(db)
    with sqlite3.connect(str(db)) as conn:
        rows = []
        rows.extend(audit_log_export.graph_rows(conn, "2026-05-20T00:00:00Z", "", 10))
        rows.extend(audit_log_export.runtime_rows(conn, "2026-05-20T00:00:00Z", "", 10))

    assert {row["EvidenceSource"] for row in rows} == {
        "local.graph_api_calls",
        "local.runtime_activation_events",
    }
    graph_row = next(row for row in rows if row["LocalEventId"] == "graph-1")
    assert graph_row["Operation"] == "BlockedGraphFileDELETE"
    assert graph_row["ResultStatus"] == "Blocked"
    assert graph_row["RiskLevel"] == "high"
    assert graph_row["SiteUrl"] == "Clients - Riley"


def test_todo_list_rename_patch_is_not_high_risk():
    risk = audit_log_export.graph_risk(
        "PATCH",
        "Succeeded",
        "GraphPATCH",
        workload="MicrosoftToDo",
        url="https://graph.microsoft.com/v1.0/users/mailbox/todo/lists/list-1",
        payload={"body_summary": {}},
    )

    assert risk == "medium"


def test_todo_task_patch_is_not_high_risk():
    risk = audit_log_export.graph_risk(
        "PATCH",
        "Succeeded",
        "GraphPATCH",
        workload="MicrosoftToDo",
        url="https://graph.microsoft.com/v1.0/users/mailbox/todo/lists/list-1/tasks/task-1",
        payload={"body_summary": {}},
    )

    assert risk == "medium"


def test_cli_writes_csv(tmp_path, monkeypatch):
    db = tmp_path / "telemetry.sqlite3"
    out = tmp_path / "audit.csv"
    make_db(db)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "audit_log_export.py",
            "--db",
            str(db),
            "--since",
            "2026-05-20T00:00:00Z",
            "--format",
            "csv",
            "--out",
            str(out),
        ],
    )

    assert audit_log_export.main() == 0
    with out.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))

    assert rows[0]["CreationTime"].startswith("2026-05-20T10:")
    assert "AuditData" in rows[0]


def test_runtime_risk_ignores_zero_deleted_counters():
    risk = audit_log_export.runtime_risk(
        "python3 tools/graph_index.py refresh",
        ["ops/caseforge-ops.sqlite3"],
        {"roots": [{"root": "Clients - Riley", "deleted": 0}]},
    )

    assert risk == "medium"


def test_runtime_risk_flags_positive_deleted_counters():
    risk = audit_log_export.runtime_risk(
        "python3 tools/graph_index.py refresh",
        ["ops/caseforge-ops.sqlite3"],
        {"roots": [{"root": "Clients - Riley", "deleted": 1}]},
    )

    assert risk == "high"


def test_runtime_risk_treats_queue_cleanup_deleted_counters_as_medium():
    for command in (
        "graph-webhook-relay pull-azure-queue calendar",
        "mail-intake pull-azure-queue",
    ):
        risk = audit_log_export.runtime_risk(
            command,
            ["ops/caseforge-ops.sqlite3"],
            {"received": 3, "queued": 3, "deleted": 3, "errors": 0},
        )

        assert risk == "medium"


def test_routine_calendar_subject_patch_is_medium_risk():
    risk = audit_log_export.graph_risk(
        "PATCH",
        "Succeeded",
        "GraphPATCH",
        workload="ExchangeCalendar",
        runtime_label="hearing-calendar-lint-cron",
        payload={"body_summary": {"subject_ref": "subject-abc123"}},
    )

    assert risk == "medium"


def test_routine_email_hidden_state_patch_is_medium_risk():
    risk = audit_log_export.graph_risk(
        "PATCH",
        "Succeeded",
        "GraphPATCH",
        workload="Exchange",
        runtime_label="email-print-archive-worker",
        payload={"body_summary": {"extended_property_count": 1}},
    )

    assert risk == "medium"


def test_unknown_patch_remains_high_risk():
    risk = audit_log_export.graph_risk(
        "PATCH",
        "Succeeded",
        "GraphPATCH",
        workload="Exchange",
        runtime_label="email-print-archive-worker",
        payload={"body_summary": {"categories": ["AI DRAFTED"]}},
    )

    assert risk == "high"


def test_graph_change_rows_focus_on_onedrive_and_email_writes(tmp_path):
    db = tmp_path / "telemetry.sqlite3"
    make_db(db)
    with sqlite3.connect(str(db)) as conn:
        rows = audit_log_export.graph_change_rows(conn, "2026-05-20T00:00:00Z", "", 10)

    uploaded = next(row for row in rows if row["LocalEventId"] == "graph-2")
    assert uploaded["ChangeArea"] == "OneDrive"
    assert uploaded["ChangeAction"] == "Uploaded file"
    assert uploaded["ChangeItem"] == "Order.pdf"
    assert uploaded["ChangeLocation"].startswith("Clients - Protective-Orders / parent")

    draft = next(row for row in rows if row["LocalEventId"] == "graph-3")
    assert draft["ChangeArea"] == "Email"
    assert draft["ChangeAction"] == "Created email draft"
    assert draft["ChangeItem"] == "Email subject subject-222222222222"


def test_routine_startup_calendar_patch_is_not_notification_alert():
    row = {
        "EvidenceSource": "local.graph_api_calls",
        "UserId": "caseforge-startup",
        "Operation": "GraphPATCH",
        "Workload": "ExchangeCalendar",
        "ResultStatus": "Succeeded",
    }

    assert audit_log_export.is_routine_local_alert(row)


def test_routine_graph_index_refresh_is_not_notification_alert():
    row = {
        "EvidenceSource": "local.runtime_activation_events",
        "UserId": "graph-index-cron/none",
        "Operation": "graph_index_refresh",
        "Workload": "CaseForgeAutomation",
        "ResultStatus": "success",
    }

    assert audit_log_export.is_routine_local_alert(row)


def _prune_row(status):
    return {
        "EvidenceSource": "local.runtime_activation_events",
        "UserId": "prune-scratch-cron/none",
        "Operation": "prune-scratch",
        "Workload": "CaseForgeAutomation",
        "ResultStatus": status,
    }


def test_a_successful_nightly_scratch_prune_is_not_notification_alert():
    assert audit_log_export.runtime_risk("tools/maintenance/prune_scratch.py --apply", [], {"deleted": 17}) == "high"
    assert audit_log_export.is_routine_local_alert(_prune_row("success"))


def test_a_scratch_prune_with_errors_or_no_status_still_alerts():
    assert not audit_log_export.is_routine_local_alert(_prune_row("errors"))
    assert not audit_log_export.is_routine_local_alert(_prune_row("Recorded"))


def _category_patch_risk(categories, *, runtime_label="mail-intake-classifier", result="Succeeded", extra=None):
    body = {"categories": categories, **(extra or {})}
    return audit_log_export.graph_risk(
        "PATCH", result, "GraphPATCH", workload="Exchange", runtime_label=runtime_label, payload={"body_summary": body}
    )


def test_every_category_write_is_high_risk():
    assert _category_patch_risk(["Someone"]) == "high"
    assert _category_patch_risk(["Jordan", "Robin"]) == "high"
    assert _category_patch_risk(["AI DRAFTED"]) == "high"
    assert _category_patch_risk([]) == "high"
    assert _category_patch_risk(["Someone"], runtime_label="unspecified-runtime") == "high"


def test_failed_subscription_patch_remains_notification_alert():
    row = {
        "EvidenceSource": "local.graph_api_calls",
        "UserId": "caseforge-startup",
        "Operation": "GraphPATCH",
        "Workload": "GraphSubscription",
        "ResultStatus": "Failed:500",
    }

    assert not audit_log_export.is_routine_local_alert(row)


def test_a_move_row_reads_old_place_arrow_new_place_and_the_real_parent_is_shown():
    payload = {"graph_action": "move", "item_kind": "file", "old_path": "Book/A/old.pdf", "new_path": "Book/B/new.pdf", "item_name": "new.pdf", "parent_path": "Book/B", "path_scope": "Book"}
    row = {"Workload": "SharePoint/OneDrive:Book"}
    assert audit_log_export._graph_change_item(row, payload) == "Book/A/old.pdf -> Book/B/new.pdf"
    assert audit_log_export._graph_change_location(row, payload) == "Book/B"
    assert audit_log_export._graph_change_item(row, {"path": "Book/B/file.pdf"}) == "Book/B/file.pdf"
    assert audit_log_export._graph_change_item({"Workload": "Exchange"}, {"body_summary": {"subject": "Re: hearing"}}) == "Email: Re: hearing"
