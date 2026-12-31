"""test_unblock_parent_status_sweep_integration.py - .

Integration test for unblock-parent-status-sweep.py --apply mutation path.
Complements test_unblock_parent_status_sweep.py (which exercises the helper
functions parse_parent_id, is_unblock_goal, is_already_swept, TERMINAL_STATES
at the unit level only). This file builds a real tempdir world+agent queue,
runs the script under DaemonFixture (script uses _rt.aspirations_read),
and asserts mutations land on disk.

The gap this closes (per g-115-699): g-250-76 shipped 12 unit tests covering
helpers, but the full --apply path -- scan active queues -> identify
Unblock+parent-terminal pair -> run aspirations.py update-goal twice ->
verify status=skipped + outcome_note set -- was not regression-pinned. A
silent regression in _mark_skipped (e.g., update sequence swapped, env
var missing, daemon write path drift after the 2026-05-14 cutover) would
not be caught by the unit tests.

Lanes:
  1. happy_path: Unblock + parent in terminal state (skipped) -> applied=1,
     status flips to skipped, outcome_note starts with "parent resolved
     without action needed".
  2a. partial_write_is_repaired: Unblock carrying the sweep phrase but a
     NON-terminal status (the state a failed second write leaves) -> applied=1,
     status flips to skipped. Self-heals; g-115-5097 inverted this lane, which
     previously asserted applied=0 and so pinned the defect.
  2b. fully_swept_not_reprocessed: Unblock with the sweep phrase AND a terminal
     status -> applied=0, untouched. Carries the no-double-mutate invariant.
  3. parent_pending_not_applied: Unblock + parent.status=pending ->
     candidates=0, applied=0, Unblock untouched.

Pattern: mirrors test_inactivity_detector.py:
DaemonFixture spins an in-process daemon pointing at tempdir world; subprocess
invocation receives MIND_WORLD + MIND_AGENT + MIND_AGENT_DIR env so the
script's _mark_skipped subprocess call (sys.executable + aspirations.py
update-goal) reaches the same temp world.

Run: py -3 -m pytest core/scripts/tests/test_unblock_parent_status_sweep_integration.py -v
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
SWEEP = CORE_SCRIPTS / "unblock-parent-status-sweep.py"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from _daemon_fixture import DaemonFixture  # noqa: E402


def _make_world_with_pair(tmp: Path, *, parent_status: str = "skipped",
                          unblock_outcome_note: str | None = None,
                          parent_extra: dict | None = None,
                          unblock_extra: dict | None = None
                          ) -> tuple[Path, Path]:
    """Build tempdir world + agent dir with one Unblock + one parent goal.

    parent_status: status to set on the parent (g-700-69). Use a TERMINAL_STATES
    member (skipped/completed/superseded/archived) for the happy path; use
    "pending" or "in-progress" for the not-eligible path.

    unblock_outcome_note: pre-seed outcome_note on the Unblock. For the
    idempotency test, set this to the canonical sweep phrase so
    _is_already_swept returns True.

    parent_extra / unblock_extra: field overrides merged LAST onto the base
    goal dicts (g-115-2536 — lets the rb-3887 provenance fixture reshape the
    Unblock's parent-link fields without a parallel builder).
    """
    world = tmp / "world"
    world.mkdir()

    parent = {
        "id": "g-700-69",
        "title": "Apply: do thing",
        "description": "Parent goal",
        "status": parent_status,
        "priority": "MEDIUM",
        "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive",
        "participants": ["agent"],
    }
    if parent_status in ("skipped", "completed"):
        parent["outcome_note"] = "parent resolved at test time"

    unblock = {
        "id": "g-700-73",
        "title": "Unblock: behavior for g-700-69",
        "description": "Layer D Unblock filed by capability-gate",
        "status": "pending",
        "priority": "HIGH",
        "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "unblock:g-700-69",
        "participants": ["agent"],
        # Aged so age_h >= 0 (default --max-age-hours=0)
        "created_at": "2026-05-01T00:00:00",
    }
    if unblock_outcome_note is not None:
        unblock["outcome_note"] = unblock_outcome_note
    if parent_extra:
        parent.update(parent_extra)
    if unblock_extra:
        unblock.update(unblock_extra)

    asp = {
        "id": "asp-700",
        "title": "Unblock sweep integration test",
        "motivation": "Test mutation path",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-05-01T00:00:00",
        "goals": [parent, unblock],
    }
    with open(world / "aspirations.jsonl", "w", encoding="utf-8") as f:
        f.write(json.dumps(asp, ensure_ascii=False) + "\n")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")

    agent_dir = tmp / "alpha"
    agent_dir.mkdir()
    (agent_dir / "session").mkdir()
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world, agent_dir


def _run_sweep(world: Path, agent_dir: Path, *, apply: bool = True,
               flags: tuple = ()):
    """Invoke the sweep script. Apply mode triggers mutations; `flags` go last."""
    env = os.environ.copy()
    env["MIND_WORLD"] = str(world)
    env["MIND_AGENT"] = "alpha"
    env["MIND_AGENT_DIR"] = str(agent_dir)
    args = [sys.executable, str(SWEEP),
            "--output", "json",
            "--metrics-log", ""]
    if apply:
        args.append("--apply")
    args.extend(flags)
    proc = subprocess.run(args, capture_output=True, text=True,
                          timeout=20, env=env)
    return proc.returncode, proc.stdout, proc.stderr


def _read_goal(world: Path, goal_id: str) -> dict | None:
    text = (world / "aspirations.jsonl").read_text(encoding="utf-8")
    for line in text.splitlines():
        if not line.strip():
            continue
        asp = json.loads(line)
        for g in asp.get("goals", []):
            if g.get("id") == goal_id:
                return g
    return None


# ---- Tests ----------------------------------------------------------------


def test_happy_path_parent_terminal_unblock_marked_skipped():
    """Canonical Layer D shape: Unblock + parent.status=skipped -> applied=1.

    Lane 1 of the four this file was filed with (g-115-699); "Layer D" is the
    capability-gate defer->Unblock auto-conversion (probe-before-defer.md rule 5,
    core/config/conventions/defer-routing.md).

    After the sweep:
      - applied counter == 1
      - candidates length == 1
      - Unblock goal status == "skipped" on disk
      - Unblock goal outcome_note starts with sweep canonical phrase
      - outcome_note references parent_id and parent.status (audit trail)
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _make_world_with_pair(Path(tmpd),
                                                  parent_status="skipped")
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=True)
            assert rc == 0, f"sweep rc={rc}; stderr={err!r}; stdout={out!r}"
            result = json.loads(out)
            assert result["applied"] == 1, (
                f"expected applied=1 (Unblock+parent-terminal pair), got {result['applied']}; "
                f"candidates={result['candidates']}")
            assert len(result["candidates"]) == 1
            cand = result["candidates"][0]
            assert cand["goal_id"] == "g-700-73"
            assert cand["parent_id"] == "g-700-69"
            assert cand["parent_status"] == "skipped"

            # Verify on-disk mutations
            unblock = _read_goal(world, "g-700-73")
            assert unblock is not None, "Unblock goal disappeared after sweep"
            assert unblock["status"] == "skipped", (
                f"expected status=skipped, got {unblock['status']!r}")
            note = unblock.get("outcome_note") or ""
            assert note.startswith("parent resolved without action needed"), (
                f"outcome_note must start with canonical sweep phrase; got {note!r}")
            assert "g-700-69" in note, (
                f"outcome_note must cite parent_id g-700-69 for audit; got {note!r}")
            assert "skipped" in note, (
                f"outcome_note must cite parent.status=skipped for audit; got {note!r}")


def test_partial_write_is_repaired_not_sealed():
    """ — END-TO-END self-heal, and this test's ASSERTIONS ARE INVERTED
    from what they were before that goal.

    It previously asserted applied==0 and "status must remain pending" for a
    note-bearing goal — i.e. it pinned the DEFECT as correct behaviour, and did
    so convincingly, because "a re-run must not double-mutate" is a real and
    good invariant. The fixture just was not an already-swept goal. It is a
    goal mid-way through a FAILED sweep: _mark_skipped writes outcome_note and
    status as two non-atomic daemon calls, so note-without-terminal-status is
    precisely the state left behind when write 2 fails. Treating it as "already
    swept" is what made the sweep's own partial success seal the goal against
    its own repair, permanently and silently.

    The correct behaviour is to finish the job. Sibling unit-level pin:
    test_partial_write_is_not_already_swept in test_unblock_parent_status_sweep.
    """
    pre_seeded_note = ("parent resolved without action needed "
                       "(parent_id=g-700-69, parent.status=skipped)")
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _make_world_with_pair(
            Path(tmpd),
            parent_status="skipped",
            unblock_outcome_note=pre_seeded_note)
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=True)
            assert rc == 0, f"sweep rc={rc}; stderr={err!r}"
            result = json.loads(out)
            assert result["applied"] == 1, (
                f"a partial write (note, no terminal status) must be RETRIED and "
                f"completed, not skipped as already-swept; got "
                f"applied={result['applied']}")

            unblock = _read_goal(world, "g-700-73")
            assert unblock is not None
            assert unblock["status"] == "skipped", (
                f"the stranded Unblock must reach a terminal status on the next "
                f"run; got {unblock['status']!r}")
            assert unblock["outcome_note"].startswith(
                "parent resolved without action needed"), (
                f"the sweep phrase must survive the repair; got "
                f"{unblock['outcome_note']!r}")


def test_fully_swept_goal_is_not_reprocessed():
    """The no-double-mutate invariant the inverted test above used to carry —
    re-pinned against a goal that is genuinely swept (note AND terminal status)
    rather than one that is merely note-bearing.

    Note this passes for two independent reasons, and that is deliberate
    belt-and-braces: main() excludes non-pending/in-progress goals before
    _is_already_swept is ever consulted, AND the guard itself now requires a
    terminal status. Either alone would hold; pinning the observable outcome
    means a future refactor of either layer still has to keep it true.
    """
    pre_seeded_note = ("parent resolved without action needed "
                       "(parent_id=g-700-69, parent.status=skipped)")
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _make_world_with_pair(
            Path(tmpd),
            parent_status="skipped",
            unblock_outcome_note=pre_seeded_note,
            unblock_extra={"status": "skipped"})
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=True)
            assert rc == 0, f"sweep rc={rc}; stderr={err!r}"
            result = json.loads(out)
            assert result["applied"] == 0, (
                f"a fully-swept Unblock must not re-apply; got "
                f"applied={result['applied']}")
            assert len(result["candidates"]) == 0, (
                f"a fully-swept Unblock must not surface as candidate; got "
                f"{result['candidates']}")

            unblock = _read_goal(world, "g-700-73")
            assert unblock is not None
            assert unblock["status"] == "skipped"
            assert unblock["outcome_note"] == pre_seeded_note, (
                f"a fully-swept Unblock's outcome_note must not change; got "
                f"{unblock['outcome_note']!r}")


def test_parent_pending_not_applied():
    """Negative path: parent.status not in TERMINAL_STATES -> applied=0.

    Pins the TERMINAL_STATES gate (skipped/completed/superseded/archived).
    A pending parent means the Unblock's premise is still live; the sweep
    must not skip it.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _make_world_with_pair(Path(tmpd),
                                                  parent_status="pending")
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=True)
            assert rc == 0, f"sweep rc={rc}; stderr={err!r}"
            result = json.loads(out)
            assert result["applied"] == 0, (
                f"parent.status=pending must NOT trigger mark-skipped; "
                f"got applied={result['applied']}")
            assert len(result["candidates"]) == 0

            # Unblock stays pending; no outcome_note added
            unblock = _read_goal(world, "g-700-73")
            assert unblock is not None
            assert unblock["status"] == "pending"
            assert "outcome_note" not in unblock or not unblock["outcome_note"]


def test_provenance_guard_fires_through_main():
    """rb-3887 guard-FIRING branch through main() ().

    Fixture: discovered_by-only parent link (origin_signal carries no goal-id,
    title has no "for <g-id>" form) on an Unblock created AFTER its parent's
    completed_at, parent terminal. That is the provenance shape — the
    completed parent's audit DISCOVERED this work; the Unblock never waited
    on it. The guard must veto the sweep: candidates empty, applied=0, the
    details[] entry cites rb-3887, and the goal is untouched on disk
    (the g-115-2530/2531 auto-skip FP this guard exists to prevent).
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _make_world_with_pair(
            Path(tmpd),
            parent_status="completed",
            parent_extra={"completed_at": "2026-05-01T00:00:00"},
            unblock_extra={
                # No goal-id in origin_signal -> priority-1 no match
                "origin_signal": "unblock:stranded-forged-body",
                # No "for g-NNN-NN" in title -> priority-2 no match
                "title": "Unblock: commit+push stranded SKILL.md body "
                         "(registered but absent from git)",
                # Priority-3 provenance link
                "discovered_by": "g-700-69",
                # Created AFTER parent completion -> guard must fire
                "created_at": "2026-05-02T00:00:00",
            })
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=True)
            assert rc == 0, f"sweep rc={rc}; stderr={err!r}; stdout={out!r}"
            result = json.loads(out)
            assert result["applied"] == 0, (
                f"provenance-linked Unblock must NOT be swept; "
                f"got applied={result['applied']}")
            assert len(result["candidates"]) == 0, (
                f"guard-vetoed Unblock must not surface as candidate; "
                f"got {result['candidates']}")
            fired = [d for d in result.get("details", [])
                     if d.get("goal_id") == "g-700-73"
                     and "rb-3887" in (d.get("reason") or "")]
            assert fired, (
                f"details[] must record the rb-3887 guard veto for g-700-73; "
                f"details={result.get('details')}")

            # On-disk: goal untouched (status pending, no outcome_note)
            unblock = _read_goal(world, "g-700-73")
            assert unblock is not None
            assert unblock["status"] == "pending", (
                f"guard-vetoed Unblock must stay pending; got {unblock['status']!r}")
            assert not unblock.get("outcome_note"), (
                f"guard-vetoed Unblock must have no outcome_note; "
                f"got {unblock.get('outcome_note')!r}")


def test_untimestamped_unblock_reports_age_uncomputable_not_below_threshold():
    """An Unblock with NO parseable timestamp gets its own verdict, not a threshold one.

    g-115-4093 (from g-115-4084). The age gate used to read

        if age_h is None or age_h < args.max_age_hours:
            ... "reason": f"age {age_h} below threshold {args.max_age_hours}h"

    which rendered the literal string "age None below threshold 0.0h" — not even
    well-formed, let alone true. A reader scanning `reason` sees a threshold word
    and moves on, while the goal is structurally incapable of ever aging into
    eligibility because it has no timestamp at all.

    This is the POSITIVE CONTROL for that fix. The live queue currently yields
    zero uncomputable rows (created_at was backfilled in g-115-4084), so a live
    run cannot distinguish "the branch works" from "the branch is unreachable" —
    exactly the flattering zero the parent goal was about. This test constructs
    the case so the branch is proven reachable.

    Skipping stays correct (guard-420: no arithmetic on a null). Only the NAME
    was wrong. guard-2024.
    """
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # created_at=None is falsy, and no defer_reason_set_at / started exist,
        # so ref_ts resolves to None and _age_hours returns None.
        world, agent_dir = _make_world_with_pair(
            tmp, parent_status="skipped", unblock_extra={"created_at": None})
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=True)
            assert rc == 0, f"sweep failed rc={rc}: {err}"
            result = json.loads(out)

            row = next((d for d in result.get("details", [])
                        if d.get("goal_id") == "g-700-73"), None)
            assert row is not None, (
                f"the untimestamped Unblock must appear in details; "
                f"scanned={result.get('scanned')} eligible={result.get('eligible')} "
                f"applied={result.get('applied')} details={result.get('details')} "
                f"candidates={result.get('candidates')}")

            assert str(row.get("reason", "")).startswith("age_uncomputable"), (
                f"an undefined age must get its OWN verdict, not a threshold "
                f"one; got reason={row.get('reason')!r}")
            assert "below threshold" not in str(row.get("reason", "")), (
                f"reason must not claim a threshold comparison it never made; "
                f"got {row.get('reason')!r}")
            assert row.get("age_hours") is None, (
                f"age_hours must stay null, not be coerced; "
                f"got {row.get('age_hours')!r}")
            assert row.get("action") == "skipped"

            # Behavior unchanged: still skipped, nothing applied, goal untouched.
            assert result["applied"] == 0
            unblock = _read_goal(world, "g-700-73")
            assert unblock is not None and unblock["status"] == "pending", (
                "an uncomputable-age Unblock must be left alone, exactly as before")


def test_diagnostic_parent_guard_fires_through_main():
    """ guard-FIRING branch through main() ().

    THE WIRING, NOT THE FUNCTION. The eight unit tests for this guard live
    in test_unblock_parent_diagnostic_guard.py and call
    _diagnostic_parent_guard DIRECTLY, so deleting its invocation from the
    apply loop leaves every one of them green -- the helper survives the
    revert, and a test bound at the helper layer is blind to a call-site
    defect by construction (guard-1648 / guard-1451, read as one law: match
    the test's binding layer to the defect's layer). Measured on this
    mutation: 110 pre-existing tests across the six test_unblock_parent_*
    files all stayed GREEN and this test was the SOLE red (guard-4034 --
    a test that is never the sole red for some mutation has not earned its
    place). This test binds at the CALL-SITE layer: it runs the real apply
    path through main() and asserts the veto reached the outcome.

    Fixture: parent COMPLETED, and the parent's own close note says the
    blocking condition still holds ("dependent goal stays blocked", a
    _PERSISTS_MARKERS member). That is the diagnostic-parent shape -- the
    parent was an investigation that ran to completion and reported the
    block is REAL, so its terminal status discharges nothing and the child
    Unblock must not be swept.

    NOTHING ELSE MAY VETO IN THIS GUARD'S PLACE, or the test is vacuous:
    every assertion here EXCEPT the reason-substring one would still hold
    with the wiring deleted -- measured, not reasoned (g-115-8613 mutation
    proof, 2026-09-06, alpha worker on cc-08; see the paragraph below).
    So the fixture defuses both siblings deliberately. The child carries no
    successor marker in any of the three SUCCESSOR_MARKER_FIELDS, so
    _successor_marker_guard returns None. And the parent completes
    2026-06-01, a MONTH AFTER the child was created -- the rb-3887
    provenance guard's "genuine wait: Unblock long predates parent
    completion" branch -- so it returns None too.

    That date gap is load-bearing and was MEASURED, not reasoned: an
    earlier draft of this fixture gave the parent completed_at equal to the
    child's created_at, and under the g-115-8613 mutation proof the rb-3887
    guard vetoed the sweep in this guard's place. applied and candidates
    both still read 0 with the invocation removed, the goal stayed pending
    on disk, and ONLY the reason-substring assertion reddened -- the test
    would have shipped mostly vacuous. Do not "simplify" the parent's
    completed_at back to the child's date. (rb-3887 covers ALL link priorities since g-115-2674 --
    a priority-1 origin_signal link does NOT exempt it, which is the part
    that is easy to get wrong from reading _provenance_only_parent alone.)
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _make_world_with_pair(
            Path(tmpd),
            parent_status="completed",
            parent_extra={
                # A MONTH after the child's created_at (2026-05-01), so the
                # rb-3887 provenance guard reads a genuine wait and abstains.
                "completed_at": "2026-06-01T00:00:00",
                "outcome_note": (
                    "Investigated end to end and CONFIRMED the processor is "
                    "still unreachable; the dependent goal stays blocked "
                    "until the service returns."),
            })
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=True)
            assert rc == 0, f"sweep rc={rc}; stderr={err!r}; stdout={out!r}"
            result = json.loads(out)
            assert result["applied"] == 0, (
                f"a diagnostic parent's completion must NOT sweep its child; "
                f"got applied={result['applied']}")
            assert len(result["candidates"]) == 0, (
                f"guard-vetoed Unblock must not surface as candidate; "
                f"got {result['candidates']}")
            fired = [d for d in result.get("details", [])
                     if d.get("goal_id") == "g-700-73"
                     and "g-115-8586" in (d.get("reason") or "")]
            assert fired, (
                f"details[] must record the g-115-8586 diagnostic-parent veto "
                f"for g-700-73 -- its absence is the apply-loop invocation "
                f"going missing; details={result.get('details')}")
            assert fired[0].get("action") == "skipped", (
                f"the veto row must be action=skipped; got {fired[0]!r}")

            # On-disk: goal untouched (status pending, no outcome_note)
            unblock = _read_goal(world, "g-700-73")
            assert unblock is not None
            assert unblock["status"] == "pending", (
                f"guard-vetoed Unblock must stay pending; got {unblock['status']!r}")
            assert not unblock.get("outcome_note"), (
                f"guard-vetoed Unblock must have no outcome_note; "
                f"got {unblock.get('outcome_note')!r}")


# ── : properties (3) and (4) of the documented fix shape ──────────
# The test above asserts the details[] ROW, so it passes with or without a
# summary counter — which is how properties 3 (own counter) and 4 (stderr when
# non-zero) shipped missing while 1 and 2 landed. These pin the counter and the
# stderr line. An uncomputable row hits `continue` BEFORE swept-marking, so it
# is re-scanned and re-skipped every precheck iteration forever; buried in
# details[] it is invisible in --output human entirely.

def test_uncomputable_increments_the_summary_counter_and_says_so_on_stderr():
    """Property 3 + property 4. Positive control for both.

    The live queue yields zero uncomputable rows, so a non-zero count is only
    reachable from a fixture — the same reason the row test above exists.
    """
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        world, agent_dir = _make_world_with_pair(
            tmp, parent_status="skipped", unblock_extra={"created_at": None})
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=True)
            assert rc == 0, f"sweep failed rc={rc}: {err}"
            result = json.loads(out)

            assert "skipped_age_uncomputable" in result, (
                "the summary dict must carry its own counter — a lone details[] "
                f"row is invisible in human mode; got keys {sorted(result)}")
            assert result["skipped_age_uncomputable"] == 1, (
                f"expected exactly the one fixture Unblock to be counted; got "
                f"{result['skipped_age_uncomputable']} (details={result.get('details')})")
            assert "no parseable" in err, (
                f"a non-zero count must reach stderr, where the precheck "
                f"operator reads; stderr was {err!r}")


def test_timestamped_unblock_leaves_the_counter_at_zero_and_stderr_quiet():
    """Negative control: the counter must count the branch, not every skip."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        world, agent_dir = _make_world_with_pair(tmp, parent_status="skipped")
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=True)
            assert rc == 0, f"sweep failed rc={rc}: {err}"
            result = json.loads(out)
            assert result.get("skipped_age_uncomputable") == 0, (
                f"a goal with a parseable timestamp must not be counted as "
                f"uncomputable; got {result.get('skipped_age_uncomputable')}")
            assert "no parseable" not in err, (
                f"stderr must stay quiet at zero; got {err!r}")


def test_diagnostic_guard_does_not_veto_a_recurring_parent():
    """ follow-up: the diagnostic guard is EXCLUDED for recurring parents.

    THE SPECIFICITY TWIN of test_diagnostic_parent_guard_fires_through_main
    above, and it binds at the same CALL-SITE layer, because the exclusion IS
    a call-site conditional -- the helper is unchanged and every unit test in
    test_unblock_parent_diagnostic_guard.py stays green if the exclusion is
    deleted (guard-1648 / guard-1451: match the test's binding layer to the
    defect's layer).

    WHY THE EXCLUSION EXISTS, MEASURED. Widening the guard's index from
    `outcome_note` to `outcome_note + progress_note` (so a parent that records
    its non-discharge in the append-only field is visible) also exposed every
    RECURRING parent's rolling multi-run log to a predicate written for a
    one-shot CLOSE note. Retro-scanned on the live corpus: g-326-942 and
    g-326-957 -- starvation Unblocks for g-326-609, a 6h-interval recurring
    parent that had fired 8h earlier -- matched 'stays blocked' (@81613) and
    'still blocked' (@82166), both incidental prose about an unrelated gated
    Groq-key retirement inside a 49,858-char log. Without this exclusion the
    guard vetoes two correctly-resolvable Unblocks, and starvation Unblocks
    are the sweep's LARGEST legitimate population (13 of 15 live rule-4 links)
    -- i.e. the widening would have quietly neutered the sweep's main job,
    which is the exact bound _successor_marker_guard's docstring warns about
    ("a marker matching everything would silently reduce the sweep to a
    no-op").

    Fixture: parent is RECURRING with a FRESH lastAchievedAt, so the cadence
    branch resolves "resumed" and FALLS THROUGH to the guard chain -- that
    fall-through is precisely how a recurring parent reaches the diagnostic
    guard at all. Its progress_note carries a _PERSISTS_MARKERS member. The
    child is a starvation Unblock (origin_signal prefix
    'unblock:recurring-starved-'), or the cadence branch would short-circuit
    on the guard-5708 undecidable path and the test would pass vacuously.
    """
    fresh = (_dt.datetime.now() - _dt.timedelta(minutes=5)).strftime(
        "%Y-%m-%dT%H:%M:%S")
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _make_world_with_pair(
            Path(tmpd),
            parent_status="pending",
            parent_extra={
                "recurring": True,
                "interval_hours": 6,
                "lastAchievedAt": fresh,
                # Incidental prose in a rolling log — NOT a close-note
                # statement about this child's condition.
                "progress_note": (
                    "Run 41: registry matched, no drift. Aside on the "
                    "unrelated key retirement: the record cannot expire while "
                    "the key is load-bearing, so that cleanup stays blocked "
                    "until the sidecar stops needing it."),
            },
            unblock_extra={
                "origin_signal": "unblock:recurring-starved-g-700-69-20260919",
                "title": ("Unblock: recurring goal g-700-69 has stopped firing "
                          "(18.1h = 3.01x its expected cadence)"),
            })
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=True)
            assert rc == 0, f"sweep rc={rc}; stderr={err!r}; stdout={out!r}"
            result = json.loads(out)

            vetoed = [d for d in result.get("details", [])
                      if d.get("goal_id") == "g-700-73"
                      and "g-115-8586" in (d.get("reason") or "")]
            assert not vetoed, (
                f"the diagnostic guard must NOT veto a RECURRING parent — its "
                f"premise is about a one-shot CLOSE note, and a rolling "
                f"multi-run log is not one; got {vetoed!r}")

            assert result["applied"] == 1, (
                f"a starvation Unblock whose recurring parent resumed firing "
                f"must still be swept; got applied={result['applied']}, "
                f"details={result.get('details')}")
            unblock = _read_goal(world, "g-700-73")
            assert unblock is not None and unblock["status"] == "skipped", (
                f"swept Unblock must land skipped on disk; got "
                f"{unblock and unblock.get('status')!r}")


# ── : --apply-healed, the form that a battery may run unattended ────
# It closes only an alarm about a recurring parent that is not late (any more),
# by the rule of the detector that filed it. Everything else is reported.

def _alarm_about_a_goal_that_runs(tmp: Path, **unblock_extra):
    """A 6h goal that ran five minutes ago, and the alarm that it has stopped."""
    fresh = (_dt.datetime.now() - _dt.timedelta(minutes=5)).strftime(
        "%Y-%m-%dT%H:%M:%S")
    return _make_world_with_pair(
        tmp, parent_status="pending",
        parent_extra={"recurring": True, "interval_hours": 6,
                      "lastAchievedAt": fresh},
        unblock_extra={
            "origin_signal": "unblock:recurring-starved-g-700-69-20260919",
            "title": ("Unblock: recurring goal g-700-69 has stopped firing "
                      "(18.1h = 3.01x its expected cadence)"),
            **unblock_extra})


def test_apply_healed_closes_a_false_alarm_and_names_it_apart():
    """`candidates` is what still waits for somebody, so the closed one is not in
    it: a battery reads a candidate as a finding and would report it for ever."""
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _alarm_about_a_goal_that_runs(
            Path(tmpd), outcome_note="NOT MET: the goal has still not run.")
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=False,
                                      flags=("--apply-healed",))
            assert rc == 0, err
            result = json.loads(out)
            assert result["candidates"] == [] and result["applied"] == 1, result
            assert [h["goal_id"] for h in result["healed"]] == ["g-700-73"]
            unblock = _read_goal(world, "g-700-73")
            assert unblock["status"] == "skipped"
            assert unblock["outcome_note"].endswith(
                "NOT MET: the goal has still not run."), unblock["outcome_note"]


def test_apply_healed_only_reports_an_unblock_whose_parent_is_closed():
    """The other lane of this sweep: whether a closed parent settles the Unblock is
    a judgement (three guards veto some), and a reducer makes it with --apply."""
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _make_world_with_pair(Path(tmpd),
                                                 parent_status="skipped")
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=False,
                                      flags=("--apply-healed",))
            assert rc == 0, err
            result = json.loads(out)
            assert [c["goal_id"] for c in result["candidates"]] == ["g-700-73"]
            assert result["healed"] == [] and result["applied"] == 0, result
            assert _read_goal(world, "g-700-73")["status"] == "pending"


def test_apply_healed_leaves_an_alarm_that_somebody_works_on():
    """A live claim is refused as under --apply, and what was not closed still waits."""
    now = _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _alarm_about_a_goal_that_runs(
            Path(tmpd), status="in-progress", claimed_by="alpha",
            claimed_by_sid="1dc6fc35-c568-4912-8ef3-1cf10b102721",
            claimed_at=now, started=now)
        with DaemonFixture(world):
            rc, out, err = _run_sweep(world, agent_dir, apply=False,
                                      flags=("--apply-healed",))
            assert rc == 0, err
            result = json.loads(out)
            assert [c["goal_id"] for c in result["candidates"]] == ["g-700-73"]
            assert result["healed"] == [] and result["applied"] == 0, result
            assert _read_goal(world, "g-700-73")["status"] == "in-progress"


def test_the_human_report_says_what_it_closed_and_in_which_form():
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _alarm_about_a_goal_that_runs(Path(tmpd))
        with DaemonFixture(world):
            rc, out, err = _run_sweep(
                world, agent_dir, apply=False,
                flags=("--apply-healed", "--output", "human"))
            assert rc == 0, err
            assert "candidates=0 applied=1 mode=apply-healed" in out, out
            assert "closed g-700-73" in out, out


def test_the_two_apply_forms_are_not_mixed():
    with tempfile.TemporaryDirectory() as tmpd:
        world, agent_dir = _alarm_about_a_goal_that_runs(Path(tmpd))
        rc, _out, err = _run_sweep(world, agent_dir, apply=True,
                                   flags=("--apply-healed",))
        assert rc == 2 and "not allowed with" in err, (rc, err)
