"""Tests for the code-intelligence package.

Weighted toward the failures that actually happened while building this store,
because those are the ones that recur and the ones that fail *silently*:

  - a display name containing `/` (illegal filename, and a path separator in a
    wikilink) killed an export midway through writing the vault
  - collapsing "lives in a worktree" into "is a copy" would have hidden 898 nodes
    of branch-only code that exist nowhere else
  - substring matching on "test" claims `latest/`, `contest/` and `fastest_path.py`
  - `::` in a node id is illegal in a Windows filename

None of these raise on the happy path. They produce a store that is quietly wrong,
which is why they are pinned here rather than left to a smoke test.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from code_intelligence import build_tier_store as bts
from code_intelligence import config, tag_nodes


def _registry(repos: dict) -> str:
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"repos": repos}, fh)
    return path


class TestConfigRegistry(unittest.TestCase):
    def setUp(self) -> None:
        config.load_repos.cache_clear()
        self.addCleanup(config.load_repos.cache_clear)

    def test_shipped_registry_loads(self) -> None:
        repos = config.load_repos()
        self.assertGreaterEqual(len(repos), 1)
        for slug, r in repos.items():
            self.assertEqual(r.slug, slug)
            self.assertTrue(r.display)

    def test_display_name_usable_as_filename_and_wikilink(self) -> None:
        for repos in config.load_repos().values():
            self.assertFalse(config.ILLEGAL_DISPLAY_CHARS & set(repos.display),
                             f"{repos.slug}: {repos.display!r} is not filename-safe")

    def test_illegal_display_is_rejected(self) -> None:
        path = _registry({"a": {"root": "C:\\x", "display": "IRER / Quantule"}})
        self.addCleanup(os.unlink, path)
        with self.assertRaises(config.ConfigError):
            config.load_repos(path)

    def test_duplicate_display_is_rejected(self) -> None:
        """Two repos sharing a display name silently overwrite each other's notes."""
        path = _registry({"a": {"root": "C:\\a", "display": "Same"},
                          "b": {"root": "C:\\b", "display": "Same"}})
        self.addCleanup(os.unlink, path)
        with self.assertRaises(config.ConfigError):
            config.load_repos(path)

    def test_test_root_defaults_to_root_but_can_differ(self) -> None:
        """Mapping coverage against the wrong root yields zero matches, which is
        indistinguishable from 'nothing executed'."""
        path = _registry({
            "plain": {"root": "C:\\plain"},
            "nested": {"root": "C:\\nested", "test_root": "C:\\nested\\backend\\pkg"},
        })
        self.addCleanup(os.unlink, path)
        repos = config.load_repos(path)
        self.assertEqual(repos["plain"].test_root, Path("C:\\plain"))
        self.assertEqual(repos["nested"].test_root, Path("C:\\nested\\backend\\pkg"))
        self.assertNotEqual(repos["nested"].test_root, repos["nested"].root)

    def test_unknown_repo_names_the_known_ones(self) -> None:
        with self.assertRaises(config.ConfigError) as ctx:
            config.repo("does_not_exist")
        self.assertIn("known:", str(ctx.exception))

    def test_collections_are_per_repo(self) -> None:
        names = {config.collection_name(s) for s in config.load_repos()}
        self.assertEqual(len(names), len(config.load_repos()))


class TestTestDetection(unittest.TestCase):
    def test_matches_real_tests(self) -> None:
        for p in ("backend/tests/test_auth.py", "src/conftest.py",
                  "app/testing/helper.py", "a/b/auth_test.py", "spec/models_spec.py",
                  "tests/deep/nested/anything.py"):
            self.assertTrue(tag_nodes.is_test(p), p)

    def test_does_not_match_substring_lookalikes(self) -> None:
        for p in ("src/latest/loader.py", "lib/contest_runner.py",
                  "core/fastest_path.py", "orchestrator/memory/snapshots.py",
                  "protest/manifest.py"):
            self.assertFalse(tag_nodes.is_test(p), p)

    def test_empty_path_is_not_a_test(self) -> None:
        self.assertFalse(tag_nodes.is_test(""))


class TestDuplicateDetection(unittest.TestCase):
    def test_strip_copy_prefix(self) -> None:
        self.assertEqual(
            tag_nodes.strip_copy_prefix(".claude/worktrees/wt-a/backend/app.py"),
            "backend/app.py")
        self.assertIsNone(tag_nodes.strip_copy_prefix("backend/app.py"))

    def test_worktree_only_code_is_not_a_duplicate(self) -> None:
        """The distinction that matters: a worktree node with no root-level
        original is branch-only work, and flagging it as a copy would hide the
        one population that exists nowhere else in the store."""
        rows = [
            {"node_id": "root", "source_file": "backend/app.py",
             "label": "handler", "start_line": 10},
            {"node_id": "copy", "source_file": ".claude/worktrees/wt-a/backend/app.py",
             "label": "handler", "start_line": 10},
            {"node_id": "branch_only", "source_file": ".claude/worktrees/wt-a/backend/new.py",
             "label": "experiment", "start_line": 5},
        ]
        flags = tag_nodes.compute_flags(rows)

        self.assertEqual(flags["root"]["is_dupe"], 0)
        self.assertEqual(flags["root"]["in_worktree"], 0)

        self.assertEqual(flags["copy"]["is_dupe"], 1)
        self.assertEqual(flags["copy"]["in_worktree"], 1)
        self.assertEqual(flags["copy"]["canonical_of"], "root")

        self.assertEqual(flags["branch_only"]["in_worktree"], 1)
        self.assertEqual(flags["branch_only"]["is_dupe"], 0,
                         "branch-only code must stay visible")
        self.assertEqual(flags["branch_only"]["canonical_of"], "")

    def test_same_name_different_lines_is_not_a_duplicate(self) -> None:
        rows = [
            {"node_id": "root", "source_file": "a.py", "label": "f", "start_line": 10},
            {"node_id": "moved", "source_file": ".claude/worktrees/w/a.py",
             "label": "f", "start_line": 44},
        ]
        flags = tag_nodes.compute_flags(rows)
        self.assertEqual(flags["moved"]["is_dupe"], 0)
        self.assertEqual(flags["moved"]["in_worktree"], 1)

    def test_every_node_gets_every_flag(self) -> None:
        """Chroma treats a missing key as non-matching, so a filter on a field
        that was never written returns nothing rather than everything."""
        rows = [{"node_id": "n", "source_file": "a.py", "label": "f", "start_line": 1}]
        flags = tag_nodes.compute_flags(rows)
        self.assertEqual(set(flags["n"]),
                         {"is_test", "is_dupe", "in_worktree", "canonical_of"})


class TestNodeIdentity(unittest.TestCase):
    def test_node_ids_are_repo_qualified(self) -> None:
        a = bts.node_id("toolset", "slice", "utils.py::run")
        b = bts.node_id("mark_xlviii", "slice", "utils.py::run")
        self.assertNotEqual(a, b)
        self.assertTrue(a.startswith("toolset::"))

    def test_fs_name_is_windows_safe(self) -> None:
        nid = bts.node_id("toolset", "slice", "utils.py::run")
        self.assertIn("::", nid)
        self.assertNotIn(":", bts.fs_name(nid))

    def test_source_link_points_at_the_lines(self) -> None:
        link = bts.source_link(Path(r"D:\repo"), "pkg/mod.py", 12, 34)
        self.assertTrue(link.startswith("file:///"))
        self.assertTrue(link.endswith("#L12-L34"))

    def test_source_link_single_line_has_no_range(self) -> None:
        self.assertTrue(
            bts.source_link(Path(r"D:\repo"), "a.py", 7, 7).endswith("#L7"))

    def test_slug_is_stable_and_bounded(self) -> None:
        self.assertEqual(bts.slug("Mark-XLVIII Main"), "mark_xlviii_main")
        self.assertLessEqual(len(bts.slug("x" * 500)), 120)


if __name__ == "__main__":
    unittest.main()
