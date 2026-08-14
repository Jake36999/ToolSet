"""Cross-repository code intelligence: build, observe, index, publish.

A store covering every registered repository, held in three layers over one node
set. SQLite is canonical; per-node JSON carries openable source links; Chroma adds
similarity retrieval. Nothing here writes into a repository — the repositories are
the evidence, and derived artefacts live under `config.WORK`.

The design commitment that everything else follows from: **a measurement and a
reconstruction never share a field.** `observed` comes from coverage.py and means
a line ran. `flow_confidence` comes from static analysis and means the slicer could
reconstruct a path. Measured on this data they are near-orthogonal — HIGH-confidence
slices are observed 15.4% of the time versus 74.6% for MEDIUM — so collapsing them
into one "confidence" score would actively mislead.

Pipeline order (each step depends on the previous):

    1. gen_bundles              run the semantic slicer over each repository
    2. build_timestamp_snapshot chronology, then resolve_best_dates
    3. build_tier_store         bundles + dates -> store.sqlite + nodes/*.json
    4. run_runtime_trace        coverage.py -> observed / observed_fraction
    5. tag_nodes                is_test / is_dupe / in_worktree
    6. staleness                traced_at -> observation_stale (has observed expired?)
    7. build_vector_layer       per-repo Chroma collections
    8. export_obsidian          publish summaries into the vault

Two side tools, neither on the chain:

    benchmark_retrieval   does semantic search beat keyword search? (it does: 42.5%
                          vs 12.5% recall@1, McNemar p = 0.013)
    vault_audit           keep the vault to finished .md summaries; hide residue

Steps 3-8 are re-runnable; 4 and 7 are resumable. Run the whole chain with:

    python -m code_intelligence.pipeline --from build_tier_store

Query it with:

    python -m code_intelligence.query_tier_store \\
        "where session state is persisted" --repo mark_xlviii --observed --no-tests
"""

from .config import (
    ConfigError,
    Repo,
    collection_name,
    load_repos,
    repo,
    traceable_repos,
)

__all__ = [
    "ConfigError",
    "Repo",
    "collection_name",
    "load_repos",
    "repo",
    "traceable_repos",
]
