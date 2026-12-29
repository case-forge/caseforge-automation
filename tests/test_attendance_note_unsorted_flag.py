from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from documents import attendance_note_drafts as drafts

OPAQUE_LINK = "https://example.sharepoint.com/:w:/s/SharedDrive/ExampleSharingToken0000000000000000000"


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "ops.sqlite3"


def _row(unsorted: bool, status: str = "committed") -> dict:
    return {
        "draft_id": "d1", "matter_id": "1", "status": status, "attempts": 1, "claimed_utc": None,
        "an_output_path": OPAQUE_LINK, "last_error": None, "billing_item_id": None,
        "billing_deleted_utc": None, "created_utc": "2026-10-08T10:00:00Z", "kind": "call",
        "filed_unsorted": unsorted,
    }


def test_a_note_filed_to_unsorted_is_flagged_whatever_its_link_looks_like():
    view = drafts._status_view(_row(True))
    assert view["state"] == "filed" and view["unsorted"] is True


def test_a_note_in_the_clients_own_folder_is_not_flagged():
    assert drafts._status_view(_row(False))["unsorted"] is False


def test_a_note_still_filing_is_never_flagged():
    assert drafts._status_view(_row(True, status="pending"))["unsorted"] is False


def test_folder_label_is_the_last_two_folders():
    ref = {"path": "/drives/b!x/root:/Company_Data/Clients Live Files - Example/Clients - Protective-Orders/2026-Concluded/Anna-Beth Mulberrytest/Attendance-NMO-MULBERRYTEST"}
    assert drafts.folder_label(ref) == "2026-Concluded / Anna-Beth Mulberrytest / Attendance-NMO-MULBERRYTEST"
    assert drafts.folder_label(None) == "" and drafts.folder_label({}) == ""


def test_mark_committed_records_where_it_went(db_path):
    import ops_db

    with ops_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO an_drafts (draft_id, matter_id, ticks_json, note_text, status, created_utc) "
            "VALUES ('a', '1', '{}', 'x', 'pending', '2026-10-08T10:00:00Z'), ('b', '1', '{}', 'x', 'pending', '2026-10-08T10:00:00Z')"
        )
        conn.commit()
    drafts.mark_committed("a", an_output_path=OPAQUE_LINK, filed_unsorted=True, filed_folder="X / Y", db_path=db_path)
    drafts.mark_committed("b", an_output_path=OPAQUE_LINK, db_path=db_path)
    assert drafts.status_of("a", db_path=db_path)["unsorted"] is True
    assert drafts.status_of("a", db_path=db_path)["filed_folder"] == "X / Y"
    assert drafts.status_of("b", db_path=db_path)["unsorted"] is False


def _committed(db_path, *drafts_for_matter):
    import ops_db

    with ops_db.connect(db_path) as conn:
        for draft_id, matter in drafts_for_matter:
            conn.execute(
                "INSERT INTO an_drafts (draft_id, matter_id, ticks_json, note_text, status, created_utc) "
                "VALUES (?, ?, '{}', 'x', 'pending', '2026-10-08T10:00:00Z')",
                (draft_id, matter),
            )
        conn.commit()
    for draft_id, _ in drafts_for_matter:
        drafts.mark_committed(draft_id, an_output_path=OPAQUE_LINK, filed_unsorted=True, filed_folder="1AA-Temporary Saved Docs", db_path=db_path)


def test_a_note_the_filer_moved_is_no_longer_unsorted_and_its_flag_clears(db_path):
    import robot_notices
    from vergil import auto_flags, client_edits

    _committed(db_path, ("a", "435"))
    robot_notices.add("attendance_note_unsorted", "Filed to Unsorted", matter_id="435", dedupe_key="an-unsorted:a", db_path=db_path)
    auto_flags.raise_flag("435", auto_flags.UNSORTED_AN_REASON, db_path=db_path)
    assert drafts.mark_moved_out_of_unsorted("435", "Book / Client / Attendance-NMO", db_path=db_path) == "a"
    view = drafts.status_of("a", db_path=db_path)
    assert view["unsorted"] is False and view["filed_folder"] == "Book / Client / Attendance-NMO"
    assert robot_notices.open_for("435", "attendance_note_unsorted", db_path=db_path) == []
    assert client_edits.list_flag_reasons("435", db_path=db_path) == {}


def test_two_unsorted_notes_for_one_client_are_left_for_a_person(db_path):
    _committed(db_path, ("a", "435"), ("b", "435"))
    assert drafts.mark_moved_out_of_unsorted("435", "X", db_path=db_path) == ""
    assert drafts.status_of("a", db_path=db_path)["unsorted"] is True
