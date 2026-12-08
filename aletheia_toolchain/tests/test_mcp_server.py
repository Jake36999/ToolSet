"""Tests for the code-intelligence MCP surface.

This surface exists because the store had none. It indexed seven repositories,
held runtime observations nothing else had, and there was no way for a model to
reach any of it — so "the tools are never used in my workflows" was literally
true rather than a matter of habit.

The Resource-Library taught the shape of the failure to avoid: its agent surface
was equally good and equally unreachable, and its `tool_capabilities` payload
pre-answered every mistake an outside agent made against it. So the properties
pinned here are about *guidance and honesty* rather than plumbing:

    discoverability   every tool says when it is the right one to call
    staleness first   a store that no longer matches the tree says so before
                      it answers anything
    separation        a measurement and a reconstruction never merge into one
                      field, at the surface any more than in the schema
    absence           a missing id, an unreachable model and an empty result
                      each say what happened rather than returning a blank
"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from code_intelligence import levels, mcp_server


class Row(dict):
    """sqlite3.Row is not constructible; the shaping code only indexes by key."""
    def __missing__(self, key):  # noqa: D105
        return None


def row(**kw):
    base = dict(node_id="r::slice::x", repo="toolset", label="f", qualname="C.f",
                source_file="pkg/m.py", start_line=10, end_line=40,
                subsystem="pkg", abstraction_level=levels.MEMBER, descent_cost=31,
                risk_level=None, source_link=None, observed=0,
                observed_fraction=None, observation_stale=0)
    base.update(kw)
    return Row(base)


class TestDiscoverability(unittest.TestCase):
    """The failure this surface was built to avoid."""

    def test_every_tool_is_described_with_when_to_use_it(self) -> None:
        cap = mcp_server.tool_capabilities()
        described = {t["name"] for t in cap["tools"]}
        registered = set(mcp_server.TOOLS) - {"capabilities"}
        self.assertEqual(registered - described, set(),
                         "a registered tool with no use_when is a tool a model "
                         "has to guess at, which is how the wrong surface gets used")

    def test_no_tool_is_described_without_a_purpose(self) -> None:
        for t in mcp_server.tool_capabilities()["tools"]:
            self.assertTrue(t.get("purpose"), t["name"])
            self.assertTrue(t.get("use_when"), t["name"])

    def test_the_surface_declares_itself_read_only(self) -> None:
        """A build surface handed to a model is not safe; this one refuses to be."""
        self.assertTrue(mcp_server.tool_capabilities()["read_only"])
        self.assertNotIn("rebuild", mcp_server.TOOLS)
        self.assertNotIn("index", mcp_server.TOOLS)

    def test_the_notes_warn_against_merging_measurement_with_inference(self) -> None:
        notes = " ".join(mcp_server.tool_capabilities()["notes"]).lower()
        self.assertIn("observed", notes)
        self.assertIn("static", notes)


class TestResultShaping(unittest.TestCase):
    def test_a_result_states_its_level_and_size(self) -> None:
        out = mcp_server._describe_row(row())
        self.assertEqual(out["level"], "member")
        self.assertEqual(out["size"], "31 lines")
        self.assertEqual(out["lines"], "10-40")

    def test_an_unobserved_node_says_so_plainly(self) -> None:
        self.assertIn("never seen to run",
                      mcp_server._describe_row(row())["observed"])

    def test_an_observed_node_with_no_coverage_does_not_claim_zero(self) -> None:
        """The defect fixed on 2026-09-25: `or 0` turned a missing measurement
        into the assertion that none of the file ran."""
        out = mcp_server._describe_row(row(observed=1, observed_fraction=None))
        self.assertIn("coverage not recorded", out["observed"])
        self.assertNotIn("0%", out["observed"])

    def test_a_file_reports_statements_and_a_symbol_reports_lines(self) -> None:
        """Different denominators, so they are named rather than implied."""
        f = mcp_server._describe_row(
            row(abstraction_level=levels.FILE, observed=1, observed_fraction=0.8))
        s = mcp_server._describe_row(
            row(abstraction_level=levels.SYMBOL, observed=1, observed_fraction=0.8))
        self.assertIn("statements", f["observed"])
        self.assertIn("lines", s["observed"])

    def test_a_stale_observation_is_flagged_not_silently_trusted(self) -> None:
        out = mcp_server._describe_row(
            row(observed=1, observed_fraction=0.5, observation_stale=1))
        self.assertIn("STALE", out["observed"])

    def test_risk_is_a_separate_field_from_observation(self) -> None:
        out = mcp_server._describe_row(row(observed=1, observed_fraction=0.5,
                                           risk_level="HIGH"))
        self.assertEqual(out["risk"], "HIGH")
        self.assertNotIn("HIGH", out["observed"])


class TestAbsenceIsExplained(unittest.TestCase):
    def test_an_unknown_node_id_explains_why_ids_move(self) -> None:
        out = mcp_server.tool_get_node("nope::does::not::exist")
        self.assertIn("error", out)
        self.assertIn("renamed", out["error"].lower())

    def test_an_empty_search_does_not_imply_the_code_is_absent(self) -> None:
        """A store that does not contain something is not evidence it does not
        exist — which is exactly the wrong conclusion an agent drew from five
        confident, wrong results before the index was rebuilt."""
        out = mcp_server._search.__wrapped__ if hasattr(mcp_server._search, "__wrapped__") \
            else None
        # _search needs an embedding model; assert on the message it is built to
        # return rather than reaching for the network in a unit test.
        import inspect
        src = inspect.getsource(mcp_server._search)
        self.assertIn("may simply not contain it", src)
        self.assertIn("store_status", src)

    def test_an_unreachable_embedding_model_is_reported_not_swallowed(self) -> None:
        import inspect
        src = inspect.getsource(mcp_server._search)
        self.assertIn("no embedding model reachable", src)


class TestStatusLeadsWithStaleness(unittest.TestCase):
    def test_status_returns_a_verdict_a_model_can_act_on(self) -> None:
        out = mcp_server.tool_store_status()
        self.assertIn("verdict", out)
        self.assertIsInstance(out["nodes"], int)

    def test_the_verdict_names_the_command_a_person_must_run(self) -> None:
        """The surface is read-only, so when it is stale it has to hand the fix
        to a person rather than appearing able to apply it."""
        import inspect
        self.assertIn("pipeline", inspect.getsource(mcp_server.tool_store_status))

    def test_every_repo_reports_whether_it_is_current(self) -> None:
        for r in mcp_server.tool_store_status()["repos"]:
            self.assertIn("current", r)


class TestUntestedIsHonestAboutUnmeasured(unittest.TestCase):
    def test_a_non_traceable_repo_is_caveated_rather_than_called_dead(self) -> None:
        """`network_management` cannot be traced from this machine at all, so
        'never observed' there is an absence of measurement, not a finding."""
        import inspect
        src = inspect.getsource(mcp_server.tool_untested)
        self.assertIn("nothing was", src)
        self.assertIn("traceable", src)

    def test_tests_are_excluded_from_the_untested_list(self) -> None:
        import inspect
        self.assertIn("is_test", inspect.getsource(mcp_server.tool_untested))


class TestServerWiring(unittest.TestCase):
    def test_the_module_imports_without_the_mcp_sdk(self) -> None:
        """Every tool is a plain function so it can be tested without a server."""
        for name, fn in mcp_server.TOOLS.items():
            self.assertTrue(callable(fn), name)

    def test_results_are_capped(self) -> None:
        """An unbounded result set defeats the purpose: the surface exists to
        return less than reading the files would."""
        self.assertLessEqual(mcp_server.MAX_RESULTS, 50)


class TestBuildServerSurvivesAnSDKRename(unittest.TestCase):
    """Nothing called `build_server()` before 2026-09-26, and the day the `mcp`
    package moved 1.x to 2.x - `FastMCP` renamed to `MCPServer`, the old import
    path left behind as a stub that raises `ModuleNotFoundError` purely to
    explain the rename - it shipped broken for a full session and reported
    "fastmcp not installed" while both packages sat in site-packages with a
    working, differently-named replacement one import away.

    These pin the property a smoke test at connect time cannot: that a second
    SDK layout is actually tried, not merely mentioned in a docstring.
    """

    def test_the_installed_sdk_is_usable_right_now(self) -> None:
        """The environment ships mcp 2.x. If this fails, no session anywhere
        can reach this server - it is the one test in this file that matters
        most if it goes red."""
        server = mcp_server.build_server()
        self.assertIsNotNone(server, "build_server() returned None against the "
                             "currently installed SDK - see stderr for which "
                             "import paths were tried")

    def test_every_tool_is_actually_registered_on_the_server(self) -> None:
        server = mcp_server.build_server()
        registered = {t.name for t in server._tool_manager.list_tools()}
        self.assertEqual(registered, set(mcp_server.TOOLS))

    def test_a_stub_module_that_raises_on_import_is_treated_as_absent(self) -> None:
        """The exact mechanism of the failure: mcp 2.x's `mcp.server.fastmcp`
        is not missing, it exists and raises. `except ImportError` must catch
        that raise rather than needing a bare `except Exception`, because a
        bare except would also swallow a real bug inside a working import."""
        import types
        import unittest.mock as mock

        stub = types.ModuleType("mcp.server.fastmcp")

        def _raise(*a, **k):
            raise ModuleNotFoundError("renamed, see migration guide")
        stub.__getattr__ = _raise

        real_import = __import__

        def fake_import(name, *a, **k):
            if name == "mcp.server.fastmcp":
                raise ModuleNotFoundError("renamed, see migration guide")
            return real_import(name, *a, **k)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            cls, errors = mcp_server._server_class()
        self.assertIsNotNone(cls, "the next candidate in the chain should "
                             "still resolve")
        self.assertTrue(any("mcp.server.fastmcp" in e for e in errors))

    def test_when_every_candidate_fails_the_reason_names_each_one(self) -> None:
        """The old message ('fastmcp not installed') was uninformative even
        when true, and actively wrong once the SDK moved. A caller reading
        stderr should see three named attempts, not a guess."""
        import unittest.mock as mock

        real_import = __import__

        def fake_import(name, *a, **k):
            if name in ("mcp.server.fastmcp", "mcp.server.mcpserver", "fastmcp"):
                raise ImportError(f"{name} unavailable in this test")
            return real_import(name, *a, **k)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            cls, errors = mcp_server._server_class()
        self.assertIsNone(cls)
        self.assertEqual(len(errors), 3)
        for modpath in ("mcp.server.fastmcp", "mcp.server.mcpserver", "fastmcp"):
            self.assertTrue(any(modpath in e for e in errors), modpath)

    def test_build_server_prints_the_reasons_rather_than_a_generic_line(self) -> None:
        import io
        import unittest.mock as mock

        with mock.patch.object(mcp_server, "_server_class",
                               return_value=(None, ["a: broke", "b: broke"])):
            buf = io.StringIO()
            with mock.patch("sys.stderr", buf):
                result = mcp_server.build_server()
        self.assertIsNone(result)
        self.assertIn("a: broke", buf.getvalue())
        self.assertIn("b: broke", buf.getvalue())


class TestOrientation(unittest.TestCase):
    """Sessions start in the project being worked on, not in the tooling repo.

    A session in `F:/Mark-XLVIII-main` has no idea a cross-repository index
    exists, which repository it is standing in as far as that index is
    concerned, or whether the index still matches the tree - so it reads files
    to find out, which is the cost the store exists to remove.
    """

    def test_a_known_repo_root_is_recognised(self) -> None:
        from code_intelligence import config
        for slug, r in config.load_repos().items():
            if r.root.exists():
                self.assertEqual(mcp_server.tool_orient(str(r.root))["repo"], slug)
                return
        self.skipTest("no repository root reachable from here")

    def test_a_directory_inside_a_repo_resolves_to_that_repo(self) -> None:
        from code_intelligence import config
        for slug, r in config.load_repos().items():
            sub = r.root / "aletheia_toolchain"
            if sub.exists():
                self.assertEqual(mcp_server.tool_orient(str(sub))["repo"], slug)
                return
        self.skipTest("no nested directory reachable from here")

    def test_an_unknown_directory_says_what_is_indexed_instead(self) -> None:
        """Silence would read as 'nothing here to help you', which is wrong -
        a cross-repo search is still useful from anywhere."""
        out = mcp_server.tool_orient(str(Path(tempfile.mkdtemp())))
        self.assertIsNone(out["repo"])
        self.assertIn("indexes", out["note"])

    def test_orientation_reports_whether_the_index_is_current(self) -> None:
        from code_intelligence import config
        for slug, r in config.load_repos().items():
            if r.root.exists():
                self.assertIn("current", mcp_server.tool_orient(str(r.root)))
                return
        self.skipTest("no repository root reachable from here")

    def test_a_non_traceable_repo_explains_the_absence_of_runtime_data(self) -> None:
        """Otherwise 'no observations' reads as 'nothing runs', which is a
        finding rather than the absence of a measurement."""
        from code_intelligence import config
        for slug, r in config.load_repos().items():
            if r.root.exists() and not r.traceable:
                self.assertIn("not traceable",
                              mcp_server.tool_orient(str(r.root))["runtime"])
                return
        self.skipTest("no non-traceable repository reachable from here")

    def test_orient_is_advertised_with_the_others(self) -> None:
        names = {t["name"] for t in mcp_server.tool_capabilities()["tools"]}
        self.assertIn("orient", names)


if __name__ == "__main__":
    unittest.main()
