"""partner-mcp-codex: stdio MCP server exposing Codex tools to Antigravity (agy)."""

from __future__ import annotations

import os
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[no-redef]
from mcp.types import ToolAnnotations

from partner_mcp.git_diff import collect_git_diff
from partner_mcp.guardrails import (
    DEFAULT_TIMEOUT_SEC,
    RoundTracker,
    check_recursion_guard,
    validate_cwd,
    validate_files,
)
from partner_mcp.prompts import (
    build_ask_prompt,
    build_critique_prompt,
    build_diff_review_prompt,
)
from partner_mcp.runners import DEFAULT_CODEX_EFFORT, DEFAULT_CODEX_MODEL, run_codex

mcp = MCPServer("partner-mcp-codex")
round_tracker = RoundTracker()

_READ_ONLY_OPEN_WORLD = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)
_READ_ONLY_LOCAL_REVIEW = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)


def _codex_bin() -> str:
    return os.environ.get("PARTNER_MCP_CODEX_BIN", "codex")


def _codex_model() -> str | None:
    return os.environ.get("PARTNER_MCP_CODEX_MODEL", DEFAULT_CODEX_MODEL) or None


def _codex_effort() -> str | None:
    return os.environ.get("PARTNER_MCP_CODEX_EFFORT", DEFAULT_CODEX_EFFORT) or None


@mcp.tool(annotations=_READ_ONLY_OPEN_WORLD)
async def ask_codex(
    prompt: str,
    cwd: str,
    session_id: str | None = None,
    files: list[str] | None = None,
    enable_web_search: bool = False,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Collaborate with or debate Codex in a read-only stateful session.

    Starts a fresh session when session_id is omitted, or resumes an existing
    session across 2-3 turns. Works in both git repositories and non-git folders.
    """
    check_recursion_guard()
    if not prompt or not prompt.strip():
        raise ValueError("prompt must be non-empty.")

    resolved_cwd = validate_cwd(cwd)
    resolved_files = validate_files(files, resolved_cwd)
    built_prompt = build_ask_prompt(
        prompt,
        files=resolved_files,
        enable_web_search=enable_web_search,
        is_resume=bool(session_id),
    )

    result = await run_codex(
        built_prompt,
        cwd=resolved_cwd,
        session_id=session_id,
        enable_web_search=enable_web_search,
        timeout_sec=timeout_sec,
        model=_codex_model(),
        effort=_codex_effort(),
        codex_bin=_codex_bin(),
    )
    round_num, note = round_tracker.record_turn(result.session_id)

    payload: dict[str, Any] = {
        "session_id": result.session_id,
        "response": result.response,
        "round": round_num,
        "truncated": result.truncated,
    }
    if note is not None:
        payload["note"] = note
    return payload


@mcp.tool(annotations=_READ_ONLY_OPEN_WORLD)
async def critique_with_codex(
    objective: str,
    cwd: str,
    draft: str | None = None,
    files: list[str] | None = None,
    focus: list[str] | None = None,
    enable_web_search: bool = True,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Run an unbiased Round-1 blind critique with Codex for research, literature reviews, or docs.

    References local PDFs/notes/BibTeX paths directly so large files are not stuffed
    into prompts. Returns a session_id for immediate follow-up via ask_codex.
    """
    check_recursion_guard()
    if not objective or not objective.strip():
        raise ValueError("objective must be non-empty.")

    resolved_cwd = validate_cwd(cwd)
    resolved_files = validate_files(files, resolved_cwd)
    built_prompt, draft_truncated = build_critique_prompt(
        objective,
        draft=draft,
        files=resolved_files,
        focus=focus,
        enable_web_search=enable_web_search,
    )

    result = await run_codex(
        built_prompt,
        cwd=resolved_cwd,
        session_id=None,
        enable_web_search=enable_web_search,
        timeout_sec=timeout_sec,
        model=_codex_model(),
        effort=_codex_effort(),
        codex_bin=_codex_bin(),
    )
    round_num, note = round_tracker.record_turn(result.session_id)

    payload: dict[str, Any] = {
        "session_id": result.session_id,
        "response": result.response,
        "round": round_num,
        "truncated": result.truncated,
        "draft_truncated": draft_truncated,
    }
    if note is not None:
        payload["note"] = note
    return payload


@mcp.tool(annotations=_READ_ONLY_LOCAL_REVIEW)
async def review_diff_with_codex(
    goal: str,
    cwd: str,
    ref: str = "HEAD",
    include_untracked: bool = True,
    focus: list[str] | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Run an unbiased Round-1 blind git diff review with Codex.

    Collects git diff (and optional untracked file previews, capped at ~60 KB) on the
    host and sends only goal + diff + focus with no author rationalization.
    Returns a session_id for follow-up debate via ask_codex.
    """
    check_recursion_guard()
    if not goal or not goal.strip():
        raise ValueError("goal must be non-empty.")

    resolved_cwd = validate_cwd(cwd)
    diff_collection = await collect_git_diff(
        resolved_cwd,
        ref=ref,
        include_untracked=include_untracked,
    )
    if diff_collection.is_empty:
        return {
            "session_id": "",
            "response": f"No tracked changes (against {diff_collection.ref}) or untracked files found to review.",
            "round": 0,
            "truncated": False,
            "diff_truncated": False,
            "changed_files": [],
            "omitted_files": [],
        }

    built_prompt = build_diff_review_prompt(
        goal,
        diff_collection,
        focus=focus,
    )
    result = await run_codex(
        built_prompt,
        cwd=diff_collection.repo_root,
        session_id=None,
        enable_web_search=False,
        timeout_sec=timeout_sec,
        model=_codex_model(),
        effort=_codex_effort(),
        codex_bin=_codex_bin(),
    )
    round_num, note = round_tracker.record_turn(result.session_id)

    payload: dict[str, Any] = {
        "session_id": result.session_id,
        "response": result.response,
        "round": round_num,
        "truncated": result.truncated,
        "diff_truncated": diff_collection.truncated,
        "changed_files": diff_collection.changed_files,
        "omitted_files": diff_collection.omitted_files,
    }
    if note is not None:
        payload["note"] = note
    return payload


def main() -> None:
    """Entrypoint for the partner-mcp-codex stdio MCP server."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
