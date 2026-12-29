from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

SCAN_ROOTS = ("tools", "products")

IMPLEMENTATION_PATHS = (
    "tools/agwu/",
    "tools/sql/client_name_resolver.py",
)

TEST_PATH_PREFIX = "tests/"


def _iter_source_files():
    for root_name in SCAN_ROOTS:
        root = REPO_ROOT / root_name
        if not root.is_dir():
            continue
        for path in root.rglob("*.py"):
            rel = path.relative_to(REPO_ROOT).as_posix()
            if rel.startswith(IMPLEMENTATION_PATHS):
                continue
            if "__pycache__" in rel or "node_modules" in path.parts:
                continue
            yield path, rel


def _balanced_call_span(text: str, open_paren_index: int) -> str:
    depth = 0
    for i in range(open_paren_index, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return text[open_paren_index : i + 1]
    return text[open_paren_index:]


def _resolve_folder_calls(source: str):
    for match in re.finditer(r"resolve_folder\s*\(", source):
        open_idx = match.end() - 1
        span = _balanced_call_span(source, open_idx)
        line_no = source.count("\n", 0, match.start()) + 1
        yield span, line_no


_ID_LIKE_ARG_RE = re.compile(r"(?:^|_)(?:matter_?id|mid)$", re.IGNORECASE)


def _first_positional_arg(call_text: str) -> str:
    depth = 0
    start = 1
    for i, ch in enumerate(call_text):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return call_text[start:i].strip()
        elif depth == 1 and ch == ",":
            return call_text[start:i].strip()
        elif depth == 1 and ch == "=" and call_text[i - 1 : i] != "=" and call_text[i + 1 : i + 2] != "=":
            return ""
    return call_text[start:].strip()


def test_no_caller_combines_allow_live_fallback_without_a_search_hint():
    violations = []
    for path, rel in _iter_source_files():
        if rel.startswith(TEST_PATH_PREFIX):
            continue
        source = path.read_text(encoding="utf-8", errors="replace")
        if "resolve_folder" not in source:
            continue
        for call_text, line_no in _resolve_folder_calls(source):
            if "allow_live_fallback=True" not in call_text.replace(" ", ""):
                continue
            if "live_search_hint" in call_text:
                continue
            first_arg = _first_positional_arg(call_text)
            if not _ID_LIKE_ARG_RE.search(first_arg):
                continue
            violations.append(f"{rel}:{line_no} (first arg: {first_arg!r})")

    assert not violations, (
        "resolve_folder() called with an id-shaped first argument, "
        "allow_live_fallback=True, and no live_search_hint (issue rule 2 "
        "-- the bare id would be used as the live free-text search itself, "
        "as the rule says): " + ", ".join(violations)
    )


def test_the_violation_shape_is_actually_detected(tmp_path):
    bad = tmp_path / "would_be_a_violation.py"
    bad.write_text(
        "import agwu\n"
        "\n"
        "def lookup(matter_id):\n"
        "    return agwu.resolve_folder(\n"
        "        matter_id,\n"
        "        allow_live_fallback=True,\n"
        "        caller='fixture',\n"
        "    )\n",
        encoding="utf-8",
    )
    source = bad.read_text(encoding="utf-8")
    calls = list(_resolve_folder_calls(source))
    assert len(calls) == 1
    call_text, _ = calls[0]
    assert "allow_live_fallback=True" in call_text.replace(" ", "")
    assert "live_search_hint" not in call_text

    good = tmp_path / "would_not_be_a_violation.py"
    good.write_text(
        "import agwu\n"
        "\n"
        "def lookup(matter_id, client_name):\n"
        "    return agwu.resolve_folder(\n"
        "        matter_id,\n"
        "        allow_live_fallback=True,\n"
        "        live_search_hint=client_name,\n"
        "        caller='fixture',\n"
        "    )\n",
        encoding="utf-8",
    )
    source = good.read_text(encoding="utf-8")
    call_text, _ = next(_resolve_folder_calls(source))
    assert "live_search_hint" in call_text


def test_an_already_text_keyed_first_argument_is_not_flagged():
    assert not _ID_LIKE_ARG_RE.search("text")
    assert not _ID_LIKE_ARG_RE.search("_fl_query")
    assert _ID_LIKE_ARG_RE.search("matter_id")
    assert _ID_LIKE_ARG_RE.search("resolved_mid")
    assert _ID_LIKE_ARG_RE.search("_fl_matter_id")


SCORE_COMPARISON_RE = re.compile(r"\.score\s*(?:>=|<=|==|!=|>|<)")

KNOWN_UNRELATED_SCORE_FILES = ("tools/maintenance/check_duplicate_tool.py",)


def test_no_caller_compares_raw_score_outside_the_implementation():
    violations = []
    for path, rel in _iter_source_files():
        if rel.startswith(TEST_PATH_PREFIX) or rel in KNOWN_UNRELATED_SCORE_FILES:
            continue
        source = path.read_text(encoding="utf-8", errors="replace")
        for match in SCORE_COMPARISON_RE.finditer(source):
            line_no = source.count("\n", 0, match.start()) + 1
            violations.append(f"{rel}:{line_no}")

    assert not violations, (
        "Raw `.score` comparison found outside agwu/'s own "
        "implementation (issue rule 1 -- check "
        "'exact_search' in candidate.match_sources instead): "
        + ", ".join(violations)
    )


def test_the_score_comparison_shape_is_actually_detected():
    assert SCORE_COMPARISON_RE.search("if candidate.score >= 25:")
    assert SCORE_COMPARISON_RE.search("top.score > threshold")
    assert not SCORE_COMPARISON_RE.search('"score": candidate.score,')
    assert not SCORE_COMPARISON_RE.search("margin = candidate.score - next_score")
