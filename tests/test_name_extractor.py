from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import model_backend
import name_extractor as ne


@pytest.fixture(autouse=True)
def _fresh_cache():
    ne._cache.clear()
    yield
    ne._cache.clear()


def _model_says(monkeypatch, answer, calls=None):
    def fake(role, prompt, timeout=None):
        if calls is not None:
            calls.append(prompt)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(model_backend, "run_text", fake)


def test_names_come_back_in_order_without_duplicates(monkeypatch):
    _model_says(monkeypatch, '["Mia Miketest", "mia miketest", " Julie Wagtailtest "]')
    assert ne.extract_candidate_names_via_model("check Mia Miketest hearing") == ["Mia Miketest", "Julie Wagtailtest"]


def test_two_names_in_the_dash_memo_shorthand_come_back_separately(monkeypatch):
    _model_says(monkeypatch, '["Casey Eagletest", "Jay Millettest"]')
    assert ne.extract_candidate_names_via_model("Casey Eagletest  - jay millettest, counsel from 33 Bedford Row") == [
        "Casey Eagletest", "Jay Millettest",
    ]


def test_no_name_is_an_empty_list(monkeypatch):
    _model_says(monkeypatch, "[]")
    assert ne.extract_candidate_names_via_model("what is the status of my case") == []


@pytest.mark.parametrize("answer", ["not json", '{"name": "Jane Doe"}', "", None, '[1, null, ""]'])
def test_an_unusable_answer_is_an_empty_list(monkeypatch, answer):
    _model_says(monkeypatch, answer)
    assert ne.extract_candidate_names_via_model("anything") == []


def test_a_backend_failure_never_raises(monkeypatch):
    _model_says(monkeypatch, OSError("backend unavailable"))
    assert ne.extract_candidate_names_via_model("anything") == []


def test_empty_text_makes_no_model_call(monkeypatch):
    calls: list[str] = []
    _model_says(monkeypatch, '["Jane Doe"]', calls)
    assert ne.extract_candidate_names_via_model("   ") == []
    assert calls == []


def test_the_same_text_is_asked_once_even_when_the_answer_is_no_name(monkeypatch):
    calls: list[str] = []
    _model_says(monkeypatch, "[]", calls)
    ne.extract_candidate_names_via_model("how are you")
    ne.extract_candidate_names_via_model("how are you")
    assert len(calls) == 1


def test_a_failure_is_not_remembered(monkeypatch):
    calls: list[str] = []
    _model_says(monkeypatch, OSError("down"), calls)
    assert ne.extract_candidate_names_via_model("jane doe") == []
    _model_says(monkeypatch, '["Jane Doe"]', calls)
    assert ne.extract_candidate_names_via_model("jane doe") == ["Jane Doe"]
    assert len(calls) == 2


def test_the_prompt_asks_for_partial_names_too(monkeypatch):
    calls: list[str] = []
    _model_says(monkeypatch, "[]", calls)
    ne.extract_candidate_names_via_model("chase mia about the WS")
    assert "first name or surname on its own" in calls[0]
    assert calls[0].endswith("chase mia about the WS")


def test_an_explanation_after_the_array_is_ignored(monkeypatch):
    _model_says(monkeypatch, '["Mia Miketest"]\n\nNote: "Miketest" is a surname, not present elsewhere.')
    assert ne.extract_candidate_names_via_model("any update on Miketest?") == ["Mia Miketest"]


def test_the_prompt_says_a_bare_surname_counts(monkeypatch):
    calls: list[str] = []
    _model_says(monkeypatch, "[]", calls)
    ne.extract_candidate_names_via_model("anything at all")
    assert "single word" in calls[0]
