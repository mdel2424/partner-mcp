"""Host-side Git diff and untracked file preview collector."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from partner_mcp.guardrails import MAX_INLINE_BYTES

MAX_UNTRACKED_FILE_BYTES = 12 * 1024  # Cap individual untracked file preview


class GitDiffError(Exception):
    """Raised when git diff collection fails or cwd is not a git repository."""


@dataclass(slots=True)
class DiffCollection:
    """Result of collecting tracked diffs and optional untracked previews."""

    repo_root: Path
    ref: str
    diff_text: str
    truncated: bool
    changed_files: list[str]
    untracked_files: list[str]
    omitted_files: list[str]
    is_empty: bool


async def _run_git(args: list[str], cwd: Path) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(cwd),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    return proc.returncode or 0, stdout, stderr


def _split_diff_by_file(diff_text: str) -> list[tuple[str, str]]:
    """Split a unified git diff into (filepath, chunk) tuples."""
    if not diff_text.strip():
        return []
    chunks: list[tuple[str, str]] = []
    current_lines: list[str] = []
    current_path = "unknown"

    for line in diff_text.splitlines(keepends=True):
        if line.startswith("diff --git "):
            if current_lines:
                chunks.append((current_path, "".join(current_lines)))
            current_lines = [line]
            parts = line.strip().split(" ")
            if len(parts) >= 4:
                b_path = parts[3]
                current_path = b_path[2:] if b_path.startswith("b/") else b_path
            else:
                current_path = "unknown"
        else:
            current_lines.append(line)

    if current_lines:
        chunks.append((current_path, "".join(current_lines)))
    return chunks


def _format_untracked_preview(repo_root: Path, rel_path: str) -> str:
    full_path = repo_root / rel_path
    header = f"--- /dev/null\n+++ b/{rel_path} (untracked file)\n"
    if not full_path.exists() or full_path.is_dir():
        return f"{header}[untracked path skipped: not a regular file]\n"
    try:
        raw = full_path.read_bytes()
    except OSError as exc:
        return f"{header}[untracked file unreadable: {exc}]\n"

    # Simple binary heuristic matching git's null-byte check in first 8 KB.
    if b"\x00" in raw[:8192]:
        return f"{header}[binary untracked file omitted ({len(raw)} bytes)]\n"

    truncated_note = ""
    if len(raw) > MAX_UNTRACKED_FILE_BYTES:
        raw_slice = raw[:MAX_UNTRACKED_FILE_BYTES]
        truncated_note = (
            f"\n[... untracked file preview truncated: "
            f"{len(raw)} bytes total, showing first {MAX_UNTRACKED_FILE_BYTES} bytes ...]\n"
        )
    else:
        raw_slice = raw

    text = raw_slice.decode("utf-8", errors="replace")
    prefixed = "".join(f"+{line}" for line in text.splitlines(keepends=True))
    if text and not text.endswith("\n"):
        prefixed += "\n"
    return f"{header}{prefixed}{truncated_note}"


async def collect_git_diff(
    cwd: Path,
    *,
    ref: str = "HEAD",
    include_untracked: bool = True,
    max_bytes: int = MAX_INLINE_BYTES,
) -> DiffCollection:
    """Collect git diff against ref plus optional untracked file previews.

    Caps total output at ~max_bytes and records omitted files cleanly.
    """
    ref_clean = ref.strip()
    if not ref_clean:
        raise GitDiffError("ref must be a non-empty git revision or range.")
    if ref_clean.startswith("-"):
        raise GitDiffError(f"Invalid git ref (must not start with '-'): {ref_clean!r}")

    rc, out, err = await _run_git(["rev-parse", "--show-toplevel"], cwd)
    if rc != 0:
        detail = err.decode("utf-8", errors="replace").strip()
        raise GitDiffError(f"cwd is not inside a git repository ({cwd}): {detail}")
    repo_root = Path(out.decode("utf-8", errors="replace").strip())

    # Check if HEAD exists (handles freshly initialized repos with no commits yet).
    has_head = True
    if ref_clean == "HEAD":
        rc_head, _, _ = await _run_git(["rev-parse", "--verify", "HEAD"], repo_root)
        has_head = rc_head == 0
    elif ".." not in ref_clean:
        rc_ref, _, err_ref = await _run_git(
            ["rev-parse", "--verify", f"{ref_clean}^{{commit}}"], repo_root
        )
        if rc_ref != 0:
            detail = err_ref.decode("utf-8", errors="replace").strip()
            raise GitDiffError(f"Invalid git ref {ref_clean!r}: {detail}")

    if has_head:
        rc_diff, diff_out, diff_err = await _run_git(
            ["diff", "--no-color", "--no-ext-diff", ref_clean], repo_root
        )
        if rc_diff != 0:
            detail = diff_err.decode("utf-8", errors="replace").strip()
            raise GitDiffError(f"git diff {ref_clean!r} failed: {detail}")
        _, names_out, _ = await _run_git(
            ["diff", "--name-only", ref_clean], repo_root
        )
        raw_diff = diff_out.decode("utf-8", errors="replace")
        changed_files = [
            line.strip()
            for line in names_out.decode("utf-8", errors="replace").splitlines()
            if line.strip()
        ]
    else:
        # Unborn HEAD: combine staged and unstaged tracked diffs.
        _, staged_out, _ = await _run_git(
            ["diff", "--cached", "--no-color", "--no-ext-diff"], repo_root
        )
        _, unstaged_out, _ = await _run_git(
            ["diff", "--no-color", "--no-ext-diff"], repo_root
        )
        _, staged_names, _ = await _run_git(["diff", "--cached", "--name-only"], repo_root)
        _, unstaged_names, _ = await _run_git(["diff", "--name-only"], repo_root)
        raw_diff = (
            staged_out.decode("utf-8", errors="replace")
            + unstaged_out.decode("utf-8", errors="replace")
        )
        changed_files = list(
            dict.fromkeys(
                line.strip()
                for line in (
                    staged_names.decode("utf-8", errors="replace").splitlines()
                    + unstaged_names.decode("utf-8", errors="replace").splitlines()
                )
                if line.strip()
            )
        )

    untracked_files: list[str] = []
    if include_untracked:
        rc_u, u_out, _ = await _run_git(
            ["ls-files", "--others", "--exclude-standard"], repo_root
        )
        if rc_u == 0:
            untracked_files = [
                line.strip()
                for line in u_out.decode("utf-8", errors="replace").splitlines()
                if line.strip()
            ]

    if not raw_diff.strip() and not untracked_files:
        return DiffCollection(
            repo_root=repo_root,
            ref=ref_clean,
            diff_text="",
            truncated=False,
            changed_files=[],
            untracked_files=[],
            omitted_files=[],
            is_empty=True,
        )

    # Assemble diff within max_bytes budget, reserving space for an omitted-files footer.
    reserve_footer = 1024 if max_bytes > 2048 else 0
    budget = max(512, max_bytes - reserve_footer)
    parts: list[str] = []
    used_bytes = 0
    truncated = False
    omitted_files: list[str] = []

    file_chunks = _split_diff_by_file(raw_diff)
    for filepath, chunk in file_chunks:
        chunk_bytes = len(chunk.encode("utf-8"))
        if used_bytes + chunk_bytes <= budget:
            parts.append(chunk)
            used_bytes += chunk_bytes
        else:
            truncated = True
            remaining = budget - used_bytes
            if remaining > 512 and not omitted_files:
                partial = chunk.encode("utf-8")[:remaining].decode("utf-8", errors="ignore")
                parts.append(
                    f"{partial}\n[... diff for {filepath} truncated due to size cap ...]\n"
                )
                used_bytes = budget
            omitted_files.append(filepath)

    if include_untracked and untracked_files:
        section_header = "\n=== UNTRACKED FILE PREVIEWS ===\n"
        header_bytes = len(section_header.encode("utf-8"))
        added_header = False
        for rel_path in untracked_files:
            preview = _format_untracked_preview(repo_root, rel_path)
            preview_bytes = len(preview.encode("utf-8"))
            needed = preview_bytes + (0 if added_header else header_bytes)
            if used_bytes + needed <= budget:
                if not added_header:
                    parts.append(section_header)
                    used_bytes += header_bytes
                    added_header = True
                parts.append(preview)
                used_bytes += preview_bytes
            else:
                truncated = True
                omitted_files.append(f"{rel_path} (untracked)")

    if omitted_files:
        omitted_list = "\n".join(f"- {f}" for f in omitted_files)
        parts.append(
            f"\n[... Diff capped at ~{max_bytes} bytes. "
            f"Omitted/truncated files (inspect directly in read-only mode if relevant):\n"
            f"{omitted_list}\n...]\n"
        )

    return DiffCollection(
        repo_root=repo_root,
        ref=ref_clean,
        diff_text="".join(parts),
        truncated=truncated,
        changed_files=changed_files,
        untracked_files=untracked_files,
        omitted_files=omitted_files,
        is_empty=False,
    )
