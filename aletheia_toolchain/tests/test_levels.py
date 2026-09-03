"""Tests for abstraction-level labelling.

The label exists because a result could not say what it was. A reader — or a model
given only the store — received a node id, a similarity score and a line range,
and had to open the file to learn whether it had been handed a 900-line module or
a four-line helper. That opening is the cost the store exists to reduce.

What these tests pin down is the distinction that makes the label worth having:
**level is not tier**. Tier says where a node is stored; level says what it is. They
agree for files and diverge for symbols, because a method inside a class sits one
level below a module-level function and the tier column has no way to say so.

They also pin down that a level is honest about missing information. `descent_cost`
returns 0 when the record cannot say, and 0 must not be mistaken for "this file
holds no symbols".
"""
from __future__ import annotations

import unittest

from code_intelligence import levels


def file_rec(src="core/db.py", slice_count=12):
    return {"kind": "file", "label": "db.py", "source": {"file": src},
            "metadata": {"slice_count": slice_count}}


def sym_rec(src="core/db.py", parent_type="", qualname="search",
            start=10, end=40):
    return {"kind": "slice", "label": qualname.rsplit(".", 1)[-1],
            "source": {"file": src, "start_line": start, "end_line": end},
            "metadata": {"parent_type": parent_type, "qualname": qualname}}


class TestLevelAssignment(unittest.TestCase):
    def test_a_file_is_the_file_level(self) -> None:
        self.assertEqual(levels.level_of(file_rec()), levels.FILE)

    def test_a_module_level_function_is_a_symbol(self) -> None:
        self.assertEqual(levels.level_of(sym_rec()), levels.SYMBOL)

    def test_a_method_is_a_member_one_level_below_a_function(self) -> None:
        """The distinction tier cannot express, and the reason level exists."""
        method = sym_rec(parent_type="class", qualname="Store.search")
        self.assertEqual(levels.level_of(method), levels.MEMBER)
        self.assertGreater(levels.level_of(method), levels.level_of(sym_rec()))

    def test_a_closure_is_a_symbol_not_a_member(self) -> None:
        """Nesting inside a function is not the same as belonging to a class."""
        closure = sym_rec(parent_type="function", qualname="outer.inner")
        self.assertEqual(levels.level_of(closure), levels.SYMBOL)

    def test_every_level_has_a_name(self) -> None:
        for lvl in (levels.REPO, levels.SUBSYSTEM, levels.FILE,
                    levels.SYMBOL, levels.MEMBER):
            self.assertNotEqual(levels.name(lvl), "unknown")

    def test_an_unknown_level_says_so_rather_than_guessing(self) -> None:
        self.assertEqual(levels.name(99), "unknown")

    def test_a_record_with_no_metadata_still_gets_a_level(self) -> None:
        """Records predating the slicer upgrade must not raise."""
        self.assertEqual(levels.level_of({"kind": "slice"}), levels.SYMBOL)


class TestDescentCost(unittest.TestCase):
    def test_a_file_costs_its_symbols(self) -> None:
        self.assertEqual(levels.descent_cost(file_rec(slice_count=12)), 12)

    def test_a_symbol_costs_its_lines_inclusive(self) -> None:
        self.assertEqual(levels.descent_cost(sym_rec(start=10, end=40)), 31)

    def test_a_one_line_symbol_costs_one_line(self) -> None:
        self.assertEqual(levels.descent_cost(sym_rec(start=7, end=7)), 1)

    def test_a_file_falls_back_to_counting_children(self) -> None:
        rec = {"kind": "file", "source": {"file": "a.py"},
               "metadata": {}, "children": ["a", "b", "c"]}
        self.assertEqual(levels.descent_cost(rec), 3)

    def test_unusable_line_numbers_give_zero_rather_than_raising(self) -> None:
        rec = sym_rec()
        rec["source"]["end_line"] = None
        self.assertEqual(levels.descent_cost(rec), 0)

    def test_the_unit_matches_the_level(self) -> None:
        """A cost without its unit is a number, not information."""
        self.assertEqual(levels.UNITS[levels.FILE], "symbols")
        self.assertEqual(levels.UNITS[levels.SYMBOL], "lines")


class TestSubsystem(unittest.TestCase):
    def test_two_directory_levels_are_used_when_available(self) -> None:
        self.assertEqual(levels.subsystem_of("a/b/c/d.py"), "a/b")

    def test_one_level_deep_uses_that_level(self) -> None:
        self.assertEqual(levels.subsystem_of("core/db.py"), "core")

    def test_a_root_file_is_named_root_not_left_blank(self) -> None:
        self.assertEqual(levels.subsystem_of("setup.py"), "(root)")

    def test_windows_separators_are_handled(self) -> None:
        self.assertEqual(levels.subsystem_of(chr(92).join(["a", "b", "c.py"])), "a/b")

    def test_it_agrees_with_the_subsystem_exporter(self) -> None:
        """Two implementations exist deliberately; they must not drift apart."""
        from code_intelligence import export_subsystems
        for path in ("a/b/c/d.py", "core/db.py", "setup.py", "x/y.py"):
            self.assertEqual(levels.subsystem_of(path),
                             export_subsystems.subsystem_of(path), path)


class TestAddress(unittest.TestCase):
    def test_a_member_address_reads_as_a_location(self) -> None:
        rec = sym_rec(src="actions/jarvis_memory.py", parent_type="class",
                      qualname="MemoryStore.search")
        self.assertEqual(levels.address(rec, "mark_xlviii"),
                         "mark_xlviii / actions / jarvis_memory.py / MemoryStore.search")

    def test_a_file_address_stops_at_the_file(self) -> None:
        self.assertEqual(levels.address(file_rec("core/db.py"), "toolset"),
                         "toolset / core / db.py")

    def test_no_empty_segments_appear(self) -> None:
        self.assertNotIn(" /  / ", levels.address({"kind": "file", "source": {}}, "r"))


class TestLabel(unittest.TestCase):
    def test_the_label_carries_every_field_the_store_writes(self) -> None:
        got = levels.label(sym_rec(parent_type="class", qualname="S.f"), "repo")
        self.assertEqual(
            set(got),
            {"abstraction_level", "level_name", "subsystem",
             "descent_cost", "descent_unit", "address"})

    def test_label_values_are_chroma_safe_scalars(self) -> None:
        """Chroma rejects None and nested values; every field must be a scalar."""
        for rec in (file_rec(), sym_rec(), {"kind": "slice"}):
            for key, val in levels.label(rec, "repo").items():
                self.assertIsInstance(val, (int, str), f"{key}={val!r}")

    def test_describe_cost_names_the_level_when_there_is_no_cost(self) -> None:
        rec = {"kind": "file", "source": {"file": "a.py"}, "metadata": {}}
        self.assertEqual(levels.describe_cost(rec), "file")

    def test_describe_cost_reads_as_a_phrase(self) -> None:
        self.assertEqual(levels.describe_cost(file_rec(slice_count=12)),
                         "file, 12 symbols")


class TestLevelsAreLabelsNotGates(unittest.TestCase):
    """The measured result this design rests on.

    A ladder that searched files then symbols within them scored 30.0% recall@10
    against flat search's 67.5%, found nothing flat search missed, and stayed
    behind at p = 0.013 even after its first stage was enriched. Nothing in the
    default retrieval path may therefore filter on level.
    """

    def test_the_query_builder_does_not_filter_by_level_unless_asked(self) -> None:
        from code_intelligence import query_tier_store

        class Args:
            tier = kind = risk = confidence = level = None
            observed = unobserved = fresh = entry_points = False
            no_tests = tests_only = False

        where = query_tier_store.build_where(Args())
        self.assertNotIn("abstraction_level", repr(where))

    def test_naming_a_level_does_filter(self) -> None:
        from code_intelligence import query_tier_store

        class Args:
            tier = kind = risk = confidence = None
            level = ["file"]
            observed = unobserved = fresh = entry_points = False
            no_tests = tests_only = False

        self.assertIn("abstraction_level", repr(query_tier_store.build_where(Args())))


if __name__ == "__main__":
    unittest.main()
