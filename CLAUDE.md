# CLAUDE.md — eth-trend-bot

Read `ARCHITECTURE.md` and `BUILD_BRIEF.md` in full before doing anything. They are
the source of truth; this file only pins the non-negotiable invariants so they
survive across sessions.

## Non-negotiable invariants

1. **Build strictly in brief order. Step 0 gates Phase 1.** Do not start Phase 1
   until the Step 0 spike passes all six acceptance criteria on testnet. Do not
   scaffold modules ahead of the step that needs them.

2. **The Executor contains NO LLM calls in v1.** The component that signs orders is
   plain, auditable Python. The "agentic" layer is the external cloud Claude Routine
   (Phase 2) — it observes only, never holds the agent key, and may at most pause.

3. **The loop is idempotent.** Each cycle computes a *target position* and reconciles
   actual → target. Always re-read live state from the exchange; never assume prior
   state (SQLite, in-memory, or a previous cycle) is correct. State is for audit and
   PnL, not for correctness — a fresh start must re-converge to target.

4. **Verify every Hyperliquid SDK method signature against the installed package's
   `examples/` directory before using it.** Method names and signatures shift between
   releases; the names in the brief are a guide, not gospel. If the installed SDK
   differs from what the brief assumes, stop and ask rather than guessing.

5. **Testnet only until the Phase 3 checklist passes.** The entire build runs on
   Hyperliquid testnet (`constants.TESTNET_API_URL`). Mainnet promotion is gated on
   the full Phase 3 checklist in the brief.

6. **Query account data with the MAIN wallet address, never the agent address.**
   `Exchange` is constructed with the agent key but `account_address` =
   MAIN_WALLET_ADDRESS. All reads (`user_state`, etc.) use the MAIN address —
   querying with the agent address returns empty.

## When in doubt

If the docs are ambiguous, or the installed SDK differs from the brief, ask rather
than guessing.
