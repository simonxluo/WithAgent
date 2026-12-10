"""Tests for Default-FAIL contracts, evidence tampering, role isolation, and circuit breaker."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from withagent.protocol import DualAgentProtocol, ProtocolError


class TestDualAgentProtocol(unittest.TestCase):
    def test_default_fail_gate_evidence_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proto = DualAgentProtocol(root, harness="claude-code")

            feat = proto.add_feature("F1", "Test feature", verify_commands=["python3 -c 'print(123)'"])
            self.assertEqual(feat["status"], "failing")

            # Cannot pass without evidence
            with self.assertRaises(ProtocolError):
                proto.submit_evaluation(feature_id="F1", verdict="PASS", summary="looks good")

            gate = proto.run_gate("F1")
            self.assertTrue(gate["passed"])
            digest = gate["digest"]

            # Builder cannot self-approve
            with self.assertRaises(ProtocolError):
                proto.submit_evaluation(
                    feature_id="F1", verdict="PASS", evidence_digest=digest, summary="self", reviewer="builder"
                )

            # Tampering with evidence file breaks SHA-256 verification
            ev_file = root / gate["evidence_path"]
            original = ev_file.read_text(encoding="utf-8")
            ev_file.write_text(original + " ", encoding="utf-8")
            with self.assertRaises(ProtocolError):
                proto.submit_evaluation(feature_id="F1", verdict="PASS", evidence_digest=digest, summary="tampered")

            # Restore intact evidence -> Evaluator PASS succeeds
            ev_file.write_text(original, encoding="utf-8")
            proto.send_message(
                sender="builder",
                recipient="evaluator",
                kind="review_request",
                feature_id="F1",
                evidence_digest=digest,
                body="Ready for review",
            )
            inbox = proto.read_inbox("evaluator", unread_only=True, ack=True)
            self.assertEqual(len(inbox), 1)
            self.assertEqual(inbox[0]["evidence_digest"], digest)

            done = proto.submit_evaluation(feature_id="F1", verdict="PASS", evidence_digest=digest, summary="verified")
            self.assertEqual(done["status"], "passing")
            self.assertIn("1/1 passing", proto.store.handoff_path.read_text(encoding="utf-8"))

    def test_failed_gate_blocks_review_request_and_circuit_breaker_escalates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proto = DualAgentProtocol(root, harness="antigravity")
            proto.add_feature("F2", "Broken cmd", verify_commands=["python3 -c 'import sys; sys.exit(1)'"], max_rounds=2)

            bad_gate = proto.run_gate("F2")
            self.assertFalse(bad_gate["passed"])

            with self.assertRaises(ProtocolError):
                proto.send_message(
                    sender="builder",
                    recipient="evaluator",
                    kind="review_request",
                    feature_id="F2",
                    evidence_digest=bad_gate["digest"],
                    body="Please review anyway",
                )

            # FAIL verdict requires concrete blocker
            with self.assertRaises(ProtocolError):
                proto.submit_evaluation(feature_id="F2", verdict="FAIL", summary="vague")

            # Round 1 rejection -> stays failing, notifies builder
            r1 = proto.submit_evaluation(
                feature_id="F2", verdict="FAIL", summary="bug", blockers=["app.py:10 | missing check"]
            )
            self.assertEqual(r1["status"], "failing")
            self.assertEqual(len(proto.read_inbox("builder", unread_only=True)), 1)

            # Round 2 rejection -> trips circuit breaker (max_rounds=2), escalates to human
            r2 = proto.submit_evaluation(
                feature_id="F2", verdict="FAIL", summary="still broken", blockers=["app.py:10 | still missing"]
            )
            self.assertEqual(r2["status"], "blocked")
            human_msgs = proto.read_inbox("human", unread_only=True)
            self.assertEqual(len(human_msgs), 1)
            self.assertEqual(human_msgs[0]["kind"], "circuit_breaker")

    def test_memory_promotion_validates_refs_and_leases_prevent_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".context" / "tree" / "core").mkdir(parents=True)
            (root / "core").mkdir()
            (root / "core" / "engine.py").write_text("x = 1\n", encoding="utf-8")

            proto = DualAgentProtocol(root, harness="codex")
            m_bad = proto.put_memory(scope="core", key="ghost", value="stale fact", refs=["core/missing.py"])
            with self.assertRaises(ProtocolError):
                proto.promote_memory(m_bad["id"], ".context/tree/core/CONTEXT.md")

            m_ok = proto.put_memory(scope="core", key="real", value="verified fact", refs=["core/engine.py"])
            res = proto.promote_memory(m_ok["id"], ".context/tree/core/CONTEXT.md")
            self.assertEqual(res["target"], ".context/tree/core/CONTEXT.md")
            self.assertIn("verified fact", (root / ".context/tree/core/CONTEXT.md").read_text(encoding="utf-8"))

            proto.acquire_lease("F1", owner="builder-a", ttl_sec=60)
            with self.assertRaises(ProtocolError):
                proto.acquire_lease("F1", owner="builder-b", ttl_sec=60)
            proto.release_lease("F1", owner="builder-a")
            proto.acquire_lease("F1", owner="builder-b", ttl_sec=60)


if __name__ == "__main__":
    unittest.main()
