"""End-to-end CLI tests simulating a cross-harness dual-agent session."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"


def run_cli(root: Path, *args: str, harness: str = "claude-code") -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_DIR)
    env["WITHAGENT_HARNESS"] = harness
    return subprocess.run(
        [sys.executable, "-m", "withagent", "--root", str(root), "--json", *args],
        capture_output=True,
        text=True,
        env=env,
    )


class TestCliE2E(unittest.TestCase):
    def test_full_dual_agent_and_cross_harness_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")

            # 1. Init repo in Claude Code harness
            p = run_cli(root, "init")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue((root / "AGENTS.md").is_file())
            self.assertTrue((root / "CLAUDE.md").is_file())
            self.assertTrue((root / ".skills" / "withagent" / "SKILL.md").is_file())

            # 2. Register feature
            p = run_cli(
                root,
                "feature",
                "add",
                "--id",
                "F1",
                "--title",
                "Verify calc add",
                "--path",
                "src",
                "--skill",
                "withagent",
                "--verify",
                "python3 -c \"import sys; sys.path.insert(0, 'src'); import calc; assert calc.add(2, 3) == 5\"",
            )
            self.assertEqual(p.returncode, 0, p.stderr)

            # 3. Progressive disclosure L0 & L1
            p_l0 = run_cli(root, "ctx", "index")
            self.assertEqual(p_l0.returncode, 0, p_l0.stderr)
            self.assertIn("withagent", p_l0.stdout)

            p_l1 = run_cli(root, "ctx", "resolve", "--paths", "src/calc.py", "--skills", "withagent")
            self.assertEqual(p_l1.returncode, 0, p_l1.stderr)
            self.assertIn("Single-Session Dual-Agent", p_l1.stdout)

            # 4. Builder records shared memory & runs deterministic gate
            p_mem = run_cli(
                root,
                "mem",
                "put",
                "--scope",
                "src",
                "--key",
                "calc_pure",
                "--value",
                "calc.add is pure integer addition",
                "--ref",
                "src/calc.py",
            )
            self.assertEqual(p_mem.returncode, 0, p_mem.stderr)

            p_gate = run_cli(root, "gate", "run", "F1")
            self.assertEqual(p_gate.returncode, 0, p_gate.stderr)
            digest = json.loads(p_gate.stdout)["digest"]

            # 5. Builder -> Evaluator structured envelope
            p_send = run_cli(
                root,
                "msg",
                "send",
                "--from",
                "builder",
                "--to",
                "evaluator",
                "--feature",
                "F1",
                "--kind",
                "review_request",
                "--evidence",
                digest,
                "--body",
                "Gate green, ready for independent audit.",
            )
            self.assertEqual(p_send.returncode, 0, p_send.stderr)

            # 6. Switch harness to Codex, wipe local WAL DB, sync from events.jsonl, and evaluate!
            for db_file in (root / ".withagent" / "runtime").glob("memory.db*"):
                db_file.unlink()

            p_sync = run_cli(root, "sync", harness="codex")
            self.assertEqual(p_sync.returncode, 0, p_sync.stderr)

            p_inbox = run_cli(root, "msg", "inbox", "--agent", "evaluator", "--ack", harness="codex")
            self.assertEqual(p_inbox.returncode, 0, p_inbox.stderr)
            msgs = json.loads(p_inbox.stdout)
            self.assertEqual(len(msgs), 1)
            self.assertEqual(msgs[0]["evidence_digest"], digest)

            p_eval = run_cli(
                root,
                "eval",
                "submit",
                "F1",
                "--verdict",
                "PASS",
                "--evidence",
                digest,
                "--summary",
                "Verified independently in Codex harness.",
                harness="codex",
            )
            self.assertEqual(p_eval.returncode, 0, p_eval.stderr)
            self.assertEqual(json.loads(p_eval.stdout)["status"], "passing")

            p_ho = run_cli(root, "handoff", "show", harness="antigravity")
            self.assertEqual(p_ho.returncode, 0, p_ho.stderr)
            self.assertIn("1/1 passing", p_ho.stdout)


if __name__ == "__main__":
    unittest.main()
