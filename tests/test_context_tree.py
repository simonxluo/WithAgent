"""Tests for three-tier Progressive Disclosure Context Tree & drift verifier."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from withagent.context_tree import ContextTree


class TestContextTree(unittest.TestCase):
    def _setup_repo(self, root: Path) -> None:
        (root / ".context" / "tree" / "backend" / "auth").mkdir(parents=True)
        (root / ".context" / "ROOT.md").write_text("# Root Index\nThin guide.\n", encoding="utf-8")
        (root / ".context" / "tree" / "backend" / "CONTEXT.md").write_text(
            "Backend rules referencing `backend/app.py`.\n", encoding="utf-8"
        )
        (root / ".context" / "tree" / "backend" / "auth" / "CONTEXT.md").write_text(
            "Auth rules referencing `backend/auth/jwt.py`.\n", encoding="utf-8"
        )
        (root / "backend" / "auth").mkdir(parents=True)
        (root / "backend" / "app.py").write_text("print('ok')\n", encoding="utf-8")
        (root / "backend" / "auth" / "jwt.py").write_text("print('jwt')\n", encoding="utf-8")

        (root / ".skills" / "demo" / "references").mkdir(parents=True)
        (root / ".skills" / "demo" / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Short L0 summary\n---\n\n# Secret L1 Body\nFull details here.\n",
            encoding="utf-8",
        )
        (root / ".skills" / "demo" / "references" / "deep.md").write_text("Deep L2 reference.\n", encoding="utf-8")

    def test_l0_hides_skill_body_and_l1_loads_ancestors_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._setup_repo(root)
            ct = ContextTree(root)

            l0 = ct.load_l0_index()
            self.assertIn("Short L0 summary", str(l0["rendered"]))
            self.assertNotIn("Secret L1 Body", str(l0["rendered"]))

            l1 = ct.resolve_l1(target_paths=["backend/auth/jwt.py"], skill_names=["demo"])
            self.assertEqual(
                l1["loaded_files"],
                [
                    ".context/tree/backend/CONTEXT.md",
                    ".context/tree/backend/auth/CONTEXT.md",
                    ".skills/demo/SKILL.md",
                ],
            )
            self.assertIn("Secret L1 Body", str(l1["rendered"]))

    def test_l1_enforces_hard_char_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._setup_repo(root)
            ct = ContextTree(root)
            with self.assertRaises(ValueError):
                ct.resolve_l1(target_paths=["backend/auth/jwt.py"], max_chars=20)

    def test_l2_blocks_path_traversal_and_allows_references(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._setup_repo(root)
            (root / "secret.txt").write_text("top-secret", encoding="utf-8")
            ct = ContextTree(root)

            l2 = ct.read_l2(".skills/demo/references/deep.md")
            self.assertIn("Deep L2 reference.", str(l2["content"]))

            with self.assertRaises(PermissionError):
                ct.read_l2("secret.txt")
            with self.assertRaises(PermissionError):
                ct.read_l2(".context/../secret.txt")

    def test_verify_no_drift_detects_missing_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._setup_repo(root)
            ct = ContextTree(root)

            ok_res = ct.verify_no_drift()
            self.assertTrue(ok_res["ok"])
            self.assertEqual(ok_res["refs_checked"], 2)

            (root / "backend" / "auth" / "jwt.py").unlink()
            bad_res = ct.verify_no_drift()
            self.assertFalse(bad_res["ok"])
            self.assertEqual(len(bad_res["issues"]), 1)
            self.assertEqual(bad_res["issues"][0]["missing_ref"], "backend/auth/jwt.py")


if __name__ == "__main__":
    unittest.main()
