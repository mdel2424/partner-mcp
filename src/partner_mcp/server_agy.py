"""partner-mcp-agy: stdio MCP server exposing Antigravity (agy) to Pi and Codex."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[no-redef]
    from mcp.server.fastmcp.exceptions import ToolError  # type: ignore[no-redef]
from mcp.types import ToolAnnotations

from partner_mcp.git_diff import collect_git_diff
from partner_mcp.guardrails import (
    DEFAULT_TIMEOUT_SEC,
    RoundTracker,
    check_recursion_guard,
    truncate_head_tail,
    validate_cwd,
    validate_files,
)
from partner_mcp.prompts import (
    DelegationRole,
    build_ask_prompt,
    build_critique_prompt,
    build_delegation_prompt,
    build_diff_review_prompt,
)
from partner_mcp.runners import (
    DEFAULT_AGY_EFFORT,
    DEFAULT_AGY_MODEL,
    AgyApprovalError,
    RunnerError,
    RunnerResult,
    run_agy,
)

mcp = MCPServer("partner-mcp-agy")
round_tracker = RoundTracker()
DEFAULT_CONSULT_MODEL = "gemini-4-neon-low"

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
_ROLE_DELEGATION = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=True,
)


def _agy_bin() -> str:
    return os.environ.get("PARTNER_MCP_AGY_BIN", "agy")


def _agy_model() -> str | None:
    return os.environ.get("PARTNER_MCP_AGY_MODEL", DEFAULT_AGY_MODEL) or None


def _agy_effort() -> str | None:
    return os.environ.get("PARTNER_MCP_AGY_EFFORT", DEFAULT_AGY_EFFORT) or None


async def _run_agy_tool(
    prompt: str,
    *,
    cwd: Path,
    timeout_sec: int,
    conversation_id: str | None = None,
    mode: Literal["plan", "accept-edits"] = "plan",
    text_only: bool = False,
) -> RunnerResult:
    try:
        return await run_agy(
            prompt,
            cwd=cwd,
            timeout_sec=timeout_sec,
            conversation_id=conversation_id,
            mode=mode,
            text_only=text_only,
            model=(os.environ.get("PARTNER_MCP_AGY_CONSULT_MODEL", DEFAULT_CONSULT_MODEL) or None) if text_only else _agy_model(),
            effort=None if text_only else _agy_effort(),
            agy_bin=_agy_bin(),
        )
    except RunnerError as exc:
        # Report known failures without returning raw CLI output to the caller.
        details = f"{exc}\n{exc.__cause__ or ''}".lower()
        if isinstance(exc, AgyApprovalError) or any(
            marker in details for marker in ("auto-denied", "headless mode cannot prompt")
        ):
            message = (
                "Antigravity denied a tool that requires approval in headless mode. "
                "Check AGY permissions for the requested action."
            )
        elif any(marker in details for marker in ("print timeout", "timed out", "deadline_exceeded")):
            message = (
                "Antigravity timed out before returning a complete result. "
                "Retry with a longer timeout_sec or a smaller task."
            )
        elif "cli binary not found on path" in details:
            message = "Antigravity CLI was not found. Check the MCP server PATH or PARTNER_MCP_AGY_BIN."
        else:
            message = "Antigravity CLI failed. Run AGY in the same workspace to inspect its CLI output."
        raise ToolError(message) from exc


@mcp.tool(annotations=_READ_ONLY_OPEN_WORLD)
async def consult_agy(question: str, stance: Literal["collaborate", "challenge"] = "collaborate") -> dict[str, Any]:
    """Quick second opinion from AGY. Use a short, non-sensitive question; no files, commands, or web browsing.

    Use 'collaborate' for a useful alternative or diagnostic; 'challenge' for counterexamples and failure modes.
    """
    check_recursion_guard()
    question = question.strip()
    if not question or len(question.encode("utf-8")) > 4096:
        raise ValueError("Supply one non-empty question of at most 4096 UTF-8 bytes.")
    approach = (
        "Look for the strongest realistic counterexample or flaw. Do not invent an objection if none is supported."
        if stance == "challenge" else
        "Think independently. Offer one useful alternative, diagnostic, or next step that the caller may have missed."
    )
    prompt = (
        "You are a text-only peer consultant. Work only from the question below. Do not call tools, search the web, "
        "inspect files, ask for approval, or claim to have run checks. If evidence is missing, say how to verify it.\n"
        f"{approach} Answer in at most three concrete bullets.\n\nQuestion:\n{question}"
    )
    with TemporaryDirectory(prefix="agy-consult-") as workspace:
        result = await _run_agy_tool(prompt, cwd=Path(workspace), timeout_sec=60, text_only=True)
    response, clipped = truncate_head_tail(result.response, max_bytes=2048)
    return {"response": response, "truncated": clipped or result.truncated}


@mcp.tool(annotations=_ROLE_DELEGATION)
async def delegate_to_agy(
    role: DelegationRole,
    objective: str,
    cwd: str,
    context: str | None = None,
    acceptance_criteria: list[str] | None = None,
    timeout_sec: int = 540,
) -> dict[str, Any]:
    """Hand one scoped task to AGY from the current Codex conversation.

    Orchestrator prioritizes work and assesses completion. Explorer plans changes.
    Coder edits files in cwd. Verifier reviews the diff and runs checks. For example,
    use this when asked to hand off to AGY to code, plan, orchestrate, or verify.
    Include relevant plans, paths, or check commands in context. Inspect the diff
    after a coder run, including on failure, and verify changes before accepting them.
    If fixes are in scope, send the verifier's exact diagnostics back to the coder.
    Recap the task, changed files or findings, check results, and next step in Codex for csync.
    Use workspace-relative paths so the recap makes sense on another machine.
    """
    check_recursion_guard()
    objective = objective.strip()
    if not objective:
        raise ValueError("objective must be non-empty.")

    resolved_cwd = validate_cwd(cwd)
    prompt = build_delegation_prompt(
        role, objective, context=context, acceptance_criteria=acceptance_criteria
    )
    result = await _run_agy_tool(
        prompt,
        cwd=resolved_cwd,
        timeout_sec=timeout_sec,
        mode="accept-edits" if role in {"coder", "verifier"} else "plan",
    )
    return {
        "role": role,
        "objective": objective,
        "response": result.response,
        "truncated": result.truncated,
    }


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
    Choose timeout_sec before calling based on scope. Use the default for quick
    questions and 300–540 seconds for multi-file investigation or extensive web search.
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

    result = await _run_agy_tool(
        built_prompt,
        cwd=resolved_cwd,
        conversation_id=conversation_id,
        timeout_sec=timeout_sec,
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

    Pass short drafts inline or reference larger local documents by path. Returns a
    conversation_id for immediate follow-up via ask_agy.
    Use the default timeout_sec for focused critiques and 300–540 seconds for long
    documents, multiple sources, or substantial web research.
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
    if draft and draft.strip() and not resolved_files:
        built_prompt += (
            "\n\nThe draft to critique is already supplied in this message. "
            "Analyze it directly and respond in chat. Do not inspect the workspace "
            "or run shell commands."
        )

    result = await _run_agy_tool(
        built_prompt,
        cwd=resolved_cwd,
        timeout_sec=timeout_sec,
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
    Use the default timeout_sec for focused diffs and 300–540 seconds for large
    diffs or reviews that need to trace behavior across several modules.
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
    result = await _run_agy_tool(
        built_prompt,
        cwd=diff_collection.repo_root,
        timeout_sec=timeout_sec,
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
