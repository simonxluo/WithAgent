"""Workspace scaffolding & cross-harness Skill installation for WithAgent."""

from __future__ import annotations

import shutil
from pathlib import Path

from withagent.protocol import DualAgentProtocol

THIN_POINTER_MD = """# Agent Entry Point (WithAgent Thin Pointer)

Do NOT treat this file as an encyclopedia. Follow **Progressive Disclosure**:

1. Run `withagent sync` if switching harnesses or after `git pull`.
2. Read L0 index: `withagent ctx index` (or `.context/ROOT.md`).
3. Read handoff state: `.withagent/handoff.md` and `.withagent/intent.md`.
4. Load L1 scoped context on demand: `withagent ctx resolve --paths <target_paths>`.
5. Follow the `withagent` skill (`skills/withagent/SKILL.md` or `.skills/withagent/SKILL.md`) for single-session dual-agent (Builder + Read-Only Evaluator) execution.
"""

CURSOR_RULE_MDC = """---
description: WithAgent progressive disclosure & dual-agent entry point
alwaysApply: true
---

Read `.context/ROOT.md`, `.withagent/intent.md`, and `.withagent/handoff.md` first.
Use the `withagent` CLI for scoped context resolution (`withagent ctx resolve`), shared memory (`withagent mem`), deterministic verification (`withagent gate run`), and role-separated evaluation (`withagent eval submit`).
"""

DEFAULT_ROOT_CONTEXT_MD = """# Repository Context Root (L0 Index)

Keep this file thin (<150 lines). Put subsystem details in `.context/tree/<dir>/CONTEXT.md`.

## Non-Negotiable Red Lines
1. Never alter `.withagent/intent.md` or feature verification commands without explicit human approval.
2. Never claim a feature is done without passing `withagent gate run <id>` and an independent read-only Evaluator `PASS`.
3. Keep branches named `<type>/<topic>` (e.g. `feature/***`, `fix/***`) and commits formatted as `<type>: <concise summary>` (under 30-50 chars; first repo push uses `init: ***`).
4. Load subsystem docs and skills on demand via `withagent ctx resolve` instead of dumping the full repo into context.
5. Prefer deterministic checks (lint/type/test/simulation) over lengthy prompt instructions.

## Routing Map
- Intent & invariants: `.withagent/intent.md`
- Current handoff snapshot: `.withagent/handoff.md`
- Subsystem context nodes: `.context/tree/<subdir>/CONTEXT.md`
"""

DEFAULT_INTENT_MD = """# Project Intent & Invariants (Human-Owned, Read-Only for Builder)

## Core Goal
- Describe the end-user outcome this long-horizon effort must deliver.

## Invariants (Must Never Break)
- Add hard behavioral, API, security, or performance invariants here.

## Non-Goals (Anti-Overengineering Guardrail)
- Explicitly list out-of-scope features and hypothetical edge cases that neither Builder nor Evaluator should spend time on.
"""

GITIGNORE_MARKER = ".withagent/runtime/"


def locate_bundled_skill_dir() -> Path | None:
    """Locate the canonical `skills/withagent` directory from source checkout or package tree."""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "skills" / "withagent",  # editable / source tree: repo/src/withagent/scaffold.py
        here.parent / "bundled_skills" / "withagent",
    ]
    for cand in candidates:
        if (cand / "SKILL.md").is_file():
            return cand
    return None


def install_skill(repo_root: Path, target: str = "skills") -> dict[str, str]:
    """Copy the WithAgent skill into a harness-specific skills directory."""
    src = locate_bundled_skill_dir()
    if src is None:
        raise FileNotFoundError("Bundled `skills/withagent/SKILL.md` not found.")

    mapping = {
        "skills": repo_root / "skills" / "withagent",
        "dot-skills": repo_root / ".skills" / "withagent",
        "claude": repo_root / ".claude" / "skills" / "withagent",
        "codex": repo_root / ".codex" / "skills" / "withagent",
        "antigravity": repo_root / ".agent" / "skills" / "withagent",
        "agents": repo_root / ".agents" / "skills" / "withagent",
    }
    if target not in mapping:
        raise ValueError(f"Unknown target `{target}`. Choose from: {', '.join(mapping)}")

    dest = mapping[target]
    if dest.resolve() == src.resolve():
        return {"installed_to": str(dest.relative_to(repo_root)), "status": "already_canonical"}
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dest)
    return {"installed_to": str(dest.relative_to(repo_root)), "status": "installed"}


def init_workspace(repo_root: Path, *, with_pointers: bool = True, skill_target: str | None = "dot-skills") -> dict[str, object]:
    """Initialize `.withagent/`, `.context/`, thin cross-harness pointers, and `.gitignore`."""
    root = repo_root.resolve()
    created: list[str] = []

    proto = DualAgentProtocol(root)
    proto.store.ensure_initialized()

    def _write_if_missing(path: Path, content: str) -> None:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            created.append(str(path.relative_to(root)))

    _write_if_missing(root / ".context" / "ROOT.md", DEFAULT_ROOT_CONTEXT_MD)
    (root / ".context" / "tree").mkdir(parents=True, exist_ok=True)
    _write_if_missing(root / ".withagent" / "intent.md", DEFAULT_INTENT_MD)

    if with_pointers:
        _write_if_missing(root / "AGENTS.md", THIN_POINTER_MD)
        _write_if_missing(root / "CLAUDE.md", THIN_POINTER_MD)
        _write_if_missing(root / ".cursor" / "rules" / "00-withagent.mdc", CURSOR_RULE_MDC)

    gitignore = root / ".gitignore"
    existing_gi = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
    if GITIGNORE_MARKER not in existing_gi:
        sep = "\n" if existing_gi and not existing_gi.endswith("\n") else ""
        gitignore.write_text(
            existing_gi + sep + "\n# WithAgent local WAL runtime cache (rebuild via `withagent sync`)\n.withagent/runtime/\n",
            encoding="utf-8",
        )
        created.append(".gitignore (updated)")

    skill_info = None
    if skill_target and locate_bundled_skill_dir() is not None:
        skill_info = install_skill(root, target=skill_target)

    proto.build_handoff()
    return {"root": str(root), "created": created, "skill": skill_info}
