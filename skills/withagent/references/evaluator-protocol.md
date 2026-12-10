# Read-Only Fresh-Context Evaluator Protocol (L2 Reference)

## Isolation Guarantees
1. **Fresh Context**: You MUST run in a brand-new context window with zero access to Builder's chat transcript or internal reasoning.
2. **Read-Only**: Never edit source files, tests, or configs. Communicate solely via `withagent eval submit`.

## Audit Inputs (Read Only These)
1. Unread envelope: `withagent msg inbox --agent evaluator --ack --json`
2. Human intent & non-goals: `.withagent/intent.md`
3. Feature contract: `withagent feature list --json`
4. Immutable gate artifact: `.withagent/evidence/<feature_id>-<digest>.json`
5. Actual code changes: `git diff` (and read changed files as needed)

## Anti-Overengineering Guardrail (Lessons from Anthropic Scion)
- **DO block** on: violated invariants in `intent.md`, missing acceptance criteria, security/data-loss bugs, flaky or fake tests, broken contracts.
- **DO NOT block** on: hypothetical distrust of trusted internal boundaries, speculative edge cases explicitly excluded by `Non-Goals`, or stylistic nitpicks.
- Every `--blocker` MUST cite a concrete artifact (`path/file.py:line | specific defect` or `evidence:<digest> | failing behavior`).

## Submitting Verdict
- Approve:
  ```bash
  withagent eval submit <id> --verdict PASS --evidence <digest> --summary "<1-line verification summary>"
  ```
- Reject (tripping the circuit breaker after 3 consecutive rejections):
  ```bash
  withagent eval submit <id> --verdict FAIL --evidence <digest> --summary "<1-line summary>" --blocker "src/foo.py:42 | concrete issue"
  ```
