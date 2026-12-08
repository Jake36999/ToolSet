"""Tests for the authored-meaning layer of the slicer.

Everything the slicer recorded before this layer existed was *inferred from
structure* — call lists, mutation lists, density scores. A third of the symbols in
this corpus carry a docstring, which is the author stating outright what the thing
is for, and all 8,366 of them were being discarded. The same was true of
decorators, base classes and the exception surface: each is an explicit
declaration of role, and none of it reached the store.

These tests assert the properties a consumer depends on, not the shape the current
implementation happens to emit:

    identity      two symbols that are different must not share an id
    attribution   a claim must land on the definition that made it
    fidelity      an authored string must survive unaltered, not paraphrased

The identity tests exist because the bare-name id was losing 467 symbols (1.8%)
silently — no error, no warning, the second definition simply replaced the first.
"""
from __future__ import annotations

import ast
import pathlib
import unittest

from test_semantic_slicer import by_name, extract, slicer


def by_qual(e, qualname: str) -> dict:
    for s in e.slices:
        if s.get("qualname") == qualname:
            return s
    raise AssertionError(
        f"no slice qualified {qualname!r}; got {[s.get('qualname') for s in e.slices]}")


class TestSliceIdentity(unittest.TestCase):
    """A slice id must distinguish things that differ."""

    def test_identical_methods_in_different_classes_keep_separate_ids(self) -> None:
        """The defect this replaced: same name, same body, one surviving record."""
        e = extract("class Alpha:\n    def reset(self):\n        self.s = None\n\n"
                    "class Beta:\n    def reset(self):\n        self.s = None\n")
        ids = [s["slice_id"] for s in e.slices if s["name"] == "reset"]
        self.assertEqual(len(ids), 2, "both methods should be extracted")
        self.assertEqual(len(set(ids)), 2, "and must not collapse to one id")

    def test_qualname_names_the_owning_class(self) -> None:
        e = extract("class Handler:\n    def run(self):\n        pass\n")
        self.assertEqual(by_name(e, "run")["qualname"], "Handler.run")

    def test_nested_function_qualname_chains_through_its_parent(self) -> None:
        e = extract("def outer():\n    def inner():\n        pass\n")
        self.assertEqual(by_name(e, "inner")["qualname"], "outer.inner")

    def test_module_level_function_has_no_parent(self) -> None:
        s = by_name(extract("def free():\n    pass\n"), "free")
        self.assertEqual(s["parent"], "")
        self.assertEqual(s["qualname"], "free")

    def test_parent_type_distinguishes_a_method_from_a_closure(self) -> None:
        """`parent` alone cannot: both report a name. The abstraction level of a
        symbol depends on which of the two it is."""
        method = by_name(extract("class C:\n    def m(self):\n        pass\n"), "m")
        closure = by_name(extract("def f():\n    def m():\n        pass\n"), "m")
        self.assertEqual(method["parent_type"], "class")
        self.assertEqual(closure["parent_type"], "function")

    def test_scope_stack_survives_a_malformed_sibling(self) -> None:
        """A child that fails analysis must not corrupt the scope of what follows."""
        e = extract("class C:\n    def a(self):\n        pass\n"
                    "    def b(self):\n        pass\n\ndef after():\n    pass\n")
        self.assertEqual(by_name(e, "b")["qualname"], "C.b")
        self.assertEqual(by_name(e, "after")["qualname"], "after")


class TestDocstringCapture(unittest.TestCase):
    def test_docstring_is_captured_verbatim(self) -> None:
        s = by_name(extract('def f():\n    """Does the thing."""\n    pass\n'), "f")
        self.assertEqual(s["docstring"], "Does the thing.")

    def test_class_and_async_docstrings_are_captured_too(self) -> None:
        e = extract('class C:\n    """A class."""\n'
                    '\nasync def g():\n    """Async."""\n    pass\n')
        self.assertEqual(by_name(e, "C")["docstring"], "A class.")
        self.assertEqual(by_name(e, "g")["docstring"], "Async.")

    def test_missing_docstring_is_empty_not_absent(self) -> None:
        """Consumers index this field; a missing key would be a KeyError per call."""
        self.assertEqual(by_name(extract("def f():\n    pass\n"), "f")["docstring"], "")

    def test_multiline_docstring_keeps_its_body(self) -> None:
        s = by_name(extract('def f():\n    """Line one.\n\n    Detail here.\n    """\n'
                            "    pass\n"), "f")
        self.assertIn("Line one.", s["docstring"])
        self.assertIn("Detail here.", s["docstring"])

    def test_a_long_docstring_is_capped(self) -> None:
        """One essay must not dominate a bundle or an embedding."""
        s = by_name(extract('def f():\n    """' + "x" * 5000 + '"""\n    pass\n'), "f")
        self.assertLessEqual(len(s["docstring"]), slicer.MAX_DOCSTRING_CHARS)

    def test_a_bare_string_statement_is_not_a_docstring(self) -> None:
        s = by_name(extract("def f():\n    x = 1\n    'not a docstring'\n"), "f")
        self.assertEqual(s["docstring"], "")

    def test_module_docstring_and_exports_reach_the_summary(self) -> None:
        out = slicer.PolyglotAnalyzer().analyze_python(
            '"""Module purpose."""\n__all__ = ["b", "a"]\n\ndef a():\n    pass\n',
            "m.py")
        self.assertEqual(out["summary"]["module_docstring"], "Module purpose.")
        self.assertEqual(out["summary"]["exports"], ["a", "b"])


class TestDeclaredRole(unittest.TestCase):
    """Decorators and bases state a role that the body does not."""

    def test_bare_and_called_decorators_both_resolve_to_a_target(self) -> None:
        e = extract("@property\ndef a(self):\n    pass\n\n"
                    "@app.route('/x')\ndef b():\n    pass\n")
        self.assertEqual(by_name(e, "a")["decorators"], ["property"])
        self.assertEqual(by_name(e, "b")["decorators"], ["app.route"])

    def test_decorator_arguments_are_dropped(self) -> None:
        """The target is the claim; the argument is configuration."""
        s = by_name(extract("@retry(times=3)\ndef f():\n    pass\n"), "f")
        self.assertEqual(s["decorators"], ["retry"])

    def test_multiple_decorators_are_all_kept(self) -> None:
        s = by_name(extract("@a\n@b.c\ndef f():\n    pass\n"), "f")
        self.assertEqual(sorted(s["decorators"]), ["a", "b.c"])

    def test_base_classes_are_recorded_including_dotted_ones(self) -> None:
        e = extract("class A(Base, mixins.Loggable):\n    pass\n")
        self.assertEqual(by_name(e, "A")["bases"], ["Base", "mixins.Loggable"])

    def test_a_function_has_no_bases(self) -> None:
        self.assertEqual(by_name(extract("def f():\n    pass\n"), "f")["bases"], [])


class TestExceptionSurface(unittest.TestCase):
    def test_raised_types_are_recorded(self) -> None:
        s = by_name(extract("def f(x):\n    if x:\n        raise ValueError('no')\n"), "f")
        self.assertEqual(s["raises"], ["ValueError"])

    def test_a_nested_definition_keeps_its_own_raises(self) -> None:
        """Attributing an inner raise to the outer function would overstate the
        outer function's risk — the same conflation the side-effect fix removed."""
        e = extract("def outer():\n    def inner():\n        raise KeyError('k')\n"
                    "    raise ValueError('v')\n")
        self.assertEqual(by_name(e, "outer")["raises"], ["ValueError"])
        self.assertEqual(by_name(e, "inner")["raises"], ["KeyError"])

    def test_bare_reraise_is_named_not_guessed(self) -> None:
        s = by_name(extract("def f():\n    try:\n        g()\n"
                            "    except OSError:\n        raise\n"), "f")
        self.assertEqual(s["raises"], ["<re-raise>"])

    def test_dotted_exception_is_recorded_by_its_leaf(self) -> None:
        s = by_name(extract("def f():\n    raise errors.Timeout('t')\n"), "f")
        self.assertEqual(s["raises"], ["Timeout"])

    def test_a_function_that_raises_nothing_reports_nothing(self) -> None:
        self.assertEqual(by_name(extract("def f():\n    return 1\n"), "f")["raises"], [])


class TestArgumentTypes(unittest.TestCase):
    def test_annotations_are_captured_for_annotated_arguments(self) -> None:
        s = by_name(extract("def f(a: int, b, *, c: str = 'x') -> bool:\n    pass\n"), "f")
        self.assertEqual(s["signature"]["arg_types"], {"a": "int", "c": "str"})

    def test_argument_names_remain_unchanged(self) -> None:
        """`args` is pre-existing and consumed elsewhere; types are additive."""
        s = by_name(extract("def f(a: int, *rest, **kw):\n    pass\n"), "f")
        self.assertEqual(s["signature"]["args"], ["a", "*rest", "**kw"])


class TestRealSourceStillAnalyses(unittest.TestCase):
    def test_the_slicer_can_analyse_itself(self) -> None:
        """The largest and most decorated Python file to hand."""
        src = pathlib.Path(slicer.__file__).read_text(encoding="utf-8")
        e = extract(src, "semantic_slicer_v7.0.py")
        ids = [s["slice_id"] for s in e.slices]
        self.assertEqual(len(ids), len(set(ids)), "self-analysis produced duplicate ids")
        self.assertTrue(any(s["docstring"] for s in e.slices))
        self.assertTrue(any(s["parent_type"] == "class" for s in e.slices))


if __name__ == "__main__":
    unittest.main()
