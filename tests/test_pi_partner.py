import os
from unittest.mock import AsyncMock

import pytest

from partner_mcp import server_pi


@pytest.fixture(autouse=True)
def reset_history():
    server_pi.history.clear()
    yield
    server_pi.history.clear()


@pytest.mark.asyncio
async def test_pi_second_opinion_is_ephemeral_and_limits_debate(monkeypatch, tmp_path):
    runner = AsyncMock(return_value=(0, "Independent response", ""))
    monkeypatch.setattr(server_pi, "run_subprocess", runner)
    monkeypatch.delenv("PARTNER_MCP_DEPTH", raising=False)
    monkeypatch.setenv("PARTNER_MCP_PI_MODEL", "alternate/example")
    result = await server_pi.ask_pi("First round", str(tmp_path))
    args = runner.call_args.args[0]
    assert {"--no-session", "--no-tools", "--no-mcp", "--no-extensions", "--no-context-files"} <= set(args)
    assert args[args.index("--model") + 1] == "alternate/example"
    assert runner.call_args.kwargs["env"]["PARTNER_MCP_DEPTH"] == "1"
    assert result["round"] == 1
    debate_id = result["session_id"]
    with pytest.raises(ValueError, match="Unknown debate ID"):
        await server_pi.ask_pi("Wrong project", str(tmp_path.parent), session_id=debate_id)
    await server_pi.ask_pi("Second round", str(tmp_path), session_id=debate_id)
    assert "Independent response" in runner.call_args.kwargs["stdin_text"]
    last = await server_pi.ask_pi("Third round", str(tmp_path), session_id=debate_id)
    assert last["round"] == 3 and "note" in last
    with pytest.raises(ValueError, match="complete"):
        await server_pi.ask_pi("Fourth round", str(tmp_path), session_id=debate_id)


def test_attachment_policy(tmp_path):
    private = tmp_path / "out-of-scope.txt"
    private.write_text("out of scope")
    workspace = tmp_path / "project"
    workspace.mkdir()
    (workspace / "draft.md").write_text("within scope")
    (workspace / "outside").symlink_to(private)
    (workspace / "document.pdf").write_bytes(b"%PDF-1.7")
    assert "within scope" in server_pi.supplied_files(workspace, ["draft.md"])
    with pytest.raises(ValueError, match="inside the working directory"):
        server_pi.supplied_files(workspace, ["outside"])
    with pytest.raises(ValueError, match="Not a text file"):
        server_pi.supplied_files(workspace, ["document.pdf"])


@pytest.mark.asyncio
async def test_prop_failure_is_not_reported_as_review(monkeypatch, tmp_path):
    monkeypatch.delenv("PARTNER_MCP_DEPTH", raising=False)
    monkeypatch.setattr(server_pi, "run_subprocess", AsyncMock(return_value=(42, "Failure text", "secret diagnostics")))
    with pytest.raises(server_pi.RunnerError, match="exit 42") as exc:
        await server_pi.ask_pi("Review", os.fspath(tmp_path))
    assert "secret diagnostics" not in str(exc.value)
    assert not server_pi.history
