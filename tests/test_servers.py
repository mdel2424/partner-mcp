"""Tests for partner-mcp-agy and partner-mcp-codex MCP servers."""

from __future__ import annotations

import inspect
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from partner_mcp import server_agy, server_codex
from partner_mcp.guardrails import DEPTH_ENV_VAR, RecursionGuardError


def _write_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _make_fake_agy(tmp_path: Path) -> Path:
    return _write_executable(
        tmp_path / "fake-agy",
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
argv = sys.argv[1:]
conv_id = "agy-conv-42"
if "-r" in argv:
    conv_id = argv[argv.index("-r") + 1]
prompt = argv[argv.index("-p") + 1] if "-p" in argv else ""
if trace := os.environ.get("AGY_CONSULT_TEST_TRACE"):
    Path(trace).write_text(json.dumps({{"cwd": os.getcwd(), "args": argv, "prompt": prompt}}))
if "simulate log-only denial" in prompt:
    log = Path(argv[argv.index("--log-file") + 1])
    log.write_text('Print mode: soft-denying tool confirmation "Bash" at step 4\\n'
                   'private diagnostic detail\\n')
    print(json.dumps({{"status": "ERROR", "response": "", "error": "turn cancelled"}}))
    sys.exit(1)
if "simulate headless denial" in prompt or "simulate deadline" in prompt:
    error = (
        'a tool required the command permission that headless mode cannot prompt for'
        if "simulate headless denial" in prompt else 'print timeout after 45s'
    )
    print(json.dumps({{"status": "ERROR", "response": "", "error": error}}))
    print("private diagnostic detail", file=sys.stderr)
    sys.exit(1)
if prompt.startswith("Delegated role:"):
    settings = json.loads(argv[argv.index("--settings") + 1]) if "--settings" in argv else {{}}
    Path("delegation.json").write_text(json.dumps({{
        "mode": argv[argv.index("--mode") + 1],
        "sandbox": "--sandbox" in argv,
        "tool_permission": settings.get("toolPermission"),
        "resumed": "-r" in argv,
        "prompt": prompt,
    }}), encoding="utf-8")
print(json.dumps({{
    "conversation_id": conv_id,
    "status": "SUCCESS",
    "response": f"AGY_REPLY:{{prompt[:80]}}",
}}))
""",
    )


def _make_fake_codex(tmp_path: Path) -> Path:
    return _write_executable(
        tmp_path / "fake-codex",
        f"""#!{sys.executable}
import json, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
sess_id = "codex-sess-99"
if "resume" in argv:
    # resume --skip-git-repo-check --json <session_id> -
    sess_id = argv[-2]
print(json.dumps({{"type": "thread.started", "thread_id": sess_id}}))
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": f"CODEX_REPLY:{{prompt[:80]}}"}}}}))
""",
    )


async def test_mcp_tool_registration_separation() -> None:
    raw_agy = server_agy.mcp.list_tools()
    if inspect.isawaitable(raw_agy):
        raw_agy = await raw_agy
    raw_codex = server_codex.mcp.list_tools()
    if inspect.isawaitable(raw_codex):
        raw_codex = await raw_codex

    agy_tools = {t.name for t in raw_agy}
    codex_tools = {t.name for t in raw_codex}

    assert agy_tools == {"consult_agy", "ask_agy", "critique_with_agy", "review_diff_with_agy", "delegate_to_agy"}
    assert codex_tools == {"ask_codex", "critique_with_codex", "review_diff_with_codex"}

    for tool in [*raw_agy, *raw_codex]:
        assert tool.annotations is not None
        allows_changes = tool.name == "delegate_to_agy"
        assert tool.annotations.read_only_hint is (not allows_changes)
        assert tool.annotations.destructive_hint is allows_changes


async def test_consult_agy_uses_a_bounded_fresh_workspace_with_tool_denials(tmp_path, monkeypatch):
    fake_agy = _make_fake_agy(tmp_path)
    trace = tmp_path / "trace.json"
    monkeypatch.setenv("AGY_CONSULT_TEST_TRACE", str(trace))
    monkeypatch.setenv("PARTNER_MCP_AGY_BIN", str(fake_agy))
    monkeypatch.delenv("PARTNER_MCP_AGY_CONSULT_MODEL", raising=False)
    monkeypatch.delenv(DEPTH_ENV_VAR, raising=False)
    result = await server_agy.consult_agy("How could this lease design fail?", "challenge")
    assert result["response"].startswith("AGY_REPLY:")
    assert "conversation_id" not in result
    observation = json.loads(trace.read_text())
    assert not Path(observation["cwd"]).exists()  # Fresh temporary directory, cleaned up.
    assert not Path(observation["cwd"]).is_relative_to(tmp_path)
    args = observation["args"]
    settings = json.loads(args[args.index("--settings") + 1])
    assert args[args.index("--mode") + 1] == "plan"
    assert args[args.index("--model") + 1] == "gemini-4-neon-low"
    assert "--effort" not in args and "-r" not in args and "--print-timeout" in args
    assert settings["toolPermission"] == "strict"
    assert set(settings["permissions"]["deny"]) == {
        "read_file(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "command(*)", "mcp(*)",
    }
    assert "strongest realistic counterexample" in observation["prompt"]
    with pytest.raises(ValueError, match="4096"):
        await server_agy.consult_agy("é" * 2050)


async def test_server_agy_three_round_debate_and_non_git_critique(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server_agy.round_tracker.clear()
    fake_agy = _make_fake_agy(tmp_path)
    monkeypatch.setenv("PARTNER_MCP_AGY_BIN", str(fake_agy))
    monkeypatch.delenv(DEPTH_ENV_VAR, raising=False)

    # Non-git literature review folder works for critique_with_agy + ask_agy
    notes = tmp_path / "lit_notes.md"
    notes.write_text("# Literature review notes\n", encoding="utf-8")

    r1 = await server_agy.critique_with_agy(
        objective="Check blindspots in transformer scaling review",
        cwd=str(tmp_path),
        draft="Short synthesis",
        files=["lit_notes.md"],
        enable_web_search=True,
    )
    assert r1["conversation_id"] == "agy-conv-42"
    assert r1["round"] == 1
    assert r1["draft_truncated"] is False
    assert "note" not in r1

    r2 = await server_agy.ask_agy(
        prompt="Pushback round 2",
        cwd=str(tmp_path),
        conversation_id=r1["conversation_id"],
    )
    assert r2["round"] == 2
    assert "note" not in r2

    r3 = await server_agy.ask_agy(
        prompt="Final clarification round 3",
        cwd=str(tmp_path),
        conversation_id=r1["conversation_id"],
    )
    assert r3["round"] == 3
    assert "note" in r3 and "escalate" in r3["note"].lower()


async def test_server_codex_diff_review_empty_and_nonempty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server_codex.round_tracker.clear()
    fake_codex = _make_fake_codex(tmp_path)
    monkeypatch.setenv("PARTNER_MCP_CODEX_BIN", str(fake_codex))
    monkeypatch.delenv(DEPTH_ENV_VAR, raising=False)

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)
    (repo / "main.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "main.py"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    empty = await server_codex.review_diff_with_codex(goal="Check nothing", cwd=str(repo))
    assert empty["round"] == 0
    assert empty["changed_files"] == []

    (repo / "main.py").write_text("x = 2\n", encoding="utf-8")
    reviewed = await server_codex.review_diff_with_codex(
        goal="Update x to 2",
        cwd=str(repo),
        focus=["edge-cases"],
    )
    assert reviewed["session_id"] == "codex-sess-99"
    assert reviewed["round"] == 1
    assert reviewed["changed_files"] == ["main.py"]
    assert reviewed["response"].startswith("CODEX_REPLY:")


async def test_servers_enforce_recursion_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(DEPTH_ENV_VAR, "1")
    with pytest.raises(RecursionGuardError):
        await server_agy.ask_agy(prompt="hi", cwd=str(tmp_path))
    with pytest.raises(RecursionGuardError):
        await server_codex.ask_codex(prompt="hi", cwd=str(tmp_path))


async def test_stdio_mcp_protocol_end_to_end_with_fake_cli(tmp_path: Path) -> None:
    fake_agy = _make_fake_agy(tmp_path)
    env = {
        **os.environ,
        "PARTNER_MCP_AGY_BIN": str(fake_agy),
    }
    env.pop(DEPTH_ENV_VAR, None)

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "partner_mcp.server_agy"],
        env=env,
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {t.name for t in tools.tools}
            assert names == {"consult_agy", "ask_agy", "critique_with_agy", "review_diff_with_agy", "delegate_to_agy"}

            res1 = await session.call_tool(
                "ask_agy",
                arguments={"prompt": "Turn one over stdio", "cwd": str(tmp_path)},
            )
            assert not res1.is_error
            data1 = json.loads(res1.content[0].text)
            assert data1["conversation_id"] == "agy-conv-42"
            assert data1["round"] == 1

            res2 = await session.call_tool(
                "ask_agy",
                arguments={
                    "prompt": "Turn two over stdio",
                    "cwd": str(tmp_path),
                    "conversation_id": data1["conversation_id"],
                },
            )
            assert not res2.is_error
            data2 = json.loads(res2.content[0].text)
            assert data2["conversation_id"] == data1["conversation_id"]
            assert data2["round"] == 2

            for objective, message in [
                ("simulate headless denial", "requires approval in headless mode"),
                ("simulate log-only denial", "requires approval in headless mode"),
                ("simulate deadline", "timed out before returning a complete result"),
            ]:
                failed = await session.call_tool(
                    "critique_with_agy",
                    arguments={"objective": objective, "cwd": str(tmp_path)},
                )
                assert failed.is_error
                assert message in failed.content[0].text
                assert "private diagnostic detail" not in failed.content[0].text

            for role, mode in [
                ("orchestrator", "plan"),
                ("explorer", "plan"),
                ("coder", "accept-edits"),
                ("verifier", "accept-edits"),
            ]:
                delegated = await session.call_tool(
                    "delegate_to_agy",
                    arguments={
                        "role": role,
                        "objective": "Handle the parser change",
                        "cwd": str(tmp_path),
                        "context": "Parser tests are in tests/test_parsers.py",
                        "acceptance_criteria": ["All parser tests pass"],
                    },
                )
                assert not delegated.is_error
                handoff = json.loads(delegated.content[0].text)
                assert handoff["role"] == role
                assert handoff["objective"] == "Handle the parser change"
                assert handoff["response"].startswith("AGY_REPLY:")
                assert "conversation_id" not in handoff

                cli_call = json.loads((tmp_path / "delegation.json").read_text())
                assert cli_call["mode"] == mode
                assert cli_call["sandbox"] is (mode == "accept-edits")
                expected_permission = "proceed-in-sandbox" if mode == "accept-edits" else None
                assert cli_call["tool_permission"] == expected_permission
                assert cli_call["resumed"] is False
                assert "tests/test_parsers.py" in cli_call["prompt"]
                assert "All parser tests pass" in cli_call["prompt"]
