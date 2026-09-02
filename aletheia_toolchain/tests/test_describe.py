"""Tests for prose extraction — recovering what a file is *for*.

Every heuristic here decides whether a sentence gets published as a file's stated
purpose, so each failure mode is a wrong claim in a note rather than a crash:

  - reading our own generated reports back as "documentation" (circular)
  - quoting a navigation list or a shell command as a description
  - headlining a sentence that names the file while describing something else
  - reading a whole markdown table when one row was the answer

Nothing here generates text. If a file has no stated purpose the extractor must
say so, because an invented summary is worse than an admitted gap.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from code_intelligence import describe


class TestModulePurpose(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d, True)

    def _py(self, body: str, name: str = "m.py") -> Path:
        p = self.d / name
        p.write_text(body, encoding="utf-8")
        return p

    def test_first_paragraph_only(self) -> None:
        p = self._py('"""Route model calls.\n\nLonger rationale follows here.\n"""\n')
        self.assertEqual(describe.module_purpose(p), "Route model calls.")

    def test_absent_docstring_returns_none_not_a_guess(self) -> None:
        self.assertIsNone(describe.module_purpose(self._py("x = 1\n")))

    def test_unparseable_file_does_not_raise(self) -> None:
        self.assertIsNone(describe.module_purpose(self._py("def (:\n")))

    def test_documented_symbols_are_quoted_in_source_order(self) -> None:
        p = self._py('def a():\n    """First."""\n\n'
                     'def b():\n    pass\n\n'
                     'class C:\n    """Third."""\n')
        self.assertEqual(describe.symbol_docs(p), [("a", "First."), ("C", "Third.")])


class TestTableRowExtraction(unittest.TestCase):
    """`| path | purpose |` rows are the richest source of one-line purposes."""

    def test_row_yields_the_description_cell(self) -> None:
        row = "| `core/model_router.py` | OpenAI/local routing and fallback |"
        self.assertEqual(
            describe._table_row_purpose(row, "core/model_router.py"),
            "OpenAI/local routing and fallback")

    def test_non_table_line_is_ignored(self) -> None:
        self.assertIsNone(
            describe._table_row_purpose("see core/model_router.py", "core/model_router.py"))

    def test_separator_row_yields_nothing(self) -> None:
        self.assertIsNone(describe._table_row_purpose("| --- | --- |", "x.py"))


class TestDescriptiveness(unittest.TestCase):
    def test_a_navigation_list_is_not_a_description(self) -> None:
        s = ("## Community Hubs (Navigation) - dual_orchestrator.py - jarvis_canvas.py "
             "- jarvis_memory.py - model_registry.py - game_updater.py")
        self.assertFalse(describe.is_descriptive(s, "dual_orchestrator.py"))

    def test_a_shell_command_is_not_a_description(self) -> None:
        s = "python -m pytest tests/test_model_router.py -q --no-header"
        self.assertFalse(describe.is_descriptive(s, "test_model_router.py"))

    def test_real_prose_is_descriptive(self) -> None:
        s = ("Create `core/model_router.py` as the single text-generation boundary "
             "for every provider.")
        self.assertTrue(describe.is_descriptive(s, "core/model_router.py"))

    def test_a_bare_mention_carries_no_information(self) -> None:
        self.assertFalse(describe.is_descriptive("- core/model_router.py", "core/model_router.py"))


class TestAboutness(unittest.TestCase):
    """Naming a file is not describing it."""

    def test_table_rows_are_always_about_the_file(self) -> None:
        self.assertTrue(describe.is_about({"kind": "table", "says": "anything"}, "x.py"))

    def test_subject_position_counts_as_about(self) -> None:
        m = {"kind": "prose",
             "says": "`core/model_router.py` is the single text-generation boundary."}
        self.assertTrue(describe.is_about(m, "core/model_router.py"))

    def test_incidental_late_mention_does_not(self) -> None:
        """The README's project attribution named mcp_server.py near the end and
        was headlined as its purpose."""
        m = {"kind": "prose",
             "says": ("Built on two open-source foundations under CC BY-NC 4.0, see "
                      "the licence file for the full terms, and wired through "
                      "core/mcp_server.py")}
        self.assertFalse(describe.is_about(m, "core/mcp_server.py"))


class TestGeneratedDocExclusion(unittest.TestCase):
    def test_our_own_graph_report_is_not_documentation(self) -> None:
        """Reading a report derived from the same source it describes, and
        presenting it as the author's account, is circular."""
        self.assertTrue(describe.is_generated_doc("# Graph Report - F:\\repo (2026)"))
        self.assertTrue(describe.is_generated_doc("Nodes (18): x\nCohesion: 0.15"))

    def test_ordinary_documentation_is_kept(self) -> None:
        self.assertFalse(describe.is_generated_doc(
            "# Architecture\n\nThe router is the single boundary for generation."))

    def test_tool_output_directories_are_skipped(self) -> None:
        self.assertIn("graphify-out", describe.SKIP_DIRS)


class TestDescribeEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "core").mkdir()
        (self.root / "core" / "router.py").write_text("def go():\n    pass\n",
                                                      encoding="utf-8")
        (self.root / "README.md").write_text(
            "| Path | Purpose |\n| --- | --- |\n"
            "| `core/router.py` | Routes calls to providers |\n", encoding="utf-8")

    def test_purpose_recovered_from_documentation(self) -> None:
        d = describe.describe(self.root, "core/router.py")
        self.assertIsNone(d["purpose"], "no module docstring in the file")
        self.assertEqual(d["headline"]["says"], "Routes calls to providers")
        self.assertFalse(d["undescribed"])

    def test_file_described_nowhere_is_reported_as_such(self) -> None:
        (self.root / "core" / "orphan.py").write_text("x = 1\n", encoding="utf-8")
        d = describe.describe(self.root, "core/orphan.py")
        self.assertTrue(d["undescribed"],
                        "an undescribed file is a finding, not an empty field")


class TestQuotedProseIsNotMarkup(unittest.TestCase):
    """Quoted text must read as written without acting as markup.

    Several of these tools write into an Obsidian vault, so their docstrings
    mention `[[wikilinks]]` — which became live links pointing at pages that do
    not exist the moment the docstring was quoted into a note.
    """

    def test_wikilink_syntax_in_quoted_prose_is_neutralised(self) -> None:
        out = describe._flat("resolve [[wikilinks]] in a note")
        self.assertNotIn("[[", out)
        self.assertIn("wikilinks", out)

    def test_ordinary_text_is_untouched_apart_from_whitespace(self) -> None:
        self.assertEqual(describe._flat("Routes   calls\nto providers"),
                         "Routes calls to providers")


class TestDocIndexEquivalence(unittest.TestCase):
    """The indexed path must be a pure optimisation.

    Reading each document once instead of once per file took one repository's
    export from 613 seconds to 4.4. A speedup that changes an answer is not a
    speedup, so equivalence is pinned rather than assumed.
    """

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "core").mkdir()
        for n in ("router.py", "store.py", "quiet.py"):
            (self.root / "core" / n).write_text("x = 1\n", encoding="utf-8")
        (self.root / "README.md").write_text(
            "| Path | Purpose |\n| --- | --- |\n"
            "| `core/router.py` | Routes calls to providers |\n"
            "| `core/store.py` | Persists results to disk |\n", encoding="utf-8")
        (self.root / "NOTES.md").write_text(
            "The `core/router.py` module owns every outbound provider call "
            "and is the only place retries happen.\n", encoding="utf-8")

    def test_indexed_and_per_file_agree(self) -> None:
        files = ["core/router.py", "core/store.py", "core/quiet.py"]
        idx = describe.DocIndex(self.root, files)
        for f in files:
            self.assertEqual(
                [(m["doc"], m["says"]) for m in idx.get(f)],
                [(m["doc"], m["says"]) for m in describe.doc_mentions(self.root, f)],
                f)

    def test_a_file_named_nowhere_has_no_mentions(self) -> None:
        idx = describe.DocIndex(self.root, ["core/quiet.py"])
        self.assertEqual(idx.get("core/quiet.py"), [])

    def test_mention_cap_is_respected(self) -> None:
        idx = describe.DocIndex(self.root, ["core/router.py"], limit=1)
        self.assertEqual(len(idx.get("core/router.py")), 1)

    def test_windows_separators_resolve(self) -> None:
        # Raw string: "core\router.py" contains a carriage return, not a path.
        idx = describe.DocIndex(self.root, ["core/router.py"])
        self.assertTrue(idx.get(r"core\router.py"))

class TestSelfNamingDocstrings(unittest.TestCase):
    """A docstring that opens with the file's own path states nothing.

    Published as a purpose it reads as a confident claim carrying no
    information, which is worse than an honest "not stated". Skipping that
    paragraph also *recovers* the real purpose sitting behind it - 22 files
    across two repositories had one.
    """

    def setUp(self) -> None:
        self.d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d, True)

    def _py(self, body: str, name: str = "physics.py") -> Path:
        p = self.d / name
        p.write_text(body, encoding="utf-8")
        return p

    DOC = '"""{first}\n\nSolves the field equations.\n"""\n'

    def test_path_only_first_paragraph_is_skipped(self) -> None:
        p = self._py(self.DOC.format(first="jax_scout/physics.py"))
        self.assertEqual(describe.module_purpose(p), "Solves the field equations.")

    def test_bare_name_first_paragraph_is_skipped(self) -> None:
        p = self._py(self.DOC.format(first="physics.py"))
        self.assertEqual(describe.module_purpose(p), "Solves the field equations.")

    def test_a_docstring_that_is_only_the_name_yields_nothing(self) -> None:
        self.assertIsNone(describe.module_purpose(self._py('"""physics.py"""\n')))

    def test_a_real_purpose_starting_with_the_name_is_kept(self) -> None:
        """Only a paragraph that is *nothing but* the name is discarded."""
        p = self._py('"""physics.py solves the field equations."""\n')
        self.assertEqual(describe.module_purpose(p),
                         "physics.py solves the field equations.")


if __name__ == "__main__":
    unittest.main()
