"""partner-mcp-agy: stdio MCP server exposing Antigravity (agy) tools to Codex."""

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
from partner_mcp.runners import DEFAULT_AGY_EFFORT, DEFAULT_AGY_MODEL, run_agy

mcp = MCPServer("partner-mcp-agy")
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


def _agy_bin() -> str:
    return os.environ.get("PARTNER_MCP_AGY_BIN", "agy")


def _agy_model() -> str | None:
    return os.environ.get("PARTNER_MCP_AGY_MODEL", DEFAULT_AGY_MODEL) or None


def _agy_effort() -> str | None:
    return os.environ.get("PARTNER_MCP_AGY_EFFORT", DEFAULT_AGY_EFFORT) or None


@mcp.tool(annotations=_READ_ONLY_OPEN_WORLD)
async def ask_agy(
    prompt: str,
    cwd: str,
    conversation_id: str | None = None,
    files: list[str] | None = None,
    enable_web_search: bool = False,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Collaborate with or debate Antigravity (agy) in a read-only stateful session.

    Starts a fresh session when conversation_id is omitted, or resumes an existing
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
        is_resume=bool(conversation_id),
    )

    result = await run_agy(
        built_prompt,
        cwd=resolved_cwd,
        conversation_id=conversation_id,
        timeout_sec=timeout_sec,
        model=_agy_model(),
        effort=_agy_effort(),
        agy_bin=_agy_bin(),
    )
    round_num, note = round_tracker.record_turn(result.session_id)

    payload: dict[str, Any] = {
        "conversation_id": result.session_id,
        "response": result.response,
        "round": round_num,
        "truncated": result.truncated,
    }
    if note is not None:
        payload["note"] = note
    return payload


@mcp.tool(annotations=_READ_ONLY_OPEN_WORLD)
async def critique_with_agy(
    objective: str,
    cwd: str,
    draft: str | None = None,
    files: list[str] | None = None,
    focus: list[str] | None = None,
    enable_web_search: bool = True,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Run an unbiased Round-1 blind critique with Antigravity (agy) for research, literature reviews, or docs.

    References local PDFs/notes/BibTeX paths directly so large files are not stuffed
    into prompts. Returns a conversation_id for immediate follow-up via ask_agy.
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

    result = await run_agy(
        built_prompt,
        cwd=resolved_cwd,
        conversation_id=None,
        timeout_sec=timeout_sec,
        model=_agy_model(),
        effort=_agy_effort(),
        agy_bin=_agy_bin(),
    )
    round_num, note = round_tracker.record_turn(result.session_id)

    payload: dict[str, Any] = {
        "conversation_id": result.session_id,
        "response": result.response,
        "round": round_num,
        "truncated": result.truncated,
        "draft_truncated": draft_truncated,
    }
    if note is not None:
        payload["note"] = note
    return payload


@mcp.tool(annotations=_READ_ONLY_LOCAL_REVIEW)
async def review_diff_with_agy(
    goal: str,
    cwd: str,
    ref: str = "HEAD",
    include_untracked: bool = True,
    focus: list[str] | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Run an unbiased Round-1 blind git diff review with Antigravity (agy).

    Collects git diff (and optional untracked file previews, capped at ~60 KB) on the
    host and sends only goal + diff + focus with no author rationalization.
    Returns a conversation_id for follow-up debate via ask_agy.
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
            "conversation_id": "",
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
    result = await run_agy(
        built_prompt,
        cwd=diff_collection.repo_root,
        conversation_id=None,
        timeout_sec=timeout_sec,
        model=_agy_model(),
        effort=_agy_effort(),
        agy_bin=_agy_bin(),
    )
    round_num, note = round_tracker.record_turn(result.session_id)

    payload: dict[str, Any] = {
        "conversation_id": result.session_id,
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
    """Entrypoint for the partner-mcp-agy stdio MCP server."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
