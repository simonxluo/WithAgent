# Builder Protocol (L2 Reference)

## Permissions & Boundaries
- **Allowed**: Read/edit project source files and tests, run local commands, query/write shared memory (`withagent mem search|put`), run `withagent gate run <id>`, and send `review_request` envelopes (`withagent msg send`).
- **Forbidden**:
  - Do NOT edit `.withagent/intent.md`, `.withagent/events.jsonl`, or `.withagent/evidence/*`.
  - Do NOT call `withagent eval submit` (the kernel blocks `builder` from self-approving).
  - Do NOT weaken or delete existing assertions to fake a green gate.

## Memory & Progressive Disclosure Discipline
1. Before touching an unfamiliar module, pull L1 context (`withagent ctx resolve --paths <dir>`) and search prior gotchas (`withagent mem search "<keyword>" --scope <dir>`).
2. Whenever you uncover a non-obvious constraint (e.g., ordering invariant, env quirk, subtle bug), persist it immediately for future windows and other harnesses:
   ```bash
   withagent mem put --scope <dir> --key <short_key> --value "<concise fact>" --ref <path/to/file> --source builder
   ```
3. Keep fixes surgical. Do not refactor unrelated modules outside `target_paths`.

## Handoff to Evaluator
1. Run `withagent gate run <feature_id> --json`.
2. Fix any failures locally until `"passed": true`.
3. Send a short, factual envelope with the passing `digest`:
   ```bash
   withagent msg send --from builder --to evaluator --feature <id> --kind review_request --evidence <digest> --body "<what changed and why>"
   ```

## Git Branch & Commit Discipline
- Branch format: `feature/<topic>`, `fix/<topic>`, `<type>/<topic>`.
- Commit format: `<type>: <concise summary>` (first push uses `init: <summary>`), strictly 30-50 chars max.
