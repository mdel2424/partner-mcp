"""Async subprocess runners and output parsers for agy and codex CLIs."""

from __future__ import annotations

import asyncio
import json
import os
import signal
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from partner_mcp.guardrails import (
    DEFAULT_TIMEOUT_SEC,
    MAX_CLI_ARG_BYTES,
    MAX_RESPONSE_BYTES,
    build_child_env,
    check_recursion_guard,
    clamp_timeout,
    truncate_head_tail,
)

TERMINATE_GRACE_SEC = 3.0
AGY_EXIT_GRACE_SEC = 10
AGY_LOG_TAIL_BYTES = 64 * 1024

DEFAULT_AGY_MODEL = "gemini-4-neon-xhigh"
DEFAULT_AGY_EFFORT = "xhigh"
DEFAULT_CODEX_MODEL = "gpt-6.2-sol"
DEFAULT_CODEX_EFFORT = "xhigh"


class RunnerError(Exception):
    """Raised when a partner CLI subprocess fails, times out, or returns unparseable output."""


class AgyApprovalError(RunnerError):
    """AGY reported a headless tool approval denial in its invocation log."""


@dataclass(slots=True)
class RunnerResult:
    """Normalized result returned by run_agy or run_codex."""

    session_id: str
    response: str
    truncated: bool = False
    raw_stderr: str = ""


def _pgrp_alive(pgid: int) -> bool:
    """Return True if any process remains in the given process group."""
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


async def _terminate_process_group(proc: asyncio.subprocess.Process) -> None:
    """Send SIGTERM then SIGKILL to the subprocess's entire process group."""
    pgid = proc.pid
    if proc.returncode is None:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            return
        except PermissionError:
            proc.terminate()

        try:
            await asyncio.wait_for(proc.wait(), timeout=TERMINATE_GRACE_SEC)
        except TimeoutError:
            pass
    elif _pgrp_alive(pgid):
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass

    # Even if the leader exited on SIGTERM, grandchildren in the process group may remain.
    if proc.returncode is None or _pgrp_alive(pgid):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            return
        except PermissionError:
            if proc.returncode is None:
                proc.kill()
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except TimeoutError:
                pass


async def run_subprocess(
    cmd: Sequence[str],
    *,
    cwd: Path,
    timeout_sec: int,
    env: Mapping[str, str],
    stdin_text: str | None = None,
) -> tuple[int, str, str]:
    """Run an async subprocess in its own process group with clean timeout teardown."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(cwd),
            env=dict(env),
            stdin=asyncio.subprocess.PIPE if stdin_text is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise RunnerError(f"CLI binary not found on PATH: {cmd[0]!r}") from exc
    except OSError as exc:
        raise RunnerError(f"Failed to launch {cmd[0]!r}: {exc}") from exc

    stdin_bytes = stdin_text.encode("utf-8") if stdin_text is not None else None
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(input=stdin_bytes),
            timeout=timeout_sec,
        )
    except TimeoutError as exc:
        await _terminate_process_group(proc)
        raise RunnerError(
            f"Partner CLI {cmd[0]!r} timed out after {timeout_sec}s and its process group was terminated."
        ) from exc
    except asyncio.CancelledError:
        await _terminate_process_group(proc)
        raise

    return (
        proc.returncode if proc.returncode is not None else -1,
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


def _extract_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object from stdout, tolerating leading/trailing non-JSON log lines."""
    stripped = text.strip()
    if not stripped:
        raise RunnerError("Empty stdout from agy CLI.")

    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Fallback: scan lines from the end for a standalone JSON object line.
    for line in reversed(stripped.splitlines()):
        candidate = line.strip()
        if candidate.startswith("{") and candidate.endswith("}"):
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue

    # Last resort: find the outermost {...} slice.
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(stripped[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    excerpt = stripped[:400]
    raise RunnerError(f"Could not parse JSON output from agy CLI. Stdout excerpt: {excerpt!r}")


def parse_agy_json(stdout: str, stderr: str = "") -> tuple[str, str]:
    """Parse `agy --output-format json` stdout into (conversation_id, response_text)."""
    try:
        payload = _extract_json_object(stdout)
    except RunnerError as exc:
        if stderr.strip():
            raise RunnerError(f"{exc} CLI stderr: {stderr.strip()[:500]}") from exc
        raise
    conversation_id = str(payload.get("conversation_id") or payload.get("session_id") or "").strip()
    status = str(payload.get("status") or "").strip().upper()
    response = payload.get("response")
    response_text = response.strip() if isinstance(response, str) else ""

    if status and status not in {"SUCCESS", "OK", "COMPLETED"}:
        err_msg = payload.get("error") or payload.get("message") or stderr.strip() or status
        raise RunnerError(f"agy CLI reported status={status}: {err_msg}")

    if not response_text:
        err_msg = payload.get("error") or payload.get("message") or stderr.strip() or "no response text"
        raise RunnerError(f"agy CLI returned an empty response: {err_msg}")

    return conversation_id, response_text


def _extract_codex_item_text(item: Mapping[str, Any]) -> str:
    text = item.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    content = item.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, Mapping):
                block_text = block.get("text")
                if isinstance(block_text, str) and block_text.strip():
                    parts.append(block_text.strip())
        if parts:
            return "\n".join(parts)
    return ""


def parse_codex_jsonl(
    stdout: str,
    stderr: str = "",
    *,
    fallback_session_id: str = "",
) -> tuple[str, str]:
    """Parse `codex exec --json` JSONL stdout into (session_id, response_text)."""
    session_id = fallback_session_id
    agent_messages: list[str] = []
    errors: list[str] = []
    parsed_any = False

    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        parsed_any = True

        event_type = event.get("type")
        if event_type == "thread.started":
            tid = event.get("thread_id") or event.get("session_id")
            if isinstance(tid, str) and tid.strip():
                session_id = tid.strip()
        elif event_type in {"item.completed", "item.updated"}:
            item = event.get("item")
            if isinstance(item, Mapping) and item.get("type") == "agent_message":
                msg = _extract_codex_item_text(item)
                if msg and event_type == "item.completed":
                    agent_messages.append(msg)
        elif event_type == "error":
            msg = event.get("message") or event.get("error")
            if msg:
                errors.append(str(msg))
        elif event_type == "turn.failed":
            err_obj = event.get("error")
            if isinstance(err_obj, Mapping) and err_obj.get("message"):
                errors.append(str(err_obj["message"]))
            elif err_obj:
                errors.append(str(err_obj))

    if agent_messages:
        # Match codex's --output-last-message semantics: final agent_message is the answer.
        return session_id, agent_messages[-1]

    if errors:
        raise RunnerError(f"codex CLI failed: {'; '.join(errors)}")

    if not parsed_any:
        detail = stderr.strip() or stdout.strip()[:400] or "no JSONL events emitted"
        raise RunnerError(f"Could not parse JSONL output from codex CLI: {detail}")

    detail = stderr.strip() or "no agent_message item in JSONL output"
    raise RunnerError(f"codex CLI returned no response message: {detail}")


def _agy_log_has_approval_denial(log_path: Path) -> bool:
    try:
        with log_path.open("rb") as log:
            size = log.seek(0, os.SEEK_END)
            log.seek(max(0, size - AGY_LOG_TAIL_BYTES))
            return b"Print mode: soft-denying tool confirmation " in log.read(AGY_LOG_TAIL_BYTES)
    except OSError:
        return False


async def run_agy(
    prompt: str,
    *,
    cwd: Path,
    conversation_id: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    model: str | None = DEFAULT_AGY_MODEL,
    effort: str | None = DEFAULT_AGY_EFFORT,
    mode: Literal["plan", "accept-edits"] = "plan",
    text_only: bool = False,
    agy_bin: str = "agy",
    env: Mapping[str, str] | None = None,
) -> RunnerResult:
    """Run Antigravity (`agy`) in print mode and parse its JSON response."""
    check_recursion_guard(env)
    child_env = build_child_env(env)
    clamped_timeout = clamp_timeout(timeout_sec)

    if text_only and (mode != "plan" or conversation_id):
        raise RunnerError("Text-only consultations must start a fresh plan-mode conversation.")
    if mode == "plan" and not text_only:
        prompt += (
            "\n\nThis is a headless session. Use the supplied text and prefer built-in "
            "file-reading and search tools. If accessing a source requires interactive "
            "shell approval, report that limit and continue with the available evidence."
        )
    safe_prompt, _ = truncate_head_tail(prompt, max_bytes=MAX_CLI_ARG_BYTES, label="prompt")

    cmd: list[str] = [agy_bin]
    if conversation_id:
        cmd.extend(["-r", conversation_id])
    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["--effort", effort])
    if text_only:
        deny = [f"{action}(*)" for action in ("read_file", "write_file", "read_url", "execute_url", "command", "mcp")]
        cmd.extend(["--settings", json.dumps({"toolPermission": "strict", "permissions": {"deny": deny}})])
    elif mode == "accept-edits":
        cmd.extend(["--sandbox", "--settings", json.dumps({"toolPermission": "proceed-in-sandbox"})])
    cmd.extend(
        [
            "-p",
            safe_prompt,
            "--mode",
            mode,
            "--disable-slash-commands",
            "--output-format",
            "json",
            "--print-timeout",
            f"{clamped_timeout}s",
        ]
    )

    # Isolate the log so concurrent calls cannot pick up one another's denials.
    with TemporaryDirectory(prefix="partner-mcp-agy-") as log_dir:
        log_path = Path(log_dir) / "agy.log"
        cmd.extend(["--log-file", str(log_path)])
        try:
            rc, stdout, stderr = await run_subprocess(
                cmd,
                cwd=cwd,
                timeout_sec=clamped_timeout + AGY_EXIT_GRACE_SEC,
                env=child_env,
            )
            parsed_id, response = parse_agy_json(stdout, stderr)
            if rc != 0 and (text_only or mode == "accept-edits"):
                err_excerpt = stderr.strip()[:500] or "AGY returned a reply before exiting."
                raise RunnerError(f"agy exited with code {rc}: {err_excerpt}")
        except RunnerError as exc:
            if _agy_log_has_approval_denial(log_path):
                raise AgyApprovalError("AGY denied a tool confirmation in headless mode.") from exc
            raise

    final_id = parsed_id or (conversation_id or "")
    capped_response, truncated = truncate_head_tail(
        response, max_bytes=MAX_RESPONSE_BYTES, label="agy response"
    )
    return RunnerResult(
        session_id=final_id,
        response=capped_response,
        truncated=truncated,
        raw_stderr=stderr,
    )


async def run_codex(
    prompt: str,
    *,
    cwd: Path,
    session_id: str | None = None,
    enable_web_search: bool = False,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    model: str | None = DEFAULT_CODEX_MODEL,
    effort: str | None = DEFAULT_CODEX_EFFORT,
    codex_bin: str = "codex",
    env: Mapping[str, str] | None = None,
) -> RunnerResult:
    """Run Codex (`codex exec`) in read-only mode and parse its JSONL output."""
    check_recursion_guard(env)
    child_env = build_child_env(env)
    clamped_timeout = clamp_timeout(timeout_sec)

    cmd: list[str] = [codex_bin]
    if enable_web_search:
        cmd.append("--search")
    if model:
        cmd.extend(["-m", model])
    if effort:
        cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
    cmd.extend(["-s", "read-only", "-C", str(cwd), "exec"])

    if session_id:
        cmd.extend(["resume", "--skip-git-repo-check", "--json", session_id, "-"])
    else:
        cmd.extend(["--skip-git-repo-check", "--json", "-"])

    rc, stdout, stderr = await run_subprocess(
        cmd,
        cwd=cwd,
        timeout_sec=clamped_timeout,
        env=child_env,
        stdin_text=prompt,
    )

    try:
        parsed_id, response = parse_codex_jsonl(
            stdout, stderr, fallback_session_id=session_id or ""
        )
    except RunnerError as exc:
        if rc != 0:
            err_excerpt = stderr.strip()[:500] or stdout.strip()[:500]
            raise RunnerError(f"codex exited with code {rc}: {err_excerpt}") from exc
        raise

    if rc != 0 and not response:
        err_excerpt = stderr.strip()[:500]
        raise RunnerError(f"codex exited with code {rc}: {err_excerpt}")

    capped_response, truncated = truncate_head_tail(
        response, max_bytes=MAX_RESPONSE_BYTES, label="codex response"
    )
    return RunnerResult(
        session_id=parsed_id,
        response=capped_response,
        truncated=truncated,
        raw_stderr=stderr,
    )
