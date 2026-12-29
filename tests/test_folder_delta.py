from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import ops_db
import robot_notices
from agwu import folder_delta

BASE = "Company_Data/Clients Live Files - Example"
BOOK = "Clients - Protective-Orders"
OTHER = "Clients - Riley"
ROOTS = [BOOK, OTHER]


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "ops.sqlite3"
    ops_db.ensure_database(path)
    for i, book in enumerate(ROOTS):
        ops_db.upsert_onedrive_items(
            [{"item_id": f"book{i}", "drive_id": "d", "path": f"{BASE}/{book}", "item_type": "folder"}], db_path=path
        )
    return path


def _folders(db, book, names, start=0):
    bi = ROOTS.index(book)
    ops_db.upsert_onedrive_items(
        [
            {"item_id": f"{book[:3]}-{start + i}", "drive_id": "d", "parent_item_id": f"book{bi}", "path": f"{BASE}/{book}/{n}", "item_type": "folder"}
            for i, n in enumerate(names)
        ],
        db_path=db,
    )


def _run(db):
    return folder_delta.run(live_base=BASE, roots=ROOTS, db_path=db)


def _link(db, matter_id, item_id, path):
    ops_db.upsert_matter_onedrive_root(matter_id=matter_id, folder_item_id=item_id, drive_id="d", folder_path=path, db_path=db)


def _seeded(db, count=40):
    _folders(db, BOOK, [f"Client Number{i}" for i in range(count)])
    for i in range(count):
        _link(db, str(100 + i), f"{BOOK[:3]}-{i}", f"{BASE}/{BOOK}/Client Number{i}")


def _kinds(db):
    return sorted(n["kind"] for n in robot_notices.list_open(db_path=db))


def test_a_partial_index_says_nothing(db):
    _folders(db, BOOK, ["Only One"])
    assert "skipped" in _run(db)
    assert robot_notices.count_open(db_path=db) == 0


def test_a_fully_linked_book_raises_nothing(db):
    _seeded(db)
    out = _run(db)
    assert out["unlinked"] == 0 and out["moved"] == 0
    assert robot_notices.count_open(db_path=db) == 0


def test_the_first_run_records_the_backlog_as_one_summary_notice(db):
    _seeded(db)
    _folders(db, BOOK, ["Old Unlinked", "Another Unlinked"], start=500)
    out = _run(db)
    assert out["first_run"] and out["unlinked"] == 2
    assert _kinds(db) == ["folder_gap_baseline"]
    _run(db)
    assert _kinds(db) == ["folder_gap_baseline"]


def test_a_folder_that_appears_later_gets_its_own_notice_once(db):
    _seeded(db)
    _run(db)
    _folders(db, BOOK, ["Hazel Larchtest"], start=600)
    _run(db)
    notices = robot_notices.list_open(db_path=db)
    assert [n["kind"] for n in notices] == ["folder_no_record"]
    assert notices[0]["client_name"] == "Hazel Larchtest"
    assert BOOK in notices[0]["detail"]
    robot_notices.dismiss(notices[0]["notice_id"], "test", db_path=db)
    _run(db)
    assert robot_notices.count_open(db_path=db) == 0


def test_linking_the_folder_clears_its_notice(db):
    _seeded(db)
    _run(db)
    _folders(db, BOOK, ["Hazel Larchtest"], start=600)
    _run(db)
    _link(db, "900", f"{BOOK[:3]}-600", f"{BASE}/{BOOK}/Hazel Larchtest")
    out = _run(db)
    assert out["resolved"] == 1
    assert robot_notices.count_open(db_path=db) == 0


def test_many_new_folders_at_once_are_one_summary(db):
    _seeded(db)
    _run(db)
    _folders(db, OTHER, [f"Handed Over{i}" for i in range(folder_delta.MAX_INDIVIDUAL + 3)], start=700)
    _run(db)
    assert _kinds(db) == ["folder_gap_many"]


def test_a_moved_folder_is_reported_once_with_both_books(db):
    _seeded(db)
    _run(db)
    ops_db.upsert_onedrive_items(
        [{"item_id": f"{BOOK[:3]}-3", "drive_id": "d", "parent_item_id": "book1", "path": f"{BASE}/{OTHER}/Client Number3", "item_type": "folder"}],
        db_path=db,
    )
    _run(db)
    _run(db)
    (notice,) = robot_notices.list_open(db_path=db)
    assert notice["kind"] == "folder_moved" and notice["matter_id"] == "103"
    assert notice["detail"].startswith("Moved from Clients - Protective-Orders to Clients - Riley.")
    assert notice["title"] == "Case moved" and notice["detail"].endswith("Casework carries on as normal wherever the folder is.")
    assert notice["dedupe_key"] == "folder_moved:Cli-3:clients - riley"


def test_a_move_already_announced_from_history_is_not_raised_again(db):
    _seeded(db)
    _run(db)
    robot_notices.add("folder_moved", "Case moved", "x", matter_id="103", dedupe_key=folder_delta.moved_dedupe_key("Cli-3", OTHER), db_path=db)
    robot_notices.dismiss(robot_notices.list_open(db_path=db)[0]["notice_id"], db_path=db)
    ops_db.upsert_onedrive_items(
        [{"item_id": "Cli-3", "drive_id": "d", "parent_item_id": "book1", "path": f"{BASE}/{OTHER}/Client Number3", "item_type": "folder"}],
        db_path=db,
    )
    _run(db)
    assert robot_notices.count_open(db_path=db) == 0


def test_bucket_folders_are_not_clients(db):
    _seeded(db)
    _run(db)
    _folders(db, BOOK, ["2024-Concluded", "Templates", "Delete Later", "1 Concluded Matters"], start=800)
    _run(db)
    assert robot_notices.count_open(db_path=db) == 0


def test_report_lists_names_by_book(db):
    _seeded(db)
    _folders(db, OTHER, ["Beta Person", "Alpha Person"], start=900)
    assert folder_delta.report(live_base=BASE, roots=ROOTS, db_path=db) == {OTHER: ["Alpha Person", "Beta Person"]}
