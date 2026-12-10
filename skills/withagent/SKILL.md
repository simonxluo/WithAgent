---
name: withagent
description: Single-session dual-agent (Builder + Read-Only Fresh-Context Evaluator) long-horizon development paradigm with three-tier progressive disclosure and cross-harness shared memory via the `withagent` CLI.
---

# WithAgent Paradigm (Single-Session Dual-Agent Long-Horizon Workflow)

Use this skill whenever executing multi-step or long-horizon engineering work inside a single harness session (Claude Code, Codex, Antigravity, Cursor, or custom CLI). The **Skill** defines the collaboration contract; the **`withagent` CLI** is the communication client, progressive-disclosure resolver, and shared-memory engine.

## Core Invariants
1. **Strict Role Separation**: Inside one session, run two isolated agents per feature — **Builder** (read/write source code, forbidden from editing `.withagent/intent.md` or flipping feature status) and **Evaluator** (read-only, **fresh zero-history context**, never sees Builder's chat log).
2. **Deterministic Gate First**: Always run `withagent gate run <id>` before invoking the Evaluator. Never burn Evaluator tokens on failing lint/tests.
3. **Default-FAIL Contract**: A feature becomes `passing` ONLY when `withagent eval submit <id> --verdict PASS --evidence <digest>` verifies an intact, passing gate evidence file.
4. **3-Round Circuit Breaker**: If a feature hits 3 Evaluator rejections, stop immediately, escalate to the human via `.withagent/handoff.md`, and do not loop endlessly.
5. **Progressive Disclosure**: Load L0 index first, expand L1 context tree / skills only for target paths, and read L2 references on demand.
6. **Git Hygiene**: Use branch names `feature/***`, `fix/***`, `<type>/***` and commit messages `<type>: <summary>` (first repo push: `init: ***`), keeping commit titles concise (<= 30-50 chars).

## Session Execution Loop (Orchestrator)

### Phase 0 — Bootstrap & Cross-Harness Sync
```bash
withagent sync                  # Rebuild local SQLite WAL+FTS5 cache from events.jsonl
withagent ctx index             # L0: read thin ROOT.md + skill catalog
withagent handoff show          # Read latest compact cross-harness snapshot (<800 tokens)
withagent feature next --json   # Pick next failing Default-FAIL feature
```
If no feature exists yet, register features with explicit `--path` and `--verify` commands (`withagent feature add ...`).

### Phase 1 — L1 Progressive Disclosure & Lease
```bash
withagent ctx resolve --paths <feature.target_paths> --skills <feature.skills>
withagent mem search "<topic>" --scope <dir> --limit 5
withagent lease acquire <feature_id> --owner builder
```

### Phase 2 — Spawn Builder Subagent (RW, Scoped Context)
Invoke a subagent with Role **Builder** (or follow `references/builder-protocol.md` via `withagent ctx read`). Pass ONLY:
- `.withagent/intent.md`
- Target feature JSON + L1 resolved context + relevant `mem search` hits
- Any unread `eval_fail` messages from `withagent msg inbox --agent builder --ack`

Builder implements incrementally, records durable discoveries via `withagent mem put`, and runs:
```bash
withagent gate run <feature_id> --json
```
- If gate fails -> Builder fixes directly (do NOT invoke Evaluator).
- If gate passes -> Builder sends a structured review envelope to Evaluator:
```bash
withagent msg send --from builder --to evaluator --feature <id> --kind review_request --evidence <digest> --body "<concise summary>"
```

### Phase 3 — Spawn Evaluator Subagent (RO, Fresh Context)
In the **same harness session**, spawn a **brand-new read-only subagent** with Role **Evaluator** (must NOT inherit Builder's conversation history; see `references/evaluator-protocol.md`).

Evaluator executes:
1. `withagent msg inbox --agent evaluator --ack --json`
2. Inspects ONLY: `.withagent/intent.md`, feature contract, `git diff`, and `.withagent/evidence/<id>-<digest>.json`.
3. Enforces **Anti-Overengineering**: reject ONLY for concrete violations of `intent.md`, acceptance criteria, or real bugs backed by file/line or log evidence — never hypothetical defensive bloat.
4. Submits verdict via CLI:
   - Pass: `withagent eval submit <id> --verdict PASS --evidence <digest> --summary "<why>"`
   - Fail: `withagent eval submit <id> --verdict FAIL --evidence <digest> --summary "<why>" --blocker "file:line | concrete defect"`

### Phase 4 — Checkpoint, Commit & Window Reset
- On `PASS`: release lease (`withagent lease release <id> --owner builder`), commit with `<type>: <concise summary>` (<= 30-50 chars), run `withagent handoff build`, optionally promote verified memories (`withagent mem promote <mem_id> --target .context/tree/.../CONTEXT.md`), and **start the next feature with a fresh Builder context window** to prevent context rot.
- On `blocked` (circuit breaker): stop and present `.withagent/handoff.md` to the user.

## L2 References (Read On Demand via `withagent ctx read`)
- `references/builder-protocol.md` — Builder rules, memory capture, and forbidden mutations.
- `references/evaluator-protocol.md` — Read-only fresh-context audit checklist & anti-overengineering rules.
- `references/cross-harness.md` — Switching cleanly between Claude Code, Codex, Cursor, and Antigravity.
