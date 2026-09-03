"""Tests for the runtime-evidence layer: what it records, and what it admits.

Runtime observation is the one thing in this store that is a *measurement* rather
than a reconstruction, so a claim it makes has to be exactly as strong as its
evidence. It was not: a file node inherited `observed=1` from having a slice that
ran, its `observed_fraction` was never computed, and `or 0` at the point of display
turned "not recorded" into `OBSERVED (0% of lines)` — asserting simultaneously that
the file ran and that none of it did, for all 311 observed files in the store.

Two properties are pinned down here:

    absence reads as absence   a missing measurement must never render as zero
    denominators are named     a file's fraction is statement coverage; a slice's
                               is executed lines over its whole span. The same
                               column holds both, so the unit is stated at display
                               rather than implied, and the two are never printed
                               as though they were comparable.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from code_intelligence import build_tier_store as bts
from code_intelligence import query_tier_store as qts
from code_intelligence import run_runtime_trace as rrt


class TestObservationDisplay(unittest.TestCase):
    """`describe_observation` is the whole reason the defect was visible."""

    def test_unobserved_says_so(self) -> None:
        self.assertEqual(qts.describe_observation({"observed": 0}),
                         "not observed in any traced run")

    def test_observed_without_a_fraction_does_not_claim_zero(self) -> None:
        """The defect. `0%` is a measurement; the truth was that none was taken."""
        got = qts.describe_observation({"observed": 1, "tier": 1,
                                        "observed_fraction": None})
        self.assertNotIn("0%", got)
        self.assertIn("not recorded", got)

    def test_a_genuine_zero_is_still_reportable(self) -> None:
        """0.0 is not None. A node measured at zero must still say zero."""
        got = qts.describe_observation({"observed": 1, "tier": 2,
                                        "observed_fraction": 0.0})
        self.assertIn("0%", got)

    def test_a_file_fraction_is_named_as_statements(self) -> None:
        got = qts.describe_observation({"observed": 1, "tier": 1,
                                        "observed_fraction": 0.43})
        self.assertIn("43%", got)
        self.assertIn("statements", got)

    def test_a_slice_fraction_is_named_as_lines(self) -> None:
        got = qts.describe_observation({"observed": 1, "tier": 2,
                                        "observed_fraction": 0.67})
        self.assertIn("67%", got)
        self.assertIn("lines", got)

    def test_the_two_tiers_do_not_read_as_the_same_quantity(self) -> None:
        """Both said '% of lines' before, inviting a comparison that is invalid."""
        f = qts.describe_observation({"observed": 1, "tier": 1, "observed_fraction": 0.5})
        s = qts.describe_observation({"observed": 1, "tier": 2, "observed_fraction": 0.5})
        self.assertNotEqual(f, s)


class UpgradeCase(unittest.TestCase):
    """Exercises `upgrade_confidences` against a temporary store."""

    REPO = "demo"

    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.store = self.dir / "store"
        self.store.mkdir()
        con = sqlite3.connect(self.store / "store.sqlite")
        con.executescript(bts.SCHEMA)
        con.close()
        self._saved = rrt.STORE
        rrt.STORE = self.store

    def tearDown(self) -> None:
        rrt.STORE = self._saved

    def add(self, rows) -> None:
        con = sqlite3.connect(self.store / "store.sqlite")
        for nid, tier, src, s, e, parent in rows:
            con.execute(
                "INSERT INTO nodes (node_id, repo, tier, kind, label, source_file,"
                " start_line, end_line, parent_id) VALUES (?,?,?,?,?,?,?,?,?)",
                (nid, self.REPO, tier, "file" if tier == 1 else "slice",
                 nid, src, s, e, parent))
        con.commit()
        con.close()

    def run_upgrade(self, files: dict) -> None:
        cov = self.dir / "coverage.json"
        cov.write_text(json.dumps({"files": files}), encoding="utf-8")
        rrt.upgrade_confidences(self.REPO, str(self.dir), cov, store_root=str(self.dir))

    def node(self, nid: str) -> sqlite3.Row:
        con = sqlite3.connect(self.store / "store.sqlite")
        con.row_factory = sqlite3.Row
        try:
            return con.execute("SELECT * FROM nodes WHERE node_id=?", (nid,)).fetchone()
        finally:
            con.close()


class TestFileFractionIsRecorded(UpgradeCase):
    def test_an_observed_file_gets_a_fraction(self) -> None:
        """The defect: this was left NULL for every file in the store."""
        self.add([("f1", 1, "a.py", None, None, None),
                  ("s1", 2, "a.py", 1, 4, "f1")])
        self.run_upgrade({"a.py": {"executed_lines": [1, 2, 3],
                                   "missing_lines": [7],
                                   "summary": {"covered_lines": 3,
                                               "num_statements": 4}}})
        f = self.node("f1")
        self.assertEqual(f["observed"], 1)
        self.assertIsNotNone(f["observed_fraction"])
        self.assertAlmostEqual(f["observed_fraction"], 0.75, places=3)

    def test_the_file_fraction_is_statement_coverage_not_span_coverage(self) -> None:
        """3 of 4 statements ran, but the slice's own span is 3 of 4 lines too —
        so the test uses a file whose two answers differ."""
        self.add([("f1", 1, "a.py", None, None, None),
                  ("s1", 2, "a.py", 1, 10, "f1")])
        self.run_upgrade({"a.py": {"executed_lines": [1, 2],
                                   "missing_lines": [3, 4, 5, 6, 7, 8],
                                   "summary": {"covered_lines": 2,
                                               "num_statements": 8}}})
        self.assertAlmostEqual(self.node("f1")["observed_fraction"], 0.25, places=3)
        # the slice saw 2 of its 10 span lines
        self.assertAlmostEqual(self.node("s1")["observed_fraction"], 0.2, places=3)

    def test_an_unobserved_file_gets_no_fraction(self) -> None:
        """A fraction on an unobserved node would be a claim without evidence."""
        self.add([("f1", 1, "a.py", None, None, None),
                  ("s1", 2, "a.py", 1, 4, "f1"),
                  ("f2", 1, "b.py", None, None, None)])
        self.run_upgrade({"a.py": {"executed_lines": [1],
                                   "summary": {"covered_lines": 1, "num_statements": 2}},
                          "b.py": {"executed_lines": [],
                                   "summary": {"covered_lines": 0, "num_statements": 5}}})
        f2 = self.node("f2")
        self.assertFalse(f2["observed"])
        self.assertIsNone(f2["observed_fraction"])

    def test_a_file_with_no_statements_is_not_claimed_as_covered(self) -> None:
        """coverage.py reports percent_covered 100.0 for an empty file; inheriting
        that would assert full coverage of something that cannot run."""
        self.add([("f1", 1, "empty.py", None, None, None),
                  ("s1", 2, "empty.py", 1, 2, "f1")])
        self.run_upgrade({"empty.py": {"executed_lines": [1],
                                       "summary": {"covered_lines": 0,
                                                   "num_statements": 0,
                                                   "percent_covered": 100.0}}})
        self.assertIsNone(self.node("f1")["observed_fraction"])

    def test_a_missing_summary_leaves_the_fraction_absent(self) -> None:
        """Older coverage output has no per-file summary. Absent, not zero."""
        self.add([("f1", 1, "a.py", None, None, None),
                  ("s1", 2, "a.py", 1, 4, "f1")])
        self.run_upgrade({"a.py": {"executed_lines": [1, 2]}})
        f = self.node("f1")
        self.assertEqual(f["observed"], 1)
        self.assertIsNone(f["observed_fraction"])

    def test_two_paths_resolving_to_one_file_are_summed_not_overwritten(self) -> None:
        """Coverage can report the same repo-relative file under two raw paths."""
        self.add([("f1", 1, "a.py", None, None, None),
                  ("s1", 2, "a.py", 1, 4, "f1")])
        # Chosen so the three candidate behaviours give three different answers:
        # summed 4/8 = 0.50, last-seen 3/4 = 0.75, first-seen 1/4 = 0.25.
        self.run_upgrade({
            "a.py": {"executed_lines": [1],
                     "summary": {"covered_lines": 1, "num_statements": 4}},
            "./a.py": {"executed_lines": [2],
                       "summary": {"covered_lines": 3, "num_statements": 4}},
        })
        self.assertAlmostEqual(self.node("f1")["observed_fraction"], 0.5, places=3)

    def test_no_node_ends_up_observed_with_a_zero_fraction(self) -> None:
        """The exact query that found the defect, run against a fresh store."""
        self.add([("f1", 1, "a.py", None, None, None),
                  ("s1", 2, "a.py", 1, 4, "f1")])
        self.run_upgrade({"a.py": {"executed_lines": [1, 2, 3],
                                   "summary": {"covered_lines": 3,
                                               "num_statements": 4}}})
        con = sqlite3.connect(self.store / "store.sqlite")
        bad = con.execute("SELECT COUNT(*) FROM nodes WHERE observed=1 "
                          "AND COALESCE(observed_fraction,0)=0").fetchone()[0]
        con.close()
        self.assertEqual(bad, 0)


if __name__ == "__main__":
    unittest.main()
