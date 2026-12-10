# Cross-Harness Context Sharing Guide (L2 Reference)

WithAgent keeps all durable state in plain Git-friendly files while accelerating high-frequency reads/writes with a local SQLite WAL + FTS5 cache.

## Storage Layers
| Layer | Path | Git-Tracked | Purpose |
| :--- | :--- | :--- | :--- |
| Hot Index | `.withagent/runtime/memory.db` | No (`.gitignore`) | High-frequency concurrent WAL R/W + BM25 FTS5 search |
| Durable Log | `.withagent/events.jsonl` | Yes | Append-only event stream; source of truth across machines/harnesses |
| Handoff Projection | `.withagent/handoff.md` | Yes | Compact (<800 tokens) session resume snapshot |
| Gate Evidence | `.withagent/evidence/*.json` | Optional / Yes | SHA-256 tamper-evident deterministic check outputs |
| Context Tree | `.context/ROOT.md` + `.context/tree/` | Yes (PR-reviewed) | Progressive disclosure static knowledge verified via `ctx verify` |

## Switching Harnesses Mid-Task
When switching from **Claude Code -> Codex -> Cursor -> Antigravity** (or pulling on another machine):
```bash
export WITHAGENT_HARNESS=codex   # or claude-code / antigravity / cursor
withagent sync                   # Deterministic replay of events.jsonl -> fresh SQLite WAL DB
withagent handoff show           # Resume state in <800 tokens
withagent ctx verify             # Confirm Context Tree has zero drifted file paths
```

## Installing the Skill Across Harnesses
```bash
withagent skill install --target claude       # .claude/skills/withagent/
withagent skill install --target codex        # .codex/skills/withagent/
withagent skill install --target antigravity  # .agent/skills/withagent/
withagent skill install --target dot-skills   # .skills/withagent/
```
