"""Tests for what a rebuild must remove, not only what it writes.

`INSERT OR REPLACE` updates a row whose id already exists and leaves untouched
one whose id has gone. For a store keyed on ids derived from code, that is a
merge rather than a rebuild: every id that ever existed survives. Renaming a
function, deleting a file, or — measured here — qualifying slice ids with their
owning class stranded 7,132 rows in a single build across seven repositories.

A stranded row is worse than a missing one. It keeps a `json_path` that still
resolves, so it embeds, ranks and returns exactly like a live node while
describing code that is no longer there. The store's whole claim is that a result
can be opened; a phantom breaks that quietly.

Schema migration is tested alongside, because the two failure modes are opposites
and both were live: a schema change that is not migrated cannot insert at all,
and a rebuild that is not cleared inserts too much.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from code_intelligence import build_tier_store as bts


def bundle(slices: list[tuple[str, int, int]], path: str = "app.py") -> dict:
    """A minimal bundle carrying the named slices in one file."""
    return {
        "meta": {"content_hash": "h", "slicer_version": "test"},
        "layer_2_intelligence": [{
            "path": path, "syntax_valid": True, "call_graph": [], "import_graph": [],
            "module_docstring": "A module.", "exports": [],
            "slices": [{
                "slice_id": f"{path}::{name}@{name[:6]}",
                "name": name.rsplit(".", 1)[-1], "qualname": name,
                "parent": name.rsplit(".", 1)[0] if "." in name else "",
                "parent_type": "class" if "." in name else "",
                "type": "function", "start_line": s, "end_line": e,
                "docstring": "", "decorators": [], "bases": [], "raises": [],
                "calls": [], "mutations": [], "signature": {"args": []},
                "component": {}, "density": {},
            } for name, s, e in slices],
        }],
        "layer_1_7_import_graph": [], "layer_1_8_entry_points": [],
        "layer_2_5_slice_dependency_graph": {}, "layer_2_6_execution_flow": {},
        "layer_2_7_patch_collision_risk": {}, "state_mutation_map": {},
        "layer_x_uncertainties": {},
    }


class RebuildCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.bundle_path = self.dir / "b.json"

    def build(self, slices, repo="demo"):
        self.bundle_path.write_text(json.dumps(bundle(slices)), encoding="utf-8")
        b = bts.TierStoreBuilder(self.dir / "store")
        try:
            return b.build(repo=repo, root=self.dir, bundle_path=self.bundle_path)
        finally:
            b.close()

    def rows(self, repo="demo") -> set[str]:
        con = sqlite3.connect(self.dir / "store" / "store.sqlite")
        try:
            return {r[0] for r in con.execute(
                "SELECT label FROM nodes WHERE repo=? AND tier=2", (repo,))}
        finally:
            con.close()


class TestRebuildRemovesWhatIsGone(RebuildCase):
    def test_a_renamed_symbol_does_not_leave_its_old_row(self) -> None:
        """The defect exactly: rename, rebuild, both names present."""
        self.build([("old_name", 1, 5)])
        self.assertEqual(self.rows(), {"old_name"})
        self.build([("new_name", 1, 5)])
        self.assertEqual(self.rows(), {"new_name"})

    def test_a_deleted_symbol_disappears(self) -> None:
        self.build([("keep", 1, 5), ("drop", 7, 9)])
        self.build([("keep", 1, 5)])
        self.assertEqual(self.rows(), {"keep"})

    def test_the_build_reports_what_it_dropped(self) -> None:
        """Silence here is how the store accumulated phantoms unnoticed."""
        self.build([("a", 1, 5), ("b", 7, 9), ("c", 11, 13)])
        out = self.build([("a", 1, 5)])
        self.assertEqual(out["rows_dropped"], 2)

    def test_an_unchanged_rebuild_drops_nothing(self) -> None:
        self.build([("a", 1, 5), ("b", 7, 9)])
        self.assertEqual(self.build([("a", 1, 5), ("b", 7, 9)])["rows_dropped"], 0)

    def test_clearing_one_repo_leaves_another_alone(self) -> None:
        """Rebuilding one repository must not empty its neighbour."""
        self.build([("mine", 1, 5)], repo="alpha")
        self.build([("theirs", 1, 5)], repo="beta")
        self.build([("mine2", 1, 5)], repo="alpha")
        self.assertEqual(self.rows("beta"), {"theirs"})
        self.assertEqual(self.rows("alpha"), {"mine2"})

    def test_edges_and_flow_are_cleared_with_the_nodes(self) -> None:
        """A dangling edge points at a node id that no longer resolves."""
        self.build([("a", 1, 5)])
        con = sqlite3.connect(self.dir / "store" / "store.sqlite")
        con.execute("INSERT OR REPLACE INTO edges VALUES (?,?,?,?,?,?)",
                    ("demo", "demo::slice::ghost", "demo::slice::a", "calls", 2, "X"))
        con.commit()
        con.close()
        self.build([("a", 1, 5)])
        con = sqlite3.connect(self.dir / "store" / "store.sqlite")
        left = con.execute("SELECT COUNT(*) FROM edges WHERE source_id LIKE '%ghost%'"
                           ).fetchone()[0]
        con.close()
        self.assertEqual(left, 0)


class TestOrphanFilePruning(RebuildCase):
    def test_a_node_json_without_a_row_is_removed(self) -> None:
        b = bts.TierStoreBuilder(self.dir / "store")
        try:
            (b.nodes_dir / "demo__slice__ghost.json").write_text("{}", encoding="utf-8")
            self.assertEqual(b.prune_orphan_files(set()), 1)
            self.assertFalse((b.nodes_dir / "demo__slice__ghost.json").exists())
        finally:
            b.close()

    def test_a_referenced_json_survives(self) -> None:
        b = bts.TierStoreBuilder(self.dir / "store")
        try:
            keep = "demo::slice::real"
            (b.nodes_dir / f"{bts.fs_name(keep)}.json").write_text("{}", encoding="utf-8")
            self.assertEqual(b.prune_orphan_files({keep}), 0)
            self.assertTrue((b.nodes_dir / f"{bts.fs_name(keep)}.json").exists())
        finally:
            b.close()


class TestSchemaMigration(unittest.TestCase):
    def test_a_missing_column_is_added_to_an_existing_table(self) -> None:
        """Adding to SCHEMA left every existing store unable to insert."""
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE nodes (node_id TEXT PRIMARY KEY, repo TEXT NOT NULL,"
                    " tier INTEGER NOT NULL, kind TEXT NOT NULL)")
        added = bts.migrate(con)
        cols = {r[1] for r in con.execute("PRAGMA table_info(nodes)")}
        self.assertIn("abstraction_level", cols)
        self.assertTrue(any("abstraction_level" in a for a in added))
        con.close()

    def test_migration_is_idempotent(self) -> None:
        con = sqlite3.connect(":memory:")
        con.executescript(bts.SCHEMA)
        bts.migrate(con)
        self.assertEqual(bts.migrate(con), [])
        con.close()

    def test_existing_data_survives_migration(self) -> None:
        """The reason to migrate rather than delete: observations cannot be
        recomputed from source."""
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE nodes (node_id TEXT PRIMARY KEY, repo TEXT NOT NULL,"
                    " tier INTEGER NOT NULL, kind TEXT NOT NULL, observed INTEGER)")
        con.execute("INSERT INTO nodes VALUES ('n1','r',2,'slice',1)")
        bts.migrate(con)
        self.assertEqual(
            con.execute("SELECT observed FROM nodes WHERE node_id='n1'").fetchone()[0], 1)
        con.close()

    def test_index_ddl_is_not_mistaken_for_a_column(self) -> None:
        """The CREATE INDEX statements follow the last table in one string."""
        con = sqlite3.connect(":memory:")
        con.executescript(bts.SCHEMA)
        for name in bts.migrate(con):
            self.assertNotIn("CREATE", name.upper())
        con.close()


class TestLevelsReachTheStore(RebuildCase):
    def test_a_method_is_stored_a_level_below_a_function(self) -> None:
        self.build([("free_fn", 1, 5), ("Holder.method", 7, 12)])
        con = sqlite3.connect(self.dir / "store" / "store.sqlite")
        got = dict(con.execute(
            "SELECT label, abstraction_level FROM nodes WHERE tier=2"))
        con.close()
        self.assertEqual(got["free_fn"], 3)
        self.assertEqual(got["method"], 4)

    def test_every_node_is_labelled(self) -> None:
        self.build([("a", 1, 5), ("B.c", 7, 12)])
        con = sqlite3.connect(self.dir / "store" / "store.sqlite")
        unlabelled = con.execute(
            "SELECT COUNT(*) FROM nodes WHERE abstraction_level IS NULL").fetchone()[0]
        con.close()
        self.assertEqual(unlabelled, 0)

    def test_the_qualified_name_is_stored_not_only_the_bare_one(self) -> None:
        self.build([("Holder.method", 7, 12)])
        con = sqlite3.connect(self.dir / "store" / "store.sqlite")
        got = con.execute("SELECT qualname FROM nodes WHERE label='method'").fetchone()[0]
        con.close()
        self.assertEqual(got, "Holder.method")


if __name__ == "__main__":
    unittest.main()
