"""Tests for core/scripts/self-blocked-defer-sweep.py ().

The sweep classifies free-text `defer_reason` prose into bands. Its whole value
is that an EMPTY or SMALL candidate band means "nothing matched" rather than
"the reader is broken", so the tests here pin the CONTROL machinery at least as
hard as the classifier itself.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "_self_blocked_defer_sweep", SCRIPT_DIR / "self-blocked-defer-sweep.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def mod():
    return _load()


def test_control_passes_as_shipped(mod):
    ok, bad = mod.run_control()
    assert ok, f"shipped control is RED: {bad}"


def test_control_has_both_a_positive_and_a_negative_half(mod):
    """guard-3845: a keyword classifier over a work queue needs BOTH.

    This predicate's failure mode is UNDER-exclusion — an exogenous row
    surfacing as a candidate — which a positive-only control cannot see.
    """
    wants = {want for _text, want, _why in mod.CONTROL}
    assert "self_blocked_candidate" in wants, "no positive fixture"
    assert wants - {"self_blocked_candidate"}, "no negative fixture"


def test_negative_half_catches_an_always_candidate_classifier(mod):
    """The mutation the negative half exists to catch."""
    real = mod.classify
    try:
        mod.classify = lambda _text: "self_blocked_candidate"
        ok, bad = mod.run_control()
    finally:
        mod.classify = real
    assert not ok, "an always-candidate classifier passed the control"
    assert len(bad) >= 2, f"only {len(bad)} fixture(s) bit; the negative half is thin"


def test_positive_half_catches_a_dropped_clearer_family(mod):
    """Removing a family must make a real corpus row flip into the candidate band."""
    saved = mod.COMPILED
    try:
        mod.COMPILED = tuple((n, r) for n, r in saved if n != "role")
        ok, bad = mod.run_control()
    finally:
        mod.COMPILED = saved
    assert not ok, "dropping the role family did not regress the control"
    assert any(b["got"] == "self_blocked_candidate" for b in bad)


def test_role_is_its_own_band_not_folded_into_neighbours(mod):
    """A reducer-only block is exogenous to a WORKER and not to the fleet.

    It clears when a differently-roled Body picks the goal up, so it is neither
    a self-blocked candidate nor a world-condition wait. Collapsing it either
    way erases that distinction.
    """
    got = mod.classify(
        "precondition_unmet: hypothesis resolution is reducer-only "
        "(worker-loop Phase 3.65); evidence supplied via hyp_capture")
    assert got == "role"


def test_other_structured_prefixes_are_out_of_scope(mod):
    """Only `precondition_unmet:` re-probes, so only it can freeze on itself.

    `human_blocked:` never auto-clears BY DESIGN and must not be swept in.
    """
    assert mod.classify("human_blocked: owner must approve the deploy") == "out_of_scope"
    assert mod.classify("blocked_on_dependency g-115-1") == "out_of_scope"
    assert mod.classify("") == "out_of_scope"
    assert mod.classify(None) == "out_of_scope"


@pytest.mark.parametrize("text", [
    "precondition_unmet: the livelihood metric is unwritten",   # not \\blive\\b
    "precondition_unmet: rehousing the helper is unfinished",   # not \\bhost\\b
    "precondition_unmet: the approver-agnostic path is unbuilt",  # \\bapprov\\w*\\b DOES match
])
def test_tokens_do_not_match_inside_unrelated_words(mod, text):
    """guard-3845: every token \\b-anchored.

    An unanchored fragment excludes rows silently — a wrongly-EXCLUDED row never
    appears in the output at all, so the failure is invisible by construction.
    The third case is a deliberate TRUE positive: `approv` is a prefix-token by
    design (`\\bapprov\\w*\\b` covers approve/approval/approver), so it is listed
    here to pin that the anchoring is word-START, not whole-word.
    """
    got = mod.classify(text)
    if "approver" in text:
        assert got == "exogenous:human"
    else:
        assert got == "self_blocked_candidate", (
            f"{text!r} was excluded as {got} — a token matched inside a word")


def test_sweep_rejects_an_apply_flag(mod):
    """Read-only by construction: argparse must not know `--apply`.

    Pinned BEHAVIOURALLY, not by grepping the source. A source scan for the
    literal "--apply" matches this script's own docstring, which says it has
    none — a predicate that fires on its own documentation is the guard-2421
    shape and it failed exactly that way when first written.
    """
    with pytest.raises(SystemExit) as exc:
        mod.main(["--apply"])
    assert exc.value.code == 2


def test_sweep_imports_no_mutation_helper(mod):
    """No writer is reachable from the module namespace."""
    for banned in ("locked_rmw", "locked_append_jsonl", "_fileops",
                   "write_text", "atomic_write"):
        assert not hasattr(mod, banned), f"read-only sweep exposes {banned!r}"


def test_a_read_that_scanned_no_goals_is_refused_not_reported_as_clean(
        mod, monkeypatch, capsys):
    """An unreadable queue is NOT a queue with no self-blocked defers."""
    monkeypatch.setattr(mod, "_load_population",
                        lambda: ([], {"sources_read": 0, "goals_scanned": 0}))
    rc = mod.main([])
    assert rc == 2
    assert "REFUSING" in capsys.readouterr().err


# ── empty is not unreadable () ──────────────────────────────────────
#
# The sweep used to refuse any queue whose loader returned no DEFERRED goal, so a
# queue that was read in full and simply holds no deferred goal could never pass,
# on any box. These tests drive the REAL loader over a tmp store (patching `_paths`,
# which audit-deferred-defers.py reads at import) rather than hand the sweep a
# coverage the test wrote: the expectation must come from the OTHER component at
# runtime (guard-1220). The unreadable cases are the control that the guard still
# fires; the candidate case is the control that the sweep still finds work in the
# same harness (guard-4166: a fix whose effect is that something stops appearing
# needs a positive control that does NOT flip under the mutant).

def _point_loader_at(monkeypatch, tmp_path, world_text):
    """A tmp world (no agents) for the real loader. `None` writes no queue file."""
    import _paths  # on sys.path: the `mod` fixture's import of the sweep put it there
    world = tmp_path / "world"
    world.mkdir()
    if world_text is not None:
        (world / "aspirations.jsonl").write_text(world_text, encoding="utf-8")
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(_paths, "agents_root", lambda: agents)


def _queue(*goals):
    return json.dumps({"id": "asp-900", "goals": list(goals)}) + "\n"


def test_a_readable_queue_with_no_deferred_goal_is_a_clean_census(
        mod, monkeypatch, tmp_path, capsys):
    """Pre-fix this returned 2 on any queue without a deferred goal."""
    _point_loader_at(monkeypatch, tmp_path, _queue(
        {"id": "g-1", "title": "a", "status": "pending"},
        {"id": "g-2", "title": "b", "status": "completed"}))
    rc = mod.main(["--json"])
    out = capsys.readouterr()
    assert rc == 0, out.err
    d = json.loads(out.out)
    assert d["population"] == 0
    assert d["coverage"] == {"sources_read": 1, "goals_scanned": 2}
    assert d["self_blocked_candidates"] == []


def test_the_human_report_of_a_clean_census_says_what_it_scanned(
        mod, monkeypatch, tmp_path, capsys):
    _point_loader_at(monkeypatch, tmp_path, _queue({"id": "g-1", "status": "pending"}))
    assert mod.main([]) == 0
    out = capsys.readouterr().out
    assert "deferred population (SSOT loader) : 0" in out
    assert "scanned (queue files / goals)     : 1 / 1" in out


@pytest.mark.parametrize("world_text,why", [
    (None, "the world dir holds no aspirations.jsonl"),
    ("", "a zero-byte aspirations.jsonl, the shape of a truncated store"),
    ("not json\n{also not\n", "every line unparseable"),
    (json.dumps({"id": "asp-900", "goals": []}) + "\n",
     "a store with aspirations and no goals: the deliberate conservative boundary, "
     "indistinguishable from a truncation that kept the aspiration shells"),
])
def test_an_unreadable_queue_is_still_refused(
        mod, monkeypatch, tmp_path, capsys, world_text, why):
    _point_loader_at(monkeypatch, tmp_path, world_text)
    rc = mod.main(["--json"])
    out = capsys.readouterr()
    assert rc == 2, why
    assert "REFUSING" in out.err and out.out == "", why


def test_the_sweep_still_finds_a_candidate_in_a_readable_queue(
        mod, monkeypatch, tmp_path, capsys):
    """Specificity control: same harness, one deferred goal naming no external clearer.

    The sweep's own positive CONTROL string is the input, so the expectation is the
    classifier's, not this test's.
    """
    own_fix = mod.CONTROL[0][0]
    assert mod.classify(own_fix) == "self_blocked_candidate"
    _point_loader_at(monkeypatch, tmp_path, _queue(
        {"id": "g-1", "title": "t", "status": "pending", "defer_reason": own_fix}))
    rc = mod.main(["--json"])
    d = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert d["population"] == 1
    assert [c["goal_id"] for c in d["self_blocked_candidates"]] == ["g-1"]


def test_control_regression_refuses_to_report(mod, monkeypatch, capsys):
    """A broken classifier must not emit a band count at all."""
    monkeypatch.setattr(mod, "classify", lambda _t: "self_blocked_candidate")
    rc = mod.main([])
    assert rc == 2
    err = capsys.readouterr().err
    assert "CONTROL REGRESSED" in err


# ── band counts are exclusion counts, not a taxonomy () ─────────────

def test_band_attribution_is_order_dependent(mod):
    """The mechanical fact behind the 'not a taxonomy' warning.

    `classify` returns the FIRST matching family, so a defer naming TWO
    clearers is attributed to whichever is listed earlier in CLEARERS — the
    cascade is tuned to EXCLUDE reliably, not to attribute correctly. Pinned
    BEHAVIOURALLY rather than by grepping the docstring for the warning text:
    a predicate that fires on its own documentation is the guard-2421 shape.
    """
    # NOTE the id shape: `\\bg-\\d{3}-\\d{2,4}\\b` needs >=2 trailing digits, so
    # "" does NOT match other-goal and would make this fixture inert.
    # An earlier draft used it and the test passed for the wrong reason — it
    # was asserting locus against a string only locus ever matched.
    both = "precondition_unmet: cc-04 must run g-115-11 before this can proceed"
    names = [n for n, _ in mod.CLEARERS]
    assert names.index("locus") < names.index("other-goal"), (
        "this test encodes the shipped order; if CLEARERS is reordered the "
        "band counts change meaning and the docstring note needs revisiting")
    assert mod.classify(both) == "exogenous:locus", (
        "a row naming BOTH a box and a goal must land in the earlier family — "
        "that is why a band size is a lower bound on itself and nothing more")

    # and prove it is the ORDER doing the work: swap the two families and the
    # SAME text must change bands. Without this half the assertion above is
    # satisfied by any string locus alone would have matched.
    saved = mod.COMPILED
    try:
        by_name = dict(saved)
        mod.COMPILED = tuple(
            [(n, by_name[n]) for n in ("other-goal", "locus")]
            + [(n, r) for n, r in saved if n not in ("other-goal", "locus")])
        assert mod.classify(both) == "exogenous:other-goal", (
            "reordering CLEARERS did not move the row — the fixture does not "
            "actually match both families")
    finally:
        mod.COMPILED = saved


def test_candidate_floor_is_invariant_under_reattribution(mod):
    """Moving rows BETWEEN exogenous families must not change the floor.

    This is the property that makes the band-attribution softness tolerable:
    the one number this script exists to produce is unaffected by it. Measured
    live when the locus pattern was widened (g-363-60): locus 68->72,
    other-goal 33->29, candidates 18->18.
    """
    rows = [
        # matches BOTH locus and other-goal, so reordering moves it
        "precondition_unmet: cc-04 must run g-115-11 before this can proceed",
        # matches other-goal only
        "precondition_unmet: waiting on g-115-11 to land",
        # matches nothing — the candidate, and the row that must not move
        "precondition_unmet: the byte-range read code is not yet written",
    ]
    before = [mod.classify(r) for r in rows]
    saved = mod.COMPILED
    try:
        # reorder so other-goal is consulted before locus
        by_name = dict(saved)
        mod.COMPILED = tuple(
            [(n, by_name[n]) for n in ("other-goal", "locus")]
            + [(n, r) for n, r in saved if n not in ("other-goal", "locus")])
        after = [mod.classify(r) for r in rows]
    finally:
        mod.COMPILED = saved
    assert before != after, "reordering changed nothing — the fixtures are weak"
    n = lambda bands: sum(1 for b in bands if b == "self_blocked_candidate")
    assert n(before) == n(after) == 1, (
        "the candidate floor moved when only the ATTRIBUTION order changed")


@pytest.mark.parametrize("text,why", [
    ("precondition_unmet: no Linux fleet box can host one",
     "one intervening qualifier — the four-row miss this fix addresses"),
    ("precondition_unmet: needs the linux box", "bare two-word form, no regression"),
    ("precondition_unmet: needs the windows box", "bare two-word form, no regression"),
])
def test_box_locus_tolerates_one_qualifier(mod, text, why):
    assert mod.classify(text) == "exogenous:locus", why


def test_population_rows_carry_what_the_classifier_needs(mod):
    """Guards the SSOT loader's PROJECTION, which is easy to forget it has.

    `load_deferred()` returns a 9-key projection, not full goal records. The
    sweep only needs `defer_reason` (+ `title` for display), so the projection
    is fine HERE — but a consumer asking a DIFFERENT question of this same
    population (does this goal set `blocked_by`?) gets a confident zero from
    every row, because the key is absent rather than falsy. Measured g-363-60:
    a first pass reported '0 of 191 use blocked_by' that was purely an artifact
    of the projection. Ask an axis question by joining to the full store.

    Asserts the MINIMUM the classifier needs, so a future widening of the
    loader still passes.
    """
    pop, _coverage = mod._load_population()
    if not pop:
        pytest.skip("no deferred goals on this box — nothing to characterise")
    assert all("defer_reason" in r for r in pop)
    assert all("goal_id" in r for r in pop)


# ── the named-clearer report () ───────────────────────────────────
#
# Every test below drives the REAL loader and the REAL index over a tmp store, so
# the expectation comes from the sweep reading files, never from the test writing
# the answer into a fixture the sweep echoes back (guard-1220). The ids are asp-900
# fixtures; none is a goal of this deployment.

_DEFER_AT = "2026-11-01T10:00:00"


def _g(gid, status="pending", defer=None, lm=None):
    g = {"id": gid, "title": f"title of {gid}", "status": status}
    if defer is not None:
        g["defer_reason"] = defer
        g["defer_reason_set_at"] = _DEFER_AT
    if lm is not None:
        g["last_modified"] = lm
    return g


def _jsonl(*asps):
    return "".join(json.dumps(a) + "\n" for a in asps)


def _verdict_stores(monkeypatch, tmp_path):
    """One world queue (with an eviction census), one archive, two agent queues:
    one deferred row of every verdict the report can give."""
    world = _jsonl({
        "id": "asp-900",
        "archived_census": {"evicted_ids": {"completed": ["g-900-120"]}},
        "goals": [
            # THE MOTIVATING CASE: the defer names a goal that has since landed what
            # it waited for, and nothing else joins the two records.
            _g("g-900-26", defer="precondition_unmet: Clears when g-900-109 lands a "
                                 "source for 8686 that a fleet host holds."),
            _g("g-900-109", status="completed", lm="2026-11-02T09:00:00"),
            # the named goal has not been touched since before the defer
            _g("g-900-30", defer="precondition_unmet: waiting on g-900-110"),
            _g("g-900-110", lm="2026-10-30T00:00:00"),
            # the named goal is live and was modified after the defer: the weak signal
            _g("g-900-31", defer="precondition_unmet: waiting on g-900-111"),
            _g("g-900-111", status="in-progress", lm="2026-11-03T00:00:00"),
            # the named goal was evicted: only the census knows it ended, and it
            # carries no timestamp
            _g("g-900-32", defer="precondition_unmet: waiting on g-900-120"),
            # the named goal left with its archived aspiration
            _g("g-900-35", defer="precondition_unmet: waiting on g-900-130"),
            # no store holds the named goal
            _g("g-900-33", defer="precondition_unmet: waiting on g-900-999"),
            # cites only its own id
            _g("g-900-34", defer="precondition_unmet: g-900-34 itself is unbuilt"),
            # the named id sits in two agent queues
            _g("g-900-36", defer="precondition_unmet: waiting on g-900-50"),
            # the named goal carries no last_modified, so nothing can be compared
            _g("g-900-37", defer="precondition_unmet: waiting on g-900-112"),
            _g("g-900-112"),
        ]})
    _point_loader_at(monkeypatch, tmp_path, world)
    (tmp_path / "world" / "aspirations-archive.jsonl").write_text(_jsonl({
        "id": "asp-899", "goals": [_g("g-900-130", status="completed",
                                      lm="2026-09-18T15:57:00")]}), encoding="utf-8")
    for name, goals in (
            ("alpha", [_g("g-900-50", lm="2026-10-01T00:00:00")]),
            # an AGENT-queue row naming a goal that only the world queue holds
            ("bravo", [_g("g-900-50", lm="2026-10-01T00:00:00"),
                       _g("g-901-1", defer="precondition_unmet: after g-900-109")])):
        (tmp_path / "agents" / name).mkdir()
        (tmp_path / "agents" / name / "aspirations.jsonl").write_text(
            _jsonl({"id": "asp-901", "goals": goals}), encoding="utf-8")


def _report(mod, capsys):
    rc = mod.main(["--json"])
    out = capsys.readouterr()
    assert rc == 0, out.err
    return json.loads(out.out)["named_goal_clearers"]


def test_the_motivating_case_is_reported_and_every_other_verdict_is_counted(
        mod, monkeypatch, tmp_path, capsys):
    """A defer naming a goal that has since landed what it waited for appears.

    One row of each verdict, so the report is shown to separate them rather than to
    flag everything: the reported rows are exactly the ones whose named goal ended
    or changed, and the rows it declines to judge are COUNTED, never read as clean.
    """
    _verdict_stores(monkeypatch, tmp_path)
    r = _report(mod, capsys)
    # strongest tier first (a named goal that completed), the weak signal last
    assert [x["goal_id"] for x in r["reported"]] == [
        "g-900-26", "g-900-32", "g-900-35", "g-901-1", "g-900-31"]
    assert r["rows_reported"] == 5
    assert r["verdicts"] == {"terminal": 4, "changed_since_defer": 1, "unchanged": 1,
                             "undated": 1, "unresolved": 1, "ambiguous": 1}
    assert r["terminal_by_status"] == {"completed": 4}
    assert r["rows_naming_a_goal"] == 9      # every deferred row but the self-citing one
    assert r["self_citations_dropped"] == 1
    assert r["named_ids_distinct"] == 8

    by = {x["goal_id"]: x for x in r["reported"]}
    live = by["g-900-26"]["named"][0]
    assert (live["id"], live["verdict"], live["status"]) == ("g-900-109", "terminal", "completed")
    assert (live["store"], live["disposition"]) == ("world", "live")
    ev = by["g-900-32"]["named"][0]
    assert (ev["verdict"], ev["disposition"], ev["last_modified"]) == ("terminal", "evicted", None)
    arch = by["g-900-35"]["named"][0]
    assert (arch["verdict"], arch["disposition"]) == ("terminal", "archived")
    # an agent-queue row resolves a goal that only the world queue holds
    assert by["g-901-1"]["agent"] == "bravo"
    assert by["g-901-1"]["named"][0]["store"] == "world"
    weak = by["g-900-31"]["named"][0]
    assert (weak["verdict"], weak["status"]) == ("changed_since_defer", "in-progress")


def test_a_goal_found_in_two_queues_is_ambiguous_not_guessed(
        mod, monkeypatch, tmp_path, capsys):
    """Agent-queue goal ids repeat across agents, so a bare id has no single referent."""
    _verdict_stores(monkeypatch, tmp_path)
    r = _report(mod, capsys)
    assert "g-900-36" not in [x["goal_id"] for x in r["reported"]]
    assert r["verdicts"]["ambiguous"] == 1, "the two-queue id was resolved by a guess"
    audit = mod._audit_module()
    index, _cov = mod.index_named_goals(mod._goal_stores(audit), {"g-900-50"})
    assert sorted(c["store"] for c in index["g-900-50"]) == ["alpha", "bravo"]


def test_the_index_reads_the_archive_and_the_census_not_only_live_records(
        mod, monkeypatch, tmp_path):
    """Without both, the two most valuable rows read as unresolved: a goal that ended
    and aged out of the live queue exists ONLY in the census or the archive (g-353-108)."""
    _verdict_stores(monkeypatch, tmp_path)
    audit = mod._audit_module()
    stores = mod._goal_stores(audit)
    index, cov = mod.index_named_goals(stores, {"g-900-120", "g-900-130", "g-900-109"})
    assert [(c["disposition"], c["status"]) for c in index["g-900-120"]] == [("evicted", "completed")]
    assert [(c["disposition"], c["status"]) for c in index["g-900-130"]] == [("archived", "completed")]
    assert [c["disposition"] for c in index["g-900-109"]] == ["live"]
    assert cov["stores_read"] == 4 and cov["goals_scanned"] > 0 and cov["parse_skipped"] == 0


def test_the_sweep_never_edits_a_store_while_reporting(
        mod, monkeypatch, tmp_path, capsys):
    """The report proposes and never acts: no store file changes, none is created."""
    _verdict_stores(monkeypatch, tmp_path)
    snap = lambda: {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    before = snap()
    assert mod.main(["--json"]) == 0
    capsys.readouterr()
    assert mod.main([]) == 0
    capsys.readouterr()
    assert snap() == before, "the sweep wrote to a store while reporting"


def test_the_human_report_names_the_row_the_named_goal_and_the_caveat(
        mod, monkeypatch, tmp_path, capsys):
    _verdict_stores(monkeypatch, tmp_path)
    assert mod.main([]) == 0
    out = capsys.readouterr().out
    assert "NAMED-CLEARER REPORT" in out
    assert "--- g-900-26  [world]" in out
    assert "NAMES : g-900-109 -> terminal (world/live status=completed" in out
    assert "overstates real goal-waits" in out
    assert "REPORTED ROWS: 5" in out


def test_an_index_that_cannot_find_the_deferred_rows_own_goals_is_refused(
        mod, monkeypatch, tmp_path, capsys):
    """Control: every deferred row's OWN goal must be found in its own queue store.

    If the stores were enumerated or read differently from the population, every
    id would read unresolved and the report would look like a clean sweep. It
    refuses instead (guard-4093: a zero with a blind lane is unreachable, not empty).
    """
    _verdict_stores(monkeypatch, tmp_path)
    monkeypatch.setattr(mod, "_goal_stores", lambda _audit: [])
    rc = mod.main(["--json"])
    out = capsys.readouterr()
    assert rc == 2
    assert "REFUSING" in out.err and "OWN goals" in out.err
    assert out.out == ""


def test_the_named_clearer_report_is_empty_and_clean_over_an_empty_population(
        mod, monkeypatch, tmp_path, capsys):
    _point_loader_at(monkeypatch, tmp_path, _queue({"id": "g-1", "status": "pending"}))
    r = _report(mod, capsys)
    assert r["rows_naming_a_goal"] == 0 and r["reported"] == []
    assert r["index_coverage"]["stores_read"] == 0   # nothing to look up, nothing read


@pytest.mark.parametrize("status,lm,defer_at,want", [
    ("completed", "2026-11-02T09:00:00", _DEFER_AT, "terminal"),
    ("skipped", None, None, "terminal"),            # terminal needs no timestamp
    ("superseded", None, _DEFER_AT, "terminal"),
    ("retired", None, _DEFER_AT, "terminal"),       # the deferred-goal loader's own set
    ("pending", "2026-11-01T10:00:01", _DEFER_AT, "changed_since_defer"),
    ("pending", "2026-11-01T10:00:00", _DEFER_AT, "unchanged"),   # equal is not later
    ("pending", "2026-10-01T00:00:00", _DEFER_AT, "unchanged"),
    ("pending", None, _DEFER_AT, "undated"),
    ("pending", "2026-11-02T00:00:00", None, "undated"),
    ("pending", "not a timestamp", _DEFER_AT, "undated"),
    ("in-progress", "2026-11-02T00:00:00Z", _DEFER_AT, "changed_since_defer"),
])
def test_a_named_goal_is_judged_against_the_defer_that_names_it(
        mod, status, lm, defer_at, want):
    terminal = mod._audit_module().TERMINAL_STATUSES
    cand = {"status": status, "last_modified": lm}
    assert mod.judge_named(cand, defer_at, terminal) == want


def test_named_goal_ids_read_the_shared_grammar(mod):
    """The id grammar has ONE owner (goal_id_patterns), and the other-goal band is built
    from it, so a row names a goal in the report exactly when the band says it does."""
    from goal_id_patterns import GOAL_ID_ANYWHERE
    assert dict(mod.CLEARERS)["other-goal"].startswith(GOAL_ID_ANYWHERE.pattern)
    corpus = [
        "Clears when g-373-109 lands a source",                    # the motivating shape
        "precondition_unmet: g-115-13453 then g-115-13453 again",  # a five-digit sequence
        "after g-115-12-a and g-115-12 both close",                # a decomposition child
        "on branch alpha/g-387-64-phase-2-3-merge",                # an id inside a branch name
        "needs the g-xw-20261001T120000-01 goal",                  # a cross-world id: not in-text grammar
        "PR #13 is merged and the host is up",                     # no goal id at all
        "g-12-5 is not an id and neither is xg-115-12",
        "",
        None,
    ]
    for text in corpus:
        assert bool(mod.named_goal_ids(text)) == bool(GOAL_ID_ANYWHERE.search(str(text or ""))), text
    assert mod.named_goal_ids("g-115-12-a and g-115-12 and g-115-12-a") == [
        "g-115-12-a", "g-115-12"]
    assert mod.named_goal_ids("g-115-13453 then g-115-13453") == ["g-115-13453"]
    assert mod.named_goal_ids(None) == []
