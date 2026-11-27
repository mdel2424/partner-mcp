"""Tests for safety and reliability guardrails."""

from __future__ import annotations

from pathlib import Path

import pytest

from partner_mcp.guardrails import (
    DEFAULT_TIMEOUT_SEC,
    DEPTH_ENV_VAR,
    MAX_TIMEOUT_SEC,
    MIN_TIMEOUT_SEC,
    PathValidationError,
    RecursionGuardError,
    RoundTracker,
    build_child_env,
    check_recursion_guard,
    clamp_timeout,
    get_recursion_depth,
    truncate_head_tail,
    validate_cwd,
    validate_files,
)


def test_recursion_guard_allows_depth_zero() -> None:
    assert get_recursion_depth({}) == 0
    assert get_recursion_depth({DEPTH_ENV_VAR: ""}) == 0
    assert get_recursion_depth({DEPTH_ENV_VAR: "0"}) == 0
    check_recursion_guard({})
    check_recursion_guard({DEPTH_ENV_VAR: "0"})


@pytest.mark.parametrize("raw_val", ["1", "2", "99", "not-a-number", "-1"])
def test_recursion_guard_blocks_nested_or_invalid_depth(raw_val: str) -> None:
    with pytest.raises(RecursionGuardError):
        check_recursion_guard({DEPTH_ENV_VAR: raw_val})


def test_build_child_env_increments_depth() -> None:
    env0 = {"PATH": "/usr/bin"}
    child1 = build_child_env(env0)
    assert child1[DEPTH_ENV_VAR] == "1"
    assert DEPTH_ENV_VAR not in env0

    child2 = build_child_env(child1)
    assert child2[DEPTH_ENV_VAR] == "2"


def test_clamp_timeout() -> None:
    assert clamp_timeout(None) == DEFAULT_TIMEOUT_SEC
    assert clamp_timeout(1) == MIN_TIMEOUT_SEC
    assert clamp_timeout(0) == MIN_TIMEOUT_SEC
    assert clamp_timeout(120) == 120
    assert clamp_timeout(9999) == MAX_TIMEOUT_SEC


def test_validate_cwd(tmp_path: Path) -> None:
    assert validate_cwd(str(tmp_path)) == tmp_path.resolve()

    missing = tmp_path / "does-not-exist"
    with pytest.raises(PathValidationError):
        validate_cwd(str(missing))

    file_path = tmp_path / "note.md"
    file_path.write_text("hi", encoding="utf-8")
    with pytest.raises(PathValidationError):
        validate_cwd(str(file_path))

    with pytest.raises(PathValidationError):
        validate_cwd("   ")


def test_validate_files(tmp_path: Path) -> None:
    f1 = tmp_path / "paper.pdf"
    f2 = tmp_path / "notes.md"
    f1.write_text("pdf", encoding="utf-8")
    f2.write_text("notes", encoding="utf-8")

    result = validate_files(["paper.pdf", str(f2), "./paper.pdf"], tmp_path)
    assert result == [f1.resolve(), f2.resolve()]
    assert validate_files(None, tmp_path) == []

    with pytest.raises(PathValidationError):
        validate_files(["missing.bib"], tmp_path)


def test_truncate_head_tail_preserves_short_text() -> None:
    text = "short text"
    out, truncated = truncate_head_tail(text, max_bytes=1024, label="test")
    assert out == text
    assert truncated is False


def test_truncate_head_tail_caps_utf8_bytes_and_keeps_ends() -> None:
    head_marker = "START_MARKER_"
    tail_marker = "_END_MARKER"
    body = "é🚀" * 1000
    text = f"{head_marker}{body}{tail_marker}"

    max_bytes = 512
    out, truncated = truncate_head_tail(text, max_bytes=max_bytes, label="response")
    assert truncated is True
    assert len(out.encode("utf-8")) <= max_bytes
    assert out.startswith(head_marker)
    assert out.endswith(tail_marker)
    assert "truncated" in out


def test_round_tracker_warns_at_round_three() -> None:
    tracker = RoundTracker()
    r1, n1 = tracker.record_turn("sess-a")
    r2, n2 = tracker.record_turn("sess-a")
    r3, n3 = tracker.record_turn("sess-a")
    r4, n4 = tracker.record_turn("sess-a")

    assert (r1, n1) == (1, None)
    assert (r2, n2) == (2, None)
    assert r3 == 3 and n3 is not None and "escalate" in n3.lower()
    assert r4 == 4 and n4 is not None

    # Independent session starts fresh at round 1
    assert tracker.record_turn("sess-b") == (1, None)
