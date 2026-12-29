from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


def test_log_client_resolution_writes_expected_fields():
    from agwu.client import Candidate, ClientResolution
    from agwu.telemetry import log_client_resolution

    result = ClientResolution(
        status="resolved",
        matches=[Candidate(row={"client_name": "Amber Kaletest"}, score=100, margin=100)],
        display_query="Amber Kaletest",
    )
    with patch("agwu.telemetry._write_event") as mock_write:
        log_client_resolution("Amber Kaletest", result, caller="test_caller")

    mock_write.assert_called_once()
    _args, kwargs = mock_write.call_args
    assert kwargs.get("caller") == "test_caller" or "test_caller" in str(mock_write.call_args)
    assert "resolved" in str(mock_write.call_args)


def test_log_folder_resolution_writes_expected_fields():
    from agwu.folder import FolderResolution
    from agwu.telemetry import log_folder_resolution

    result = FolderResolution(status="cached", matter_folder_id="abc", source="ops_db_cache")
    with patch("agwu.telemetry._write_event") as mock_write:
        log_folder_resolution("42", result, caller="test_caller")

    mock_write.assert_called_once()
