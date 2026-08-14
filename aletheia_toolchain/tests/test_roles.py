"""Tests for the role register — the boundary between asserted and derived.

`confirmed` is the only status meaning a person stands behind the text. Everything
protecting that boundary is tested here, because a register that quietly accepts an
unattributed or empty assertion turns the strongest label in the vault into the
weakest.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from code_intelligence import describe, roles


class TestRegisterRoundTrip(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._real = roles.REGISTER
        roles.REGISTER = self.tmp / "roles.json"
        self.addCleanup(setattr, roles, "REGISTER", self._real)

    def test_confirm_then_lookup(self) -> None:
        roles.confirm("r", "a/b.py", "Does the thing", "jake")
        got = roles.lookup("r", "a/b.py")
        self.assertEqual(got["role"], "Does the thing")
        self.assertEqual(got["stated_by"], "jake")
        self.assertEqual(got["status"], "confirmed")
        self.assertTrue(got["stated_at"].endswith("Z"), "timestamps are UTC")

    def test_windows_paths_normalise(self) -> None:
        roles.confirm("r", "a\\b.py", "Does the thing", "jake")
        self.assertIsNotNone(roles.lookup("r", "a/b.py"))

    def test_missing_entry_is_none_not_an_empty_claim(self) -> None:
        self.assertIsNone(roles.lookup("r", "nope.py"))

    def test_an_assertion_needs_an_author(self) -> None:
        with self.assertRaises(ValueError):
            roles.confirm("r", "a.py", "Does the thing", "  ")

    def test_an_assertion_needs_content(self) -> None:
        with self.assertRaises(ValueError):
            roles.confirm("r", "a.py", "   ", "jake")

    def test_correction_history_is_kept_not_overwritten(self) -> None:
        """A superseded role is evidence about where the pipeline misreads this
        codebase; discarding it loses the only signal the heuristic needs work."""
        roles.confirm("r", "a.py", "First understanding", "jake")
        roles.confirm("r", "a.py", "Better understanding", "agent")
        got = roles.lookup("r", "a.py")
        self.assertEqual(got["role"], "Better understanding")
        self.assertEqual(len(got["previous"]), 1)
        self.assertEqual(got["previous"][0]["role"], "First understanding")

    def test_register_is_human_readable_json(self) -> None:
        roles.confirm("r", "a.py", "Does the thing", "jake")
        data = json.loads(roles.REGISTER.read_text(encoding="utf-8"))
        self.assertIn("roles", data)
        self.assertIn("_comment", data, "the file should explain itself")

    def test_missing_register_is_not_an_error(self) -> None:
        roles.REGISTER = self.tmp / "does-not-exist.json"
        self.assertEqual(roles.load(), {})


class TestStatusPrecedence(unittest.TestCase):
    """A human assertion outranks anything extracted or derived."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._real = roles.REGISTER
        roles.REGISTER = self.tmp / "roles.json"
        self.addCleanup(setattr, roles, "REGISTER", self._real)

        self.root = self.tmp / "repo"
        (self.root / "core").mkdir(parents=True)
        (self.root / "core" / "a.py").write_text('"""Docstring purpose."""\n',
                                                 encoding="utf-8")
        (self.root / "core" / "b.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "README.md").write_text(
            "| Path | Purpose |\n| --- | --- |\n"
            "| `core/b.py` | Documented purpose |\n", encoding="utf-8")

    def test_docstring_gives_authored(self) -> None:
        d = describe.describe(self.root, "core/a.py", "r")
        self.assertEqual(d["status"], "authored")
        self.assertEqual(d["text"], "Docstring purpose.")

    def test_documentation_gives_documented(self) -> None:
        d = describe.describe(self.root, "core/b.py", "r")
        self.assertEqual(d["status"], "documented")

    def test_nothing_gives_unstated(self) -> None:
        (self.root / "core" / "c.py").write_text("x = 1\n", encoding="utf-8")
        self.assertEqual(describe.describe(self.root, "core/c.py", "r")["status"],
                         "unstated")

    def test_confirmation_outranks_a_docstring(self) -> None:
        roles.confirm("r", "core/a.py", "What it really does", "jake")
        d = describe.describe(self.root, "core/a.py", "r")
        self.assertEqual(d["status"], "confirmed")
        self.assertEqual(d["text"], "What it really does")
        self.assertIn("jake", d["source"])

    def test_confirmation_is_scoped_to_its_repository(self) -> None:
        """The same path in two projects is two different files."""
        roles.confirm("other", "core/a.py", "Elsewhere", "jake")
        self.assertEqual(describe.describe(self.root, "core/a.py", "r")["status"],
                         "authored")

    def test_status_ordering_is_declared(self) -> None:
        self.assertEqual(roles.STATUS_ORDER[0], "confirmed")
        self.assertIn("unstated", roles.STATUS_ORDER)


if __name__ == "__main__":
    unittest.main()
