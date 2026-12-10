"""Three-tier Progressive Disclosure Context Tree engine for WithAgent.

- L0 (Index): Thin `.context/ROOT.md` + Skill YAML frontmatter catalog (<500 tokens).
- L1 (Scoped): Ancestor-chain `.context/tree/<path>/CONTEXT.md` + matched `SKILL.md`
  bodies, guarded by a hard character budget to prevent context rot.
- L2 (Reference): Explicit file read jailed to `.context/`, `.skills/`, or `skills/`.
- Drift Check: Verifies backtick-quoted repo paths in `.context/**/*.md` exist on disk.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import re

DEFAULT_MAX_L1_CHARS = 12_000


@dataclass(frozen=True)
class SkillHeader:
    name: str
    description: str
    path: str


class ContextTree:
    """Progressive disclosure context resolver & drift verifier."""

    def __init__(self, repo_root: Path) -> None:
        self.root = repo_root.resolve()
        self.ctx_dir = self.root / ".context"
        self.skill_roots = [
            self.root / ".skills",
            self.root / "skills",
            self.root / ".agent" / "skills",
            self.root / ".claude" / "skills",
        ]

    def load_l0_index(self) -> dict[str, object]:
        root_file = self.ctx_dir / "ROOT.md"
        root_text = root_file.read_text(encoding="utf-8").strip() if root_file.is_file() else ""
        skills = self.scan_skill_headers()
        tree_nodes = sorted(
            str(p.relative_to(self.root))
            for p in (self.ctx_dir / "tree").rglob("CONTEXT.md")
        ) if (self.ctx_dir / "tree").exists() else []

        catalog_lines = [f"- `{s.name}`: {s.description} ({s.path})" for s in skills]
        nodes_lines = [f"- `{n}`" for n in tree_nodes]
        rendered = root_text
        if nodes_lines:
            rendered += "\n\n## Context Tree Nodes (L1 On-Demand)\n" + "\n".join(nodes_lines)
        if catalog_lines:
            rendered += "\n\n## Available Skills (L0 Metadata Only)\n" + "\n".join(catalog_lines)

        return {
            "level": "L0",
            "root_file": str(root_file.relative_to(self.root)) if root_file.is_file() else None,
            "tree_nodes": tree_nodes,
            "skills": [asdict(s) for s in skills],
            "rendered": rendered.strip() + "\n",
        }

    def resolve_l1(
        self,
        target_paths: list[str] | None = None,
        skill_names: list[str] | None = None,
        max_chars: int = DEFAULT_MAX_L1_CHARS,
    ) -> dict[str, object]:
        seen: set[Path] = set()
        loaded_files: list[str] = []
        chunks: list[str] = []

        for raw in target_paths or []:
            rel = Path(raw.strip("/"))
            # Walk shallow -> deep along mirrored `.context/tree/<dir>/CONTEXT.md`
            candidates: list[Path] = []
            ancestors = [p for p in reversed(list(rel.parents)) if str(p) != "."]
            if str(rel) not in ("", "."):
                ancestors.append(rel)
            for anc in ancestors:
                candidates.append(self.ctx_dir / "tree" / anc / "CONTEXT.md")
            for cand in candidates:
                if cand.is_file() and cand not in seen:
                    seen.add(cand)
                    rel_str = str(cand.relative_to(self.root))
                    loaded_files.append(rel_str)
                    chunks.append(f"### Context Node: `{rel_str}`\n\n{cand.read_text(encoding='utf-8').strip()}")

        skill_map = {s.name: self.root / s.path for s in self.scan_skill_headers()}
        missing_skills: list[str] = []
        for name in skill_names or []:
            skill_path = skill_map.get(name)
            if not skill_path or not skill_path.is_file():
                missing_skills.append(name)
                continue
            if skill_path not in seen:
                seen.add(skill_path)
                rel_str = str(skill_path.relative_to(self.root))
                loaded_files.append(rel_str)
                chunks.append(f"### Skill: `{name}` (`{rel_str}`)\n\n{skill_path.read_text(encoding='utf-8').strip()}")

        rendered = "\n\n---\n\n".join(chunks)
        if len(rendered) > max_chars:
            raise ValueError(
                f"L1 context size ({len(rendered)} chars) exceeds budget ({max_chars} chars). "
                "Narrow target_paths or split bloated CONTEXT.md nodes."
            )

        return {
            "level": "L1",
            "loaded_files": loaded_files,
            "missing_skills": missing_skills,
            "char_count": len(rendered),
            "budget": max_chars,
            "rendered": rendered,
        }

    def read_l2(self, relative_ref: str, max_chars: int = DEFAULT_MAX_L1_CHARS) -> dict[str, object]:
        target = (self.root / relative_ref).resolve()
        allowed_bases = [self.ctx_dir.resolve(), *(d.resolve() for d in self.skill_roots)]
        if not any(self._is_relative_to(target, base) for base in allowed_bases):
            raise PermissionError(
                f"L2 reference `{relative_ref}` is outside allowed context/skill directories."
            )
        if not target.is_file():
            raise FileNotFoundError(f"L2 reference not found: {relative_ref}")
        content = target.read_text(encoding="utf-8")
        if len(content) > max_chars:
            content = content[:max_chars] + f"\n\n[TRUNCATED at {max_chars} chars]"
        return {
            "level": "L2",
            "path": str(target.relative_to(self.root)),
            "char_count": len(content),
            "content": content,
        }

    def verify_no_drift(self) -> dict[str, object]:
        """Verify backtick-quoted repo-relative file paths inside `.context/**/*.md` exist."""
        issues: list[dict[str, str]] = []
        checked = 0
        # Match backticked relative paths like `src/app/main.py` or `docs/arch.md`
        path_pat = re.compile(r"`([a-zA-Z0-9_.-]+/[a-zA-Z0-9_./-]+\.[a-zA-Z0-9]+)`")
        if self.ctx_dir.exists():
            for md in sorted(self.ctx_dir.rglob("*.md")):
                text = md.read_text(encoding="utf-8")
                for ref in path_pat.findall(text):
                    if ref.startswith(("http", ".context/", ".withagent/", ".skills/")):
                        continue
                    checked += 1
                    if not (self.root / ref).exists():
                        issues.append({
                            "doc": str(md.relative_to(self.root)),
                            "missing_ref": ref,
                        })
        return {"ok": len(issues) == 0, "refs_checked": checked, "issues": issues}

    def scan_skill_headers(self) -> list[SkillHeader]:
        headers: dict[str, SkillHeader] = {}
        for base in self.skill_roots:
            if not base.exists():
                continue
            for skill_md in sorted(base.glob("*/SKILL.md")):
                text = skill_md.read_text(encoding="utf-8")
                match = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
                if not match:
                    continue
                fm = match.group(1)
                name_m = re.search(r"^name:\s*(.+)$", fm, re.M)
                desc_m = re.search(r"^description:\s*(.+)$", fm, re.M)
                if not (name_m and desc_m):
                    continue
                name = name_m.group(1).strip().strip("\"'")
                desc = desc_m.group(1).strip().strip("\"'")
                if name not in headers:
                    headers[name] = SkillHeader(
                        name=name,
                        description=desc,
                        path=str(skill_md.relative_to(self.root)),
                    )
        return list(headers.values())

    @staticmethod
    def _is_relative_to(path: Path, base: Path) -> bool:
        try:
            path.relative_to(base)
            return True
        except ValueError:
            return False
