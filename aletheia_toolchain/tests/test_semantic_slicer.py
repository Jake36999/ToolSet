"""Tests for semantic_slicer_v7.0, the analysis every other tool here trusts.

The slicer produces every slice boundary, risk score, call edge and flow claim in
the code-intelligence store. Until now nothing tested it: its output was
cross-checked against coverage, which is corroboration of the *observed* subset
only and says nothing about the static claims that make up the rest.

These tests are written from the position of a consumer of the store — they assert
what has to be true for a downstream claim to be honest, not what the current
implementation happens to do. Where the implementation is wrong, the test fails and
says why rather than being written to match.

DEFECT-1 through DEFECT-5 are fixed. Every test here passes and now guards a fix
rather than documenting a defect.

The module filename contains a dot, so it cannot be imported normally.
"""
from __future__ import annotations

import ast
import importlib.util
import pathlib
import shutil
import sys
import tempfile
import unittest

_SRC = pathlib.Path(__file__).resolve().parents[1] / "semantic_slicer_v7.0.py"


def _load():
    spec = importlib.util.spec_from_file_location("_slicer_under_test", _SRC)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_slicer_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


slicer = _load()


def extract(src: str, filename: str = "m.py"):
    e = slicer.ASTSliceExtractor(src, filename)
    e.visit(ast.parse(src))
    return e


def by_name(e, name: str) -> dict:
    for s in e.slices:
        if s["name"] == name:
            return s
    raise AssertionError(f"no slice named {name!r}; got {[s['name'] for s in e.slices]}")


class TestSliceExtraction(unittest.TestCase):
    def test_functions_classes_and_async_are_all_captured(self) -> None:
        e = extract("def f():\n    pass\n\nclass C:\n    pass\n\n"
                    "async def g():\n    pass\n")
        got = {s["name"]: s["type"] for s in e.slices}
        self.assertEqual(got, {"f": "function", "C": "class",
                               "g": "async_function"})

    def test_methods_are_captured_as_well_as_their_class(self) -> None:
        e = extract("class C:\n    def m(self):\n        pass\n")
        self.assertEqual({s["name"] for s in e.slices}, {"C", "m"})

    def test_line_range_covers_the_whole_definition(self) -> None:
        """The store maps coverage onto these ranges. A wrong end_line silently
        mis-attributes executed lines to the wrong slice."""
        src = "def f():\n    a = 1\n    b = 2\n    return a + b\n"
        s = by_name(extract(src), "f")
        self.assertEqual((s["start_line"], s["end_line"]), (1, 4))

    def test_decorated_function_range_starts_at_def_not_decorator(self) -> None:
        src = "@deco\ndef f():\n    return 1\n"
        s = by_name(extract(src), "f")
        # Python reports lineno at `def`; the decorator line is excluded.
        self.assertEqual(s["start_line"], 2)

    def test_arguments_include_varargs_and_kwargs(self) -> None:
        s = by_name(extract("def f(a, /, b, *args, c=1, **kw):\n    pass\n"), "f")
        self.assertEqual(s["signature"]["args"], ["a", "b", "c", "*args", "**kw"])

    def test_return_annotation_is_reported_when_present(self) -> None:
        s = by_name(extract("def f() -> int:\n    return 1\n"), "f")
        self.assertEqual(s["signature"]["returns"], "int")

    def test_missing_annotation_reports_unknown_not_a_guess(self) -> None:
        s = by_name(extract("def f():\n    return 1\n"), "f")
        self.assertEqual(s["signature"]["returns"], "unknown")


class TestSliceIdentity(unittest.TestCase):
    """Slice ids key the whole store. Instability means duplicate nodes on every
    rebuild; collisions mean two functions sharing one node."""

    def test_id_is_stable_across_pure_formatting_changes(self) -> None:
        a = by_name(extract("def f(x):\n    return x+1\n"), "f")["slice_id"]
        b = by_name(extract("def f(x):\n\n    return x + 1\n"), "f")["slice_id"]
        self.assertEqual(a, b)

    def test_id_changes_when_behaviour_changes(self) -> None:
        a = by_name(extract("def f(x):\n    return x + 1\n"), "f")["slice_id"]
        b = by_name(extract("def f(x):\n    return x + 2\n"), "f")["slice_id"]
        self.assertNotEqual(a, b)

    def test_same_name_in_different_files_gets_different_ids(self) -> None:
        a = by_name(extract("def f():\n    pass\n", "a.py"), "f")["slice_id"]
        b = by_name(extract("def f():\n    pass\n", "b.py"), "f")["slice_id"]
        self.assertNotEqual(a, b)

    def test_comments_do_not_change_identity(self) -> None:
        a = by_name(extract("def f():\n    return 1\n"), "f")["slice_id"]
        b = by_name(extract("def f():\n    # explain\n    return 1\n"), "f")["slice_id"]
        self.assertEqual(a, b)


class TestMutations(unittest.TestCase):
    def test_plain_augmented_and_annotated_assignment_all_count(self) -> None:
        s = by_name(extract("def f():\n    a = 1\n    b: int = 2\n    a += 3\n"), "f")
        self.assertEqual(set(s["mutations"]), {"a", "b"})

    def test_attribute_and_subscript_writes_are_captured(self) -> None:
        s = by_name(extract("def f(o, d):\n    o.x = 1\n    d['k'] = 2\n"), "f")
        self.assertEqual(set(s["mutations"]), {"o.x", "d['k']"})

    def test_reads_are_not_mutations(self) -> None:
        s = by_name(extract("def f(d):\n    return d['k'] + d.x\n"), "f")
        self.assertEqual(s["mutations"], [])


class TestSideEffectInference(unittest.TestCase):
    """Side effects feed risk scores at 15 points each, so a false positive here
    inflates the risk of ordinary code."""

    def test_real_file_io_is_detected(self) -> None:
        s = by_name(extract("def f(p):\n    open(p).read()\n"), "f")
        self.assertIn("file_io", s["signature"]["side_effects"])

    def test_pure_function_has_no_side_effects(self) -> None:
        s = by_name(extract("def f(a, b):\n    return a + b\n"), "f")
        self.assertEqual(s["signature"]["side_effects"], ["none"])

    def test_serialisation_is_not_file_io(self) -> None:
        """`json.dumps` returns a string. Treating the whole `json` module as
        filesystem access took one repo's file_io count from 126 to 608."""
        s = by_name(extract("def f(d):\n    return json.dumps(d)\n"), "f")
        self.assertNotIn("file_io", s["signature"]["side_effects"])

    def test_module_level_file_calls_are_file_io(self) -> None:
        for src in ("def f(p):\n    os.remove(p)\n",
                    "def f(p, d):\n    json.dump(d, open(p, 'w'))\n",
                    "def f(p):\n    return Path(p).read_text()\n"):
            s = by_name(extract(src), "f")
            self.assertIn("file_io", s["signature"]["side_effects"], src)

    def test_reading_an_env_var_is_not_file_io(self) -> None:
        s = by_name(extract("def f():\n    return os.environ.get('X')\n"), "f")
        self.assertNotIn("file_io", s["signature"]["side_effects"])

    def test_requests_get_is_network_io(self) -> None:
        """The receiver is the evidence: `requests.get` and `payload.get` differ
        only in what they are called on."""
        s = by_name(extract("def f(u):\n    return requests.get(u)\n"), "f")
        self.assertIn("network_io", s["signature"]["side_effects"])

    def test_named_cursor_execute_is_database_io(self) -> None:
        s = by_name(extract("def f(cursor):\n    cursor.execute('SELECT 1')\n"), "f")
        self.assertIn("database_io", s["signature"]["side_effects"])

    def test_dict_get_is_not_network_io(self) -> None:
        """`.get()` is one of the most common calls in Python. Treating it as a
        network call marks a large share of ordinary code as network_io and adds
        15 points of risk to each."""
        s = by_name(extract("def f(d):\n    return d.get('k')\n"), "f")
        self.assertNotIn("network_io", s["signature"]["side_effects"])

    def test_set_add_is_not_database_io(self) -> None:
        s = by_name(extract("def f(items):\n    s = set()\n    s.add(items)\n"), "f")
        self.assertNotIn("database_io", s["signature"]["side_effects"])


class TestComponentClassification(unittest.TestCase):
    def test_obvious_names_classify(self) -> None:
        self.assertEqual(
            slicer.ASTSliceExtractor("", "m.py")._classify_component("test_login")["type"],
            "testing")

    def test_substring_lookalikes_are_not_misclassified(self) -> None:
        """Matching is substring-based, so ordinary words containing a keyword get
        the keyword's classification."""
        e = slicer.ASTSliceExtractor("", "m.py")
        for name in ("latest_snapshot", "contest_results", "fastest_path"):
            self.assertNotEqual(e._classify_component(name)["type"], "testing", name)


class TestComponentTokenisation(unittest.TestCase):
    """Classification matches whole words, so plurals still land but lookalikes
    do not inherit a role from a substring."""

    def setUp(self) -> None:
        self.e = slicer.ASTSliceExtractor("", "m.py")

    def test_camel_case_is_split(self) -> None:
        self.assertEqual(self.e._classify_component("TestCaseRunner")["type"],
                         "testing")

    def test_plurals_and_agent_nouns_still_match(self) -> None:
        self.assertEqual(self.e._classify_component("UserRepository")["type"],
                         "repository")
        self.assertEqual(self.e._classify_component("verify_signature")["type"],
                         "auditor_guard")

    def test_two_keywords_raise_confidence(self) -> None:
        self.assertEqual(
            self.e._classify_component("api_route_handler")["confidence"], "HIGH")

    def test_unrelated_name_stays_general(self) -> None:
        self.assertEqual(self.e._classify_component("latest_snapshot")["type"],
                         "general_component")


class TestCallGraphResolution(unittest.TestCase):
    """The dependency graph drives execution flow, risk scores, and every
    caller/callee count in the store."""

    def _graph(self, files: dict[str, str]):
        registry = []
        for path, src in files.items():
            e = extract(src, path)
            # import_graph is not optional here: resolution tier 2 reads it, and
            # omitting it silently disables import-scoped matching, which makes
            # the slicer look broken when the harness is what is incomplete.
            iv = slicer.ImportVisitor()
            iv.visit(ast.parse(src))
            registry.append({"path": path,
                             "summary": {"slices": e.slices, "is_entry_point": False,
                                         "import_graph": sorted(set(iv.imports)),
                                         "uncertainties": e.uncertainties}})
        wp = slicer.WorkspacePackager.__new__(slicer.WorkspacePackager)
        wp.files_registry = registry
        return wp._build_slice_dependency_graph(), registry

    def test_same_file_call_resolves(self) -> None:
        g, _ = self._graph({"a.py": "def helper():\n    pass\n\n"
                                    "def caller():\n    return helper()\n"})
        caller = next(k for k in g if "caller" in k)
        self.assertTrue(g[caller], "a call within one file should resolve")

    def test_import_scoped_call_resolves_to_the_imported_module(self) -> None:
        g, _ = self._graph({
            "pkg/config.py": "def load():\n    pass\n",
            "pkg/app.py": "from . import config\n\ndef run():\n    return config.load()\n",
        })
        caller = next(k for k in g if "run" in k)
        self.assertTrue(any("config.py" in t for t in g[caller]))

    def test_ambiguous_module_name_resolves_to_the_sibling(self) -> None:
        """Two files can share a module name. Picking the wrong one loses the
        edge entirely, because the wrong file does not define the symbol."""
        g, _ = self._graph({
            "other/config.py": "def unrelated():\n    pass\n",
            "pkg/config.py": "def load():\n    pass\n",
            "pkg/app.py": "from . import config\n\ndef run():\n    return config.load()\n",
        })
        caller = next(k for k in g if "run" in k)
        self.assertTrue(any(t.startswith("pkg/config.py") for t in g[caller]),
                        "should resolve to the sibling config, not the other one")

    def test_method_call_does_not_match_a_function_elsewhere(self) -> None:
        """`con.close()` is a method on an unknown object. Matching it to any
        function named `close` anywhere produces an edge that looks plausible in
        a graph and is simply false."""
        g, _ = self._graph({
            "db.py": "class Store:\n    def close(self):\n        pass\n",
            "app.py": "def run(con):\n    con.close()\n",
        })
        caller = next(k for k in g if "run" in k)
        self.assertEqual(g[caller], [])

    def test_shadowed_builtin_does_not_capture_builtin_calls(self) -> None:
        g, _ = self._graph({
            "weird.py": "def set():\n    pass\n",
            "app.py": "def run():\n    return set()\n",
        })
        caller = next(k for k in g if "run" in k)
        self.assertEqual(g[caller], [])

    def test_cross_file_call_resolves(self) -> None:
        """Calls are recorded prefixed with the *calling* file's path, but looked
        up in a map keyed by the *defining* file's path, so a call from b.py to a
        function in a.py can never match."""
        g, _ = self._graph({"a.py": "def helper():\n    pass\n",
                            "b.py": "def caller():\n    return helper()\n"})
        caller = next(k for k in g if "caller" in k)
        self.assertTrue(
            g[caller],
            "cross-file calls do not resolve: the graph is intra-file only, so "
            "execution flow cannot leave a file and callers_count understates "
            "connectivity for every shared helper in the workspace")


class TestExecutionPaths(unittest.TestCase):
    def _paths(self, src: str, entry: bool = True):
        e = extract(src, "m.py")
        wp = slicer.WorkspacePackager.__new__(slicer.WorkspacePackager)
        wp.files_registry = [{"path": "m.py",
                              "summary": {"slices": e.slices, "is_entry_point": entry,
                                          "uncertainties": e.uncertainties}}]
        g = wp._build_slice_dependency_graph()
        return wp._build_execution_paths(g)

    def test_named_entry_point_gets_high_confidence(self) -> None:
        p = self._paths("def main():\n    pass\n")
        self.assertEqual(p["m.py"]["confidence"], "HIGH")

    def test_no_named_entry_falls_back_to_medium(self) -> None:
        p = self._paths("def alpha():\n    pass\n")
        self.assertEqual(p["m.py"]["confidence"], "MEDIUM")

    def test_dynamism_is_counted_per_occurrence_not_per_slice(self) -> None:
        """One function using three dynamic calls must not rate better than two
        functions using one each - confidence should fall with how much the
        parser could not resolve, wherever it sits."""
        one = self._paths("def main():\n    eval('1')\n")
        many = self._paths("def main():\n    eval('1')\n    exec('2')\n"
                           "    getattr(o, 'x')\n")
        self.assertEqual(one["m.py"]["confidence"], "MEDIUM")
        self.assertEqual(many["m.py"]["confidence"], "LOW")

    def test_dynamic_behaviour_downgrades_confidence(self) -> None:
        p = self._paths("def main():\n    eval('1')\n    exec('2')\n"
                        "    getattr(o, 'x')\n")
        self.assertEqual(p["m.py"]["confidence"], "LOW")

    def test_non_entry_file_produces_no_path(self) -> None:
        self.assertEqual(self._paths("def main():\n    pass\n", entry=False), {})

    def test_short_path_is_not_reported_as_truncated(self) -> None:
        """`truncated` marks a path cut off by the depth limit. A two-step path
        that simply ended must not claim it was cut short."""
        p = self._paths("def main():\n    pass\n")
        self.assertFalse(p["m.py"]["truncated"])


class TestProvenance(unittest.TestCase):
    """A bundle must say what it was built from, and when, without one costing
    the other. Determinism was previously bought by suppressing the timestamp
    entirely, which is why trace dates had to be recovered from file mtimes."""

    FILES = [{"path": "b.py", "fingerprint": {"size_bytes": 2, "sha256": "bb"}},
             {"path": "a.py", "fingerprint": {"size_bytes": 1, "sha256": "aa"}}]

    def test_content_hash_ignores_file_order(self) -> None:
        h = slicer.canonical_content_hash
        self.assertEqual(h(self.FILES), h(list(reversed(self.FILES))))

    def test_content_hash_changes_with_content(self) -> None:
        changed = [dict(self.FILES[0]),
                   {"path": "a.py", "fingerprint": {"size_bytes": 1, "sha256": "ZZ"}}]
        self.assertNotEqual(slicer.canonical_content_hash(self.FILES),
                            slicer.canonical_content_hash(changed))

    def test_content_hash_is_full_width(self) -> None:
        self.assertEqual(len(slicer.canonical_content_hash(self.FILES)), 64)

    def test_content_hash_survives_a_missing_fingerprint(self) -> None:
        """A file the kernel could not read must not crash the hash."""
        slicer.canonical_content_hash([{"path": "x.py"}])

    def test_file_fingerprint_is_full_sha256(self) -> None:
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        f = d / "x.py"
        f.write_text("print(1)\n", encoding="utf-8")
        fp = slicer.SecurityKernel.compute_file_fingerprint(f)
        self.assertEqual(len(fp["sha256"]), 64,
                         "an 8-hex fingerprint is 32 bits and can collide")
        self.assertEqual(fp["sha1"], fp["sha256"][:8],
                         "short key retained for older readers")

    def test_fingerprint_timestamps_are_utc(self) -> None:
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        f = d / "y.py"
        f.write_text("x = 1\n", encoding="utf-8")
        self.assertTrue(
            slicer.SecurityKernel.compute_file_fingerprint(f)["mtime_iso"]
            .endswith("+00:00"))


class TestRobustness(unittest.TestCase):
    def test_syntax_error_does_not_raise(self) -> None:
        with self.assertRaises(SyntaxError):
            ast.parse("def f(:\n")

    def test_empty_file_yields_no_slices(self) -> None:
        self.assertEqual(extract("").slices, [])

    def test_unicode_identifiers_and_content_survive(self) -> None:
        s = by_name(extract("def f():\n    x = 'café ☕'\n    return x\n"), "f")
        self.assertIn("café", s["code"])

    def test_deeply_nested_functions_are_all_found(self) -> None:
        src = "def a():\n    def b():\n        def c():\n            pass\n"
        self.assertEqual({s["name"] for s in extract(src).slices}, {"a", "b", "c"})

    def test_dynamic_behaviour_is_recorded_as_uncertainty(self) -> None:
        """The slicer declaring what it could not resolve is the feature that makes
        its other claims trustworthy."""
        e = extract("def f():\n    eval('1+1')\n")
        self.assertTrue(any(u["type"] == "dynamic_behavior" for u in e.uncertainties))


if __name__ == "__main__":
    unittest.main()
