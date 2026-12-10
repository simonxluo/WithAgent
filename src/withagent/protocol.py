"""Dual-agent long-horizon protocol engine for WithAgent.

Enforces:
- Default-FAIL feature contracts (status flips to `passing` ONLY with verified
  deterministic evidence SHA-256 + independent Evaluator PASS verdict).
- Immutable deterministic gate evidence under `.withagent/evidence/`.
- Evidence-anchored rejections & automatic 3-round circuit breaker to human.
- Structured Builder <-> Evaluator message bus with role isolation.
- Compact `.withagent/handoff.md` projection for cross-window & cross-harness continuity.
- Verified memory promotion from hot WAL/FTS5 store into Git-tracked `.context/`.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from withagent.storage import HybridStore


class ProtocolError(RuntimeError):
    """Raised when a hard protocol invariant is violated."""


class DualAgentProtocol:
    """Kernel enforcing WithAgent's dual-agent collaboration invariants."""

    def __init__(self, repo_root: Path, harness: str = "") -> None:
        self.root = repo_root.resolve()
        self.harness = harness or os.environ.get("WITHAGENT_HARNESS", "cli")
        self.store = HybridStore(self.root)

    # --- Features (Default-FAIL) ---

    def add_feature(
        self,
        feature_id: str,
        title: str,
        description: str = "",
        target_paths: list[str] | None = None,
        skills: list[str] | None = None,
        verify_commands: list[str] | None = None,
        max_rounds: int = 3,
    ) -> dict[str, Any]:
        if not verify_commands:
            raise ProtocolError("Default-FAIL contract requires at least one --verify command.")
        self.store.append_and_apply(
            "feature_add",
            {
                "id": feature_id,
                "title": title,
                "description": description,
                "target_paths": target_paths or [],
                "skills": skills or [],
                "verify_commands": verify_commands,
                "max_rounds": max_rounds,
            },
            harness=self.harness,
        )
        self.build_handoff()
        feat = self.store.get_feature(feature_id)
        assert feat is not None
        return feat

    def reset_feature(self, feature_id: str) -> dict[str, Any]:
        if not self.store.get_feature(feature_id):
            raise ProtocolError(f"Unknown feature: {feature_id}")
        self.store.append_and_apply("feature_reset", {"feature_id": feature_id}, harness=self.harness)
        self.build_handoff()
        feat = self.store.get_feature(feature_id)
        assert feat is not None
        return feat

    # --- Deterministic Verification Gate ---

    def run_gate(self, feature_id: str, timeout_sec: int = 300) -> dict[str, Any]:
        feat = self.store.get_feature(feature_id)
        if not feat:
            raise ProtocolError(f"Unknown feature: {feature_id}")

        self.store.ensure_initialized()
        results: list[dict[str, Any]] = []
        all_passed = True

        for cmd in feat["verify_commands"]:
            t0 = time.time()
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            ok = proc.returncode == 0
            all_passed = all_passed and ok
            results.append(
                {
                    "cmd": cmd,
                    "returncode": proc.returncode,
                    "duration_sec": round(time.time() - t0, 3),
                    "stdout_tail": proc.stdout[-4000:],
                    "stderr_tail": proc.stderr[-4000:],
                }
            )

        payload = {
            "feature_id": feature_id,
            "ts": time.time(),
            "harness": self.harness,
            "passed": all_passed,
            "results": results,
        }
        canonical = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        evidence_path = self.store.evidence_dir / f"{feature_id}-{digest}.json"
        tmp = evidence_path.with_suffix(".tmp")
        tmp.write_text(canonical + "\n", encoding="utf-8")
        os.replace(tmp, evidence_path)

        self.store.append_and_apply(
            "gate_run",
            {
                "feature_id": feature_id,
                "digest": digest,
                "passed": all_passed,
                "evidence_path": str(evidence_path.relative_to(self.root)),
            },
            harness=self.harness,
        )
        return {
            "feature_id": feature_id,
            "passed": all_passed,
            "digest": digest,
            "evidence_path": str(evidence_path.relative_to(self.root)),
            "results": results,
        }

    def verify_evidence_digest(self, feature_id: str, digest: str) -> dict[str, Any]:
        evidence_path = self.store.evidence_dir / f"{feature_id}-{digest}.json"
        if not evidence_path.is_file():
            raise ProtocolError(
                f"Evidence file missing for feature `{feature_id}` digest `{digest}`. Run `withagent gate run {feature_id}` first."
            )
        raw = evidence_path.read_text(encoding="utf-8")
        # Verify tamper-resistance against canonical content (stripped trailing newline)
        actual_digest = hashlib.sha256(raw.rstrip("\n").encode("utf-8")).hexdigest()[:16]
        if actual_digest != digest:
            raise ProtocolError(
                f"Evidence integrity mismatch for `{evidence_path.name}`: expected {digest}, got {actual_digest}."
            )
        payload = json.loads(raw)
        if payload.get("feature_id") != feature_id:
            raise ProtocolError("Evidence feature_id does not match target feature.")
        return payload

    # --- Agent-to-Agent Communication Client ---

    def send_message(
        self,
        *,
        sender: str,
        recipient: str,
        kind: str,
        body: str,
        feature_id: str = "",
        evidence_digest: str = "",
    ) -> dict[str, Any]:
        if sender == recipient:
            raise ProtocolError("Sender and recipient must be distinct roles.")
        if kind == "review_request":
            if not feature_id or not evidence_digest:
                raise ProtocolError("`review_request` requires both --feature and a passing --evidence digest.")
            ev = self.verify_evidence_digest(feature_id, evidence_digest)
            if not ev.get("passed"):
                raise ProtocolError(
                    f"Gate evidence `{evidence_digest}` FAILED. Fix deterministic checks before requesting Evaluator review."
                )

        msg_id = uuid.uuid4().hex[:10]
        self.store.append_and_apply(
            "msg_send",
            {
                "msg_id": msg_id,
                "feature_id": feature_id,
                "sender": sender,
                "recipient": recipient,
                "kind": kind,
                "body": body,
                "evidence_digest": evidence_digest,
            },
            harness=self.harness,
        )
        return {
            "msg_id": msg_id,
            "feature_id": feature_id,
            "sender": sender,
            "recipient": recipient,
            "kind": kind,
            "evidence_digest": evidence_digest,
        }

    def read_inbox(self, agent: str, unread_only: bool = True, ack: bool = False, limit: int = 20) -> list[dict[str, Any]]:
        msgs = self.store.get_inbox(agent, unread_only=unread_only, limit=limit)
        if ack and msgs:
            self.store.append_and_apply(
                "msg_ack",
                {"msg_ids": [m["msg_id"] for m in msgs]},
                harness=self.harness,
            )
        return msgs

    # --- Independent Evaluator Verdict + Circuit Breaker ---

    def submit_evaluation(
        self,
        *,
        feature_id: str,
        verdict: str,
        summary: str,
        evidence_digest: str = "",
        blockers: list[str] | None = None,
        reviewer: str = "evaluator",
    ) -> dict[str, Any]:
        verdict_norm = verdict.upper()
        if verdict_norm not in ("PASS", "FAIL"):
            raise ProtocolError("Verdict must be PASS or FAIL.")
        feat = self.store.get_feature(feature_id)
        if not feat:
            raise ProtocolError(f"Unknown feature: {feature_id}")
        if reviewer == "builder":
            raise ProtocolError("Role separation violated: Builder cannot submit its own evaluation verdict.")

        if verdict_norm == "PASS":
            if not evidence_digest:
                raise ProtocolError("PASS verdict requires --evidence <digest> from a passing deterministic gate.")
            ev = self.verify_evidence_digest(feature_id, evidence_digest)
            if not ev.get("passed"):
                raise ProtocolError(f"Cannot PASS feature `{feature_id}`: gate evidence `{evidence_digest}` failed.")
            self.store.append_and_apply(
                "feature_pass",
                {"feature_id": feature_id, "evidence_digest": evidence_digest, "summary": summary},
                harness=self.harness,
            )
            self.send_message(
                sender=reviewer,
                recipient="orchestrator",
                kind="eval_pass",
                feature_id=feature_id,
                evidence_digest=evidence_digest,
                body=summary,
            )
        else:
            clean_blockers = [b.strip() for b in (blockers or []) if b.strip()]
            if not clean_blockers:
                raise ProtocolError(
                    "FAIL verdict requires at least one evidence-anchored --blocker (e.g. `path/file.py:42 | reason`)."
                )
            self.store.append_and_apply(
                "feature_reject",
                {"feature_id": feature_id, "summary": summary, "blockers": clean_blockers},
                harness=self.harness,
            )
            updated = self.store.get_feature(feature_id)
            assert updated is not None
            blocker_text = "\n".join(f"- {b}" for b in clean_blockers)
            body = f"{summary}\n\nBlockers:\n{blocker_text}"
            if updated["status"] == "blocked":
                self.send_message(
                    sender=reviewer,
                    recipient="human",
                    kind="circuit_breaker",
                    feature_id=feature_id,
                    evidence_digest=evidence_digest,
                    body=f"Circuit breaker tripped after {updated['reject_count']} rejections.\n{body}",
                )
            else:
                self.send_message(
                    sender=reviewer,
                    recipient="builder",
                    kind="eval_fail",
                    feature_id=feature_id,
                    evidence_digest=evidence_digest,
                    body=body,
                )

        self.build_handoff()
        final_feat = self.store.get_feature(feature_id)
        assert final_feat is not None
        return final_feat

    # --- Shared High-Frequency Memory + Verified Promotion ---

    def put_memory(
        self,
        *,
        scope: str,
        key: str,
        value: str,
        source: str = "builder",
        refs: list[str] | None = None,
        tags: list[str] | None = None,
        confidence: float = 0.8,
    ) -> dict[str, Any]:
        mem_id = hashlib.sha256(f"{scope}:{key}".encode("utf-8")).hexdigest()[:12]
        self.store.append_and_apply(
            "mem_put",
            {
                "id": mem_id,
                "scope": scope.strip("/") or "repo",
                "key": key,
                "value": value,
                "source": source,
                "refs": refs or [],
                "tags": tags or [],
                "confidence": confidence,
            },
            harness=self.harness,
        )
        mem = self.store.get_memory(mem_id)
        assert mem is not None
        return mem

    def promote_memory(self, mem_id: str, target_doc: str) -> dict[str, Any]:
        mem = self.store.get_memory(mem_id)
        if not mem:
            raise ProtocolError(f"Memory not found: {mem_id}")
        # Verify all referenced source files exist before promoting to Git-tracked Context Tree
        missing_refs = [r for r in mem["refs"] if not (self.root / r).exists()]
        if missing_refs:
            raise ProtocolError(f"Cannot promote stale memory `{mem_id}`; missing refs: {missing_refs}")

        target = (self.root / target_doc).resolve()
        ctx_root = (self.root / ".context").resolve()
        try:
            target.relative_to(ctx_root)
        except ValueError as exc:
            raise ProtocolError("Memory promotion target must reside inside `.context/`.") from exc

        target.parent.mkdir(parents=True, exist_ok=True)
        refs_str = ", ".join(f"`{r}`" for r in mem["refs"]) if mem["refs"] else "none"
        entry = (
            f"\n- **{mem['mem_key']}** (`mem:{mem['id']}`): {mem['value']} "
            f"(refs: {refs_str})\n"
        )
        existing = target.read_text(encoding="utf-8") if target.exists() else f"# Context: {mem['scope']}\n"
        if f"(`mem:{mem['id']}`)" not in existing:
            tmp = target.with_suffix(".tmp")
            tmp.write_text(existing.rstrip() + "\n" + entry, encoding="utf-8")
            os.replace(tmp, target)

        rel_target = str(target.relative_to(self.root))
        self.store.append_and_apply("mem_promote", {"id": mem_id, "target": rel_target}, harness=self.harness)
        return {"promoted_id": mem_id, "target": rel_target}

    # --- Leases (Cross-Harness / Parallel Safety) ---

    def acquire_lease(self, resource: str, owner: str, ttl_sec: int = 900) -> dict[str, Any]:
        active = self.store.get_active_lease(resource)
        if active and active["owner"] != owner:
            raise ProtocolError(
                f"Resource `{resource}` is currently leased by `{active['owner']}` ({active['harness']})."
            )
        expires_at = time.time() + ttl_sec
        self.store.append_and_apply(
            "lease_acquire",
            {"resource": resource, "owner": owner, "expires_at": expires_at},
            harness=self.harness,
        )
        return {"resource": resource, "owner": owner, "harness": self.harness, "expires_at": expires_at}

    def release_lease(self, resource: str, owner: str) -> dict[str, Any]:
        self.store.append_and_apply(
            "lease_release",
            {"resource": resource, "owner": owner},
            harness=self.harness,
        )
        return {"released": resource, "owner": owner}

    # --- Cross-Harness Handoff Projection ---

    def build_handoff(self) -> str:
        """Project compact `.withagent/handoff.md` (<800 tokens) from WAL state."""
        features = self.store.list_features()
        passing = [f for f in features if f["status"] == "passing"]
        failing = [f for f in features if f["status"] == "failing"]
        blocked = [f for f in features if f["status"] == "blocked"]
        next_feat = failing[0] if failing else None

        recent_mems = self.store.search_memories("", limit=5)
        human_alerts = self.store.get_inbox("human", unread_only=True, limit=5)

        lines = [
            "# WithAgent Handoff Snapshot",
            "",
            f"- Last Harness: `{self.harness}`",
            f"- Progress: **{len(passing)}/{len(features)} passing**, {len(failing)} remaining, {len(blocked)} blocked",
            "",
        ]
        if next_feat:
            lines.extend(
                [
                    "## Next Target Feature",
                    f"- ID: `{next_feat['id']}` — {next_feat['title']}",
                    f"- Target paths: {', '.join(f'`{p}`' for p in next_feat['target_paths']) or '(none)'}",
                    f"- Skills: {', '.join(f'`{s}`' for s in next_feat['skills']) or '(none)'}",
                    f"- Rejections so far: {next_feat['reject_count']}/{next_feat['max_rounds']}",
                    "",
                ]
            )
        if blocked:
            lines.append("## Blocked (Human Attention Required)")
            for b in blocked:
                lines.append(f"- `{b['id']}` ({b['title']}): hit circuit breaker ({b['reject_count']}/{b['max_rounds']})")
            lines.append("")
        if human_alerts:
            lines.append("## Unread Escalations")
            for a in human_alerts:
                snippet = a["body"].splitlines()[0][:140]
                lines.append(f"- [{a['feature_id']}] {snippet}")
            lines.append("")
        if recent_mems:
            lines.append("## Recent Shared Memories (Use `withagent mem search` for more)")
            for m in recent_mems:
                lines.append(f"- `{m['scope']}` / **{m['mem_key']}**: {m['value'][:140]}")
            lines.append("")
        lines.extend(
            [
                "## Resume Across Any Harness",
                "1. `withagent sync` (rebuild local SQLite WAL from `events.jsonl`)",
                "2. `withagent ctx index` (load L0 index)",
                "3. `withagent feature next` -> `withagent ctx resolve --paths ...` (L1 progressive disclosure)",
            ]
        )

        text = "\n".join(lines).strip() + "\n"
        self.store.ensure_initialized()
        tmp = self.store.handoff_path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.store.handoff_path)
        return text
