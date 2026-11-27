---
name: codex-partner
description: Collaborate with Codex as an independent read-only cross-model partner via partner-mcp-codex for blind code reviews, architecture stress-testing, and literature review / research critiques.
---

# Codex Cross-Model Partner Protocol

Use the `partner-mcp-codex` MCP tools (`review_diff_with_codex`, `critique_with_codex`, `ask_codex`) to catch blindspots through independent review and structured 2–3 round cross-examination.

## Core Rules
- **Stay blind on Round 1:** Never lead Codex toward your conclusions or paste defensive justifications on Round 1.
- **Verify locally before accepting:** Treat every finding from Codex as a hypothesis until you verify it against actual code, tests, papers, or citations.
- **Cap debates at 3 rounds:** Reuse `session_id` via `ask_codex` to challenge or refine findings, and stop by Round 3 (when the tool includes a convergence note). Escalate unresolved tradeoffs directly to the user.
- **Read-only partner:** Codex runs with `-s read-only` and never edits files. You remain responsible for all edits and verification.

## Protocol 1: Code Review (Git Repositories)
1. **Round 1 — Blind Diff Review:**
   - Call `review_diff_with_codex(goal=..., cwd=..., ref=..., include_untracked=True, focus=...)`.
   - Provide only the concise `goal` and relevant `focus` areas (e.g., `["security", "edge-cases", "concurrency", "architecture"]`). Do not explain why you wrote the code that way.
2. **Local Verification:**
   - Inspect every file/line cited by Codex. Separate confirmed defects from false positives or design tradeoffs.
3. **Rounds 2–3 — Targeted Debate (if needed):**
   - Call `ask_codex(prompt=..., cwd=..., session_id=<id>)` with concrete evidence (code snippets, invariants, test results) to push back on false positives or probe edge cases on real defects.
4. **Synthesize for the User:**
   - Fix confirmed issues (or propose fixes if in review-only mode).
   - Report: confirmed findings & resolutions, rejected false positives (briefly why), and any unresolved architectural tradeoffs needing the user's call.

## Protocol 2: Literature Review, Research & Technical Writing (Git or Non-Git Folders)
1. **Round 1 — Blind Critique:**
   - Call `critique_with_codex(objective=..., cwd=..., draft=..., files=[...], focus=..., enable_web_search=True)`.
   - Pass local PDFs, Markdown/LaTeX notes, or `.bib` files via `files` instead of pasting huge documents into `draft`.
   - Typical `focus` values: `["missing-literature", "unsupported-claims", "methodology-gaps", "counterarguments", "citation-accuracy"]`.
2. **Cross-Check Evidence:**
   - Verify suggested papers, citation claims, and methodology critiques against local notes and primary sources.
3. **Rounds 2–3 — Cross-Examination:**
   - Call `ask_codex(prompt=..., cwd=..., session_id=<id>, enable_web_search=True)` to test strongest counterarguments, check whether specific omitted works actually contradict the thesis, or refine methodological boundaries.
4. **Synthesize for the User:**
   - Present: **consensus points**, **verified literature/evidence gaps**, **unverified claims needing primary-source checks**, and **open disagreements** between models.
