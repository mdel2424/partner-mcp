# `partner-mcp` — Example Prompts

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
