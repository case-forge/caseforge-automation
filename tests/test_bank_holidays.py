from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from hearing_calendar import bank_holidays as bh


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("CASEFORGE_STATE_DIR", str(tmp_path))


def test_the_snapshot_names_the_holidays_a_court_closes_for():
    assert bh.name_on("2026-12-25") == "Christmas Day"
    assert bh.name_on("2027-01-01").startswith("New Year")
    assert bh.name_on("2026-12-24") == ""
    assert list(bh.between("2026-12-24", "2026-12-28")) == ["2026-12-25", "2026-12-28"]


def _payload(n=30):
    return {"england-and-wales": {"events": [{"date": f"2030-01-{i + 1:02d}", "title": f"Day {i}", "notes": ""} for i in range(n)]}}


def test_a_refresh_writes_the_state_copy_and_it_wins_over_the_snapshot():
    assert bh.refresh(lambda: _payload()) == 30
    assert bh.name_on("2030-01-05") == "Day 4"
    assert bh.name_on("2026-12-25") == ""


def test_a_thin_answer_keeps_the_old_copy():
    with pytest.raises(ValueError):
        bh.refresh(lambda: _payload(3))
    assert bh.name_on("2026-12-25") == "Christmas Day"


ONE_OFF = ("jubilee", "coronation", "funeral", "VE day", "75")


def test_the_worked_out_days_are_gov_uks_days():
    listed = {e["date"]: e["title"] for e in json.loads(bh.SNAPSHOT.read_text(encoding="utf-8"))["events"]}
    years = sorted({d[:4] for d in listed})
    checked = 0
    for year in years:
        real = {d: t for d, t in listed.items() if d[:4] == year}
        if len(real) != 8 or any(w.lower() in t.lower() for t in real.values() for w in ONE_OFF):
            continue
        assert bh.worked_out(int(year)) == real, year
        checked += 1
    assert checked >= 5


@pytest.mark.parametrize("year", [2030, 2050, 2099])
def test_the_list_never_runs_out_even_if_nobody_refreshes_it(year):
    days = bh.holidays(today=dt.date(year, 1, 1))
    for y in (year, year + 1):
        assert sum(d.startswith(str(y)) for d in days) == 8
    assert all(dt.date.fromisoformat(d).weekday() < 5 for d in days)


def test_with_no_list_at_all_the_days_are_still_known(monkeypatch, tmp_path):
    monkeypatch.setattr(bh, "SNAPSHOT", tmp_path / "missing.json")
    assert bh.holidays(today=dt.date(2026, 6, 1))["2026-12-28"] == "Boxing Day (substitute)"


def test_easter_is_right_for_this_century():
    from dateutil.easter import easter

    assert all(bh.easter_sunday(y) == easter(y) for y in range(1900, 2200))
