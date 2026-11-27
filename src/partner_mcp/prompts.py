"""Prompt builders for stateful debate, blind critique, and blind diff review."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from partner_mcp.git_diff import DiffCollection
from partner_mcp.guardrails import MAX_INLINE_BYTES, truncate_inline_text

DEFAULT_CRITIQUE_FOCUS = (
    "missing-literature",
    "unsupported-claims",
    "methodology-gaps",
    "counterarguments",
    "citation-accuracy",
)

DEFAULT_DIFF_FOCUS = (
    "correctness",
    "edge-cases",
    "security",
    "concurrency",
    "architecture",
)

READ_ONLY_DIRECTIVE = (
    "OPERATING MODE: Strict read-only peer partner. "
    "You may read local files and search to verify facts, but do NOT edit, create, "
    "or delete any files and do NOT run mutating commands."
)


def _format_file_pointers(files: Sequence[Path] | None) -> str:
    if not files:
        return ""
    lines = "\n".join(f"- {path}" for path in files)
    return (
        "Local files to inspect directly (read these from disk as needed):\n"
        f"{lines}"
    )


def build_ask_prompt(
    prompt: str,
    *,
    files: Sequence[Path] | None = None,
    enable_web_search: bool = False,
    is_resume: bool = False,
) -> str:
    """Build a prompt for stateful partner collaboration or follow-up debate."""
    sections: list[str] = []
    if not is_resume:
        sections.append(READ_ONLY_DIRECTIVE)
        sections.append(
            "Be direct, concrete, and evidence-based. Challenge weak assumptions, "
            "cite exact file paths/lines or sources when verifying claims, and clearly "
            "distinguish verified facts from open hypotheses."
        )
    if enable_web_search:
        sections.append(
            "Web search is enabled for this turn: use live web search when helpful to "
            "verify external facts, literature, citations, or up-to-date documentation."
        )
    file_block = _format_file_pointers(files)
    if file_block:
        sections.append(file_block)
    sections.append(prompt.strip())
    return "\n\n".join(sections)


def build_critique_prompt(
    objective: str,
    *,
    draft: str | None = None,
    files: Sequence[Path] | None = None,
    focus: Sequence[str] | None = None,
    enable_web_search: bool = True,
    max_draft_bytes: int = MAX_INLINE_BYTES,
) -> tuple[str, bool]:
    """Build an unbiased Round-1 blind critique prompt for research/lit-review/docs.

    Returns (prompt_text, draft_truncated).
    """
    focus_items = list(focus) if focus else list(DEFAULT_CRITIQUE_FOCUS)
    focus_text = ", ".join(focus_items)

    sections: list[str] = [
        READ_ONLY_DIRECTIVE,
        (
            "TASK: Independent Round-1 blind critique. Evaluate the work strictly on "
            "evidence and methodological rigor without deferring to the author's framing "
            "or conclusions."
        ),
        f"OBJECTIVE / RESEARCH QUESTION:\n{objective.strip()}",
        f"FOCUS AREAS:\n{focus_text}",
    ]

    if enable_web_search:
        sections.append(
            "WEB SEARCH: Enabled. Independently check for missing foundational or recent "
            "literature, verify citations/claims where uncertain, and look for strong "
            "counter-evidence or alternative explanations."
        )
    else:
        sections.append(
            "WEB SEARCH: Disabled. Base your critique on the provided draft, local files, "
            "and your own knowledge, clearly flagging any citations or claims that still "
            "require external verification."
        )

    file_block = _format_file_pointers(files)
    if file_block:
        sections.append(file_block)

    draft_truncated = False
    if draft is not None and draft.strip():
        capped_draft, draft_truncated = truncate_inline_text(
            draft.strip(), max_bytes=max_draft_bytes, label="draft"
        )
        sections.append(f"DRAFT / SYNTHESIS:\n{capped_draft}")

    sections.append(
        "OUTPUT FORMAT:\n"
        "1. Major Blindspots & Missing Perspectives (prioritized)\n"
        "2. Unsupported Claims, Citation Issues, or Logical Gaps\n"
        "3. Methodology Risks & Strongest Counterarguments\n"
        "4. Concrete Next Checks or Revisions\n"
        "Cite exact file paths/sections or verifiable external sources for every concrete claim."
    )

    return "\n\n".join(sections), draft_truncated


def build_diff_review_prompt(
    goal: str,
    diff_collection: DiffCollection,
    *,
    focus: Sequence[str] | None = None,
) -> str:
    """Build an unbiased Round-1 blind git diff review prompt (goal + diff + focus only)."""
    focus_items = list(focus) if focus else list(DEFAULT_DIFF_FOCUS)
    focus_text = ", ".join(focus_items)

    sections: list[str] = [
        READ_ONLY_DIRECTIVE,
        (
            "TASK: Independent Round-1 blind code review. You are given only the stated "
            "goal and the raw diff—no author rationale. Inspect surrounding repository "
            "files in read-only mode whenever needed to verify invariants, callers, tests, "
            "or omitted files."
        ),
        f"STATED GOAL:\n{goal.strip()}",
        f"GIT REF: {diff_collection.ref}",
        f"FOCUS AREAS:\n{focus_text}",
    ]

    if diff_collection.changed_files:
        changed = "\n".join(f"- {p}" for p in diff_collection.changed_files)
        sections.append(f"CHANGED TRACKED FILES:\n{changed}")

    if diff_collection.untracked_files:
        untracked = "\n".join(f"- {p}" for p in diff_collection.untracked_files)
        sections.append(f"UNTRACKED FILES:\n{untracked}")

    if diff_collection.omitted_files:
        omitted = "\n".join(f"- {p}" for p in diff_collection.omitted_files)
        sections.append(
            "FILES OMITTED OR TRUNCATED FROM INLINE DIFF (inspect on disk if relevant):\n"
            f"{omitted}"
        )

    sections.append(f"DIFF:\n```diff\n{diff_collection.diff_text}\n```")

    sections.append(
        "OUTPUT FORMAT:\n"
        "- List findings ordered by severity (High / Medium / Low / Question).\n"
        "- For each finding include: file:line (when applicable), exact failure mode or "
        "risk, and a concrete fix or verification question.\n"
        "- Avoid style nitpicks unless they mask a bug or maintainability hazard.\n"
        "- If you find no material defects after verifying the code, state that clearly "
        "along with what you checked and any residual risks."
    )

    return "\n\n".join(sections)
