"""Tests for file discovery — the layer that replaced a manifest nobody wrote.

The defect: `gen_bundles` read a hand-written file list per repository and
nothing generated one. All seven were 43 days old, and the `code_intelligence`
package had never appeared in any of them, so the most active part of the
toolchain was absent from the store it powers while three superseded slicers
stayed indexed and outranked the live one in search. Every rebuild exited 0.

What these pin down:

    completeness   current first-party code is found without being listed
    accountability an excluded file is excluded *for a stated reason*
    humility       a nested checkout is reported for a ruling, never guessed at

The third exists because the first attempt guessed. A rule excluding any
directory named `<something>-main` removed `project-Mnemosyne-main/backend` —
359 files of this user's own code — because it is shaped exactly like a
downloaded archive. Scale is evidence; it is not a verdict.
"""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from code_intelligence import discover


def tree(spec: dict[str, str]) -> Path:
    root = Path(tempfile.mkdtemp())
    for rel, body in spec.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    return root


class TestCompleteness(unittest.TestCase):
    def test_a_new_file_is_found_without_being_listed(self) -> None:
        """The whole point: no list to fall out of date."""
        root = tree({"pkg/mod.py": "x = 1\n"})
        names = [p.name for p in discover.discover(root).included]
        self.assertIn("mod.py", names)

    def test_nested_first_party_code_is_found(self) -> None:
        root = tree({"a/b/c/deep.py": "x = 1\n"})
        self.assertEqual(len(discover.discover(root).included), 1)

    def test_several_languages_are_discovered(self) -> None:
        root = tree({"a.py": "", "b.js": "", "c.rs": "", "d.ps1": "", "e.sh": ""})
        self.assertEqual(len(discover.discover(root).included), 5)


class TestAccountability(unittest.TestCase):
    """Every exclusion states a reason. A file missing for no stated reason is
    the defect this module replaced."""

    def test_pycache_is_excluded_by_name(self) -> None:
        root = tree({"__pycache__/x.py": "", "real.py": ""})
        d = discover.discover(root)
        self.assertEqual([p.name for p in d.included], ["real.py"])
        self.assertIn("in __pycache__/", d.excluded)

    def test_a_vendored_directory_is_excluded(self) -> None:
        root = tree({"vendor/dep.py": "", "mine.py": ""})
        d = discover.discover(root)
        self.assertEqual([p.name for p in d.included], ["mine.py"])

    def test_a_worktree_copy_of_a_root_file_is_excluded(self) -> None:
        """It duplicates code already indexed; tag_nodes otherwise flags 4,000+
        of them as duplicates after the fact."""
        root = tree({"mod.py": "x=1", ".claude/worktrees/wt1/mod.py": "x=1"})
        d = discover.discover(root)
        self.assertEqual([p.name for p in d.included], ["mod.py"])
        self.assertIn("worktree copy of a root file", d.excluded)

    def test_branch_only_worktree_code_is_kept(self) -> None:
        """The regression this replaced: excluding every worktree file dropped 44
        files that exist only on a branch - approvals/, deep_research/ - which is
        work in progress, not duplication."""
        root = tree({"mod.py": "x=1",
                     ".claude/worktrees/wt1/mod.py": "x=1",
                     ".claude/worktrees/wt1/only_here.py": "y=2"})
        names = sorted(p.name for p in discover.discover(root).included)
        self.assertEqual(names, ["mod.py", "only_here.py"])

    def test_generated_bundles_are_excluded(self) -> None:
        """Indexing our own output is the circularity the doc scan was fixed for."""
        self.assertEqual(
            discover.exclusion_reason("ToolSet_bundle_2026/x.py"), "generated bundle")

    def test_a_non_code_file_says_so(self) -> None:
        self.assertEqual(discover.exclusion_reason("notes.md"), "not a code extension")

    def test_an_oversized_file_is_excluded(self) -> None:
        self.assertEqual(
            discover.exclusion_reason("big.py", size=discover.MAX_BYTES + 1), "oversized")

    def test_an_ordinary_file_has_no_reason(self) -> None:
        self.assertIsNone(discover.exclusion_reason("pkg/mod.py", size=100))

    def test_the_summary_counts_what_was_left_out(self) -> None:
        root = tree({"__pycache__/a.py": "", "notes.md": "", "real.py": ""})
        self.assertIn("1 included", discover.discover(root).summary)


class TestDeclaredExclusions(unittest.TestCase):
    def test_a_declared_prefix_is_excluded(self) -> None:
        root = tree({"theirs/dep.py": "", "mine.py": ""})
        d = discover.discover(root, declared=("theirs",))
        self.assertEqual([p.name for p in d.included], ["mine.py"])
        self.assertIn("declared exclude: theirs", d.excluded)

    def test_a_declared_prefix_does_not_match_a_similar_name(self) -> None:
        """`theirs` must not swallow `theirs_of_mine/`."""
        root = tree({"theirs_of_mine/a.py": ""})
        self.assertEqual(len(discover.discover(root, declared=("theirs",)).included), 1)

    def test_nothing_is_declared_by_default(self) -> None:
        root = tree({"project-Mnemosyne-main/backend/api.py": ""})
        self.assertEqual(len(discover.discover(root).included), 1)


class TestSuggestionsAreNotVerdicts(unittest.TestCase):
    """The rule that guessed wrong, demoted to a report."""

    def test_a_nested_checkout_is_reported_not_excluded(self) -> None:
        spec = {f"linux-csitool-master/d/f{i}.c": "" for i in range(60)}
        spec["mine.py"] = ""
        root = tree(spec)
        d = discover.discover(root)
        self.assertEqual(len(d.included), 61, "nothing should be silently dropped")
        self.assertEqual(discover.suggestions(d)[0][0], "linux-csitool-master")

    def test_a_multi_hyphen_name_is_detected(self) -> None:
        """`doc_classes.VENDORED` stops at the first hyphen, so it misses these —
        46,529 kernel files hid behind exactly this gap."""
        self.assertTrue(discover.NESTED_CHECKOUT.match("linux-80211n-csitool-master"))

    def test_a_deeply_nested_checkout_is_still_reported(self) -> None:
        """A top-level-only scan reported nothing for the largest one in this
        corpus, which sits two directories down."""
        spec = {f"Wi-Fi Sensing/vendor-tool-master/f{i}.c": "" for i in range(60)}
        root = tree(spec)
        found = discover.suggestions(discover.discover(root))
        self.assertEqual(found[0][0], "Wi-Fi Sensing/vendor-tool-master")

    def test_a_small_nested_directory_is_not_suggested(self) -> None:
        root = tree({"tiny-thing-main/a.py": ""})
        self.assertEqual(
            [s for s in discover.suggestions(discover.discover(root)) if s[1] >= 50], [])


class TestManifestAndStaleness(unittest.TestCase):
    def test_a_manifest_is_written_with_one_path_per_line(self) -> None:
        root = tree({"a.py": "", "b.py": ""})
        m = root / "out" / "m.txt"
        discover.write_manifest(root, m)
        self.assertEqual(len(m.read_text(encoding="utf-8").strip().splitlines()), 2)

    def test_an_empty_discovery_refuses_to_write(self) -> None:
        """An empty manifest reads downstream as 'this repository has no code'."""
        root = tree({"readme.md": ""})
        with self.assertRaises(RuntimeError):
            discover.write_manifest(root, root / "m.txt")

    def test_a_missing_manifest_is_stale(self) -> None:
        root = tree({"a.py": ""})
        stale, why = discover.staleness(root / "nope.txt", root)
        self.assertTrue(stale)
        self.assertIn("no manifest", why)

    def test_a_manifest_older_than_the_tree_is_stale(self) -> None:
        """The defect, reduced to one assertion."""
        root = tree({"a.py": ""})
        m = root / "m.txt"
        discover.write_manifest(root, m)
        later = time.time() + 10
        (root / "a.py").touch()
        import os
        os.utime(root / "a.py", (later, later))
        stale, why = discover.staleness(m, root)
        self.assertTrue(stale)
        self.assertIn("newer than the manifest", why)

    def test_a_fresh_manifest_is_not_stale(self) -> None:
        root = tree({"a.py": ""})
        m = root / "m.txt"
        discover.write_manifest(root, m)
        self.assertFalse(discover.staleness(m, root)[0])


if __name__ == "__main__":
    unittest.main()
