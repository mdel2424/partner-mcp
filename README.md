# `partner-mcp` — Example Prompts

## Pi and Antigravity

Pi can use the existing `partner-mcp-agy` server directly. Configure it in `~/.pi/agent/mcp.json` with `timeout: 620` (seconds) and `exposure: "direct"`, or use the [local-tooling Pi installer](https://github.com/mdel2424/local-tooling/blob/main/docs/pi-migration.md). `pi mcp list` shows the AGY tools. Start with `consult_agy(question, stance)` for a quick second opinion: `collaborate` looks for a useful alternative and `challenge` looks for realistic failure modes. This sends only the question, starts in a temporary directory with strict tool denials, and uses low effort by default. Use the approval-gated file review or delegation tools when AGY actually needs the workspace.

For the reverse direction, configure `partner-mcp-pi` as a stdio server in Antigravity. It offers `ask_pi`, `critique_with_pi`, and `review_diff_with_pi`. It uses Pi's configured model (override with `PARTNER_MCP_PI_MODEL` / `PARTNER_MCP_PI_THINKING`) and no Pi tools, project context, or persisted sessions. Pass an inline draft or explicit UTF-8 files for critique. The review has no web access. Use the returned `session_id` for up to three debate rounds while the MCP server is running. The named Codex partner remains available for older workflows.

## Delegate roles from Codex CLI

Start Codex with `csync codex` and assign roles in your prompt. Codex can take any of these roles itself and call `delegate_to_agy` when you assign one to AGY.

| Role | What it delivers |
| --- | --- |
| Orchestrator | Breaks down the goal, tracks progress and dependencies, and decides what is done. Codex dispatches any follow-up work. |
| Explorer / Planner | Identifies the relevant files and dependencies and writes a focused execution plan. |
| Coder | Implements the scoped change in the current workspace and reports what changed and which checks ran. |
| Verifier / Critic | Runs relevant tests, lint, and type checks and reviews the diff. Reports a verdict, exact failures, and what the coder needs to fix. |

Try `You’re the orchestrator. Scope the implementation, hand it off to AGY as coder, then check the diff.` Or use `Hand off to AGY to verify this diff. Run the test suite and lint, then report any failing commands and exact errors.`

The MCP result lands in the current Codex session. Codex records the outcome and the next step there, and `csync` pushes the session when Codex exits. Use `csync resume` on the other device to pick it back up. The next AGY handoff starts fresh with the relevant context from Codex. Use your project’s usual Git workflow to transfer code changes.

## Inside Codex (asking Antigravity)

### Code Review
- `"Have agy do a blind diff review of my uncommitted changes (goal: add rate limiting to the API). Verify any issues it finds against the codebase, push back if it's wrong, and summarize what actually needs fixing."`
- `"Ask agy to review main...HEAD focusing on security, concurrency, and edge cases. Debate any real disagreements up to 3 rounds, then give me the final list of confirmed bugs and open tradeoffs."`

### Architecture & Debugging Debate
- `"Ask agy for a second opinion on our caching design in src/cache.py and src/store.py. Challenge its assumptions if needed and highlight where you two disagree."`
- `"Use agy to independently diagnose why tests/test_worker.py is flaky. Cross-check its hypothesis against the code before proposing a fix."`

### Literature Review & Research (works in non-Git folders)
- `"Have agy run a blind critique of my literature synthesis in draft.md using papers/smith2024.pdf and refs.bib, with web search enabled. Focus on missing literature, unsupported claims, and citation accuracy."`
- `"Ask agy with web search to find the strongest counterarguments and recent papers contradicting my thesis in notes/outline.md. Cross-examine its claims and separate verified gaps from unverified ones."`
- `"Critique the methodology section in manuscript.tex with agy (focus: methodology-gaps, identification strategy, confounders). Debate for 2–3 rounds and summarize consensus issues vs. open disagreements."`

---

## Inside Antigravity (`agy`) (asking Codex)

### Code Review
- `"Have Codex do a blind diff review of my current changes (goal: refactor auth middleware). Verify every claim locally before accepting it, debate if needed, and report confirmed findings."`
- `"Ask Codex to review main...HEAD focusing on edge cases, error handling, and performance."`

### Architecture & Debugging Debate
- `"Ask Codex to stress-test the proposed schema migration in migrations/004_users.sql and models/user.py. Push back on weak points and surface unresolved tradeoffs for me."`

### Literature Review & Research (works in non-Git folders)
- `"Have Codex critique my research note in synthesis.md along with references.bib and papers/chen2025.pdf, using web search to flag missing papers, citation errors, or logical gaps."`
- `"Debate with Codex (web search on) whether our evaluation framing in proposal.md misses key baselines or counter-evidence, and give me a consensus vs. disagreement summary."`

---

## Codex Note (`~/.codex/config.toml`)

Headless AGY cannot approve terminal requests interactively. For a critique of a short outline or Markdown draft, pass the text in `draft` so AGY can review it directly. Codex can choose `timeout_sec` per call based on scope. The review tools suggest 300–540 seconds for larger tasks.

Allow at least 10 extra seconds in Codex's `tool_timeout_sec` beyond the largest AGY `timeout_sec` you use, so AGY can finish writing its result.

If Codex auto-review (`approvals_reviewer = "auto_review"`) rejects `agy-partner` calls or they time out at Codex's default 60s limit, add `tool_timeout_sec` and `default_tools_approval_mode` under `[mcp_servers.agy-partner]`:

```toml
[mcp_servers.agy-partner]
command = "uv"
args = ["run", "--directory", "/home/mdel2424/dev/partner-mcp", "partner-mcp-agy"]
tool_timeout_sec = 620
default_tools_approval_mode = "approve" # or "writes" to auto-allow read-only tools only
```

Restart Codex after editing so it reloads the config and MCP tool annotations.
