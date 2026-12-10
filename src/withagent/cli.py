"""CLI entry point for WithAgent."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from withagent.context_tree import DEFAULT_MAX_L1_CHARS, ContextTree
from withagent.protocol import DualAgentProtocol, ProtocolError
from withagent.scaffold import init_workspace, install_skill


def _emit(data: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if isinstance(data, str):
        print(data, end="" if data.endswith("\n") else "\n")
    elif isinstance(data, dict) and "rendered" in data:
        print(data["rendered"], end="" if str(data["rendered"]).endswith("\n") else "\n")
    elif isinstance(data, dict) and "content" in data:
        print(data["content"], end="" if str(data["content"]).endswith("\n") else "\n")
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="withagent",
        description="WithAgent CLI: agent-to-agent client, progressive disclosure, and cross-harness shared memory.",
    )
    parser.add_argument("--root", default=".", help="Repository root directory (default: current directory)")
    parser.add_argument("--harness", default="", help="Harness identifier (e.g. claude-code, codex, antigravity)")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output structured JSON")

    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Initialize .withagent/, .context/, and cross-harness thin pointers")
    p_init.add_argument("--no-pointers", action="store_true", help="Skip AGENTS.md / CLAUDE.md / Cursor pointers")
    p_init.add_argument(
        "--skill-target",
        default="dot-skills",
        choices=["dot-skills", "skills", "claude", "codex", "antigravity", "agents", "none"],
        help="Where to install the bundled withagent SKILL.md (default: dot-skills)",
    )

    # skill
    p_skill = sub.add_parser("skill", help="Manage WithAgent SKILL.md installation")
    skill_sub = p_skill.add_subparsers(dest="skill_cmd", required=True)
    p_skill_inst = skill_sub.add_parser("install", help="Install withagent skill into target harness folder")
    p_skill_inst.add_argument(
        "--target",
        default="dot-skills",
        choices=["dot-skills", "skills", "claude", "codex", "antigravity", "agents"],
    )

    # sync
    sub.add_parser("sync", help="Rebuild local SQLite WAL index deterministically from events.jsonl")

    # ctx (Progressive Disclosure)
    p_ctx = sub.add_parser("ctx", help="Three-tier Progressive Disclosure Context Tree commands")
    ctx_sub = p_ctx.add_subparsers(dest="ctx_cmd", required=True)
    ctx_sub.add_parser("index", help="Load L0 thin root index + Skill frontmatter catalog")
    p_ctx_res = ctx_sub.add_parser("resolve", help="Load L1 ancestor CONTEXT.md + matched SKILL.md")
    p_ctx_res.add_argument("--paths", nargs="*", default=[], help="Target source paths")
    p_ctx_res.add_argument("--skills", nargs="*", default=[], help="Skill names to expand")
    p_ctx_res.add_argument("--max-chars", type=int, default=DEFAULT_MAX_L1_CHARS, help="Hard character budget")
    p_ctx_read = ctx_sub.add_parser("read", help="Load L2 reference inside .context/ or skills directories")
    p_ctx_read.add_argument("ref", help="Repo-relative path inside .context/ or skills/")
    p_ctx_read.add_argument("--max-chars", type=int, default=DEFAULT_MAX_L1_CHARS)
    ctx_sub.add_parser("verify", help="Verify .context/**/*.md path references exist on disk")

    # feature (Default-FAIL contracts)
    p_feat = sub.add_parser("feature", help="Manage Default-FAIL long-horizon feature contracts")
    feat_sub = p_feat.add_subparsers(dest="feat_cmd", required=True)
    p_fadd = feat_sub.add_parser("add", help="Register a feature (starts as failing)")
    p_fadd.add_argument("--id", required=True, help="Feature ID (e.g. F1)")
    p_fadd.add_argument("--title", required=True, help="Short feature title")
    p_fadd.add_argument("--desc", default="", help="Acceptance details")
    p_fadd.add_argument("--path", dest="paths", action="append", default=[], help="Target path (repeatable)")
    p_fadd.add_argument("--skill", dest="skills", action="append", default=[], help="Skill name (repeatable)")
    p_fadd.add_argument("--verify", dest="verifies", action="append", required=True, help="Verification command (repeatable)")
    p_fadd.add_argument("--max-rounds", type=int, default=3, help="Circuit breaker threshold (default: 3)")
    feat_sub.add_parser("list", help="List all features and statuses")
    feat_sub.add_parser("next", help="Get the next failing feature to work on")
    p_freset = feat_sub.add_parser("reset", help="Reset a blocked/passing feature back to failing")
    p_freset.add_argument("feature_id")

    # gate (Deterministic verification)
    p_gate = sub.add_parser("gate", help="Run deterministic verification gates & produce SHA-256 evidence")
    gate_sub = p_gate.add_subparsers(dest="gate_cmd", required=True)
    p_grun = gate_sub.add_parser("run", help="Run all verify commands for a feature")
    p_grun.add_argument("feature_id")
    p_grun.add_argument("--timeout", type=int, default=300)

    # msg (Agent-to-agent communication client)
    p_msg = sub.add_parser("msg", help="Structured agent-to-agent communication bus")
    msg_sub = p_msg.add_subparsers(dest="msg_cmd", required=True)
    p_msend = msg_sub.add_parser("send", help="Send a structured envelope to another role")
    p_msend.add_argument("--from", dest="sender", required=True, help="Sender role (builder/evaluator/orchestrator)")
    p_msend.add_argument("--to", dest="recipient", required=True, help="Recipient role")
    p_msend.add_argument("--kind", required=True, help="Envelope kind (review_request/note/handoff/etc.)")
    p_msend.add_argument("--body", required=True, help="Message body")
    p_msend.add_argument("--feature", default="", help="Related feature ID")
    p_msend.add_argument("--evidence", default="", help="Deterministic gate evidence digest")
    p_minbox = msg_sub.add_parser("inbox", help="Read messages addressed to a specific agent role")
    p_minbox.add_argument("--agent", required=True, help="Agent role name")
    p_minbox.add_argument("--all", dest="include_acked", action="store_true", help="Include acknowledged messages")
    p_minbox.add_argument("--ack", action="store_true", help="Mark returned messages as acknowledged")
    p_minbox.add_argument("--limit", type=int, default=20)
    p_mthread = msg_sub.add_parser("thread", help="Read structured message thread for a feature")
    p_mthread.add_argument("feature_id")

    # eval (Independent read-only Evaluator verdict)
    p_eval = sub.add_parser("eval", help="Submit independent Evaluator verdict (PASS/FAIL + circuit breaker)")
    eval_sub = p_eval.add_subparsers(dest="eval_cmd", required=True)
    p_esub = eval_sub.add_parser("submit", help="Submit PASS or FAIL verdict")
    p_esub.add_argument("feature_id")
    p_esub.add_argument("--verdict", required=True, choices=["PASS", "FAIL", "pass", "fail"])
    p_esub.add_argument("--summary", required=True, help="Concise verdict summary")
    p_esub.add_argument("--evidence", default="", help="Passing gate evidence digest (required for PASS)")
    p_esub.add_argument("--blocker", dest="blockers", action="append", default=[], help="Evidence-anchored blocker (required for FAIL)")
    p_esub.add_argument("--reviewer", default="evaluator", help="Reviewer role (cannot be builder)")

    # mem (High-frequency shared memory + FTS5 search + verified promotion)
    p_mem = sub.add_parser("mem", help="High-frequency SQLite WAL+FTS5 shared memory & Context Tree promotion")
    mem_sub = p_mem.add_subparsers(dest="mem_cmd", required=True)
    p_mput = mem_sub.add_parser("put", help="Store or update a scoped memory entry")
    p_mput.add_argument("--scope", default="repo", help="Scope path (e.g. repo, src/auth)")
    p_mput.add_argument("--key", required=True, help="Short memory key")
    p_mput.add_argument("--value", required=True, help="Concise fact or gotcha")
    p_mput.add_argument("--source", default="builder", help="Origin role")
    p_mput.add_argument("--ref", dest="refs", action="append", default=[], help="Referenced repo file path")
    p_mput.add_argument("--tag", dest="tags", action="append", default=[], help="Tag (repeatable)")
    p_mput.add_argument("--confidence", type=float, default=0.8)
    p_msearch = mem_sub.add_parser("search", help="BM25 full-text search over shared memory")
    p_msearch.add_argument("query", nargs="?", default="", help="Search query")
    p_msearch.add_argument("--scope", default=None)
    p_msearch.add_argument("--limit", type=int, default=8)
    p_mpromote = mem_sub.add_parser("promote", help="Verify refs & promote a memory entry into .context/")
    p_mpromote.add_argument("mem_id")
    p_mpromote.add_argument("--target", required=True, help="Target doc inside .context/ (e.g. .context/tree/src/CONTEXT.md)")

    # lease (Cross-harness concurrency lease)
    p_lease = sub.add_parser("lease", help="Acquire or release cross-harness resource leases")
    lease_sub = p_lease.add_subparsers(dest="lease_cmd", required=True)
    p_lacq = lease_sub.add_parser("acquire")
    p_lacq.add_argument("resource")
    p_lacq.add_argument("--owner", required=True)
    p_lacq.add_argument("--ttl", type=int, default=900)
    p_lrel = lease_sub.add_parser("release")
    p_lrel.add_argument("resource")
    p_lrel.add_argument("--owner", required=True)

    # handoff
    p_ho = sub.add_parser("handoff", help="Build or display compact cross-harness handoff snapshot")
    ho_sub = p_ho.add_subparsers(dest="ho_cmd", required=True)
    ho_sub.add_parser("build", help="Regenerate .withagent/handoff.md from WAL state")
    ho_sub.add_parser("show", help="Print .withagent/handoff.md")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    proto = DualAgentProtocol(root, harness=args.harness)
    ctx = ContextTree(root)

    try:
        if args.command == "init":
            target = None if args.skill_target == "none" else args.skill_target
            _emit(init_workspace(root, with_pointers=not args.no_pointers, skill_target=target), args.as_json)
        elif args.command == "skill":
            if args.skill_cmd == "install":
                _emit(install_skill(root, target=args.target), args.as_json)
        elif args.command == "sync":
            _emit(proto.store.sync(), args.as_json)
        elif args.command == "ctx":
            if args.ctx_cmd == "index":
                _emit(ctx.load_l0_index(), args.as_json)
            elif args.ctx_cmd == "resolve":
                _emit(ctx.resolve_l1(args.paths, args.skills, max_chars=args.max_chars), args.as_json)
            elif args.ctx_cmd == "read":
                _emit(ctx.read_l2(args.ref, max_chars=args.max_chars), args.as_json)
            elif args.ctx_cmd == "verify":
                res = ctx.verify_no_drift()
                _emit(res, args.as_json)
                return 0 if res["ok"] else 2
        elif args.command == "feature":
            if args.feat_cmd == "add":
                _emit(
                    proto.add_feature(
                        feature_id=args.id,
                        title=args.title,
                        description=args.desc,
                        target_paths=args.paths,
                        skills=args.skills,
                        verify_commands=args.verifies,
                        max_rounds=args.max_rounds,
                    ),
                    args.as_json,
                )
            elif args.feat_cmd == "list":
                _emit(proto.store.list_features(), args.as_json)
            elif args.feat_cmd == "next":
                _emit(proto.store.next_feature(), args.as_json)
            elif args.feat_cmd == "reset":
                _emit(proto.reset_feature(args.feature_id), args.as_json)
        elif args.command == "gate":
            if args.gate_cmd == "run":
                res = proto.run_gate(args.feature_id, timeout_sec=args.timeout)
                _emit(res, args.as_json)
                return 0 if res["passed"] else 1
        elif args.command == "msg":
            if args.msg_cmd == "send":
                _emit(
                    proto.send_message(
                        sender=args.sender,
                        recipient=args.recipient,
                        kind=args.kind,
                        body=args.body,
                        feature_id=args.feature,
                        evidence_digest=args.evidence,
                    ),
                    args.as_json,
                )
            elif args.msg_cmd == "inbox":
                _emit(
                    proto.read_inbox(
                        agent=args.agent,
                        unread_only=not args.include_acked,
                        ack=args.ack,
                        limit=args.limit,
                    ),
                    args.as_json,
                )
            elif args.msg_cmd == "thread":
                _emit(proto.store.get_thread(args.feature_id), args.as_json)
        elif args.command == "eval":
            if args.eval_cmd == "submit":
                _emit(
                    proto.submit_evaluation(
                        feature_id=args.feature_id,
                        verdict=args.verdict,
                        summary=args.summary,
                        evidence_digest=args.evidence,
                        blockers=args.blockers,
                        reviewer=args.reviewer,
                    ),
                    args.as_json,
                )
        elif args.command == "mem":
            if args.mem_cmd == "put":
                _emit(
                    proto.put_memory(
                        scope=args.scope,
                        key=args.key,
                        value=args.value,
                        source=args.source,
                        refs=args.refs,
                        tags=args.tags,
                        confidence=args.confidence,
                    ),
                    args.as_json,
                )
            elif args.mem_cmd == "search":
                _emit(proto.store.search_memories(args.query, scope=args.scope, limit=args.limit), args.as_json)
            elif args.mem_cmd == "promote":
                _emit(proto.promote_memory(args.mem_id, args.target), args.as_json)
        elif args.command == "lease":
            if args.lease_cmd == "acquire":
                _emit(proto.acquire_lease(args.resource, args.owner, ttl_sec=args.ttl), args.as_json)
            elif args.lease_cmd == "release":
                _emit(proto.release_lease(args.resource, args.owner), args.as_json)
        elif args.command == "handoff":
            if args.ho_cmd == "build":
                _emit(proto.build_handoff(), args.as_json)
            elif args.ho_cmd == "show":
                if not proto.store.handoff_path.exists():
                    proto.build_handoff()
                _emit(proto.store.handoff_path.read_text(encoding="utf-8"), args.as_json)
        return 0
    except (ProtocolError, ValueError, PermissionError, FileNotFoundError) as exc:
        err = {"error": str(exc)}
        if args.as_json:
            print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
