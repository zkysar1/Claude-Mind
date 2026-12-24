"""test_guardrail_retire.py -  (asp-303, D1 Phase 2).

Pins the D1 guardrail cluster-retirement engine (core/scripts/guardrail_retire.py),
the guardrail instantiation of the shared cluster-refresh pattern whose reference
is tree_archive.py (D2).

  PURE (no WORLD_DIR - import the engine directly):
   - compute_cluster edge (i): empty-tags + unparseable-source guard in a LARGE
     category clusters to ITSELF only (signal A not standalone in a >floor
     category; no B; no C).
   - compute_cluster edge (ii): signal C uses the Jaccard FLOOR, not
     intersection-non-empty (the `ops-gotcha`-tag mega-cluster regression guard).
   - compute_cluster edge (iii): signal B parses the source-incident TOKEN, so two
     guards from `session-bravo-2026-04-17:...` cluster even when their full
     `source` strings differ after the prefix.
   - compute_cluster edge (iv): status != active guards are NEVER members.
   - category cohesion floor: signal A IS a standalone edge in a small category.
   - MAX_CLUSTER_SIZE fallback to B-only.
   - effective_relevance / staleness_days default to `created`; last_active_at /
     last_retrieved win when more recent.
   - _parse_source_incident_token (session prefix / g-/rb-/asp- ids / None).
   - _verdict_mutations keep|refresh|retire|revise mapping.

  guard-707 (item 6): doc_referenced EXCLUDES .history/ (the ~78x inflation).

  GATING (records= + repo_root= passed directly - no subprocess, no daemon):
   - apply retire on a doc-referenced guard refuses (HARD keep).
   - apply retire while DORMANT (retires_per_pass=0) refuses without --force.
   - apply retire on an ALLOWLISTED guard refuses even with --force.
   - apply retire --force emits a status->retired mutation; restore un-retires.

  INTEGRATION (subprocess + tmp world guardrails.jsonl, mirrors
  test_cluster_archival):
   - scan emits a stale ACTIVE candidate + its cluster + refresh-eligibility;
     skips the fresh sibling and the retired guard; dormant=True.

  g-115-11565 - the guard-707 doc-reference hard keep is SCOPED BY ORIGIN and
  carries an audited override (records= + repo_root= + world_dir= passed directly):
   - a frontier world counts every framework citation; a downstream world counts
     only the forged skills it registered; an unreadable role or registry keeps
     the full corpus (default-to-keep).
   - `--override-doc-ref` retires past the hard keep, leaves a retirement_reason
     naming the citing line, and bypasses nothing else.
   - the wrapper's executor loop (the real script against a stand-in writer) writes
     that audit BEFORE the status flip, SKIPS the flip when the audit write failed,
     and still runs every planned write when a writer reads stdin (guard-4527).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent          # core/scripts/tests
CORE_SCRIPTS = SCRIPT_DIR.parent                       # core/scripts
PROJECT_ROOT = CORE_SCRIPTS.parent.parent              # repo root
for p in (str(CORE_SCRIPTS), str(PROJECT_ROOT), str(SCRIPT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import guardrail_retire as gr  # noqa: E402 (pure helpers import nothing from _paths)
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

ENGINE_PY = CORE_SCRIPTS / "guardrail_retire.py"
PYTHON = sys.executable
TODAY_ISO = "2026-06-25"


def _g(gid, category, source="", tags=None, status="active",
       created="2024-01-01", last_retrieved=None, last_active_at=None,
       last_relevant_at=None):
    """Build a guardrail record fixture."""
    util = {"times_active": 0}
    if last_retrieved is not None:
        util["last_retrieved"] = last_retrieved
    if last_active_at is not None:
        util["last_active_at"] = last_active_at
    rec = {"id": gid, "category": category, "source": source,
           "tags": tags or [], "status": status, "created": created,
           "utilization": util}
    if last_relevant_at is not None:
        rec["last_relevant_at"] = last_relevant_at
    return rec


@pytest.fixture(autouse=True)
def _frontier_world_by_default(tmp_path_factory, monkeypatch):
    """The doc-reference corpus is scoped by THIS world's `self_role` ().
    Pin a frontier world so no test here depends on the role of the box it runs on;
    a test that wants another role passes its own `world_dir=`."""
    try:
        import _paths
    except Exception:   # unresolved world: the engine itself falls back to the full corpus
        return
    world = tmp_path_factory.mktemp("frontier-world")
    (world / "config").mkdir()
    (world / "config" / "compatibility.yaml").write_text("self_role: frontier\n",
                                                          encoding="utf-8")
    monkeypatch.setattr(_paths, "WORLD_DIR", world)


# ---------------------------------------------------------------------------
# PURE - source-incident token parsing (signal B)
# ---------------------------------------------------------------------------

def test_parse_source_incident_token():
    p = gr._parse_source_incident_token
    assert p("session-bravo-2026-04-17: capability-gate.py ...") == "session-bravo-2026-04-17"
    assert p("g-115-348") == "g-115-348"
    assert p("g-115-348: some trailing text") == "g-115-348"
    assert p("rb-774 follow-up") == "rb-774"
    assert p("asp-303 design") == "asp-303"
    assert p("free text with no token") is None
    assert p("") is None
    assert p(None) is None


# ---------------------------------------------------------------------------
# PURE - compute_cluster edge cases (the Section 1 testable contract)
# ---------------------------------------------------------------------------

def test_cluster_edge_i_large_category_lonely_guard():
    """Empty tags + unparseable source in a LARGE category -> cluster = itself.

    45 guards in 'framework-architecture' (> cohesion floor 40) all with empty
    tags + free-text source => signal A is NOT a standalone edge, no B, no C."""
    records = {f"guard-{i}": _g(f"guard-{i}", "framework-architecture",
                                source="free text", tags=[])
               for i in range(45)}
    cluster = gr._compute_cluster_pure("guard-0", records,
                                       category_cohesion_floor=40,
                                       tag_jaccard_floor=0.5, max_cluster_size=30)
    assert cluster == {"guard-0"}


def test_cluster_edge_ii_jaccard_floor_not_intersection():
    """Signal C requires Jaccard >= floor, NOT a non-empty intersection.

    `b` shares only the ubiquitous `ops-gotcha` tag (Jaccard 1/7 < 0.5) -> excluded.
    `d` has full tag overlap (Jaccard 1.0) -> included. Different categories so A
    contributes nothing; sources unparseable so B contributes nothing."""
    records = {
        "a": _g("a", "cat-A", tags=["ops-gotcha", "deploy", "ci", "retry"]),
        "b": _g("b", "cat-B", tags=["ops-gotcha", "tree", "memory", "x"]),
        "d": _g("d", "cat-D", tags=["ops-gotcha", "deploy", "ci", "retry"]),
    }
    cluster = gr._compute_cluster_pure("a", records,
                                       category_cohesion_floor=40,
                                       tag_jaccard_floor=0.5, max_cluster_size=30)
    assert cluster == {"a", "d"}   # b below floor, d at Jaccard 1.0


def test_cluster_edge_iii_signal_b_incident_token():
    """Signal B parses the incident token: two guards from the same
    session-prefix cluster even when full source strings differ after it."""
    records = {
        "a": _g("a", "cat-A", source="session-bravo-2026-04-17: gate fail-open"),
        "b": _g("b", "cat-B", source="session-bravo-2026-04-17: different tail text"),
        "c": _g("c", "cat-C", source="session-zeta-2026-05-01: unrelated"),
    }
    cluster = gr._compute_cluster_pure("a", records,
                                       category_cohesion_floor=40,
                                       tag_jaccard_floor=0.5, max_cluster_size=30)
    assert cluster == {"a", "b"}   # c has a different incident token


def test_cluster_edge_iv_inactive_never_member():
    """status != active guards are excluded from membership (callers pre-filter,
    and the pure function operates only on the records dict it is handed)."""
    records = {
        "a": _g("a", "small-cat"),
        "b": _g("b", "small-cat"),
    }  # an inactive guard is simply not in the active-filtered dict
    cluster = gr._compute_cluster_pure("a", records,
                                       category_cohesion_floor=40)
    assert cluster == {"a", "b"}   # both active, small category -> signal A standalone
    # And a guard absent from the dict (e.g. filtered out as retired) is never added.
    assert "retired-guard" not in cluster


def test_cluster_cohesion_floor_small_category_signal_a_standalone():
    """In a SMALL category (< floor) signal A clusters siblings standalone."""
    records = {
        "a": _g("a", "deploy"),
        "b": _g("b", "deploy"),
        "c": _g("c", "other"),
    }
    cluster = gr._compute_cluster_pure("a", records, category_cohesion_floor=40)
    assert cluster == {"a", "b"}   # c is a different category


def test_cluster_max_size_fallback_to_b_only():
    """A cluster blowing past MAX_CLUSTER_SIZE falls back to B-only.

    50 guards share a small category (signal A standalone would cluster all 50 >
    cap 30). Fallback to B-only: only guards sharing the candidate's incident
    token remain. `a` and `b` share token g-1-1; the rest have none."""
    records = {f"n{i}": _g(f"n{i}", "deploy", source="free text") for i in range(50)}
    records["a"] = _g("a", "deploy", source="g-1-1: x")
    records["b"] = _g("b", "deploy", source="g-1-1: y")
    cluster = gr._compute_cluster_pure("a", records, category_cohesion_floor=40,
                                       max_cluster_size=30)
    assert cluster == {"a", "b"}


# ---------------------------------------------------------------------------
# PURE - relevance / staleness
# ---------------------------------------------------------------------------

def test_effective_relevance_defaults_to_created():
    today = date(2026, 6, 25)
    # No last_retrieved / last_active_at / last_relevant_at -> falls back to created.
    n1 = _g("g1", "cat", created="2025-01-01")
    assert gr.staleness_days(n1, today) == (today - date(2025, 1, 1)).days
    # last_retrieved wins when more recent than created.
    n2 = _g("g2", "cat", created="2024-01-01", last_retrieved="2026-06-20")
    assert gr.staleness_days(n2, today) == 5
    # last_active_at counts as demonstrated relevance.
    n3 = _g("g3", "cat", created="2024-01-01", last_active_at="2026-06-24")
    assert gr.staleness_days(n3, today) == 1
    # last_relevant_at (explicit) wins over created.
    n4 = _g("g4", "cat", created="2024-01-01", last_relevant_at="2026-06-01")
    assert gr.staleness_days(n4, today) == 24


def test_effective_relevance_none_when_no_signal():
    today = date(2026, 6, 25)
    n = {"id": "g", "category": "c", "status": "active", "utilization": {}}
    # No created, no dates at all -> None (default-to-keep, never eligible).
    assert gr.effective_relevance(n) is None
    assert gr.staleness_days(n, today) is None


# ---------------------------------------------------------------------------
# PURE - verdict -> mutation plan
# ---------------------------------------------------------------------------

def test_verdict_mutations_keep_refresh_retire_revise():
    muts, acts = gr._verdict_mutations("g1", "keep", ["g1"], TODAY_ISO)
    assert muts == [{"id": "g1", "field": "last_relevant_at", "value": TODAY_ISO}]
    assert acts == []

    muts, acts = gr._verdict_mutations("g1", "refresh", ["g1", "g2", "g3"], TODAY_ISO)
    assert {m["id"] for m in muts} == {"g1", "g2", "g3"}
    assert all(m["field"] == "last_relevant_at" and m["value"] == TODAY_ISO for m in muts)

    muts, acts = gr._verdict_mutations("g1", "retire", ["g1"], TODAY_ISO)
    assert muts == [{"id": "g1", "field": "status", "value": "retired"}]

    muts, acts = gr._verdict_mutations("g1", "revise", ["g1"], TODAY_ISO, reason="renamed script")
    assert muts == [{"id": "g1", "field": "last_relevant_at", "value": TODAY_ISO}]
    assert acts and acts[0]["type"] == "file_revise_goal" and acts[0]["guard_id"] == "g1"


# ---------------------------------------------------------------------------
# guard-707 doc-reference pre-gate - .history/ EXCLUSION (item 6)
# ---------------------------------------------------------------------------

def test_doc_referenced_excludes_history(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".claude" / "rules").mkdir(parents=True)
    (repo / "core" / "config").mkdir(parents=True)
    (repo / "world" / ".history").mkdir(parents=True)
    (repo / "CLAUDE.md").write_text("references guard-999 here", encoding="utf-8")
    # guard-888 lives ONLY in a .history snapshot -> must NOT count (the ~78x guard).
    (repo / "world" / ".history" / "snap.md").write_text("old copy citing guard-888",
                                                         encoding="utf-8")

    ref, files = gr.doc_referenced("guard-999", repo_root=repo)
    assert ref is True and any("CLAUDE.md" in f for f in files)

    ref2, files2 = gr.doc_referenced("guard-888", repo_root=repo)
    assert ref2 is False and files2 == []   # excluded because only in .history/

    ref3, _ = gr.doc_referenced("guard-777", repo_root=repo)
    assert ref3 is False                      # not present anywhere


def test_doc_referenced_word_boundary_prefix_collision(tmp_path):
    """: a low-ID guard must NOT substring-match a prefix-colliding
    higher-ID guard. Before the word-boundary fix, doc_referenced("guard-14")
    returned True against a corpus citing only guard-147 (raw `needle in text`),
    permanently shielding low-ID guards (guard-1..99) from retirement even when
    genuinely dormant. The fix uses a word-boundary regex; this test fails on the
    old substring match and passes on the new one."""
    repo = tmp_path / "repo"
    (repo / ".claude" / "rules").mkdir(parents=True)
    (repo / "core" / "config").mkdir(parents=True)
    (repo / ".claude" / "rules" / "probe.md").write_text(
        "cited: guard-147 only", encoding="utf-8")
    (repo / "CLAUDE.md").write_text("see guard-22.", encoding="utf-8")

    # The genuinely-cited IDs still match across boundary types (space, '.').
    assert gr.doc_referenced("guard-147", repo_root=repo)[0] is True
    assert gr.doc_referenced("guard-22", repo_root=repo)[0] is True

    # The prefix-colliding low IDs must NOT match (the regression the fix closes).
    ref14, files14 = gr.doc_referenced("guard-14", repo_root=repo)
    assert ref14 is False and files14 == []   # guard-14 vs guard-147: (?![0-9]) blocks it
    assert gr.doc_referenced("guard-1", repo_root=repo)[0] is False   # vs guard-147
    assert gr.doc_referenced("guard-2", repo_root=repo)[0] is False   # vs guard-22


# ---------------------------------------------------------------------------
# GATING - apply / restore (records= + repo_root= passed; no subprocess)
# ---------------------------------------------------------------------------

_DORMANT_CFG = dict(gr._DEFAULTS)  # retires_per_pass=0 -> dormant


def _empty_repo(tmp_path):
    """A repo root with the doc-ref targets present but EMPTY (no guard cited)."""
    repo = tmp_path / "repo"
    (repo / ".claude" / "rules").mkdir(parents=True)
    (repo / "core" / "config").mkdir(parents=True)
    (repo / "CLAUDE.md").write_text("no guard ids here", encoding="utf-8")
    return repo


def test_apply_retire_dormant_refused(tmp_path):
    records = {"g1": _g("g1", "cat")}
    out = gr.apply("g1", "retire", records=records, cfg=dict(_DORMANT_CFG),
                   repo_root=_empty_repo(tmp_path), today=date(2026, 6, 25))
    assert out["ok"] is False and out["error"] == "dormant"


def test_apply_retire_force_emits_status_flip(tmp_path):
    records = {"g1": _g("g1", "cat")}
    out = gr.apply("g1", "retire", records=records, cfg=dict(_DORMANT_CFG),
                   repo_root=_empty_repo(tmp_path), force=True, today=date(2026, 6, 25))
    assert out["ok"] is True
    assert out["mutations"] == [{"id": "g1", "field": "status", "value": "retired"}]


def test_apply_retire_doc_referenced_hard_keep(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".claude" / "rules").mkdir(parents=True)
    (repo / "CLAUDE.md").write_text("load-bearing guard-keepme", encoding="utf-8")
    records = {"guard-keepme": _g("guard-keepme", "cat")}
    out = gr.apply("guard-keepme", "retire", records=records, cfg=dict(_DORMANT_CFG),
                   repo_root=repo, force=True, today=date(2026, 6, 25))
    # Even with --force, a doc-referenced guard is HARD-kept (guard-707).
    assert out["ok"] is False and out["error"] == "doc_referenced_hard_keep"


def test_apply_retire_allowlisted_refused(tmp_path):
    cfg = dict(_DORMANT_CFG)
    cfg["allowlist"] = ["g1"]
    records = {"g1": _g("g1", "cat")}
    out = gr.apply("g1", "retire", records=records, cfg=cfg,
                   repo_root=_empty_repo(tmp_path), force=True, today=date(2026, 6, 25))
    assert out["ok"] is False and out["error"] == "allowlisted"


def test_apply_keep_and_refresh_not_gated(tmp_path):
    # keep/refresh are non-destructive: they run even while dormant, no doc-gate.
    records = {"g1": _g("g1", "deploy"), "g2": _g("g2", "deploy")}
    keep = gr.apply("g1", "keep", records=records, cfg=dict(_DORMANT_CFG),
                    today=date(2026, 6, 25))
    assert keep["ok"] is True and keep["mutations"][0]["field"] == "last_relevant_at"
    refresh = gr.apply("g1", "refresh", records=records, cfg=dict(_DORMANT_CFG),
                       today=date(2026, 6, 25))
    # small category -> cluster {g1,g2} both refreshed
    assert refresh["ok"] is True and {m["id"] for m in refresh["mutations"]} == {"g1", "g2"}


def test_restore_un_retires():
    records = {"g1": _g("g1", "cat", status="retired")}
    out = gr.restore("g1", records=records)
    assert out["ok"] is True
    assert out["mutations"] == [{"id": "g1", "field": "status", "value": "active"}]
    # restore on an active guard refuses.
    records2 = {"g1": _g("g1", "cat", status="active")}
    out2 = gr.restore("g1", records=records2)
    assert out2["ok"] is False and out2["error"] == "not_retired"


# ---------------------------------------------------------------------------
#  - the doc-reference hard keep is SCOPED BY ORIGIN, and an audited
# override leaves a record. A citation in promoted framework text names the
# FRONTIER world's record; a downstream world's guardrail store is its own, so
# the same bare id there is an unrelated local rule (guard-5545).
# ---------------------------------------------------------------------------

def _world(tmp_path, role="downstream", forged=("local-skill",), registry="valid",
           name="world"):
    """A tmp world dir: config/compatibility.yaml (self_role) + forged-skills.yaml.
    registry: valid | absent | broken | not-a-mapping. role=None writes no overlay."""
    w = tmp_path / name
    (w / "config").mkdir(parents=True)
    if role is not None:
        (w / "config" / "compatibility.yaml").write_text("self_role: %s\n" % role,
                                                          encoding="utf-8")
    if registry == "valid":
        body = ("skills:\n" + "".join("  %s:\n    triggers: []\n" % n for n in forged)
                if forged else "skills: {}\n")
        (w / "forged-skills.yaml").write_text(body, encoding="utf-8")
    elif registry == "broken":
        (w / "forged-skills.yaml").write_text("skills: [unclosed\n  - : :\n",
                                              encoding="utf-8")
    elif registry == "not-a-mapping":
        (w / "forged-skills.yaml").write_text("skills:\n  - alpha\n  - beta\n",
                                              encoding="utf-8")
    return w


def _collision_repo(tmp_path):
    """A promoted framework tree. guard-341 / guard-990 / guard-1951 / guard-555 are
    cited ONLY by text a downstream world received from upstream (or sits on disk
    unregistered); guard-424 is cited by a promoted skill AND by a forged skill the
    downstream world registered ('local-skill')."""
    repo = tmp_path / "repo"
    skills = repo / ".claude" / "skills"
    for name, text in (
        ("start", "Never relay the session id (guard-341).\nSee also guard-424.\n"),
        ("local-skill", "forged: true\nThe local rule is guard-424.\n"),
        ("unregistered-skill", "cites guard-555\n"),
    ):
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(text, encoding="utf-8")
    (repo / ".claude" / "rules").mkdir(parents=True)
    (repo / ".claude" / "rules" / "r.md").write_text("per guard-341 and guard-990\n",
                                                      encoding="utf-8")
    (repo / "core" / "config").mkdir(parents=True)
    (repo / "core" / "config" / "c.md").write_text("see guard-990\n", encoding="utf-8")
    (repo / "CLAUDE.md").write_text("see guard-1951\n", encoding="utf-8")
    return repo


def _retire(gid, repo, world, **kw):
    kw.setdefault("force", True)
    kw.setdefault("cfg", dict(_DORMANT_CFG))
    return gr.apply(gid, "retire", records={gid: _g(gid, "cat")}, repo_root=repo,
                    world_dir=world, today=date(2026, 6, 25), **kw)


def test_frontier_world_counts_every_framework_citation(tmp_path):
    """The dev origin: the cited id IS this world's record (outcome 2)."""
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="frontier")
    ref, files = gr.doc_referenced("guard-341", repo_root=repo, world_dir=world)
    assert ref is True
    assert set(files) == {".claude/skills/start/SKILL.md", ".claude/rules/r.md"}
    for gid in ("guard-990", "guard-1951", "guard-555"):
        assert gr.doc_referenced(gid, repo_root=repo, world_dir=world)[0] is True, gid
    out = _retire("guard-341", repo, world)
    assert out["ok"] is False and out["error"] == "doc_referenced_hard_keep"


def test_downstream_world_ignores_citations_in_promoted_framework_text(tmp_path):
    """Outcome 1: the same ids on a downstream world. Base skills, rules, CLAUDE.md and
    core/config name the frontier's records, so none of them protects a local record."""
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="downstream")
    for gid in ("guard-341", "guard-990", "guard-1951", "guard-555"):
        assert gr.doc_referenced(gid, repo_root=repo, world_dir=world) == (False, []), gid
    out = _retire("guard-341", repo, world)
    assert out["ok"] is True, out
    assert out["mutations"] == [{"id": "guard-341", "field": "status", "value": "retired"}]


def test_downstream_world_still_counts_a_citation_from_its_own_forged_skill(tmp_path):
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="downstream")
    ref, files = gr.doc_referenced("guard-424", repo_root=repo, world_dir=world)
    # the promoted start/SKILL.md citation of guard-424 is NOT counted; the local one is
    assert ref is True and files == [".claude/skills/local-skill/SKILL.md"]
    out = _retire("guard-424", repo, world)
    assert out["ok"] is False and out["error"] == "doc_referenced_hard_keep"
    assert out["doc_reference_files"] == [".claude/skills/local-skill/SKILL.md"]


@pytest.mark.parametrize("role,registry", [
    (None, "valid"),                 # no compatibility.yaml: the role is unreadable
    ("", "valid"),                   # the init-world default `self_role: ""`
    ("downstream", "absent"),        # role says downstream, no registry to read
    ("downstream", "broken"),        # registry does not parse
    ("downstream", "not-a-mapping"),  # registry parses but `skills:` is not a mapping
])
def test_unreadable_scope_inputs_keep_the_full_corpus(tmp_path, role, registry):
    """Default-to-keep: narrowing the corpus removes protection, so it happens only when
    BOTH the role and the registry read cleanly (the engine's invariant, g-303-31)."""
    repo = _collision_repo(tmp_path)
    world = _world(tmp_path, role=role, registry=registry)
    assert gr.doc_referenced("guard-341", repo_root=repo, world_dir=world)[0] is True


def test_downstream_world_with_an_empty_registry_has_an_empty_corpus(tmp_path):
    """A registry that parsed and lists no skill is NOT an unreadable one: nothing this
    world forged can cite its records (an empty set is not None)."""
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="downstream", forged=())
    assert gr.doc_referenced("guard-424", repo_root=repo, world_dir=world) == (False, [])


def test_registry_names_that_are_not_plain_directory_names_are_ignored(tmp_path):
    """A registry key is a directory name under .claude/skills, never a path: `..` must
    not reach a sibling directory, and a registered name with no directory is harmless."""
    repo = _collision_repo(tmp_path)
    (repo / ".claude" / "outside").mkdir()
    (repo / ".claude" / "outside" / "x.md").write_text("cites guard-777\n", encoding="utf-8")
    world = _world(tmp_path, role="downstream",
                   forged=("../outside", "ghost-skill", "local-skill"))
    assert gr.doc_referenced("guard-777", repo_root=repo, world_dir=world) == (False, [])
    assert gr.doc_referenced("guard-424", repo_root=repo, world_dir=world)[0] is True


def test_downstream_corpus_still_excludes_history(tmp_path):
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="downstream")
    hist = repo / ".claude" / "skills" / "local-skill" / ".history"
    hist.mkdir()
    (hist / "snap.md").write_text("old copy citing guard-888\n", encoding="utf-8")
    assert gr.doc_referenced("guard-888", repo_root=repo, world_dir=world) == (False, [])


def test_a_citation_in_a_world_convention_or_tree_node_is_a_hard_keep(tmp_path):
    """guard-7787: this world's conventions and knowledge tree cite its own records, so they
    count on every world, a downstream one included (g-378-19027). Backups and history
    snapshots are not live citations."""
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="downstream")
    node = world / "knowledge" / "tree" / "area"
    node.mkdir(parents=True)
    (world / "conventions" / ".history").mkdir(parents=True)
    (world / "conventions" / "c.md").write_text("Follow guard-600 here.\n", encoding="utf-8")
    (node / "n.md").write_text("per guard-601\n", encoding="utf-8")
    (world / "conventions" / "c.md.bak").write_text("guard-602\n", encoding="utf-8")
    (world / "conventions" / ".history" / "old.md").write_text("guard-603\n", encoding="utf-8")
    out = _retire("guard-600", repo, world)
    assert out["ok"] is False and out["error"] == "doc_referenced_hard_keep", out
    assert out["doc_reference_files"] == ["world/conventions/c.md"]
    assert out["doc_ref_corpus"]["world_files"] == 2
    assert gr.doc_referenced("guard-601", repo_root=repo, world_dir=world) == \
        (True, ["world/knowledge/tree/area/n.md"])
    for gid in ("guard-602", "guard-603"):
        assert _retire(gid, repo, world)["ok"] is True, gid


def test_scan_scopes_its_doc_reference_flags_and_reports_the_corpus(tmp_path):
    """scan() builds its own corpus; it must apply the same scope as apply(), and say which
    corpus it read so a narrowed run is never mistaken for a full one (guard-3252)."""
    repo = _collision_repo(tmp_path)
    records = {"guard-341": _g("guard-341", "cat", created="2024-01-01")}

    def run(world):
        return gr.scan(today=date(2026, 6, 25), cfg=dict(_DORMANT_CFG), records=records,
                       repo_root=repo, counters={}, world_dir=world)

    front = run(_world(tmp_path, role="frontier", name="w-front"))
    assert front["doc_ref_corpus"]["scope"] == "full"
    assert front["candidates"][0]["doc_referenced"] is True
    down = run(_world(tmp_path, role="downstream", name="w-down"))
    assert down["doc_ref_corpus"] == {"scope": "forged-skills", "files": 1, "world_files": 0}
    assert down["candidates"][0]["doc_referenced"] is False


def test_refusal_names_each_citing_line(tmp_path):
    """The hard keep still refuses on the frontier, and now says WHICH line cites the id so
    a reader can judge whether that line means this world's record."""
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="frontier")
    out = _retire("guard-341", repo, world)
    assert out["ok"] is False and out["error"] == "doc_referenced_hard_keep"
    assert out["citations_total"] == 2
    by_file = {c["file"]: c for c in out["citations"]}
    assert set(by_file) == {".claude/skills/start/SKILL.md", ".claude/rules/r.md"}
    start = by_file[".claude/skills/start/SKILL.md"]
    assert start["line"] == 1 and "guard-341" in start["excerpt"]
    assert "--override-doc-ref" in out["detail"]


def test_override_retires_past_the_hard_keep_and_records_the_citing_line(tmp_path):
    """Outcome 3: a collision-only refusal is passable without a raw status write, and
    the retirement carries an audit record naming the citing line."""
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="frontier")
    why = "the citation means the upstream record about session ids"
    out = _retire("guard-341", repo, world, doc_ref_override=why)
    assert out["ok"] is True, out
    muts = out["mutations"]
    assert muts[-1] == {"id": "guard-341", "field": "status", "value": "retired"}
    audit = [m for m in muts if m["field"] == "retirement_reason"]
    assert len(audit) == 1 and audit[0]["id"] == "guard-341"
    assert muts.index(audit[0]) < len(muts) - 1, "the audit must land before the status flip"
    assert why in audit[0]["value"]
    assert ".claude/skills/start/SKILL.md:1" in audit[0]["value"]
    assert out["doc_ref_override"]["justification"] == why
    assert out["doc_ref_override"]["citations_total"] == 2


def test_override_does_not_bypass_the_allowlist_or_the_dormancy_gate(tmp_path):
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="frontier")
    cfg = dict(_DORMANT_CFG)
    cfg["allowlist"] = ["guard-341"]
    out = _retire("guard-341", repo, world, cfg=cfg, doc_ref_override="why")
    assert out["ok"] is False and out["error"] == "allowlisted"
    out = _retire("guard-341", repo, world, force=False, doc_ref_override="why")
    assert out["ok"] is False and out["error"] == "dormant"


@pytest.mark.parametrize("blank", ["", "   ", "\n\t "])
@pytest.mark.parametrize("gid", ["guard-341", "guard-9999"])   # cited / not cited at all
def test_blank_override_is_a_loud_error(tmp_path, blank, gid):
    """A flag whose argument is empty must not degrade into the ordinary refusal (guard-6094):
    the caller asked for an override and gave no reason."""
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="frontier")
    out = _retire(gid, repo, world, doc_ref_override=blank)
    assert out["ok"] is False and out["error"] == "override_justification_required"


def test_override_value_is_one_line_and_tab_free(tmp_path):
    """guardrail-retire.sh ships each mutation as ONE tab-separated line, so a newline or tab
    inside a value would split the record into a second, bogus mutation."""
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="frontier")
    (repo / ".claude" / "rules" / "tabs.md").write_text("a\tb\tguard-341\tc\r\n",
                                                         encoding="utf-8")
    out = _retire("guard-341", repo, world, doc_ref_override="line one\nline\ttwo\r\nthree")
    assert out["ok"] is True, out
    for m in out["mutations"]:
        for part in (m["id"], m["field"], m["value"]):
            assert not any(ch in part for ch in "\n\t\r"), m
    reason = next(m["value"] for m in out["mutations"] if m["field"] == "retirement_reason")
    assert "line one line two three" in reason


def test_override_is_inert_when_nothing_cites_the_guard(tmp_path):
    """Nothing was bypassed, so nothing is audited: the plan is the plain retire."""
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="frontier")
    out = _retire("guard-9999", repo, world, doc_ref_override="not needed here")
    assert out["ok"] is True
    assert out["mutations"] == [{"id": "guard-9999", "field": "status", "value": "retired"}]
    assert "doc_ref_override" not in out


def test_override_flag_is_retire_only(tmp_path):
    repo, world = _collision_repo(tmp_path), _world(tmp_path, role="frontier")
    out = gr.apply("guard-341", "keep", records={"guard-341": _g("guard-341", "cat")},
                   cfg=dict(_DORMANT_CFG), repo_root=repo, world_dir=world,
                   doc_ref_override="x", today=date(2026, 6, 25))
    assert out["ok"] is True and [m["field"] for m in out["mutations"]] == ["last_relevant_at"]
    assert "doc_ref_override" not in out


# ---------------------------------------------------------------------------
# INTEGRATION - subprocess + tmp world guardrails.jsonl
# ---------------------------------------------------------------------------

def _seed_guardrails(world: Path):
    world.mkdir(parents=True, exist_ok=True)
    recs = [
        # stale active candidate (created 2024, no recent retrieval).
        _g("guard-stale-x", "test-cat", created="2024-01-01"),
        # fresh sibling (same small category -> clusters via signal A; retrieved
        # within lookback -> makes the candidate refresh-eligible).
        _g("guard-fresh-x", "test-cat", created="2024-01-01",
           last_retrieved="2026-06-20"),
        # retired guard: never a candidate, never a member.
        _g("guard-retired-x", "test-cat", created="2024-01-01", status="retired"),
    ]
    path = world / "guardrails.jsonl"
    with open(path, "w", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")
    return path


def _run(args, world: Path, meta: Path):
    env = dict(os.environ)
    env["MIND_WORLD"] = str(world)
    env["MIND_META"] = str(meta)
    env.pop("MIND_AGENT", None)
    return subprocess.run([PYTHON, str(ENGINE_PY)] + args,
                          text=True, capture_output=True, env=env, timeout=60)


def test_scan_emits_stale_active_candidate(tmp_path):
    world, meta = tmp_path / "world", tmp_path / "meta"
    _seed_guardrails(world)
    r = _run(["scan", "--today", "2026-06-25"], world, meta)
    assert r.returncode == 0, f"stderr={r.stderr}"
    out = json.loads(r.stdout)
    ids = {c["id"] for c in out["candidates"]}
    assert "guard-stale-x" in ids
    assert "guard-fresh-x" not in ids       # not stale (retrieved within window)
    assert "guard-retired-x" not in ids     # not active
    stale = next(c for c in out["candidates"] if c["id"] == "guard-stale-x")
    assert "guard-fresh-x" in stale["cluster"]   # signal A (shared small category)
    assert stale["refresh_eligible"] is True     # fresh sibling retrieved within 60d
    assert stale["doc_referenced"] is False      # tmp id not in real framework files
    assert out["dormant"] is True                # real config retires_per_pass=0


def test_cli_blank_override_exits_nonzero_with_a_named_error(tmp_path):
    """: the flag reaches the engine through argv, and a blank justification
    is an error the caller can read, not a quiet refusal."""
    world, meta = tmp_path / "world", tmp_path / "meta"
    _seed_guardrails(world)
    r = _run(["apply", "guard-stale-x", "retire", "--force", "--override-doc-ref", " "],
             world, meta)
    assert r.returncode == 1, f"stderr={r.stderr}"
    assert json.loads(r.stdout)["error"] == "override_justification_required"


def test_cli_override_flag_passes_through_to_the_plan(tmp_path):
    """A non-blank justification on a guard nothing cites changes nothing: still the plain
    status flip, and the process exits 0."""
    world, meta = tmp_path / "world", tmp_path / "meta"
    _seed_guardrails(world)
    r = _run(["apply", "guard-stale-x", "retire", "--force",
              "--override-doc-ref", "nothing cites it, flag is inert"], world, meta)
    assert r.returncode == 0, f"stderr={r.stderr}"
    out = json.loads(r.stdout)
    assert out["mutations"] == [{"id": "guard-stale-x", "field": "status", "value": "retired"}]
    assert "doc_ref_override" not in out


# ---------------------------------------------------------------------------
#  - the wrapper's EXECUTOR LOOP, run for real against a stand-in writer
# (no daemon, no real store). The override's audit write leads the plan; the loop must
# not flip the status when that write failed, and must attempt EVERY planned write even
# when a writer reads stdin (guard-4527: the loop would otherwise run once and report
# success).
# ---------------------------------------------------------------------------

_WRITER_LOG = "printf '%s\\x1f%s\\x1f%s\\n' \"$1\" \"$2\" \"$3\" >> \"$STUB_LOG\"\n"
_WRITER_OK = _WRITER_LOG + "echo '{\"ok\":true}'\n"
_WRITER_AUDIT_FAILS = (_WRITER_LOG + "if [ \"$2\" = \"retirement_reason\" ]; then exit 1; fi\n"
                       "echo '{\"ok\":true}'\n")
_WRITER_READS_STDIN = _WRITER_LOG + "cat > /dev/null\necho '{\"ok\":true}'\n"


def _wrapper_tree(tmp_path, writer_body):
    """A throwaway project tree holding the REAL wrapper and engine and a stand-in for
    guardrails-update-field.sh. Returns (wrapper, env, log): `log` gets one line per
    writer call (id, field, value separated by 0x1f)."""
    repo = _collision_repo(tmp_path)
    scripts = repo / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("guardrail-retire.sh", "guardrail_retire.py", "_release_train.py"):
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    (scripts / "_paths.py").write_text(
        "import os\nfrom pathlib import Path\n"
        "PROJECT_ROOT = Path(__file__).resolve().parents[2]\n"
        "WORLD_DIR = Path(os.environ['MIND_WORLD'])\n"
        "CONFIG_DIR = PROJECT_ROOT / 'core' / 'config'\n", encoding="utf-8")
    (scripts / "guardrails-update-field.sh").write_text("#!/usr/bin/env bash\n" + writer_body,
                                                         encoding="utf-8")
    world = _world(tmp_path, role="frontier", forged=(), name="wrapper-world")
    (world / "guardrails.jsonl").write_text(json.dumps(_g("guard-341", "cat")) + "\n",
                                            encoding="utf-8")
    log = tmp_path / "writer.log"
    log.write_text("", encoding="utf-8")
    env = dict(os.environ, MIND_WORLD=str(world), MIND_META=str(tmp_path / "meta"),
               STUB_LOG=str(log))
    env.pop("MIND_AGENT", None)
    return scripts / "guardrail-retire.sh", env, log


def _run_wrapper(wrapper, env, *extra):
    return subprocess.run([BASH, wrapper.as_posix(), "apply", "guard-341", "retire", "--force",
                           *extra], text=True, capture_output=True, env=env, timeout=120)


def _writer_calls(log):
    return [tuple(line.split("\x1f")[:2])
            for line in log.read_text(encoding="utf-8").splitlines() if line]


def test_wrapper_override_writes_the_audit_before_the_status_flip(tmp_path):
    wrapper, env, log = _wrapper_tree(tmp_path, _WRITER_OK)
    refused = _run_wrapper(wrapper, env)
    assert refused.returncode == 1 and _writer_calls(log) == []     # no override: nothing written
    r = _run_wrapper(wrapper, env, "--override-doc-ref", "the citing line means another record")
    assert r.returncode == 0, r.stderr
    assert _writer_calls(log) == [("guard-341", "retirement_reason"), ("guard-341", "status")]


def test_wrapper_skips_the_status_flip_when_the_audit_write_failed(tmp_path):
    """A guard must never be retired past the hard keep with no record of why."""
    wrapper, env, log = _wrapper_tree(tmp_path, _WRITER_AUDIT_FAILS)
    r = _run_wrapper(wrapper, env, "--override-doc-ref", "the citing line means another record")
    assert r.returncode == 1                                        # the failure is loud
    assert _writer_calls(log) == [("guard-341", "retirement_reason")]   # status never attempted
    assert "SKIPPED" in r.stderr


def test_wrapper_runs_every_planned_write_when_a_writer_reads_stdin(tmp_path):
    """guard-4527: a writer that reads stdin must not swallow the rest of the plan."""
    wrapper, env, log = _wrapper_tree(tmp_path, _WRITER_READS_STDIN)
    r = _run_wrapper(wrapper, env, "--override-doc-ref", "the citing line means another record")
    assert r.returncode == 0, r.stderr
    assert _writer_calls(log) == [("guard-341", "retirement_reason"), ("guard-341", "status")]
