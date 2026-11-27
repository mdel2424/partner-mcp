"""Safety and reliability guardrails for partner-mcp."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path

DEPTH_ENV_VAR = "PARTNER_MCP_DEPTH"
MAX_RECURSION_DEPTH = 1

DEFAULT_TIMEOUT_SEC = 180
MIN_TIMEOUT_SEC = 10
MAX_TIMEOUT_SEC = 600

MAX_INLINE_BYTES = 60 * 1024  # ~60 KB for diffs / inline drafts
MAX_RESPONSE_BYTES = 16 * 1024  # ~16 KB for partner responses
MAX_CLI_ARG_BYTES = 100 * 1024  # Safe ceiling below Linux MAX_ARG_STRLEN (128 KB)

DEBATE_WARN_ROUND = 3


class GuardrailError(Exception):
    """Base exception for partner-mcp guardrail violations."""


class RecursionGuardError(GuardrailError):
    """Raised when a nested partner invocation is detected."""


class PathValidationError(GuardrailError):
    """Raised when a provided directory or file path is invalid."""


def get_recursion_depth(env: Mapping[str, str] | None = None) -> int:
    """Return the current PARTNER_MCP_DEPTH value from the environment."""
    source = os.environ if env is None else env
    raw = source.get(DEPTH_ENV_VAR)
    if raw is None or raw.strip() == "":
        return 0
    try:
        depth = int(raw.strip())
    except ValueError as exc:
        raise RecursionGuardError(
            f"Refusing partner call: invalid {DEPTH_ENV_VAR}={raw!r}. "
            "Set a non-negative integer or unset the variable."
        ) from exc
    if depth < 0:
        raise RecursionGuardError(
            f"Refusing partner call: negative {DEPTH_ENV_VAR}={depth}."
        )
    return depth


def check_recursion_guard(env: Mapping[str, str] | None = None) -> None:
    """Refuse nested partner invocations (PARTNER_MCP_DEPTH >= 1)."""
    depth = get_recursion_depth(env)
    if depth >= MAX_RECURSION_DEPTH:
        raise RecursionGuardError(
            f"Refusing nested partner call ({DEPTH_ENV_VAR}={depth}). "
            "Partner agents may not invoke partner MCP tools recursively "
            "to prevent Codex <-> Agy loops."
        )


def build_child_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Build subprocess environment with PARTNER_MCP_DEPTH incremented by 1."""
    source = os.environ if env is None else env
    depth = get_recursion_depth(source)
    child = dict(source)
    child[DEPTH_ENV_VAR] = str(depth + 1)
    return child


def clamp_timeout(timeout_sec: int | None) -> int:
    """Clamp timeout_sec to [MIN_TIMEOUT_SEC, MAX_TIMEOUT_SEC]."""
    if timeout_sec is None:
        return DEFAULT_TIMEOUT_SEC
    return max(MIN_TIMEOUT_SEC, min(int(timeout_sec), MAX_TIMEOUT_SEC))


def validate_cwd(cwd: str) -> Path:
    """Verify cwd exists and is a directory (does not require a git repo)."""
    if not cwd or not cwd.strip():
        raise PathValidationError("cwd must be a non-empty directory path.")
    path = Path(cwd).expanduser().resolve()
    if not path.exists():
        raise PathValidationError(f"cwd does not exist: {path}")
    if not path.is_dir():
        raise PathValidationError(f"cwd is not a directory: {path}")
    return path


def validate_files(files: Sequence[str] | None, cwd: Path) -> list[Path]:
    """Validate optional file paths exist (relative paths resolved against cwd)."""
    if not files:
        return []
    validated: list[Path] = []
    seen: set[Path] = set()
    for raw in files:
        if not raw or not raw.strip():
            raise PathValidationError("Empty path provided in files list.")
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = cwd / candidate
        resolved = candidate.resolve()
        if not resolved.exists():
            raise PathValidationError(f"Referenced path does not exist: {raw} (resolved: {resolved})")
        if resolved not in seen:
            seen.add(resolved)
            validated.append(resolved)
    return validated


def _decode_utf8_prefix(data: bytes, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    return data[:max_bytes].decode("utf-8", errors="ignore")


def _decode_utf8_suffix(data: bytes, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    return data[-max_bytes:].decode("utf-8", errors="ignore")


def truncate_head_tail(
    text: str,
    max_bytes: int = MAX_RESPONSE_BYTES,
    *,
    label: str = "response",
) -> tuple[str, bool]:
    """Truncate UTF-8 text to max_bytes keeping head + tail + truncation notice."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False

    if max_bytes < 128:
        return _decode_utf8_prefix(encoded, max_bytes), True

    # Estimate notice size first, then compute exact budget for head and tail.
    placeholder_omitted = len(encoded)
    notice_template = (
        "\n\n[... {label} truncated: omitted ~{omitted} bytes to stay within "
        "{limit}-byte limit ...]\n\n"
    )
    sample_notice = notice_template.format(
        label=label, omitted=placeholder_omitted, limit=max_bytes
    ).encode("utf-8")
    available = max(0, max_bytes - len(sample_notice))
    head_budget = int(available * 0.6)
    tail_budget = available - head_budget

    head = _decode_utf8_prefix(encoded, head_budget)
    tail = _decode_utf8_suffix(encoded, tail_budget)
    kept_bytes = len(head.encode("utf-8")) + len(tail.encode("utf-8"))
    omitted = max(0, len(encoded) - kept_bytes)
    notice = notice_template.format(label=label, omitted=omitted, limit=max_bytes)

    result = f"{head}{notice}{tail}"
    # Guarantee final byte length never exceeds max_bytes even with rounding.
    while len(result.encode("utf-8")) > max_bytes and head_budget > 0:
        head_budget = max(0, head_budget - 16)
        head = _decode_utf8_prefix(encoded, head_budget)
        kept_bytes = len(head.encode("utf-8")) + len(tail.encode("utf-8"))
        omitted = max(0, len(encoded) - kept_bytes)
        notice = notice_template.format(label=label, omitted=omitted, limit=max_bytes)
        result = f"{head}{notice}{tail}"
    return result, True


def truncate_inline_text(
    text: str,
    max_bytes: int = MAX_INLINE_BYTES,
    *,
    label: str = "draft",
) -> tuple[str, bool]:
    """Cap inline drafts/inputs cleanly within max_bytes."""
    return truncate_head_tail(text, max_bytes=max_bytes, label=label)


class RoundTracker:
    """In-memory tracker for multi-turn debate rounds per partner session."""

    def __init__(self, warn_at: int = DEBATE_WARN_ROUND) -> None:
        self._warn_at = warn_at
        self._rounds: dict[str, int] = {}

    def record_turn(self, session_id: str) -> tuple[int, str | None]:
        """Increment and return (round_number, optional_convergence_note)."""
        if not session_id:
            return 1, None
        current = self._rounds.get(session_id, 0) + 1
        self._rounds[session_id] = current
        if current >= self._warn_at:
            note = (
                f"Debate round {current} reached for this partner session. "
                "Stop debating further: synthesize verified findings and escalate "
                "any remaining unresolved disagreements or tradeoffs directly to the user."
            )
            return current, note
        return current, None

    def get_round(self, session_id: str) -> int:
        return self._rounds.get(session_id, 0)

    def clear(self) -> None:
        self._rounds.clear()
