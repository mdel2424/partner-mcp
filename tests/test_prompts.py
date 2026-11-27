"""Tests for prompt builders."""

from __future__ import annotations

from pathlib import Path

from partner_mcp.git_diff import DiffCollection
from partner_mcp.prompts import (
    READ_ONLY_DIRECTIVE,
    build_ask_prompt,
    build_critique_prompt,
    build_diff_review_prompt,
)


def test_build_ask_prompt_fresh_vs_resume(tmp_path: Path) -> None:
    f = tmp_path / "paper.pdf"
    fresh = build_ask_prompt(
        "Check assumption X",
        files=[f],
        enable_web_search=True,
        is_resume=False,
    )
    assert READ_ONLY_DIRECTIVE in fresh
    assert str(f) in fresh
    assert "Web search is enabled" in fresh
    assert "Check assumption X" in fresh

    resumed = build_ask_prompt(
        "Follow-up on claim 2",
        is_resume=True,
    )
    assert READ_ONLY_DIRECTIVE not in resumed
    assert "Follow-up on claim 2" in resumed


def test_build_critique_prompt_truncates_large_draft(tmp_path: Path) -> None:
    f = tmp_path / "refs.bib"
    large_draft = "CLAIM_START " + ("x" * 2000) + " CLAIM_END"
    prompt, draft_truncated = build_critique_prompt(
        "Evaluate causal inference literature on policy Y",
        draft=large_draft,
        files=[f],
        focus=["missing-literature", "citation-accuracy"],
        enable_web_search=True,
        max_draft_bytes=400,
    )
    assert draft_truncated is True
    assert "Evaluate causal inference literature on policy Y" in prompt
    assert "missing-literature, citation-accuracy" in prompt
    assert str(f) in prompt
    assert "WEB SEARCH: Enabled" in prompt
    assert "CLAIM_START" in prompt
    assert "CLAIM_END" in prompt


def test_build_diff_review_prompt_includes_metadata_and_diff(tmp_path: Path) -> None:
    diff = DiffCollection(
        repo_root=tmp_path,
        ref="main...HEAD",
        diff_text="diff --git a/a.py b/a.py\n+print('hi')\n",
        truncated=True,
        changed_files=["a.py"],
        untracked_files=["new.py"],
        omitted_files=["huge.py"],
        is_empty=False,
    )
    prompt = build_diff_review_prompt(
        "Add rate limiter",
        diff,
        focus=["security", "concurrency"],
    )
    assert READ_ONLY_DIRECTIVE in prompt
    assert "Add rate limiter" in prompt
    assert "main...HEAD" in prompt
    assert "security, concurrency" in prompt
    assert "a.py" in prompt
    assert "new.py" in prompt
    assert "huge.py" in prompt
    assert "+print('hi')" in prompt
