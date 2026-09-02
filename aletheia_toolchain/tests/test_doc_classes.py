"""Tests for document classification — which documents may state a purpose.

The classes come from the quantule_mapper document map, which sorts its corpus by
what a document *is*: a result log records one run, a design document records an
intention that may never have been executed, a static log is a point-in-time
snapshot, and external-theory content predates the live system by a year.

Quoting any of those as "what this file is for" states a plan, a snapshot or a
retired theory as a present fact. That is the measured-versus-reconstructed
conflation this store avoids everywhere else, and it was happening before the
classifier existed.

Conventions alone agree with the hand-drawn map on only 52% of 220 documents, and
96 of the disagreements are unsafely permissive. The explicit override map is what
makes that repository safe; the conventions are a floor for repositories that have
no map at all.
"""
from __future__ import annotations

import unittest

from code_intelligence import doc_classes


class TestConventions(unittest.TestCase):
    def test_result_logs(self) -> None:
        for p in ("docs/PHASE_D_C2_7_REDERIVATION_RESULTS.md",
                  "gravity_maturity/TG_B2_RESULTS.md",
                  "sweep_runs/TG_B2_FARFIELD/summary.md"):
            self.assertEqual(doc_classes.classify(p), "result-log", p)

    def test_design_documents(self) -> None:
        for p in ("docs/C2PRIME_CANONICAL_GEOMETRY_RFC.md",
                  "docs/TG_B3_FOUNDATIONS_DESIGN_CONTRACT.md"):
            self.assertEqual(doc_classes.classify(p), "rfc-design", p)

    def test_static_logs(self) -> None:
        for p in ("docs/CLAUDE_HANDOFF_20260715.md",
                  "docs/GRAVITY_LABEL_LEDGER.md",
                  "docs/00_CORPUS_COVERAGE_REGISTER.md"):
            self.assertEqual(doc_classes.classify(p), "static-log", p)

    def test_legacy_and_theory(self) -> None:
        self.assertEqual(
            doc_classes.classify("provenance_transcript_extraction/x.md"), "legacy")
        self.assertEqual(
            doc_classes.classify("theory_synthesis/irer_archive/00_MASTER.md"),
            "external-theory")

    def test_current_state_documents(self) -> None:
        for p in ("README.md", "STATUS.md", "docs/IRER_MASTER_HYPOTHESIS_CATALOG.md"):
            self.assertEqual(doc_classes.classify(p), "live-project", p)

    def test_unknown_is_unclassified_not_a_guess(self) -> None:
        self.assertEqual(doc_classes.classify("notes/thinking.md"), "unclassified")


class TestHeadlinePermission(unittest.TestCase):
    """Only current-state documents may supply a file's stated purpose."""

    def test_current_state_may_headline(self) -> None:
        self.assertTrue(doc_classes.may_headline("live-project"))

    def test_unclassified_may_headline(self) -> None:
        """The default for repositories with no convention at all; excluding it
        would silence them entirely."""
        self.assertTrue(doc_classes.may_headline("unclassified"))

    def test_intentions_and_snapshots_may_not(self) -> None:
        for cls in ("rfc-design", "static-log", "external-theory", "result-log",
                    "legacy"):
            self.assertFalse(doc_classes.may_headline(cls), cls)

    def test_superseded_material_is_excluded_entirely(self) -> None:
        self.assertTrue(doc_classes.excluded("legacy"))
        self.assertFalse(doc_classes.excluded("result-log"),
                         "a result log may still be quoted, just not as the purpose")


class TestOverrides(unittest.TestCase):
    def test_the_shipped_map_is_loadable_and_scoped(self) -> None:
        over = doc_classes._load_overrides()
        self.assertTrue(over, "the canvas-derived map should ship populated")
        self.assertTrue(all("::" in k for k in over),
                        "keys are repo-scoped: the same filename in two projects "
                        "is two different documents")

    def test_an_override_beats_the_convention(self) -> None:
        # Conventions read this as unclassified; the hand map knows it is theory.
        name = "IRER_MATHEMATICAL_PROOFS_AND_IDENTITIES.md"
        self.assertEqual(doc_classes.classify(name), "unclassified")
        self.assertEqual(doc_classes.classify(name, repo="quantule_mapper"),
                         "external-theory")

class TestVendoredDocumentation(unittest.TestCase):
    """Documentation belonging to a dependency describes someone else's code.

    Basenames collide across projects, so a vendored document was supplying the
    purpose for the wrong project's file entirely: `aletheia_tool_core/
    __init__.py` was described by a vendored note about `headroom/transforms/
    __init__.py`, and a network_management file by sozu-main's Rust LIFECYCLE.md.
    102 mentions across two repositories came from third-party trees.
    """

    def test_archive_extractions_are_vendored(self) -> None:
        for p in ("3rd-party-tools/awesome-claude-skills-master/x/README.md",
                  "Additional Services/wazuh-main/docs/ref.md",
                  "Wi-Fi Sensing/RuView-main/RuView-main/docs/adr/ADR-009.md"):
            self.assertTrue(doc_classes.is_vendored(p), p)

    def test_vendor_and_dependency_trees(self) -> None:
        for p in ("x/vendor/grpc/GOVERNANCE.md", "third_party_research/report.md",
                  "node_modules/pkg/README.md", "app/site-packages/lib/doc.md"):
            self.assertTrue(doc_classes.is_vendored(p), p)

    def test_our_own_documentation_is_not_vendored(self) -> None:
        for p in ("docs/architecture.md", "gravity_maturity/TG_B2_RESULTS.md",
                  "README.md", "docs/superpowers/plans/2026-07-23-x.md"):
            self.assertFalse(doc_classes.is_vendored(p), p)


class TestDirectoryConventions(unittest.TestCase):
    """Placement classifies as strongly as filename."""

    def test_plans_specs_and_adrs_are_designs(self) -> None:
        for p in ("docs/superpowers/plans/2026-07-23-mark-vram-admission.md",
                  "docs/superpowers/specs/2026-07-06-design.md",
                  "docs/adr/ADR-009-rvf-wasm.md"):
            self.assertEqual(doc_classes.classify(p), "rfc-design", p)

    def test_workflow_logs_are_static(self) -> None:
        self.assertEqual(doc_classes.classify("docs/workflow-log-2026-07-20.md"),
                         "static-log")


if __name__ == "__main__":
    unittest.main()
