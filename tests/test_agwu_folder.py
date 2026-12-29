from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


def test_resolve_folder_cached_hit():
    from agwu.folder import resolve_folder

    cached_row = {
        "matter_folder_id": "abc123",
        "matter_folder_path": "Clients Live Files/SMITH",
        "attendance_folder_id": "att456",
    }
    with patch("agwu.folder.find_matter_folder_locations", return_value=[cached_row]), patch(
        "agwu.telemetry._write_event"
    ):
        result = resolve_folder("42", caller="test")

    assert result.status == "cached"
    assert result.source == "ops_db_cache"
    assert result.matter_folder_id == "abc123"
    assert result.attendance_folder_id == "att456"


def test_resolve_folder_fills_in_attendance_id_missing_from_a_cached_row(tmp_path, monkeypatch):
    import ops_db
    from agwu.folder import resolve_folder

    db_path = tmp_path / "ops.sqlite3"
    monkeypatch.setenv("CASEFORGE_OPS_DB", str(db_path))
    ops_db.upsert_onedrive_items(
        [
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Protective-Orders/Karen Mallowtest",
                "name": "Karen Mallowtest",
                "item_id": "matter-556",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Protective-Orders",
            },
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Protective-Orders/Karen Mallowtest/Attendance-NMO-MALLOWTEST",
                "name": "Attendance-NMO-MALLOWTEST",
                "item_id": "att-nmo",
                "parent_item_id": "matter-556",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Protective-Orders",
            },
        ],
        db_path=db_path,
    )

    cached_row = {
        "matter_folder_id": "matter-556",
        "matter_folder_path": "Company_Data/Clients Live Files - Example/Clients - Protective-Orders/Karen Mallowtest",
        "attendance_folder_id": "",
        "drive_id": "drive-1",
    }
    with patch("agwu.folder.find_matter_folder_locations", return_value=[cached_row]), patch(
        "agwu.telemetry._write_event"
    ):
        result = resolve_folder("556", caller="test")

    assert result.status == "cached"
    assert result.attendance_folder_id == "att-nmo"


def test_resolve_folder_carries_storage_root_and_drive_id_off_the_cached_row():
    from agwu.folder import resolve_folder

    cached_row = {
        "matter_folder_id": "abc123",
        "matter_folder_path": "Company_Data/Clients Live Files - Example/Clients - Sam/SMITH",
        "attendance_folder_id": "att456",
        "storage_root": "Clients - Sam",
        "drive_id": "drive-1",
    }
    with patch("agwu.folder.find_matter_folder_locations", return_value=[cached_row]), patch(
        "agwu.telemetry._write_event"
    ):
        result = resolve_folder("42", caller="test")

    assert result.storage_root == "Clients - Sam"
    assert result.drive_id == "drive-1"


def test_live_fallback_result_also_carries_storage_root_and_drive_id(tmp_path, monkeypatch):
    import ops_db
    from agwu.folder import _graph_live_fallback

    db_path = tmp_path / "ops.sqlite3"
    monkeypatch.setenv("CASEFORGE_OPS_DB", str(db_path))
    ops_db.upsert_onedrive_items(
        [
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Sam/Ottertest",
                "name": "Ottertest",
                "item_id": "live-exact",
                "drive_id": "drive-9",
                "type": "folder",
                "root_name": "Clients - Sam",
            },
        ],
        db_path=db_path,
    )

    result = _graph_live_fallback("Ottertest")

    assert result is not None
    assert result.storage_root == "Clients - Sam"
    assert result.drive_id == "drive-9"


def test_resolve_folder_not_found_without_live_fallback():
    from agwu.folder import resolve_folder

    with patch("agwu.folder.find_matter_folder_locations", return_value=[]), patch(
        "agwu.telemetry._write_event"
    ):
        result = resolve_folder("999", allow_live_fallback=False, caller="test")

    assert result.status == "not_found"
    assert result.matter_folder_id == ""


def test_resolve_folder_live_fallback_uses_search_hint_not_bare_matter_id(tmp_path, monkeypatch):
    import ops_db
    from agwu.folder import resolve_folder

    db_path = tmp_path / "ops.sqlite3"
    monkeypatch.setenv("CASEFORGE_OPS_DB", str(db_path))
    ops_db.upsert_onedrive_items(
        [
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Protective-Orders/Karen Mallowtest",
                "name": "Karen Mallowtest",
                "item_id": "matter-556",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Protective-Orders",
            },
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Protective-Orders/Robin Eagletest/LAA-Evidence-EAGLETEST/RBS 556",
                "name": "RBS 556",
                "item_id": "wrong-client",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Protective-Orders",
            },
        ],
        db_path=db_path,
    )

    with patch("agwu.folder.find_matter_folder_locations", return_value=[]), patch(
        "agwu.telemetry._write_event"
    ):
        result = resolve_folder(
            "556", allow_live_fallback=True, live_search_hint="Karen Mallowtest", caller="test"
        )

    assert result.status == "resolved_live"
    assert result.matter_folder_id == "matter-556"


def test_resolve_folder_live_fallback_only_when_opted_in(tmp_path, monkeypatch):
    from agwu.folder import resolve_folder

    with patch("agwu.folder.find_matter_folder_locations", return_value=[]), patch(
        "agwu.folder._graph_live_fallback"
    ) as mock_fallback, patch("agwu.telemetry._write_event"):
        mock_fallback.return_value = None
        resolve_folder("999", allow_live_fallback=False, caller="test")
        mock_fallback.assert_not_called()

    import ops_db

    db_path = tmp_path / "ops.sqlite3"
    monkeypatch.setenv("CASEFORGE_OPS_DB", str(db_path))
    ops_db.upsert_onedrive_items(
        [
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Alex/Concluded/Bloggs",
                "name": "Bloggs",
                "item_id": "concluded-exact",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Alex",
            },
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Alex/Bloggs",
                "name": "Bloggs",
                "item_id": "live-exact",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Alex",
            },
        ],
        db_path=db_path,
    )

    with patch("agwu.folder.find_matter_folder_locations", return_value=[]), patch(
        "agwu.telemetry._write_event"
    ):
        result = resolve_folder("Bloggs", allow_live_fallback=True, caller="test")

    assert result.status == "resolved_live"
    assert result.source == "graph_live_fallback"
    assert result.matter_folder_id == "live-exact"
    assert "Concluded" not in result.matter_folder_path




def test_graph_live_fallback_excludes_concluded_folder_even_when_it_is_the_exact_name_match(tmp_path, monkeypatch):
    import ops_db
    from agwu.folder import _graph_live_fallback

    db_path = tmp_path / "ops.sqlite3"
    monkeypatch.setenv("CASEFORGE_OPS_DB", str(db_path))
    ops_db.upsert_onedrive_items(
        [
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Alex/Concluded/Osiertest",
                "name": "Osiertest",
                "item_id": "concluded-exact",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Alex",
            },
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Alex/Osiertest & Partners",
                "name": "Osiertest & Partners",
                "item_id": "live-partial",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Alex",
            },
        ],
        db_path=db_path,
    )

    result = _graph_live_fallback("Osiertest")

    assert result is not None
    assert result.status == "resolved_live"
    assert result.matter_folder_id == "live-partial"
    assert "Concluded" not in result.matter_folder_path


def test_graph_live_fallback_falls_back_to_unfiltered_matches_when_none_are_under_clients_live_files(
    tmp_path, monkeypatch
):
    import ops_db
    from agwu.folder import _graph_live_fallback

    db_path = tmp_path / "ops.sqlite3"
    monkeypatch.setenv("CASEFORGE_OPS_DB", str(db_path))
    ops_db.upsert_onedrive_items(
        [
            {
                "path": "Company_Data/Archive/Emeraldtest",
                "name": "Emeraldtest",
                "item_id": "archive-match",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Archive",
            },
        ],
        db_path=db_path,
    )

    result = _graph_live_fallback("Emeraldtest")

    assert result is not None
    assert result.status == "resolved_live"
    assert result.matter_folder_id == "archive-match"


def test_graph_live_fallback_resolves_attendance_subfolder(tmp_path, monkeypatch):
    import ops_db
    from agwu.folder import _graph_live_fallback

    db_path = tmp_path / "ops.sqlite3"
    monkeypatch.setenv("CASEFORGE_OPS_DB", str(db_path))
    ops_db.upsert_onedrive_items(
        [
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Sam/Mallowtest",
                "name": "Mallowtest",
                "item_id": "matter-556",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Sam",
            },
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Sam/Mallowtest/Attendance-CAO-MALLOWTEST",
                "name": "Attendance-CAO-MALLOWTEST",
                "item_id": "att-cao",
                "parent_item_id": "matter-556",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Sam",
            },
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Sam/Mallowtest/Attendance-NMO-MALLOWTEST",
                "name": "Attendance-NMO-MALLOWTEST",
                "item_id": "att-nmo",
                "parent_item_id": "matter-556",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Sam",
            },
        ],
        db_path=db_path,
    )

    result = _graph_live_fallback("Mallowtest")

    assert result is not None
    assert result.attendance_folder_id == "att-nmo"


def test_graph_live_fallback_leaves_attendance_folder_id_blank_when_no_subfolder_exists(tmp_path, monkeypatch):
    import ops_db
    from agwu.folder import _graph_live_fallback

    db_path = tmp_path / "ops.sqlite3"
    monkeypatch.setenv("CASEFORGE_OPS_DB", str(db_path))
    ops_db.upsert_onedrive_items(
        [
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Sam/Nobody",
                "name": "Nobody",
                "item_id": "matter-no-att",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Sam",
            },
        ],
        db_path=db_path,
    )

    result = _graph_live_fallback("Nobody")

    assert result is not None
    assert result.attendance_folder_id == ""


def test_graph_live_fallback_returns_none_when_nothing_matches(tmp_path, monkeypatch):
    import ops_db
    from agwu.folder import _graph_live_fallback

    db_path = tmp_path / "ops.sqlite3"
    monkeypatch.setenv("CASEFORGE_OPS_DB", str(db_path))
    ops_db.upsert_onedrive_items(
        [
            {
                "path": "Company_Data/Clients Live Files - Example/Clients - Alex/Someone Else",
                "name": "Someone Else",
                "item_id": "unrelated",
                "drive_id": "drive-1",
                "type": "folder",
                "root_name": "Clients - Alex",
            },
        ],
        db_path=db_path,
    )

    assert _graph_live_fallback("Nobody Here") is None



@pytest.mark.parametrize(
    ("tags", "group"),
    [("NMO,PSO", "nmo"), ("NMO", "nmo"), ("OO", "nmo"), ("Non-molestation order", "nmo"),
     ("PSO", "cao"), ("CAO", "cao"), ("SIO", "cao"), ("PSO, SIO", "cao"), ("", ""), ("POOL", "")],
)
def test_attendance_group(tags, group):
    from agwu.folder import attendance_group

    assert attendance_group(tags) == group


@pytest.mark.parametrize(
    ("tags", "expected"),
    [("NMO,PSO", "nmo-id"), ("PSO", "cao-id"), ("SIO", "cao-id"), ("OO", "nmo-id"), ("", "nmo-id")],
)
def test_attendance_folder_follows_the_order_type(monkeypatch, tags, expected):
    import ops_db
    from agwu.folder import attendance_subfolder_for

    children = [
        {"item_id": "cao-id", "name": "Attendance-CAO-DOE"},
        {"item_id": "nmo-id", "name": "Attendance-NMO-DOE"},
        {"item_id": "other", "name": "Court Orders"},
    ]
    monkeypatch.setattr(ops_db, "list_onedrive_children", lambda **kw: children)
    assert attendance_subfolder_for("m", "d", tags)[0] == expected


def test_a_lone_attendance_folder_is_used_whatever_the_order_type(monkeypatch):
    import ops_db
    from agwu.folder import attendance_subfolder_for

    monkeypatch.setattr(ops_db, "list_onedrive_children", lambda **kw: [{"item_id": "only", "name": "Attendance-CAO-DOE"}])
    assert attendance_subfolder_for("m", "d", "NMO")[0] == "only"


@pytest.mark.parametrize(
    "name",
    ["Attendance Notes - SAMPLE", "Attendance-Notes-(NMO)-SAMPLE", "attendance notes", "Attendance_Notes_(NMO)_SAMPLE", "001. Attendance Notes - SAMPLE"],
)
def test_every_spelling_of_the_attendance_folder_is_found(monkeypatch, name):
    import ops_db
    from agwu.folder import attendance_subfolder_for

    monkeypatch.setattr(ops_db, "list_onedrive_children", lambda **kw: [{"item_id": "an", "name": name}, {"item_id": "x", "name": "Court Orders"}])
    assert attendance_subfolder_for("m", "d", "NMO") == ("an", name)


def test_a_recognised_attendance_folder_outranks_a_name_that_merely_says_attendance(monkeypatch):
    import ops_db
    from agwu.folder import attendance_subfolder_for

    children = [{"item_id": "loose", "name": "Attendance register scans"}, {"item_id": "real", "name": "Attendance Notes - SAMPLE"}]
    monkeypatch.setattr(ops_db, "list_onedrive_children", lambda **kw: children)
    assert attendance_subfolder_for("m", "d", "")[0] == "real"


def test_no_attendance_folder_gives_nothing_and_says_what_the_case_folder_holds(monkeypatch):
    import ops_db
    from agwu.folder import attendance_subfolder_for, why_no_attendance_folder

    children = [{"item_id": "a", "name": "Notes of calls"}, {"item_id": "b", "name": "Court Orders"}]
    monkeypatch.setattr(ops_db, "list_onedrive_children", lambda **kw: children)
    monkeypatch.setattr(ops_db, "connect", lambda *a, **k: _FakeConn([(None,)]))

    assert attendance_subfolder_for("m", "d", "NMO") == ("", "")
    why = why_no_attendance_folder("m", "d")
    assert "none of its subfolders reads as an attendance notes folder" in why
    assert "'Notes of calls'" in why and "'Court Orders'" in why


def test_the_reason_names_a_missing_record_and_a_gone_folder(monkeypatch):
    import ops_db
    from agwu.folder import why_no_attendance_folder

    assert why_no_attendance_folder("", "d") == "the matter has no folder record"
    monkeypatch.setattr(ops_db, "list_onedrive_children", lambda **kw: [])
    monkeypatch.setattr(ops_db, "connect", lambda *a, **k: _FakeConn([]))
    assert "gone from the index" in why_no_attendance_folder("m", "d")


class _FakeConn:

    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, *a, **k):
        rows = self.rows
        return type("Cursor", (), {"fetchone": lambda _self: rows[0] if rows else None})()


def test_resolve_folder_seeds_one_matter_from_its_recorded_folder():
    from agwu.folder import resolve_folder

    seeded_row = {
        "matter_folder_id": "folder-1",
        "matter_folder_path": "Clients Live Files/Example",
        "attendance_folder_id": "att-1",
        "drive_id": "drive-1",
    }
    calls = {"n": 0}

    def find(matter_id="", limit=1):
        calls["n"] += 1
        return [] if calls["n"] == 1 else [seeded_row]

    with patch("agwu.folder.find_matter_folder_locations", side_effect=find), patch(
        "agwu.folder.seed_matter_folder_location", return_value="Clients Live Files/Example"
    ) as seed, patch("agwu.telemetry._write_event"):
        result = resolve_folder("900", caller="test")

    seed.assert_called_once_with("900")
    assert result.status == "cached"
    assert result.matter_folder_id == "folder-1"


def test_resolve_folder_says_why_when_the_recorded_folder_is_not_in_the_index():
    from agwu.folder import resolve_folder

    with patch("agwu.folder.find_matter_folder_locations", return_value=[]), patch(
        "agwu.folder.seed_matter_folder_location", return_value="Clients Live Files/Example"
    ), patch("agwu.telemetry._write_event"):
        result = resolve_folder("900", caller="test")

    assert result.status == "not_found"
    assert result.matter_folder_path == "Clients Live Files/Example"
    assert "not in the folder index" in result.reason


def test_resolve_folder_with_no_recorded_folder_stays_a_plain_not_found():
    from agwu.folder import resolve_folder

    with patch("agwu.folder.find_matter_folder_locations", return_value=[]), patch(
        "agwu.folder.seed_matter_folder_location", return_value=""
    ), patch("agwu.telemetry._write_event"):
        result = resolve_folder("900", caller="test")

    assert result.status == "not_found"
    assert result.reason == ""


def test_seed_matter_folder_location_never_raises_without_a_database():
    import clientdb_sql

    with patch.object(clientdb_sql, "ensure_matter_folder_locations_table", side_effect=RuntimeError("no db")):
        assert clientdb_sql.seed_matter_folder_location("900") == ""
    assert clientdb_sql.seed_matter_folder_location("") == ""

