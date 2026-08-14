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
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from code_intelligence import build_tier_store as bts
from code_intelligence import config, export_components, tag_nodes, vault_audit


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


class TestStaleness(unittest.TestCase):
    """Freshness comparison across the two date formats the store actually holds.

    `traced_at` is written with a trailing Z and `best_date` without one. Both are
    UTC (checked against file mtimes), and lexicographic ordering happens to be
    correct across that difference — but only by luck, so the comparison normalises
    and these pin the behaviour either way.
    """

    def _stale(self, best_date: str | None, traced_at: str, observed: int = 1) -> int:
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE nodes (node_id TEXT, observed INT, best_date TEXT, "
                    "observation_stale INT DEFAULT 0)")
        con.execute("INSERT INTO nodes (node_id, observed, best_date) VALUES ('n',?,?)",
                    (observed, best_date))
        con.execute("""UPDATE nodes SET observation_stale =
                         CASE WHEN observed=1 AND best_date IS NOT NULL
                                   AND RTRIM(best_date,'Z') > RTRIM(?,'Z')
                              THEN 1 ELSE 0 END""", (traced_at,))
        got = con.execute("SELECT observation_stale FROM nodes").fetchone()[0]
        con.close()
        return got

    def test_file_changed_after_trace_is_stale(self) -> None:
        self.assertEqual(self._stale("2026-08-14T09:00:00", "2026-08-13T20:02:39Z"), 1)

    def test_file_older_than_trace_is_fresh(self) -> None:
        self.assertEqual(self._stale("2026-01-01T00:00:00", "2026-08-13T20:02:39Z"), 0)

    def test_trailing_z_does_not_invert_the_comparison(self) -> None:
        """One second after the trace is stale, one second before is not — the
        Z suffix must not decide it."""
        self.assertEqual(self._stale("2026-08-13T20:02:40", "2026-08-13T20:02:39Z"), 1)
        self.assertEqual(self._stale("2026-08-13T20:02:38", "2026-08-13T20:02:39Z"), 0)

    def test_undated_node_is_never_stale(self) -> None:
        """Absence of a date is not evidence of expiry; guessing would
        manufacture a signal out of missing data."""
        self.assertEqual(self._stale(None, "2026-08-13T20:02:39Z"), 0)

    def test_unobserved_node_is_never_stale(self) -> None:
        """Stale means the evidence expired, which needs a re-trace. Unobserved
        means the suite never reached it, which needs a test. Never conflate."""
        self.assertEqual(self._stale("2026-08-14T09:00:00", "2026-08-13T20:02:39Z",
                                     observed=0), 0)


class TestLegacyRepos(unittest.TestCase):
    """Legacy repositories stay searchable but attract no further work."""

    def setUp(self) -> None:
        config.load_repos.cache_clear()
        self.addCleanup(config.load_repos.cache_clear)

    def test_legacy_defaults_to_false(self) -> None:
        path = _registry({"a": {"root": "C:\\a"}})
        self.addCleanup(os.unlink, path)
        self.assertFalse(config.load_repos(path)["a"].legacy)

    def test_legacy_excluded_from_tracing_but_still_registered(self) -> None:
        path = _registry({"live": {"root": "C:\\l"},
                          "old": {"root": "C:\\o", "legacy": True}})
        self.addCleanup(os.unlink, path)
        os.environ["ALETHEIA_CI_REPOS"] = path
        self.addCleanup(os.environ.pop, "ALETHEIA_CI_REPOS", None)
        config.load_repos.cache_clear()

        self.assertIn("old", config.load_repos(), "legacy stays indexed")
        self.assertNotIn("old", config.traceable_repos(include_legacy=False))
        self.assertIn("old", config.traceable_repos(include_legacy=True))
        self.assertNotIn("old", config.active_repos())

    def test_untraceable_is_not_the_same_as_legacy(self) -> None:
        """Two different reasons to skip: one cannot be measured here, the other
        is not worth measuring. Conflating them loses why."""
        path = _registry({"remote": {"root": "C:\\r", "traceable": False},
                          "old": {"root": "C:\\o", "legacy": True}})
        self.addCleanup(os.unlink, path)
        repos = config.load_repos(path)
        self.assertFalse(repos["remote"].traceable)
        self.assertFalse(repos["remote"].legacy)
        self.assertTrue(repos["old"].traceable)
        self.assertTrue(repos["old"].legacy)


class TestVaultHygiene(unittest.TestCase):
    """The visible vault is finished .md summaries; everything else hides."""

    def _vault(self) -> Path:
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        (d / "notes").mkdir()
        (d / "notes" / "Summary.md").write_text("x", encoding="utf-8")
        (d / "notes" / "run_manifest.json").write_text("{}", encoding="utf-8")
        (d / "notes" / "scan.pdf").write_bytes(b"%PDF")
        (d / ".hidden").mkdir()
        (d / ".hidden" / "cache.json").write_text("{}", encoding="utf-8")
        return d

    def test_residue_is_flagged_and_documents_are_not(self) -> None:
        residue, other = vault_audit.scan(self._vault())
        self.assertEqual([p.name for p in residue], ["run_manifest.json"])
        self.assertEqual([p.name for p in other], ["scan.pdf"],
                         "a filed PDF is not workflow residue")

    def test_dot_folders_are_already_compliant(self) -> None:
        """Files inside a dot-folder are invisible to Obsidian, so they are not
        findings - flagging them would make the audit never reach zero."""
        residue, other = vault_audit.scan(self._vault())
        self.assertNotIn("cache.json", [p.name for p in residue + other])

    def test_markdown_is_never_residue(self) -> None:
        residue, other = vault_audit.scan(self._vault())
        self.assertNotIn("Summary.md", [p.name for p in residue + other])


class TestComponentNoteNaming(unittest.TestCase):
    """Note titles must be unique, or files silently overwrite each other.

    mark_xlviii has seven `__init__.py` files and toolset four. Naming on basename
    alone collapsed them into one note with no error raised — six files just
    quietly absent from the vault.
    """

    def test_unique_basenames_stay_short(self) -> None:
        m = export_components.build_name_map("P", ["a/one.py", "b/two.py"])
        self.assertEqual(m["a/one.py"], "P - one.py")

    def test_colliding_basenames_are_disambiguated(self) -> None:
        paths = ["core/__init__.py", "dashboard/__init__.py", "ui/__init__.py"]
        m = export_components.build_name_map("P", paths)
        self.assertEqual(len(set(m.values())), 3)
        self.assertIn("core", m["core/__init__.py"])

    def test_disambiguation_goes_deeper_when_parents_also_collide(self) -> None:
        paths = ["pkg/mod/x.py", "vendor/pkg/mod/x.py"]
        m = export_components.build_name_map("P", paths)
        self.assertEqual(len(set(m.values())), 2)

    def test_titles_are_wikilink_and_filename_safe(self) -> None:
        paths = ["a/b/c/deep.py", "other/deep.py", "solo.py"]
        for title in export_components.build_name_map("P", paths).values():
            self.assertFalse(set(title) & set('\\/:*?"<>|'), title)


class TestMutationClassification(unittest.TestCase):
    """Local variables are not IO, and listing them as state misleads."""

    def test_persistent_state_is_recognised(self) -> None:
        for var, kind in (("_WARM_CACHE", "module-global"),
                          ("MAX_RETRIES", "module-global"),
                          ("self.model", "attribute"),
                          ("_PROVENANCE.value", "attribute"),
                          ("payload['model']", "container")):
            self.assertEqual(export_components.classify_mutation(var), kind, var)

    def test_locals_are_classified_as_locals(self) -> None:
        for var in ("cfg", "body", "candidate", "n", "resultSet"):
            self.assertEqual(export_components.classify_mutation(var), "local", var)


class TestRoleDerivation(unittest.TestCase):
    def test_entry_point_with_no_importers(self) -> None:
        role = export_components.derive_role(True, 0, 3, False)
        self.assertIn("entry point", role)

    def test_widely_imported_is_a_shared_dependency(self) -> None:
        self.assertIn("shared dependency",
                      export_components.derive_role(False, 22, 4, False))

    def test_tests_are_labelled_as_such_regardless_of_shape(self) -> None:
        self.assertEqual(export_components.derive_role(True, 9, 9, True),
                         "test suite")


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
