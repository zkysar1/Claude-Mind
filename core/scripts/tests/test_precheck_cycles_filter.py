#!/usr/bin/env python3
"""test_precheck_cycles_filter.py — precheck-eval.py cmd_cycles filter contract.

Pins what cmd_cycles excludes from repeated_failure detection AFTER the
g-115-1211 audit. History:

1. Skipped goals whose title starts "Unblock:" (g-001-220) are excluded —
   auto-Unblocks filed by defer-gate keyword false-positives. The agent's
   rejection of misrouted auto-Unblocks is defensive routing, not failure.
   This exclusion is LIVE: `title` survives the compact projection.

2. The g-115-615 "synthetic"-tag exclusion was REMOVED by g-115-1211. It was
   dead in production: the live compact projection (_COMPACT_GOAL_KEEP in
   mind_api/src/endpoints/aspirations.py) strips `tags`, so cmd_cycles never
   saw the tag on real compact data. The old synthetic tests passed only
   because they hand-injected `tags` that bypassed the projection
   (false-confidence, testSymmetry/g-115-744 class). repeated_failure is
   advisory and skip-by-design FPs self-resolve via lookback-window churn
   (g-002-23, rb-1320), so removal carries no production behavior change.

`test_cmd_cycles_through_real_projection` is the g-115-1211 REQUIRED
integration test: it sources the LIVE keep-set from the daemon endpoint and
runs cmd_cycles on a projection-shaped compact, not hand-injected dicts.

3. Skipped goals with NO attempt marker (`started`) are excluded (g-115-2175):
   a failure requires an attempt, but 96.5% of live skips are WITHDRAWN work
   (dedup/superseded/obsolete) skipped straight from pending, never claimed.
   `started` is stamped at goal-CLAIM time (aspirations_write.py) and survives
   the compact projection. A naive filter on `started` alone was reverted under
   g-115-2171 (genuine failures lacked it too, pre-writer) — making it truthful
   at claim time is the prerequisite. test_never_attempted_skips_no_cycle pins it.

4. zero_learning_velocity counts a goal-id-named experience record
   (agents/<agent>/experience/exp-<goal-id>[-slug].md) as a learning artifact,
   skips an aspiration marked plateau_exempt: true (the contract
   aspiration-trajectory.py already applies), and treats Alert: titles as
   primitives. The tests at the end of this file pin each, with the
   negative controls (no artifact, stale record, boundary miss, other
   queue) that keep the detector live (rb-3603, rb-2346, guard-6492).

5. The lookback window is the newest closes by `completed_at`, not the last
   entries in store order (g-115-12709). The key rides the compact projection
   and a goal with no stamp sorts oldest. Four tests at the end pin both
   directions on fixtures whose store order and close order disagree.

6. zero_learning_velocity does not flag a window that holds a credit-pending
   goal (g-115-13356). The trajectory reads velocity over the SETTLED goals,
   which can all sit outside the lookback window, so a window of worker closes
   whose learning has not been merged yet reads as zero. The readings in the
   tests at the end are built by the real aspiration-trajectory.py (a
   worker-closed goal with no retrospective marker is pending), so the key the
   rule reads and the key the producer writes cannot drift apart unseen. They
   pin both directions and the window scope.

7. Skipped goals that a probe or sweep filed as a CONDITION REPORT (the watchdog git-drift
   and Body-hold probes, the stranded-commit sweep) are excluded by title (g-115-14131):
   they are dispositions, not failed attempts, yet they carry `started` and their
   `origin_signal` is stripped by the projection. The tests at the end pin both
   directions on the live asp-115 window shapes of 2026-11-24..27, with the table
   emptied as the positive control, and pin each row to its producer's source.

Refs: g-115-1211 (audit + removal), g-115-615 (the dead synthetic exclusion),
g-001-220 (the live Unblock: exclusion), g-002-23 (migration FP discovery),
g-115-2175 (never-attempted exclusion + claim-time attempt marker),
rb-1320 (repeated_failure is advisory noise), g-115-11657 (item 4),
g-115-12709 (item 5), g-115-13356 (item 6; rb-2346 rail), g-115-14131 (item 7;
rb-685, rb-6741).
"""

import ast
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import typing
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

spec = importlib.util.spec_from_file_location("precheck_eval", SCRIPT_DIR / "precheck-eval.py")
pe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pe)

# aspiration-trajectory.py is hyphenated -> load by path. It PRODUCES the reading
# cmd_cycles consumes, so the  tests build that reading with it.
_spec_at = importlib.util.spec_from_file_location("aspiration_trajectory", SCRIPT_DIR / "aspiration-trajectory.py")
at = importlib.util.module_from_spec(_spec_at)
_spec_at.loader.exec_module(at)

# Live compact projection contract, sourced from the daemon endpoint. The
# daemon module is NOT importable standalone (its `from ..jsonl_cache import
# cache` relative import needs the package context), so we extract the
# _COMPACT_GOAL_KEEP set literal via ast — this stays honest if the keep-set
# gains/loses fields, without pulling in daemon dependencies.
_DAEMON_ENDPOINT = SCRIPT_DIR.parent.parent / "mind_api" / "src" / "endpoints" / "aspirations.py"


def _real_keep_set():
    """Extract _COMPACT_GOAL_KEEP from the daemon endpoint source (live projection)."""
    tree = ast.parse(_DAEMON_ENDPOINT.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "_COMPACT_GOAL_KEEP":
                    return set(ast.literal_eval(node.value))
    raise AssertionError("_COMPACT_GOAL_KEEP not found in daemon endpoint")


def _project(goal, keep):
    """Apply the daemon's per-goal projection (mirrors _compact_aspiration line 59)."""
    return {k: v for k, v in goal.items() if k in keep}


def _build_compact(recent_goals):
    """Wrap a goal list inside the minimal compact shape cmd_cycles expects."""
    return {
        "aspirations": [
            {
                "id": "asp-test",
                "status": "active",
                "goals": recent_goals,
            }
        ]
    }


def _run_cycles(compact, lookback=3):
    """Invoke cmd_cycles with a synthetic args namespace + config."""
    class Args:
        pass

    args = Args()
    config = {"cycle_detection": {"lookback_window": lookback, "report_signal_age_days": 7}}
    result = pe.cmd_cycles(args, config, compact)
    return result


def test_all_unblock_skips_no_cycle():
    """3 consecutive skipped Unblock: goals → no cycle (, LIVE exclusion)."""
    goals = [
        {"id": f"g-test-{i}", "status": "skipped", "title": "Unblock: do something",
         "tags": [], "category": "infrastructure"}
        for i in range(3)
    ]
    compact = _build_compact(goals)
    result = _run_cycles(compact)
    cycles = result.get("cycles", [])
    assert not cycles, f"Expected no cycle for all-Unblock skips, got: {cycles}"
    print("PASS: all-Unblock: skips → no cycle (live g-001-220 exclusion)")


def test_genuine_repeated_failure_still_detected():
    """3 skipped non-Unblock goals → repeated_failure cycle fires."""
    goals = [
        # : a GENUINE repeated failure was ATTEMPTED then skipped, so it
        # carries the claim-time `started` marker. A skip WITHOUT `started` is
        # WITHDRAWN work (test_never_attempted_skips_no_cycle), not failure.
        {"id": f"g-test-{i}", "status": "skipped", "title": f"Apply: something {i}",
         "started": "2026-07-14T10:00:00",
         "tags": ["apply"], "category": "npc-cognition"}
        for i in range(3)
    ]
    compact = _build_compact(goals)
    result = _run_cycles(compact)
    cycles = result.get("cycles", [])
    reasons = [c.get("reason") for c in cycles]
    assert any(r == "repeated_failure" for r in reasons), (
        f"Expected repeated_failure cycle for 3 non-exempt Apply: skips, got: {cycles}"
    )
    print("PASS: 3 Apply: skips → repeated_failure (signal NOT suppressed)")


def test_never_attempted_skips_no_cycle():
    """: 3 skipped NON-Unblock goals with NO `started` marker (never
    attempted — WITHDRAWN: duplicate/superseded/obsolete) → NO repeated_failure.

    Regression lock for the g-115-2175 fix: a failure requires an attempt, and
    96.5% of live skips are withdrawn work skipped straight from pending (never
    claimed → no `started`). Before the fix these tripped phantom repeated_failure
    (it hit asp-335). Contrast test_genuine_repeated_failure_still_detected, whose
    skips carry `started` (attempted-then-failed) and DO fire — the ONLY
    difference is the attempt marker, not the title.
    """
    goals = [
        # NO `started` → never attempted → withdrawn, not failure.
        {"id": f"g-test-{i}", "status": "skipped", "title": f"Apply: dedup {i}",
         "tags": ["apply"], "category": "npc-cognition"}
        for i in range(3)
    ]
    compact = _build_compact(goals)
    result = _run_cycles(compact)
    reasons = [c.get("reason") for c in result.get("cycles", [])]
    assert "repeated_failure" not in reasons, (
        f"never-attempted skips (no `started`) must NOT trip repeated_failure "
        f"(g-115-2175 withdrawn-vs-failed): {result}"
    )
    print("PASS: never-attempted skips (no `started`) → no repeated_failure (g-115-2175)")


def test_residual_carrier_skips_no_cycle():
    """: the live asp-369 window, a completed parent plus two
    `Residual:` carriers skipped as MOOT after being claimed (so they carry
    `started`), must NOT trip repeated_failure.

    The goals go through the REAL compact projection (rb-1265): the exclusion
    keys on `title`, which survives it, while `origin_signal` does not.
    """
    keep = _real_keep_set()
    goals = [
        {"id": "g-test-0", "status": "completed",
         "title": "Fix: the gateway marks a run mind-ready early",
         "started": "2026-10-16T09:00:00", "category": "play-session"},
        {"id": "g-test-1", "status": "skipped",
         "title": "Residual: (The residual-work gate auto-filed a second carrier)",
         "started": "2026-10-16T09:55:47", "origin_signal": "residual:g-test-0",
         "category": "play-session"},
        {"id": "g-test-2", "status": "skipped",
         "title": "Residual: (The residual-work gate auto-filed a second carrier)",
         "started": "2026-10-16T16:43:14", "origin_signal": "residual:g-test-0",
         "category": "play-session"},
    ]
    compact = _build_compact([_project(g, keep) for g in goals])
    result = _run_cycles(compact)
    reasons = [c.get("reason") for c in result.get("cycles", [])]
    assert "repeated_failure" not in reasons, (
        f"attempted-then-mooted Residual: carrier skips must NOT trip "
        f"repeated_failure (g-115-7747): {result}"
    )
    print("PASS: Residual: carrier skips (started, projected) → no repeated_failure (g-115-7747)")


def test_residual_exclusion_is_narrow():
    """: the exclusion drops only SKIPPED goals whose title STARTS with
    `Residual:`. A COMPLETED `Residual:` goal stays in the window, and attempted
    skips whose title merely CONTAINS the word still fire."""
    keep = _real_keep_set()
    started = "2026-10-16T10:00:00"
    completed_kept = [
        {"id": "g-test-0", "status": "skipped", "title": "Apply: one", "started": started},
        {"id": "g-test-1", "status": "skipped", "title": "Apply: two", "started": started},
        {"id": "g-test-2", "status": "completed", "title": "Residual: carried work done",
         "started": started},
    ]
    result = _run_cycles(_build_compact([_project(g, keep) for g in completed_kept]))
    reasons = [c.get("reason") for c in result.get("cycles", [])]
    assert "repeated_failure" in reasons, (
        f"a completed Residual: goal must stay in the window and two attempted "
        f"skips must still fire (g-115-7747): {result}"
    )
    contains_word = [
        {"id": f"g-test-{i}", "status": "skipped",
         "title": f"Apply: clear the Residual: backlog {i}", "started": started}
        for i in range(3)
    ]
    result = _run_cycles(_build_compact([_project(g, keep) for g in contains_word]))
    reasons = [c.get("reason") for c in result.get("cycles", [])]
    assert "repeated_failure" in reasons, (
        f"a title that only CONTAINS Residual: must not be excluded "
        f"(g-115-7747): {result}"
    )
    print("PASS: Residual: exclusion is skipped-only and prefix-only (g-115-7747)")


def test_synthetic_skips_fire_post_removal():
    """: synthetic-tagged skips are NO LONGER specially excluded.

    The dead g-115-615 tag branch was removed. 3 skipped goals fire
    repeated_failure like any non-Unblock skip — even with `tags` present in
    the input dict. Guards against a future dev re-adding the dead exclusion
    expecting it to fire (it never did on real, tags-stripped compact data).
    """
    goals = [
        {"id": f"g-test-{i}", "status": "skipped", "title": f"Wire test {i}",
         # : attempted-then-skipped carries `started` (this test's point
         # is that `tags` don't exclude — not the never-attempted rule).
         "started": "2026-07-14T10:00:00",
         "tags": ["synthetic", "wire-test"], "category": "framework-self-improvement"}
        for i in range(3)
    ]
    compact = _build_compact(goals)
    result = _run_cycles(compact)
    reasons = [c.get("reason") for c in result.get("cycles", [])]
    assert "repeated_failure" in reasons, (
        f"synthetic skips should fire post-removal (no special exclusion): {result}"
    )
    print("PASS: synthetic skips → repeated_failure post-removal (no dead exclusion)")


def test_cmd_cycles_through_real_projection():
    """ REQUIRED: cmd_cycles on a real-projection compact, not hand-injected dicts.

    Pins (1) the live projection strips `tags` (so any tag-based cmd_cycles
    exclusion is dead), and (2) the title-based Unblock: exclusion survives the
    projection and still works.
    """
    keep = _real_keep_set()
    assert "tags" not in keep, (
        "tags is now in the LIVE projection keep-set — the g-115-1211 removal "
        "rationale (synthetic exclusion dead because tags stripped) no longer "
        "holds. Re-evaluate whether cmd_cycles should regain a tag-based exclusion."
    )
    assert "outcome_note" not in keep, "outcome_note unexpectedly in keep-set (g-115-1211 assumed stripped)"
    assert "title" in keep, "title must survive projection for the Unblock: exclusion to be live"
    assert "started" in keep, (
        "started must survive projection for the g-115-2175 never-attempted "
        "exclusion to be live — cmd_cycles reads it from the compact to tell "
        "WITHDRAWN skips from genuine attempted-then-failed work"
    )
    assert "work_class" in keep, (
        "work_class must survive projection for the g-115-2492 all-product "
        "zero_learning_velocity suppression to be live — a check on a "
        "projection-stripped field is a dead branch (g-115-1211 class)"
    )

    # A synthetic-tagged skip loses its tags through the REAL projection.
    raw = {"id": "g-syn", "status": "skipped", "title": "Wire test",
           "tags": ["synthetic"], "category": "framework-self-improvement"}
    projected = _project(raw, keep)
    assert "tags" not in projected, f"real projection should strip tags, got: {projected}"

    # 3 Unblock: skips projected through the real keep-set: title survives →
    # cmd_cycles still excludes them → no cycle.
    unblocks = [
        _project({"id": f"g-u{i}", "status": "skipped", "title": "Unblock: x",
                  "tags": [], "category": "infrastructure"}, keep)
        for i in range(3)
    ]
    result = _run_cycles(_build_compact(unblocks))
    assert not result.get("cycles"), (
        f"Unblock: skips should not cycle on real-projection compact: {result}"
    )
    print("PASS: real-projection compact — tags stripped, Unblock: exclusion live")


def test_near_complete_same_category_no_velocity_cycle():
    """Aspiration with completion_ratio >= 0.8 and all recent goals in
    same category -> no zero_learning_velocity cycle (g-001-12 fix).

    Canonical incident: asp-006 (5/5 complete, value-proposition category)
    was flagged zero_learning_velocity while having produced 4 distinct
    knowledge tree nodes + an umbrella synthesis. The convergence shape
    of a near-complete focused aspiration is NOT unproductive cycling.

    Note: this test uses 5 completed goals in the same category. Without
    the completion-ratio gate, the detector would proceed to the trajectory
    probe (which would fail-open since no live trajectory exists in the
    minimal compact fixture). The gate at completion_ratio >= 0.8 should
    skip the probe entirely.
    """
    goals = [
        {"id": f"g-test-{i}", "status": "completed", "title": f"P{i+1} work",
         "tags": [], "category": "value-proposition"}
        for i in range(5)
    ]
    compact = _build_compact(goals)
    result = _run_cycles(compact)
    cycles = result.get("cycles", [])
    reasons = [c.get("reason") for c in cycles]
    assert "zero_learning_velocity" not in reasons, (
        f"Expected NO zero_learning_velocity for 5/5 complete aspiration, got: {cycles}"
    )
    print("PASS: 5/5 complete aspiration in same category -> no zero_learning_velocity (g-001-12)")


def _with_zero_velocity_probe(fn):
    """Run fn with the trajectory probe forced to velocity-0 and the temp-report
    suppression forced off, so the zero_learning_velocity branch is REACHABLE in
    a hermetic fixture (the real probe fails open on a nonexistent aspiration,
    making fire vs suppress indistinguishable — both yield no cycle)."""
    orig_run, orig_reports = pe._run_script, pe._has_recent_reports
    pe._run_script = lambda cmd, timeout=60: ('{"current_velocity": 0}', "", 0)
    pe._has_recent_reports = lambda *a, **k: False
    try:
        return fn()
    finally:
        pe._run_script, pe._has_recent_reports = orig_run, orig_reports


def _velocity_fixture(work_classes):
    """3 completed same-category Fix goals (work_class per element; None omits
    the field) + 2 pending pads keeping completion_ratio 3/5 = 0.6 < 0.8 so the
    g-001-12 gate does not mask the g-115-2492 branch under test."""
    goals = []
    for i, wc in enumerate(work_classes):
        g = {"id": f"g-test-{i}", "status": "completed", "title": f"Fix: thing {i}",
             "category": "product-parity"}
        if wc is not None:
            g["work_class"] = wc
        goals.append(g)
    goals += [
        {"id": f"g-test-p{i}", "status": "pending", "title": f"Fix: pending {i}",
         "category": "product-parity"}
        for i in range(2)
    ]
    return _build_compact(goals)


def test_all_product_window_no_velocity_cycle():
    """ (rb-3820): 3 completed work_class=product goals, velocity 0
    → NO zero_learning_velocity. Product deliverables are sibling-repo commits,
    invisible to all five velocity counters — the zero is expected, not a stall.
    Canonical: asp-335 flagged during Vinheim/Lodestar Fix-close stretches."""
    result = _with_zero_velocity_probe(
        lambda: _run_cycles(_velocity_fixture(["product", "product", "product"]))
    )
    reasons = [c.get("reason") for c in result.get("cycles", [])]
    assert "zero_learning_velocity" not in reasons, (
        f"all-product window must suppress zero_learning_velocity (g-115-2492): {result}"
    )
    print("PASS: all-product window -> no zero_learning_velocity (g-115-2492)")


def test_mixed_class_window_velocity_cycle_fires():
    """Control for : a MIXED window (2 product + 1 framework) with
    velocity 0 still fires — strict all() keeps the detector live, and this
    proves the monkeypatched probe actually reaches the firing branch (making
    the all-product no-fire above meaningful, not a fixture artifact)."""
    result = _with_zero_velocity_probe(
        lambda: _run_cycles(_velocity_fixture(["product", "product", "framework"]))
    )
    reasons = [c.get("reason") for c in result.get("cycles", [])]
    assert "zero_learning_velocity" in reasons, (
        f"mixed-class window must still fire zero_learning_velocity: {result}"
    )
    print("PASS: mixed product/framework window -> zero_learning_velocity still fires")


def test_missing_work_class_velocity_cycle_fires():
    """Legacy goals without work_class fail the == 'product' equality → behavior
    unchanged (safe-cutover semantics per g-115-2187-t): velocity 0 still fires."""
    result = _with_zero_velocity_probe(
        lambda: _run_cycles(_velocity_fixture([None, None, None]))
    )
    reasons = [c.get("reason") for c in result.get("cycles", [])]
    assert "zero_learning_velocity" in reasons, (
        f"work_class-less legacy window must keep firing (safe cutover): {result}"
    )
    print("PASS: missing work_class -> zero_learning_velocity unchanged (legacy safe)")


# --- Artifact scan, plateau_exempt and Alert: (experience records, aspiration opt-out, triage prefix) ---

_WINDOW = [{"id": f"g-test-{i}"} for i in range(3)]


def _in_tree(files, fn):
    """Run fn() with precheck-eval's PROJECT_ROOT/AGENT_DIR pointed at a throwaway
    tree. files: {relative path: age in days (0 = fresh)}; the bound agent is alpha."""
    saved = (pe.PROJECT_ROOT, pe.AGENT_DIR)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "agents" / "alpha").mkdir(parents=True)
        for rel, age_days in files.items():
            f = root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x", encoding="utf-8")
            if age_days:
                t = time.time() - age_days * 86400
                os.utime(f, (t, t))
        pe.PROJECT_ROOT, pe.AGENT_DIR = root, root / "agents" / "alpha"
        try:
            return fn()
        finally:
            pe.PROJECT_ROOT, pe.AGENT_DIR = saved


def _has_reports(files, source="world"):
    return _in_tree(files, lambda: pe._has_recent_reports("asp-test", _WINDOW, 7, source=source))


def _with_velocity_zero(fn, traj=None):
    """Trajectory probe forced to velocity 0 (or to the full reading `traj`, when
    given) but the REAL _has_recent_reports, so the artifact scan is what decides
    fire vs no-fire (contrast _with_zero_velocity_probe, which stubs the scan out)."""
    orig_run = pe._run_script
    out = json.dumps({"current_velocity": 0} if traj is None else traj)
    pe._run_script = lambda cmd, timeout=60: (out, "", 0)
    try:
        return fn()
    finally:
        pe._run_script = orig_run


def _window_fixture(titles, **asp_extra):
    """3 completed same-category goals with the given titles + 2 pending pads
    (completion_ratio 0.6 < 0.8, so the g-001-12 gate does not mask the branch
    under test) on a world-queue aspiration; asp_extra lands on the aspiration."""
    goals = [{"id": f"g-test-{i}", "status": "completed", "title": t, "category": "product-parity"}
             for i, t in enumerate(titles)]
    goals += [{"id": f"g-test-p{i}", "status": "pending", "title": f"Fix: pending {i}",
               "category": "product-parity"} for i in range(2)]
    compact = _build_compact(goals)
    compact["aspirations"][0]["source"] = "world"
    compact["aspirations"][0].update(asp_extra)
    return compact


def _fires(compact, files, traj=None):
    """Whether cmd_cycles raises zero_learning_velocity at velocity 0 over `files`
    (or on the trajectory reading `traj`, when given)."""
    result = _in_tree(files, lambda: _with_velocity_zero(lambda: _run_cycles(compact), traj))
    return "zero_learning_velocity" in [c.get("reason") for c in result.get("cycles", [])]


def test_experience_record_named_for_window_goal_counts():
    """An experience record named exp-<goal-id>[-slug].md for a window goal is a
    learning artifact -- the per-goal one the temp-only scan never saw."""
    for name in ("exp-g-test-1-fix-thing.md", "exp-g-test-2.md"):
        assert _has_reports({f"agents/alpha/experience/{name}": 0}), f"{name} should count"
    print("PASS: exp-<goal-id>[-slug].md for a window goal counts as an artifact")


def test_experience_name_boundary_and_other_goals_do_not_count():
    """exp-g-test-10-* is not g-test-1's (the far side of the boundary), and a
    record for a goal outside the window, or a non-exp .md, is not an artifact."""
    for name in ("exp-g-test-10-other.md", "exp-g-other-1-x.md", "RECEIPT-g-test-1.md", "g-test-1.md"):
        assert not _has_reports({f"agents/alpha/experience/{name}": 0}), f"{name} must not count"
    both = {"agents/alpha/experience/exp-g-test-10-other.md": 0,
            "agents/alpha/experience/exp-g-test-1-x.md": 0}
    assert _has_reports(both), "positive control: the right record beside the boundary miss counts"
    print("PASS: experience name boundary holds; other goals' records do not count")


def test_aspiration_id_is_not_matched_against_experience_names():
    """exp names are keyed by goal; a record whose slug merely mentions the
    aspiration belongs to some other goal and does not count."""
    assert not _has_reports({"agents/alpha/experience/exp-g-zzz-1-asp-test-note.md": 0})
    print("PASS: aspiration id is matched against temp names only, not experience names")


def test_stale_experience_record_does_not_count():
    name = "agents/alpha/experience/exp-g-test-1-x.md"
    assert _has_reports({name: 0}), "positive control: the fresh record counts"
    assert not _has_reports({name: 30}), "a 30-day-old record is outside the 7-day signal window"
    print("PASS: experience record older than report_signal_age_days does not count")


def test_experience_scan_is_queue_scoped():
    """guard-6492: goal ids are per-queue. A record in another agent's experience/
    counts for a world-queue aspiration only; the bound agent's own counts for both."""
    other = {"agents/bravo/experience/exp-g-test-1-x.md": 0}
    own = {"agents/alpha/experience/exp-g-test-1-x.md": 0}
    assert _has_reports(other, source="world")
    assert not _has_reports(other, source="agent")
    assert not _has_reports(other, source=None)
    assert _has_reports(own, source="agent")
    print("PASS: other agents' experience counts for world-queue aspirations only")


def test_temp_report_scan_unchanged():
    """The pre-existing temp/*.md filename match still decides on its own."""
    assert _has_reports({"agents/alpha/temp/g-test-1-briefing.md": 0})
    assert _has_reports({"agents/bravo/temp/asp-test-note.md": 0})
    assert not _has_reports({"agents/alpha/temp/unrelated.md": 0})
    print("PASS: temp/*.md goal-id / aspiration-id match unchanged")


def test_window_with_experience_records_no_velocity_cycle():
    """A window whose goals have goal-id-named experience records is not flagged
    zero_learning_velocity; the same window with no artifact still is."""
    compact = _window_fixture(["Fix: a", "Fix: b", "Fix: c"])
    every = {f"agents/alpha/experience/exp-g-test-{i}-fix.md": 0 for i in range(3)}
    assert not _fires(compact, every)
    # one record in the window is enough: velocity is a window total, 0 only when nothing landed
    assert not _fires(compact, {"agents/alpha/experience/exp-g-test-2-fix.md": 0})
    # negative controls: nothing, a boundary miss + a stale record -> still flagged
    assert _fires(compact, {})
    assert _fires(compact, {"agents/alpha/experience/exp-g-test-10-fix.md": 0,
                            "agents/alpha/experience/exp-g-test-1-fix.md": 30})
    print("PASS: experience records suppress zero_learning_velocity; no artifact still fires")


def test_cycles_passes_the_aspiration_queue_to_the_artifact_scan():
    """The call site hands the aspiration's queue to the scan: a record in another
    agent's experience/ clears a world-queue aspiration and not an agent-queue one."""
    other = {"agents/bravo/experience/exp-g-test-1-fix.md": 0}
    titles = ["Fix: a", "Fix: b", "Fix: c"]
    assert not _fires(_window_fixture(titles), other)
    assert _fires(_window_fixture(titles, source="agent"), other)
    print("PASS: cmd_cycles scopes the experience scan by the aspiration's source")


def test_alert_window_no_velocity_cycle():
    """Alert: goals are operational triage with no learning intent: a window of
    them is a primitive window (like Apply:/Batch:), a mixed window still fires."""
    assert not _fires(_window_fixture(["Alert: job failed", "Alert: deadline watch", "Alert: job failed"]), {})
    assert _fires(_window_fixture(["Alert: job failed", "Alert: deadline watch", "Fix: thing"]), {})
    print("PASS: 3 Alert: goals -> no zero_learning_velocity; mixed window still fires")


def test_alert_prefix_is_a_primitive_but_not_an_origin_signal_kind():
    import _prefix_registry as reg
    assert "Alert:" in reg.PRIMITIVE_PREFIXES
    assert reg.signal_kind_for_title("Alert: job failed") is None
    assert "alert" not in [k for _, k in reg.SIGNAL_KIND_PRIMITIVES]
    print("PASS: Alert: registered in PRIMITIVE_PREFIXES, kept out of SIGNAL_KIND_PRIMITIVES")


def test_plateau_exempt_aspiration_no_velocity_cycle():
    """An aspiration marked plateau_exempt: true is not flagged zero_learning_velocity
    (aspiration-trajectory.py honours the same record flag). Strict boolean."""
    titles = ["Fix: a", "Fix: b", "Fix: c"]
    assert _fires(_window_fixture(titles), {}), "control: the unmarked window fires"
    assert not _fires(_window_fixture(titles, plateau_exempt=True), {})
    for v in (False, "true", 1, None):
        assert _fires(_window_fixture(titles, plateau_exempt=v), {}), f"{v!r} must keep detection on"
    print("PASS: plateau_exempt is True -> no zero_learning_velocity; anything else keeps it")


def test_plateau_exempt_does_not_exempt_repeated_failure():
    goals = [
        {"id": f"g-test-{i}", "status": "skipped", "title": f"Apply: something {i}",
         "started": "2026-07-14T10:00:00", "category": "npc-cognition"}
        for i in range(3)
    ]
    compact = _build_compact(goals)
    compact["aspirations"][0]["plateau_exempt"] = True
    reasons = [c.get("reason") for c in _run_cycles(compact).get("cycles", [])]
    assert "repeated_failure" in reasons, f"plateau_exempt must not mask repeated_failure: {reasons}"
    print("PASS: plateau_exempt does not suppress repeated_failure")


def test_plateau_exempt_survives_the_real_aspiration_projection():
    """ class: a cycles-side check on a field the compact projection
    strips is a dead branch. Run the daemon's own _compact_aspiration and require
    the aspiration-level flag to come through while goal tags do not."""
    text = _DAEMON_ENDPOINT.read_text(encoding="utf-8")
    node = next(n for n in ast.parse(text).body
                if isinstance(n, ast.FunctionDef) and n.name == "_compact_aspiration")
    ns = {"Dict": typing.Dict, "Any": typing.Any, "_COMPACT_GOAL_KEEP": _real_keep_set()}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "_compact_aspiration", "exec"), ns)
    out = ns["_compact_aspiration"](
        {"id": "asp-x", "plateau_exempt": True, "description": "d",
         "goals": [{"id": "g-1", "title": "t", "tags": ["x"]}]}, "world")
    assert out["plateau_exempt"] is True, f"plateau_exempt stripped by the projection: {out}"
    assert out["source"] == "world" and "description" not in out
    assert out["goals"] == [{"id": "g-1", "title": "t"}]
    print("PASS: plateau_exempt survives the real aspiration projection")


def _real_compact_aspiration():
    """The daemon's own _compact_aspiration, bound to the real keep-set."""
    text = _DAEMON_ENDPOINT.read_text(encoding="utf-8")
    node = next(n for n in ast.parse(text).body
                if isinstance(n, ast.FunctionDef) and n.name == "_compact_aspiration")
    ns = {"Dict": typing.Dict, "Any": typing.Any, "_COMPACT_GOAL_KEEP": _real_keep_set()}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "_compact_aspiration", "exec"), ns)
    return ns["_compact_aspiration"]


def _closed(gid, status, closed_at=None):
    """A terminal goal as the store holds it: attempted (`started`), carrying the
    close stamp the status writer adds. closed_at=None models a goal with no stamp."""
    g = {"id": gid, "status": status, "title": f"Apply: {gid}", "category": "framework",
         "started": "2026-10-10T08:00:00", "outcome_note": "n"}
    if closed_at is not None:
        g["completed_at"] = closed_at
    return g


def _cycle_reasons(goals):
    """cmd_cycles' reasons for goals given in STORE order, after the real projection."""
    asp = _real_compact_aspiration()({"id": "asp-test", "status": "active", "goals": goals}, "world")
    return [c.get("reason") for c in _run_cycles({"aspirations": [asp]}).get("cycles", [])]


def _unstamped(goals):
    return [{k: v for k, v in g.items() if k != "completed_at"} for g in goals]


def test_close_order_clears_a_flag_the_store_order_window_would_raise():
    """: two attempted skips sit LAST in store order but closed BEFORE
    three later completions. The three newest closes hold no skip, so
    repeated_failure must not fire; the store-order window holds both and would."""
    goals = [
        _closed("g-0", "completed", "2026-10-20T10:00:00"),
        _closed("g-1", "completed", "2026-10-21T10:00:00"),
        _closed("g-2", "skipped", "2026-10-01T10:00:00"),
        _closed("g-3", "skipped", "2026-10-02T10:00:00"),
        _closed("g-4", "completed", "2026-10-22T10:00:00"),
    ]
    assert "repeated_failure" not in _cycle_reasons(goals), (
        "the three newest closes hold no skip; the store-order window must not decide"
    )
    assert "repeated_failure" in _cycle_reasons(_unstamped(goals)), (
        "control: with no stamps the same goals order by store position and fire"
    )
    print("PASS: close order clears a flag the store-order window would raise (g-115-12709)")


def test_close_order_raises_a_flag_the_store_order_window_would_miss():
    """: two attempted skips closed most recently but sit FIRST in store
    order. The store-order window (the last three) holds none and misses them."""
    goals = [
        _closed("g-0", "skipped", "2026-10-22T10:00:00"),
        _closed("g-1", "skipped", "2026-10-23T10:00:00"),
        _closed("g-2", "completed", "2026-10-01T10:00:00"),
        _closed("g-3", "completed", "2026-10-02T10:00:00"),
        _closed("g-4", "completed", "2026-10-03T10:00:00"),
    ]
    assert "repeated_failure" in _cycle_reasons(goals), (
        "the two newest closes are skips and sit in the newest three"
    )
    assert "repeated_failure" not in _cycle_reasons(_unstamped(goals)), (
        "control: with no stamps the store-order window holds none and stays quiet"
    )
    print("PASS: close order raises a flag the store-order window would miss (g-115-12709)")


def test_goal_with_no_completed_at_sorts_oldest():
    """: a goal with no usable stamp sorts before every dated one and
    undated goals keep store order, so a compact built before the daemon carried
    the key behaves as before. A non-string stamp counts as no stamp, not a crash."""
    mixed = [
        _closed("g-0", "skipped", "2026-10-22T10:00:00"),
        _closed("g-1", "skipped", "2026-10-23T10:00:00"),
        _closed("g-2", "completed"),
        _closed("g-3", "completed"),
        _closed("g-4", "completed"),
    ]
    assert "repeated_failure" in _cycle_reasons(mixed), (
        "undated completions sort OLDER than both dated skips, which stay in the newest three"
    )
    bad_stamp = mixed[:4] + [dict(_closed("g-4", "completed"), completed_at=12345)]
    assert _cycle_reasons(bad_stamp) == _cycle_reasons(mixed)
    legacy = [_closed(f"g-{i}", "skipped") for i in range(3)]
    assert "repeated_failure" in _cycle_reasons(legacy), "all undated: store order, as before"
    print("PASS: a goal with no completed_at sorts oldest; undated windows keep store order")


def test_completed_at_survives_the_real_projection():
    """ class: an ordering key the projection strips is a dead branch.
    Runs the daemon's own _compact_aspiration over a full record."""
    assert "completed_at" in _real_keep_set(), (
        "cmd_cycles orders its window on completed_at; stripped by the projection "
        "it would never see the key (g-115-12709)"
    )
    out = _real_compact_aspiration()(
        {"id": "asp-x", "goals": [{"id": "g-1", "status": "completed",
                                   "completed_at": "2026-10-22T10:00:00", "outcome_note": "n"}]},
        "world")
    assert out["goals"] == [{"id": "g-1", "status": "completed",
                             "completed_at": "2026-10-22T10:00:00"}], out
    print("PASS: completed_at survives the real aspiration projection")


# --- Credit-pending windows (): an unsettled window is not a zero window ---

def _credit_goal(n, worker, day=None):
    """A completed goal as the store holds it, closed on 2026-10-<day> (default 20+n, so a
    higher n closes later). worker=True: closed by a worker Body whose learning the reducer
    has not merged -- no retrospective marker, so the trajectory lists it credit-pending
    (g-306-518). worker=False: closed by the reducer, so its zero is a settled zero."""
    g = {"id": f"g-test-{n}", "status": "completed", "title": f"Fix: thing {n}",
         "category": "framework", "started": "2026-10-10T08:00:00",
         "completed_at": f"2026-10-{20 + n if day is None else day}T10:00:00",
         "outcome_note": "n", "executed_by": "alpha"}
    if worker:
        g["completed_by_role"] = "worker"
    return g


def _credit_case(goals):
    """(compact, trajectory) for these completed goals. The compact is the daemon's own
    projection plus 4 pending pads (5 of 9 completed, 0.56 < 0.8, so the g-001-12 gate does
    not mask the branch under test). The trajectory is what the REAL aspiration-trajectory.py
    builds for them, with nothing drained and alpha owning the capture slots."""
    pads = [{"id": f"g-test-p{i}", "status": "pending", "title": f"Fix: pending {i}",
             "category": "framework"} for i in range(4)]
    asp = _real_compact_aspiration()(
        {"id": "asp-test", "status": "active", "goals": goals + pads}, "world")
    shared = {
        "config": {"velocity_window": 5, "plateau_threshold": 0.2, "diminishing_returns_window": 5},
        "reasoning_bank": [], "guardrails": [], "pattern_sigs": [], "tree_data": {},
        "tree_attribution": {}, "script_convention_attribution": {},
        "pending_capture_goal_ids": set(), "capture_owner": "alpha",
        "asp_sources": [[{"id": "asp-test", "title": "t", "status": "active", "goals": goals}], []],
    }
    return {"aspirations": [asp]}, at.build_trajectory("asp-test", shared=shared)


def test_credit_pending_window_no_velocity_cycle():
    """ (asp-383 2026-10-26, asp-370 2026-11-03): velocity reads 0.0 over the
    SETTLED goals while the goals in the lookback window are worker closes whose learning
    has not been merged yet, so the window is unsettled and is not flagged. Fixture shaped
    like the asp-383 reading: 5 completed, 4 credit-pending, velocity read over 1 settled
    goal, which is the OLDEST close and so sits outside the window."""
    compact, traj = _credit_case([_credit_goal(0, False)] + [_credit_goal(n, True) for n in range(1, 5)])
    assert (traj["current_velocity"], traj["credit_pending_count"], traj["completed_goals_count"],
            traj["credit_strata"]["window"]["size"]) == (0.0, 4, 5, 1), traj["summary"]
    assert traj["credit_pending_goal_ids"] == ["g-test-1", "g-test-2", "g-test-3", "g-test-4"]
    assert not _fires(compact, {}, traj), "an unsettled window must not raise zero_learning_velocity"
    # Control, the pre-fix wiring's verdict on this SAME compact: the reading without the key
    # the rule reads is what cmd_cycles saw before, and it flags (guard-4281).
    unkeyed = {k: v for k, v in traj.items() if k != "credit_pending_goal_ids"}
    assert _fires(compact, {}, unkeyed), "control: the same reading without the pending list flags"
    # The other direction: a settled window with zero artifacts still flags.
    settled_compact, settled = _credit_case([_credit_goal(n, False) for n in range(5)])
    assert settled["credit_pending_count"] == 0 and settled["current_velocity"] == 0.0
    assert _fires(settled_compact, {}, settled), "a settled zero window must still raise it"
    print("PASS: a window of credit-pending goals is unsettled; a settled zero window still flags (g-115-13356)")


def test_credit_pending_goal_outside_the_window_does_not_exempt():
    """The rule is scoped to the lookback window, not the aspiration (). Pending
    goals older than the three newest closes leave the window settled, so it still flags;
    one pending goal anywhere inside the window makes it unsettled."""
    outside, t = _credit_case([_credit_goal(0, True), _credit_goal(1, True)]
                              + [_credit_goal(n, False) for n in range(2, 5)])
    assert t["credit_pending_goal_ids"] == ["g-test-0", "g-test-1"] and t["current_velocity"] == 0.0
    assert _fires(outside, {}, t), "pending goals outside the window must not silence a settled window"
    for pending_at in (4, 2):  # the newest close, then the oldest member of the window
        inside, t = _credit_case([_credit_goal(n, n == pending_at) for n in range(5)])
        assert t["credit_pending_goal_ids"] == [f"g-test-{pending_at}"] and t["current_velocity"] == 0.0
        assert not _fires(inside, {}, t), f"a pending goal at g-test-{pending_at} (in the window) must exempt"
    print("PASS: credit-pending goals outside the lookback window do not exempt; one inside does (g-115-13356)")


def test_credit_pending_window_is_the_close_order_window():
    """The goals the rule looks at are the ones cmd_cycles' window holds -- the newest closes
    by completed_at (g-115-12709) -- not the last entries in store order (rb-9299). Here the
    store order runs OPPOSITE to the close order: g-test-0 closes last, g-test-4 first, so
    the window is g-test-0..2."""
    def case(pending):
        return _credit_case([_credit_goal(n, n in pending, day=24 - n) for n in range(5)])

    compact, t = case({3, 4})  # the store-order tail, but the OLDEST closes
    assert sorted(t["credit_pending_goal_ids"]) == ["g-test-3", "g-test-4"] and t["current_velocity"] == 0.0
    assert _fires(compact, {}, t), "pending goals in the store-order tail, outside the window, must not exempt"
    compact, t = case({0})  # the NEWEST close, first in store order
    assert t["credit_pending_goal_ids"] == ["g-test-0"] and t["current_velocity"] == 0.0
    assert not _fires(compact, {}, t), "the newest close is in the window wherever it sits in store order"
    print("PASS: the credit-pending check reads the close-order window, not store order (g-115-13356)")


def test_credit_pending_goal_ids_name_goals_the_projection_keeps():
    """ class / rb-2346 rail: the rule joins the trajectory's pending ids to the
    window on goal id, so every pending id must still be a goal id in the projected compact.
    Runs the daemon's own _compact_aspiration."""
    assert "id" in _real_keep_set(), "cmd_cycles joins on goal id; stripped by the projection it would match nothing"
    compact, t = _credit_case([_credit_goal(0, False)] + [_credit_goal(n, True) for n in range(1, 5)])
    kept = {g["id"] for g in compact["aspirations"][0]["goals"]}
    assert t["credit_pending_goal_ids"] and set(t["credit_pending_goal_ids"]) <= kept, (
        t["credit_pending_goal_ids"], kept)
    print("PASS: the goal ids the trajectory lists as credit-pending survive the real aspiration projection")


# --- : condition-report skips -------------------------------------
# The titles are the producers' real ones (live asp-115 goals, 2026-11-24..27).
_DRIFT_TITLE = "Investigate: git/capacity drift on alpha's box [cc-07] - behind=58 (>50); live-carrier-unconsumed=102 (>100)"
_BODY_HELD_TITLE = "Investigate: Body 8913fdff has held g-115-13484 for 49 h with a live carrier (alert threshold 48 h)"
# The Body-hold probe's title since 34b89b6c10 (, 2026-12-07): one goal per holder Body.
# Rendered from its template with the gate's 48 h cap; no goal of this shape was in the store on 2026-12-09.
_BODY_HOLDS_TITLE = "Investigate: Body 65bae53a holds 2 goal(s) past the 48 h cap with a live carrier (oldest held 49 h)"
_STRANDED_TITLE = "Investigate: g-115-16023 closed completed but its commit is stranded on an unmerged branch (PR #138)"
# The sweep's tier-2 titles since 2026-12-11 (goal-title standard): the flagged goal's title first, then
# STRANDED_TITLE_TAIL; STRANDED_TITLE_BARE when that title leaves too little. Rendered from the
# constants; no goal of these shapes was in the store on 2026-12-11.
_STRANDED_TITLE_NEW = "Investigate: Retire the widget cache — stranded, PR unmerged"
_STRANDED_TITLE_BARE = "Investigate: stranded commit, unmerged PR"


def _condition_report_compact(closed_titles):
    """asp-115 as it read on 2026-11-27: three older real closes (three categories, so the
    velocity branch stays out of it), then the given goals skipped after them, each carrying
    started (a Body claimed it to judge it). The goals go through the REAL keep-set, so
    origin_signal is stripped exactly as in production."""
    keep = _real_keep_set()
    goals = [
        {"id": f"g-test-{i}", "status": "completed", "title": f"Fix: real close {i}",
         "started": "2026-11-27T08:00:00", "completed_at": f"2026-11-27T09:0{i}:00",
         "category": f"cat-{i}"}
        for i in range(3)
    ] + [
        {"id": f"g-test-s{i}", "status": "skipped", "title": t,
         "started": "2026-11-27T10:00:00", "completed_at": f"2026-11-27T11:1{i}:00",
         "category": "framework-infrastructure", "origin_signal": f"investigate:test-{i}"}
        for i, t in enumerate(closed_titles)
    ]
    return _build_compact([_project(g, keep) for g in goals])


def _failure_flagged(compact):
    return any(c.get("reason") == "repeated_failure" for c in _run_cycles(compact).get("cycles", []))


def test_condition_report_skips_no_cycle():
    """: the live asp-115 windows of 2026-11-24..27 (a probe's or sweep's condition
    report skipped after a Body claimed it) must NOT trip repeated_failure, and the same
    fixtures DO trip it once the title table is emptied: the positive control, so the pass
    cannot be a fixture that never flagged."""
    keep = _real_keep_set()
    assert "origin_signal" not in keep, (
        "origin_signal is now in the LIVE projection keep-set, so the title is no longer the "
        "only carrier of a condition report's producer (g-115-14131); re-evaluate the table")
    assert "title" in keep and "started" in keep and "completed_at" in keep
    cases = {
        "git-drift pair": [_DRIFT_TITLE, _DRIFT_TITLE.replace("cc-07", "cc-15")],
        "body-held pair": [_BODY_HELD_TITLE, _BODY_HELD_TITLE.replace("8913fdff", "65bae53a")],
        "body-holds pair": [_BODY_HOLDS_TITLE, _BODY_HOLDS_TITLE.replace("65bae53a", "8913fdff")],
        "stranded-commit pair": [_STRANDED_TITLE, _STRANDED_TITLE.replace("16023", "16257")],
        "stranded-commit pair, 2026-12-11 titles": [_STRANDED_TITLE_NEW, _STRANDED_TITLE_BARE],
        "one of each": [_DRIFT_TITLE, _STRANDED_TITLE],
    }
    saved = pe._CONDITION_REPORT_TITLES
    for label, titles in cases.items():
        compact = _condition_report_compact(titles)
        assert not _failure_flagged(compact), f"{label}: condition-report skips tripped repeated_failure"
        try:
            pe._CONDITION_REPORT_TITLES = re.compile(r"(?!)")
            assert _failure_flagged(compact), f"{label}: control: with the table emptied the window must flag"
        finally:
            pe._CONDITION_REPORT_TITLES = saved
    print("PASS: condition-report skips (started, projected) -> no repeated_failure; emptied table flags (g-115-14131)")


def test_condition_report_exclusion_is_narrow():
    """: the table drops only SKIPPED goals whose title STARTS with a producer's
    template. A near-miss title, a title that only CONTAINS a template, a COMPLETED condition
    report, and genuine failures beside a condition report all still count."""
    for title in (
        "Investigate: git status drift on the box",
        "Apply: clear the Investigate: git/capacity drift on backlog",
        "Investigate: Body review of the hold policy",
        "Investigate: g-115-1 closed completed and its commit landed",
        "Investigate: stranded commit, unmerged PRs across the fleet",
        "Investigate: stranded commit review",
        "Investigate: why some PRs end stranded, PR unmerged — and how often",
    ):
        compact = _condition_report_compact([title, title + " again"])
        assert _failure_flagged(compact), f"a near-miss title must not be excluded: {title!r}"

    keep = _real_keep_set()
    started = "2026-11-27T10:00:00"
    completed_kept = [
        {"id": "g-test-0", "status": "skipped", "title": "Apply: one", "started": started,
         "completed_at": "2026-11-27T11:00:00", "category": "cat-a"},
        {"id": "g-test-1", "status": "skipped", "title": "Apply: two", "started": started,
         "completed_at": "2026-11-27T11:01:00", "category": "cat-b"},
        {"id": "g-test-2", "status": "completed", "title": _STRANDED_TITLE, "started": started,
         "completed_at": "2026-11-27T11:02:00", "category": "cat-c"},
    ]
    assert _failure_flagged(_build_compact([_project(g, keep) for g in completed_kept])), (
        "a completed condition report must stay in the window and two attempted skips must still fire")

    genuine_beside = [
        {"id": "g-test-0", "status": "completed", "title": "Fix: real close", "started": started,
         "completed_at": "2026-11-27T09:00:00", "category": "cat-a"},
        {"id": "g-test-1", "status": "skipped", "title": "Apply: one", "started": started,
         "completed_at": "2026-11-27T10:00:00", "category": "cat-b"},
        {"id": "g-test-2", "status": "skipped", "title": "Apply: two", "started": started,
         "completed_at": "2026-11-27T10:10:00", "category": "cat-c"},
        {"id": "g-test-3", "status": "skipped", "title": _DRIFT_TITLE, "started": started,
         "completed_at": "2026-11-27T11:00:00", "category": "cat-d"},
    ]
    assert _failure_flagged(_build_compact([_project(g, keep) for g in genuine_beside])), (
        "two genuine attempted skips must still fire when a condition report was closed after them")
    print("PASS: condition-report exclusion is skipped-only, prefix-only and leaves genuine failures (g-115-14131)")


def test_condition_report_titles_name_their_producers():
    """: each row of the table is a copy of a title its producer builds. Pin the copy
    to the producer's source, so a reworded producer fails here instead of quietly re-opening the
    false positive, and pin each real title shape to the table."""
    watchdog = (SCRIPT_DIR / "agent-watchdog.py").read_text(encoding="utf-8")
    sweep = (SCRIPT_DIR / "completed-not-committed-sweep.py").read_text(encoding="utf-8")
    assert "Investigate: git/capacity drift on " in watchdog, "GitDriftProbe title template moved"
    assert ("Investigate: Body %s holds %d goal(s) past the %s h cap with a " in watchdog
            and "live carrier (oldest held %.0f h)" in watchdog), "Body-hold probe title template moved"
    assert ('STRANDED_TITLE_TAIL = " — stranded, PR unmerged"' in sweep
            and 'STRANDED_TITLE_BARE = "Investigate: stranded commit, unmerged PR"' in sweep), (
        "completed-not-committed-sweep tier 2 title template moved")
    assert ("tail=STRANDED_TITLE_TAIL" in sweep and "fallback=STRANDED_TITLE_BARE" in sweep), (
        "completed-not-committed-sweep tier 2 title no longer built from its constants")
    # _STRANDED_TITLE is the template before 2026-12-11; open goals of that shape remain.
    for title in (_DRIFT_TITLE, _BODY_HELD_TITLE, _BODY_HOLDS_TITLE, _STRANDED_TITLE,
                  _STRANDED_TITLE_NEW, _STRANDED_TITLE_BARE):
        assert pe._CONDITION_REPORT_TITLES.match(title), f"table row lost its real title: {title!r}"
    print("PASS: every condition-report row is pinned to its producer's title template (g-115-14131)")


if __name__ == "__main__":
    test_all_unblock_skips_no_cycle()
    test_genuine_repeated_failure_still_detected()
    test_never_attempted_skips_no_cycle()
    test_residual_carrier_skips_no_cycle()
    test_residual_exclusion_is_narrow()
    test_synthetic_skips_fire_post_removal()
    test_cmd_cycles_through_real_projection()
    test_near_complete_same_category_no_velocity_cycle()
    test_all_product_window_no_velocity_cycle()
    test_mixed_class_window_velocity_cycle_fires()
    test_missing_work_class_velocity_cycle_fires()
    test_experience_record_named_for_window_goal_counts()
    test_experience_name_boundary_and_other_goals_do_not_count()
    test_aspiration_id_is_not_matched_against_experience_names()
    test_stale_experience_record_does_not_count()
    test_experience_scan_is_queue_scoped()
    test_temp_report_scan_unchanged()
    test_window_with_experience_records_no_velocity_cycle()
    test_cycles_passes_the_aspiration_queue_to_the_artifact_scan()
    test_alert_window_no_velocity_cycle()
    test_alert_prefix_is_a_primitive_but_not_an_origin_signal_kind()
    test_plateau_exempt_aspiration_no_velocity_cycle()
    test_plateau_exempt_does_not_exempt_repeated_failure()
    test_plateau_exempt_survives_the_real_aspiration_projection()
    test_close_order_clears_a_flag_the_store_order_window_would_raise()
    test_close_order_raises_a_flag_the_store_order_window_would_miss()
    test_goal_with_no_completed_at_sorts_oldest()
    test_completed_at_survives_the_real_projection()
    test_credit_pending_window_no_velocity_cycle()
    test_credit_pending_goal_outside_the_window_does_not_exempt()
    test_credit_pending_window_is_the_close_order_window()
    test_credit_pending_goal_ids_name_goals_the_projection_keeps()
    test_condition_report_skips_no_cycle()
    test_condition_report_exclusion_is_narrow()
    test_condition_report_titles_name_their_producers()
    print()
    print("ALL cmd_cycles FILTER TESTS PASS")
