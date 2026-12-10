# WithAgent

**WithAgent** is a lightweight, zero-dependency **Skill + CLI** implementation of the Anthropic-aligned **single-session, dual-agent long-horizon development paradigm**, combining:

- **Skill defines the paradigm** (`skills/withagent/SKILL.md`): Orchestrates a **Builder** (read/write) and an independent **Evaluator** (read-only, fresh zero-history context) inside a single harness session.
- **CLI acts as the agent-to-agent communication & governance client** (`withagent`): Structured role-isolated message bus, Default-FAIL feature contracts, SHA-256 tamper-evident deterministic gates, and a 3-round circuit breaker against over-engineering loops.
- **Hybrid high-frequency local memory** (`.withagent/runtime/memory.db` + `.withagent/events.jsonl` + `.withagent/handoff.md`): **SQLite WAL + FTS5** handles concurrent high-frequency agent reads/writes and BM25 search, while **append-only JSONL** + compact Markdown projections provide zero-conflict Git portability and instant **cross-harness context sharing** (Claude Code, Codex, Cursor, Antigravity, or custom harnesses).
- **Three-tier Progressive Disclosure** (`.context/` + `SKILL.md`): L0 thin root index → L1 ancestor-chain `CONTEXT.md` & matched skills (with hard char budgets) → L2 jailed reference reads + deterministic path-drift verification (`withagent ctx verify`).

---

## Architecture

```mermaid
flowchart LR
    subgraph Shared["Cross-Harness Shared Store (Git + Hot WAL)"]
        CT[".context/ Context Tree\nL0 ROOT.md + L1 tree/*/CONTEXT.md"]
        JL[".withagent/events.jsonl\nAppend-Only Durable Log"]
        DB[".withagent/runtime/memory.db\nSQLite WAL + FTS5 (Gitignored)"]
        HO[".withagent/handoff.md\nCompact <800-Token Snapshot"]
    end

    subgraph Session["Single Harness · Single Session"]
        B["Builder Agent (RW)\nScoped L1 Context"]
        G["withagent gate run\nDeterministic SHA-256 Evidence"]
        E["Evaluator Agent (RO)\nFresh Context Window"]
    end

    B -->|"withagent mem put / msg send"| DB
    DB <-->|"Locked Append / sync replay"| JL
    B --> G
    G -->|"Pass -> review_request"| E
    E -->|"withagent eval submit PASS/FAIL"| DB
    DB -->|"Project"| HO
    CT <-->|"withagent ctx resolve / mem promote"| B
```

---

## Quickstart

### Install (Zero External Dependencies, Python >= 3.9)

```bash
pip install -e .
# or via uv:
uv tool install .
```

### Initialize Any Repository

```bash
withagent init
# Optional: install skill for specific harnesses
withagent skill install --target claude       # .claude/skills/withagent/
withagent skill install --target codex        # .codex/skills/withagent/
withagent skill install --target antigravity  # .agent/skills/withagent/
```

### Dual-Agent Single-Session Workflow

```bash
# 1. Register a Default-FAIL feature contract
withagent feature add \
  --id F1 \
  --title "Add token refresh retry" \
  --path src/auth \
  --verify "python3 -m unittest discover -s tests"

# 2. Load L0 index + L1 scoped context (Progressive Disclosure)
withagent ctx index
withagent ctx resolve --paths src/auth --skills withagent

# 3. Builder writes code, saves shared memory, runs deterministic gate
withagent mem put --scope src/auth --key refresh_lock --value "Use single-flight lock to avoid refresh storms" --ref src/auth/token.py
withagent gate run F1 --json
# -> returns passing evidence digest, e.g. 9f2a1c4b8e7d6012

# 4. Builder sends structured review envelope to Evaluator
withagent msg send --from builder --to evaluator --feature F1 --kind review_request \
  --evidence 9f2a1c4b8e7d6012 --body "Implemented single-flight refresh with unit tests."

# 5. Read-only fresh-context Evaluator reads ONLY its inbox + diff + evidence
withagent msg inbox --agent evaluator --ack --json
withagent eval submit F1 --verdict PASS --evidence 9f2a1c4b8e7d6012 \
  --summary "Matches intent.md invariants; gate evidence verified."

# 6. Switch to any other harness (Codex / Claude Code / Antigravity / Cursor)
export WITHAGENT_HARNESS=codex
withagent sync && withagent handoff show
```

---

## CLI Command Reference

| Group | Commands | Purpose |
| :--- | :--- | :--- |
| Setup & Sync | `init`, `skill install`, `sync` | Scaffold repo, install `SKILL.md`, rebuild SQLite WAL from `events.jsonl` |
| Progressive Disclosure | `ctx index`, `ctx resolve`, `ctx read`, `ctx verify` | L0/L1/L2 context loading with hard char budgets & path drift checks |
| Contracts & Gates | `feature add/list/next/reset`, `gate run` | Default-FAIL feature tracking & SHA-256 deterministic verification |
| Agent Client Bus | `msg send`, `msg inbox`, `msg thread` | Role-isolated structured messaging between Builder, Evaluator & Human |
| Independent Verdict | `eval submit` | Enforces evidence integrity, role separation & 3-round circuit breaker |
| Shared Memory | `mem put`, `mem search`, `mem promote` | High-frequency SQLite WAL+FTS5 memory + ref-verified promotion to `.context/` |
| Cross-Harness | `handoff build/show`, `lease acquire/release` | Compact `<800`-token resume snapshots & concurrency leases |

---

## Git Workflow Convention

- **Initial push**: `init: <concise summary>` (<= 30-50 chars)
- **Branches**: `feature/***`, `fix/***`, `<type>/***`
- **Commits**: `<type>: <concise summary>` (<= 30-50 chars)

## License

MIT
