"""Tests for host-side git diff and untracked file collection."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from partner_mcp.git_diff import GitDiffError, collect_git_diff


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial")
    return repo


async def test_collect_git_diff_rejects_non_git_dir(tmp_path: Path) -> None:
    with pytest.raises(GitDiffError, match="not inside a git repository"):
        await collect_git_diff(tmp_path)


async def test_collect_git_diff_rejects_option_injection(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    with pytest.raises(GitDiffError, match="must not start with '-'"):
        await collect_git_diff(repo, ref="--stat")


async def test_collect_git_diff_empty_clean_repo(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    result = await collect_git_diff(repo)
    assert result.is_empty is True
    assert result.diff_text == ""
    assert result.changed_files == []
    assert result.untracked_files == []


async def test_collect_git_diff_tracked_and_untracked(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "app.py").write_text("def add(a, b):\n    return a + b + 1\n", encoding="utf-8")
    (repo / "new_file.txt").write_text("hello world\n", encoding="utf-8")
    (repo / "blob.bin").write_bytes(b"\x00\x01\x02binary")

    result = await collect_git_diff(repo, include_untracked=True)
    assert result.is_empty is False
    assert "app.py" in result.changed_files
    assert "new_file.txt" in result.untracked_files
    assert "blob.bin" in result.untracked_files
    assert "+    return a + b + 1" in result.diff_text
    assert "+hello world" in result.diff_text
    assert "binary untracked file omitted" in result.diff_text

    without_untracked = await collect_git_diff(repo, include_untracked=False)
    assert without_untracked.untracked_files == []
    assert "new_file.txt" not in without_untracked.diff_text


async def test_collect_git_diff_commit_range(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "app.py").write_text("def add(a, b):\n    return a * b\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "change add to mul")

    result = await collect_git_diff(repo, ref="HEAD~1...HEAD", include_untracked=False)
    assert result.is_empty is False
    assert "app.py" in result.changed_files
    assert "+    return a * b" in result.diff_text


async def test_collect_git_diff_caps_large_diff_and_lists_omitted(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    for idx in range(5):
        (repo / f"file_{idx}.py").write_text(f"x = '{'A' * 1500}'\n", encoding="utf-8")
    _git(repo, "add", ".")

    result = await collect_git_diff(repo, max_bytes=3000)
    assert result.truncated is True
    assert len(result.omitted_files) > 0
    assert "Omitted/truncated files" in result.diff_text


async def test_collect_git_diff_unborn_head(tmp_path: Path) -> None:
    repo = tmp_path / "fresh"
    repo.mkdir()
    _git(repo, "init")
    (repo / "staged.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "staged.py")
    (repo / "draft.md").write_text("# Draft\n", encoding="utf-8")

    result = await collect_git_diff(repo)
    assert result.is_empty is False
    assert "staged.py" in result.changed_files
    assert "draft.md" in result.untracked_files
    assert "+x = 1" in result.diff_text
