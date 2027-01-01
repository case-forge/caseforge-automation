from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from hearing_calendar import hearing_dates as hd


@pytest.mark.parametrize("today", [dt.date(2026, 11, 3), dt.date(2027, 7, 1), dt.date(2035, 1, 1)])
def test_a_folders_date_does_not_change_as_time_passes(today):
    assert hd.year_first_start("26.10.27-Hearing-SMITH", today) == (dt.date(2026, 10, 27), "SMITH")
    assert hd.year_first_start("12.10.26-Hearing-SMITH", today) is None
