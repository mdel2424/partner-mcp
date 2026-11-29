"""Tests for agy/codex output parsers and async subprocess runners."""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from partner_mcp.guardrails import DEPTH_ENV_VAR, RecursionGuardError
from partner_mcp.runners import (
    RunnerError,
    parse_agy_json,
    parse_codex_jsonl,
    run_agy,
    run_codex,
    run_subprocess,
)


def test_parse_agy_json_verified_schema() -> None:
    stdout = json.dumps(
        {
            "conversation_id": "e93600c0-d3c3-4c68-b494-fc0e54aade72",
            "status": "SUCCESS",
            "response": "AGY_PROBE_OK\n",
            "duration_seconds": 2.96,
            "num_turns": 1,
        }
    )
    conv_id, resp = parse_agy_json(stdout)
    assert conv_id == "e93600c0-d3c3-4c68-b494-fc0e54aade72"
    assert resp == "AGY_PROBE_OK"


def test_parse_agy_json_tolerates_leading_log_lines() -> None:
    stdout = (
        "warning: some diagnostic line\n"
        '{"conversation_id":"conv-123","status":"SUCCESS","response":"Done."}\n'
    )
    conv_id, resp = parse_agy_json(stdout)
    assert conv_id == "conv-123"
    assert resp == "Done."


def test_parse_agy_json_raises_on_error_or_empty() -> None:
    with pytest.raises(RunnerError):
        parse_agy_json("")
    with pytest.raises(RunnerError, match="FAILED"):
        parse_agy_json('{"conversation_id":"c1","status":"FAILED","error":"boom"}')


def test_parse_codex_jsonl_verified_schema() -> None:
    stdout = "\n".join(
        [
            '{"type":"thread.started","thread_id":"01a21ece-3c99-74f1-99c5-f2b42ddf8bcd"}',
            '{"type":"turn.started"}',
            '{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"Checking file..."}}',
            '{"type":"item.completed","item":{"id":"item_1","type":"agent_message","text":"Final critique here."}}',
            '{"type":"turn.completed","usage":{"input_tokens":100,"output_tokens":20}}',
        ]
    )
    session_id, resp = parse_codex_jsonl(stdout)
    assert session_id == "01a21ece-3c99-74f1-99c5-f2b42ddf8bcd"
    assert resp == "Final critique here."


def test_parse_codex_jsonl_structured_content_and_fallback_id() -> None:
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "agent_message",
                "content": [{"type": "output_text", "text": "Structured reply"}],
            },
        }
    )
    session_id, resp = parse_codex_jsonl(stdout, fallback_session_id="prev-sess")
    assert session_id == "prev-sess"
    assert resp == "Structured reply"


def test_parse_codex_jsonl_error_event() -> None:
    stdout = '{"type":"turn.failed","error":{"message":"rate limit"}}'
    with pytest.raises(RunnerError, match="rate limit"):
        parse_codex_jsonl(stdout)


def _is_process_running(pid: int) -> bool:
    """Return True only if pid exists and is not a zombie/dead process."""
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        try:
            content = stat_path.read_text(encoding="utf-8")
            # State char is immediately after the last ') ' in /proc/<pid>/stat.
            state = content.rsplit(") ", 1)[1].split(" ", 1)[0]
            if state in {"Z", "X", "x"}:
                return False
        except (OSError, IndexError):
            pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


async def test_run_subprocess_timeout_kills_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import partner_mcp.runners as runners_mod

    monkeypatch.setattr(runners_mod, "TERMINATE_GRACE_SEC", 0.2)
    pid_file = tmp_path / "child.pid"
    # Grandchild ignores SIGTERM so SIGKILL escalation to the process group is exercised too.
    script = (
        "trap '' TERM\n"
        "(trap '' TERM; sleep 30) &\n"
        f"echo $! > {pid_file}\n"
        "wait\n"
    )
    with pytest.raises(RunnerError, match="timed out"):
        await run_subprocess(
            ["/bin/bash", "-c", script],
            cwd=tmp_path,
            timeout_sec=1,
            env=dict(os.environ),
        )

    assert pid_file.exists()
    grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and _is_process_running(grandchild_pid):
        time.sleep(0.05)
    assert not _is_process_running(
        grandchild_pid
    ), f"Orphan grandchild PID {grandchild_pid} survived timeout!"


def _write_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


async def test_run_agy_passes_readonly_flags_and_increments_depth(tmp_path: Path) -> None:
    args_file = tmp_path / "agy_args.json"
    fake_agy = _write_executable(
        tmp_path / "fake-agy",
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
Path({str(args_file)!r}).write_text(json.dumps({{
    "argv": sys.argv[1:],
    "depth": os.environ.get({DEPTH_ENV_VAR!r}),
}}), encoding="utf-8")
print(json.dumps({{
    "conversation_id": "conv-fake-1",
    "status": "SUCCESS",
    "response": "Fake agy response",
}}))
""",
    )

    res = await run_agy(
        "Hello partner",
        cwd=tmp_path,
        conversation_id="conv-prev",
        timeout_sec=45,
        agy_bin=str(fake_agy),
        env={**os.environ, DEPTH_ENV_VAR: "0"},
    )
    assert res.session_id == "conv-fake-1"
    assert res.response == "Fake agy response"

    recorded = json.loads(args_file.read_text(encoding="utf-8"))
    assert recorded["depth"] == "1"
    argv = recorded["argv"]
    assert "-r" in argv and "conv-prev" in argv
    assert "--model" in argv and "gemini-4-neon-xhigh" in argv
    assert "--effort" in argv and "xhigh" in argv
    assert "--mode" in argv and "plan" in argv
    assert "--disable-slash-commands" in argv
    assert "--output-format" in argv and "json" in argv
    assert "--print-timeout" in argv and "45s" in argv


async def test_run_agy_waits_for_print_timeout_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from partner_mcp import runners

    async def report_print_timeout(cmd, *, cwd, timeout_sec, env):
        assert cmd[cmd.index("--print-timeout") + 1] == "45s"
        assert timeout_sec == 55
        return 3, json.dumps({
            "status": "DEADLINE_EXCEEDED",
            "response": "Partial result",
            "error": "print timeout after 45s",
        }), ""

    monkeypatch.setattr(runners, "run_subprocess", report_print_timeout)
    with pytest.raises(RunnerError, match="DEADLINE_EXCEEDED.*print timeout after 45s"):
        await run_agy("Review", cwd=tmp_path, timeout_sec=45, env={})


async def test_run_codex_passes_readonly_search_and_stdin(tmp_path: Path) -> None:
    args_file = tmp_path / "codex_args.json"
    fake_codex = _write_executable(
        tmp_path / "fake-codex",
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
stdin_data = sys.stdin.read()
Path({str(args_file)!r}).write_text(json.dumps({{
    "argv": sys.argv[1:],
    "stdin": stdin_data,
    "depth": os.environ.get({DEPTH_ENV_VAR!r}),
}}), encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": "thread-fake-1"}}))
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": "Fake codex reply"}}}}))
""",
    )

    res = await run_codex(
        "Review this carefully",
        cwd=tmp_path,
        session_id="thread-prev",
        enable_web_search=True,
        timeout_sec=60,
        codex_bin=str(fake_codex),
        env={**os.environ, DEPTH_ENV_VAR: "0"},
    )
    assert res.session_id == "thread-fake-1"
    assert res.response == "Fake codex reply"

    recorded = json.loads(args_file.read_text(encoding="utf-8"))
    assert recorded["depth"] == "1"
    assert recorded["stdin"] == "Review this carefully"
    argv = recorded["argv"]
    assert "--search" in argv
    assert "-m" in argv and "gpt-6.2-sol" in argv
    assert "-c" in argv and 'model_reasoning_effort="xhigh"' in argv
    assert "-s" in argv and "read-only" in argv
    assert "--skip-git-repo-check" in argv
    assert "resume" in argv and "thread-prev" in argv
    assert argv[-1] == "-"


async def test_runners_refuse_nested_depth(tmp_path: Path) -> None:
    nested_env = {**os.environ, DEPTH_ENV_VAR: "1"}
    with pytest.raises(RecursionGuardError):
        await run_agy("hi", cwd=tmp_path, env=nested_env)
    with pytest.raises(RecursionGuardError):
        await run_codex("hi", cwd=tmp_path, env=nested_env)
