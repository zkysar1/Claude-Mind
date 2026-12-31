#!/usr/bin/env python3
"""Detect recurring goals that have silently stopped firing.

THE GAP THIS CLOSES (g-115-3921, measured 2026-07-30 before building):
every pre-existing recurring-cadence detector is CLOSE-TRIGGERED. The
streak-break canary is emitted by the daemon's `complete_by`
(aspirations_write.py) and consumed by streak-break-reflector.py — so a
recurring goal that eventually closes LATE produces a signal, while a goal
that simply never closes produces nothing at all. `cadence-stale-canary.py` is
the sibling for the SIX skill-invocation cadences (_cadence_registry) and has
no analogue for a goal record. So the one failure mode nobody was watching is
the open-loop one: not "closed late", but "stopped closing".

Originating incident: g-115-817 (alert-inbox sweep, interval_hours=6) sat 28.9h
unfired, unclaimed, unblocked, undeferred, with nothing erroring — found by
hand. First run of THIS sweep found 24 starved goals, including 8 of echo's own
asp-001 lane that all stopped within a 4-hour window on 2026-07-25 and had not
fired in 5 days. Nothing had noticed, because nothing was watching this
property.

TWO EVIDENCE GATES, both load-bearing (guard-138: a clock-only staleness
heuristic MUST be paired with an evidence gate before it acts):

  1. BASIS — declared `interval_hours` is frequently aspirational, so the
     overdue multiple is computed against `max(interval_hours, recent p50)`,
     the same rule `_streak_break_canary_fields` applies to the close-triggered
     canary (the rb-1391 chronic-late class). Measured: g-115-22 declares 6h and
     its demonstrated p50 is ~30h, so 20.8h is UNDER its own norm, not 3.47x
     past it. Firing on the declared interval alone would cry wolf on every
     goal whose interval was set optimistically.
  2. SHELVED — a recurring goal whose structured gates currently FAIL is
     legitimately parked, not starved. Gates are gathered and evaluated exactly
     as recurring-precondition-sweep.py does it (verification.preconditions +
     fire_when, `predicate.evaluate_all`), so the two sweeps can never disagree
     about what "shelved" means. Evaluated LIVE rather than inferred from that
     sweep having run: it is `deferrable`-tier and drops in a tight context
     zone, and a shelved goal whose lastAchievedAt was never advanced would
     otherwise read as starved.
  3. CADENCE-PARKED — a recurring goal carrying `cadence_signal` fires IFF that
     signal is PRESENT (pure gate), or once `cadence_fallback_days` elapses
     (hybrid). While the signal is absent and the floor has not elapsed,
     `goal-selector.collect_candidates` skips it DELIBERATELY. Reason 2 cannot
     see this: `_structured_gates` reads verification.preconditions/fire_when,
     and a signal-gated goal expresses its parking in `cadence_signal` (often
     alongside a STRING precondition, which is also invisible to
     `predicate.evaluate_all`). The selector's gate is mirrored by calling its
     own `evaluate_cadence_signal`, so the two can never disagree.

     Load-bearing: for this goal class the selector bypasses the hour gate
     ENTIRELY, so `interval_hours` is a field it never reads — the ratio this
     sweep computes describes nothing the selector did. MEASURED (g-001-81,
     2026-08-12): zeta's g-001-07 read 30.7x its declared 1.33h while sitting
     inside its own 3d fallback floor, and echo's copy was in the same state.
     The Unblock filed from it asserted "nothing is parking it deliberately" —
     the cadence gate was, on every cycle. Without this branch every
     signal-gated goal whose signal is chronically absent files a HIGH Unblock
     forever, and the design this reads (cadence_signals.py) targets 8
     signal-gate + 33 hybrid goals against the 4 wired today.
  4. DEFERRED-PARKED — a recurring goal whose `deferred_until` is still in the
     future is parked by a structural time gate: `goal-selector.collect_candidates`
     drops it while now < deferred_until, so it cannot fire, and `lastAchievedAt`
     against `interval_hours` describes nothing the selector did. Reasons 2 and 3
     cannot see this: the date is neither a verification precondition nor a
     `cadence_signal`, and `defer_reason` is null, which is the one field a
     routing probe reads. The selector's gate is mirrored through the shared
     `_deferred_until.has_future_deferred_until`, so the readers cannot disagree.
     A date already PAST gates nothing and the goal is reported again: the
     discriminator is the date, never the field's presence. MEASURED (g-001-183,
     2026-11-09): g-001-10 read 38.31x its declared 4.0h while parked to
     2026-12-11 by the owner-approved triage, and the Unblock filed from it
     asserted "No blocker, no defer, no claim". Counted as `deferred_parked`.
  5. PARKED-ON-THIS-BOX — two parks leave the SHARED clock untouched: a
     `box_local` gate that fails here (recurring-precondition-sweep.py marks
     the goal ineligible and never shelves it, g-115-11190) and an absent
     `cadence_signal` (reason 3). Reasons 2 and 3 park such a goal only while
     the park holds at sweep time, so the moment its work appears the goal
     reads as starved for every hour it had none (rb-102227: an Unblock filed
     30 minutes after a cadence signal turned on). Each such park this sweep
     observes is therefore logged per agent in
     `<agent>/session/recurring-parked-at.json`, and a goal that is not parked
     now has its age measured from the newest park seen ON THIS BOX when that
     is later than its anchor: within the threshold it is counted
     `recently_parked`, past it the row reports `anchor_field: parked_at`. A
     failing box-local gate is counted `box_local_parked`, not `shelved`:
     nothing shelved the shared record. `scan()` reads and writes the log only
     when handed its path, so a caller that passes none keeps the old
     behaviour.
  6. STANDING-IN-HOME: in a home (a Mind with a body) the standing subject goal
     is late whenever the run paused, and an Unblock filed about it outranks it.
     Such a row is reported as a LATE line and in `stats.standing_late`, never
     filed. standing_subject.py holds the rule; a fleet agent has no such goal.
  7. ASLEEP-IN-HOME: a home is switched off between its runs, and inside a run its
     Mind can be kept from thinking (a spent hour, a model that does not answer).
     No goal can fire in either time, so there the hours since a goal's last run
     also measure how long the home slept. Any other goal past its limit is filed
     only once the Mind has been AWAKE for longer than that limit since the goal
     last ran, in this run; until then it is counted `asleep`. The hours awake are
     body_manners.awake_hours; if the run's start cannot be read, the age alone
     decides, as before.
     MEASURED (g-391-421, 2026-12-27): a home woken after 104 h filed two HIGH
     Unblocks in its first seven minutes, one about its 4 h report and one about
     its daily brief. One or the other ranked above the brief in every selection
     after that, and the 30-minute run ended with no brief written.
     MEASURED (g-391-440, 2026-12-28): a character whose hour was spent rested for
     57 min. On waking it filed a HIGH Unblock and an Investigate about its
     ten-minute body check, which it had not passed over: of the 62 min since the
     last one it had been awake for five.
     Where the run began after the goal last ran, the row reports `anchor_field:
     run_started` and the run's own start as its anchor, so each long run is an
     episode of its own: an alarm that proved false and was closed
     (unblock-parent-status-sweep.py --apply-healed does that) cannot silence a later
     run in which the goal really is passed over. LIMIT TO NAME: each start begins the count again, so a goal
     that is passed over in one short run after another is not seen here.

Deliberately NOT keyed on selector rank: measured across three consecutive runs
on identical inputs, g-115-817's rank swung 4 -> 56 -> 8, because
exploration_noise makes rank a per-run sample rather than a property of the
goal. `lastAchievedAt` vs interval is noise-free.

Basis samples for a WORLD recurring goal are read fleet-wide (every agent dir),
which diverges from the per-agent twins (cargo-cult-detector._recent_actual_cadence
reads only the bound agent's diary). Reason: a world goal is closed by whichever
agent picks it, so a single agent's history systematically undercounts samples
and biases the basis DOWN toward the raw interval — i.e. toward firing MORE.
Fleet-wide is the conservative direction for something that files goals.

An AGENT-queue goal takes its samples from its owner alone (g-115-8567). Agent
queue ids are allocated per queue, so every agent has its own g-001-NN and the
fleet pool answers about OTHER goals with the same id: measured 2026-12-05 on
alpha, 8 of 9 sampled agent-queue goals took a 5-sample window made entirely of
another agent's records, so the basis judging alpha's g-001-10 was 50.4h where
alpha's own samples read 14.8h.

Report-only by default. `--apply` files at most `--max-file` Unblock goals per
run (default 1), highest overdue-ratio first, deduplicated on the EXACT
origin_signal built by `_origin_signal()` (never a title substring —
g-115-2196 is the vacuous-dedup class): `unblock:recurring-starved-<goal-id>`
for WORLD-source goals, whose ids are globally unique, and
`unblock:recurring-starved-<agent>-<goal-id>` for AGENT-source goals, whose
ids are per-queue and repeat across the fleet (g-115-4241). The cap exists because the starved set
is not independent: the first run's 24 hits clustered on one common cause, and
filing 24 goals would fragment one finding into 24 individually-undiagnosable
ones while swamping the queue. The summary line always reports the FULL count,
so capping what is filed never hides what was found.

Fail-open throughout: any error prints a warning and exits 0. This is
observability, not a gate — it must never block the loop.

Usage:
    py -3 core/scripts/recurring-starvation-check.py [--multiplier N]
        [--apply] [--max-file N] [--output human|json]
    py -3 core/scripts/recurring-starvation-check.py --explain <goal-id>
        [--source world|agent] [--selection <saved select JSON>]
        [--output human|json]

--explain (g-115-16927, gap-398) prints the one-page triage packet for ONE goal
instead of sweeping: its routing and holds, its gate fields with the cadence
signal's value from the selector's own function, its last run, THIS detector's own
disposition for it, the always-run lane's view, and, from a saved
"goal-selector.sh select --probe" file passed as --selection, its rank, score
breakdown and a same-aspiration control. It is read-only (files nothing, never
writes the park log, evaluates predicates live), and it names the goal's own run
command without running it. It is the one mode that does NOT fail open: a goal it
cannot find exits 2 and says which queues it read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _paths  # noqa: E402
import _rt  # noqa: E402  canonical Python -> daemon client
import body_manners  # noqa: E402  (reason 7: whether this is a home, and when its run began)
import standing_subject  # noqa: E402  (: a home's own goal gets a line, never a filing)
from predicate import evaluate_all  # noqa: E402
from cadence_signals import evaluate_cadence_signal  # noqa: E402  ()
from _deferred_until import has_future_deferred_until  # noqa: E402  ()

# A goal is late at three times the pace it really keeps (its basis, gate 1 above).
PACE_MULTIPLIER = 3.0
# No goal is filed about it before this many of its DECLARED intervals: one more than where the
# selector begins to offer a late goal first (its drain lane, from
# 1 + substantive_demotion_overdue_exempt_ratio on). Until then it is about to run by itself: with
# the pace rule alone, 16 goals were filed in eight weeks and none led to a repair.
DEFAULT_MULTIPLIER = 7.0
BASIS_WINDOW = 5
BASIS_MIN_SAMPLES = 3
# Statuses that mean "not silently starved": either already terminal, or
# already visibly flagged. A blocked/deferred goal is a KNOWN stall with an
# owner — reporting it here would double-count what the blocker sweeps own.
# "candidate" (): a candidate-tier recurring goal is dropped by
# goal-selector's own collect_candidates BY DESIGN, so no Body can ever fire
# it and an Unblock filed against it is always a false positive (measured:
#  and  were both filed this way; the --explain mode
# already names this tier as the cause at , but the main scan
# filed regardless). A candidate is not starved — it is not yet in the race.
SKIP_STATUSES = {"completed", "skipped", "expired", "blocked", "in-progress",
                 "candidate"}
# Reason 5: this agent's log of the parks that leave the shared clock untouched.
PARKED_STORE_NAME = "recurring-parked-at.json"
# One line per episode of a home's late standing subject goal (_report_standing_late).
STANDING_LATE_LOG = _paths.PROJECT_ROOT / "core" / "logs" / "standing-subject-late.jsonl"


def limit_hours(interval_h: float, basis_h: float, multiplier: float = DEFAULT_MULTIPLIER,
                home: bool = False) -> float:
    """The age past which a recurring goal counts as stopped. A home's standing subject goal only
    gets a line, no goal, so nothing waits for the selector there."""
    pace = min(multiplier, PACE_MULTIPLIER) * basis_h
    return pace if home else max(pace, multiplier * interval_h)


def _hours_since(iso_ts) -> float | None:
    if not iso_ts:
        return None
    try:
        raw = str(iso_ts).replace("Z", "")
        return (datetime.now() - datetime.fromisoformat(raw)).total_seconds() / 3600.0
    except Exception:
        return None


def _run_start() -> str | None:
    """When this home's present run began (reason 7). None for a fleet agent, and where the start
    cannot be read."""
    if _paths.AGENT_DIR is None or not body_manners.body_present():
        return None
    began = body_manners._run_started(_paths.AGENT_DIR)
    return began.isoformat() if began else None


def _awake_hours(since) -> float | None:
    """How long this home's Mind has been awake since `since`, in its present run (reason 7). None as
    for _run_start. The sweep that closes a healed alarm asks this too."""
    if _paths.AGENT_DIR is None or not body_manners.body_present():
        return None
    return body_manners.awake_hours(_paths.AGENT_DIR, body_manners._when(since))


def _recent_actual_p50(goal_id: str, breaks: dict) -> float | None:
    """Median of the last BASIS_WINDOW actual_elapsed_hours for goal_id.

    Returns None below BASIS_MIN_SAMPLES — too few samples to call a
    demonstrated cadence, so the basis stays the declared interval. Same
    min-samples posture as _streak_break_canary_fields.
    """
    vals = breaks.get(goal_id) or []
    if len(vals) < BASIS_MIN_SAMPLES:
        return None
    return statistics.median(vals[-BASIS_WINDOW:])


def _lifetime_average_hours(goal: dict) -> float | None:
    """(lastAchievedAt - created_at) / achievedCount, the demonstrated lifetime cadence.

    The fallback basis when no streak-break samples exist (p50 is None): a goal
    that keeps its streak never writes a break record, so its p50 stays None
    forever while its lifetime cadence is measurable from the goal record itself
    (g-115-11390). None below BASIS_MIN_SAMPLES closes or when either stamp is
    missing or unparseable; the caller then keeps the declared interval.
    """
    n = goal.get("achievedCount")
    first, last = goal.get("created_at"), goal.get("lastAchievedAt")
    if not isinstance(n, int) or isinstance(n, bool) or n < BASIS_MIN_SAMPLES:
        return None
    if not first or not last:
        return None
    from _dt import parse_naive_iso

    t_last, t_first = parse_naive_iso(last), parse_naive_iso(first)
    if t_last is None or t_first is None:
        return None
    return (t_last - t_first).total_seconds() / 3600.0 / n


def _read_source_lines(path: Path, backend, stats: dict | None = None) -> list | None:
    """Lines of one streak-breaks.jsonl, read through the STORAGE BACKEND.

    Returns None when the source could not be read at all (vs [] for a source
    that is genuinely empty) so the caller can count could-not-measure apart
    from measured-zero.

    Why not ``path.exists()`` + ``open()`` (g-115-4038, defect 1): under
    own-cloud the local tree is a READ-THROUGH CACHE, so a peer's file that
    nobody has read on this box never materialises locally and ``exists()``
    returns False for a file that is alive in the authoritative store
    (guard-980). Measured on a fleet box: 1 of 5 sources present locally before the
    first backend-routed run, 5 of 5 after it — the read pulled 4 peer files
    (alpha 5,075 / bravo 28,789 / foxtrot 15,871 / zeta 38,631 bytes) that
    ``path.exists()`` had been skipping.

    CORRECTION: the originating finding (board msg-20260730-100821) quoted
    "28.2% of samples, 123,034 bytes" — that was measured on
    ``execution-diary.jsonl``, a DIFFERENT file from the ``streak-breaks.jsonl``
    this loader actually reads. The defect was real and the direction was right,
    but the number cited the wrong file. Re-measured above on the correct one.

    NOTE FOR ANY FUTURE RE-MEASUREMENT: the first backend-routed run WARMS the
    local cache, so a local-vs-backend counterfactual run afterwards shows no
    difference and reads as "the fix does nothing". Capture the local file count
    BEFORE the first run, or the evidence erases itself.

    And the miss is NOT harmless-by-direction. Fewer samples means the median
    stays below BASIS_MIN_SAMPLES, the basis falls back to the DECLARED cadence,
    and the sweep fires MORE — defeating the basis gate precisely on world goals
    closed by partner agents, which is the cry-wolf class that gate exists to
    prevent.
    """
    if backend is not None:
        try:
            return backend.read_text(path).splitlines()
        except FileNotFoundError:
            return []
        except Exception as e:  # noqa: BLE001 — degrade to the local read below
            # COUNT the degrade. Falling back to the local read silently would
            # reintroduce defect 3 one layer down: the local read is exactly the
            # read this function exists to replace, so an invisible fallback
            # restores the original under-sampling while the headline still
            # claims backend-routed coverage (guard-1893 — a swallow inside a
            # resilience loop must stay VISIBLE). Caught reviewing this fix
            # 15 minutes after landing it.
            if stats is not None:
                stats["sources_backend_fallback"] = stats.get(
                    "sources_backend_fallback", 0) + 1
                stats.setdefault("backend_fallback_reason", type(e).__name__)
    try:
        if not path.exists():
            return []
        with path.open("r", encoding="utf-8") as f:
            return f.read().splitlines()
    except OSError:
        return None


def _load_break_actuals(agents_root: Path | None = None,
                        stats: dict | None = None,
                        by_agent: dict | None = None) -> dict:
    """{goal_id: [actual_elapsed_hours, ...]} across every agent's sources.

    The pooled map answers for WORLD goals only. When ``by_agent`` is passed it
    is filled as {agent_dir_name: {goal_id: [...]}}, the same records kept apart
    by the queue they belong to: an agent-queue goal id names a different goal in
    every agent's queue, so scan() judges one on its owner's samples
    (g-115-8567).

    Fail-open per-file and per-line: an unreadable source or a corrupt line
    contributes nothing rather than aborting the sweep. Missing samples only
    lower the basis toward the declared interval (fire more), never suppress.

    When ``stats`` is passed, records per-source accounting into
    ``sources_seen`` / ``sources_unreadable`` / ``sources_enumerate_failed``.
    Before g-115-4038 every skip here was silent and uncounted, so nothing
    reported that 4 of 5 sample sources had been passed over (guard-1893 — a
    swallow inside a resilience loop must stay VISIBLE).
    """
    out: dict = {}
    root = agents_root or _paths.agents_root()
    backend = None
    try:
        from _fileops import get_backend
        backend = get_backend()
    except Exception:  # noqa: BLE001 — bare subprocess / no governed root
        backend = None
    try:
        agent_dirs = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        if stats is not None:
            stats["sources_enumerate_failed"] = stats.get(
                "sources_enumerate_failed", 0) + 1
        return out
    for adir in agent_dirs:
        path = adir / "session" / "streak-breaks.jsonl"
        lines = _read_source_lines(path, backend, stats)
        if lines is None:
            if stats is not None:
                stats["sources_unreadable"] = stats.get("sources_unreadable", 0) + 1
            continue
        if stats is not None:
            # Three outcomes, deliberately counted apart. Counting a MISSING
            # source as "seen" would reproduce the very could-not-measure-vs-
            # measured-zero conflation this goal exists to fix — caught in
            # review of this fix: _read_source_lines returns [] for BOTH a
            # genuinely empty source and an absent one, so `sources_seen`
            # silently included absences until this split.
            if lines:
                stats["sources_seen"] = stats.get("sources_seen", 0) + 1
            else:
                stats["sources_empty_or_absent"] = stats.get(
                    "sources_empty_or_absent", 0) + 1
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            gid = rec.get("goal_id")
            val = rec.get("actual_elapsed_hours")
            if gid and isinstance(val, (int, float)) and val > 0:
                out.setdefault(gid, []).append(float(val))
                if by_agent is not None:
                    by_agent.setdefault(adir.name, {}).setdefault(
                        gid, []).append(float(val))
    return out


def _structured_gates(goal: dict) -> list:
    """verification.preconditions + fire_when, gathered as the sibling does.

    Kept byte-identical in shape to recurring-precondition-sweep.py's block so
    the two sweeps cannot drift on what counts as a gate.
    """
    gates = [p for p in ((goal.get("verification") or {}).get("preconditions") or [])
             if isinstance(p, dict) and "type" in p]
    fire_when = goal.get("fire_when")
    if isinstance(fire_when, dict) and "type" in fire_when:
        gates.append(fire_when)
    return gates


def _prose_gates(goal: dict) -> list:
    """The preconditions `_structured_gates` DROPS — plain strings.

    `_structured_gates` keeps only dicts carrying a "type", because that is what
    `predicate.evaluate_all` can evaluate. A STRING precondition is therefore
    discarded, and for a string-only-gated goal `gates` comes back empty, so
    `_is_shelved` takes its `if not gates` early return and reports NOT shelved —
    no matter how definitively the precondition fails. `shelved` is then a
    structural constant for that goal rather than a measurement (guard-1665
    check 2: a filter that discards every record unconditionally).

    This function does NOT fix that — a string is still unevaluatable, and
    converting these to structured predicates is a separate and NOT-free change
    (a naive `command_succeeds` wrapper around an existing reader exits 0 on the
    empty case and silently INVERTS the gate; measured on both a null slot and an
    empty list). What it enables is REPORTING the difference between "evaluated
    and passing" and "could not evaluate", which is exactly what the sibling
    sweep `precondition-defer-recheck.py` already does under `skipped_free_form`.

    Measured population (g-115-4159, two live queues in one pass): of 11 recurring
    goals declaring any precondition, 9 (82%) were all-prose — and the three
    shortest intervals in the set were all in it, so the blindness concentrates
    where re-selection frequency is highest.
    """
    return [p for p in ((goal.get("verification") or {}).get("preconditions") or [])
            if isinstance(p, str) and p.strip()]


def _is_shelved(goal: dict, gates: list | None = None) -> tuple[bool, str | None]:
    """(shelved, failing_gate_type) — a currently-failing gate means parked.

    `gates` defaults to every structured gate; scan() passes a subset so the
    box-local gates are judged apart from the rest (reason 5).

    Fail-open: an evaluator error returns not-shelved, so a broken predicate
    surfaces the goal for a human read rather than silently hiding it.
    """
    if gates is None:
        gates = _structured_gates(goal)
    if not gates:
        return False, None
    try:
        results = evaluate_all(gates, mode="fail_fast", include_skippable=False)
    except Exception as e:  # noqa: BLE001
        print(f"[recurring-starvation] WARN gate eval failed for "
              f"{goal.get('id')}: {e}", file=sys.stderr)
        return False, None
    failed = [r for r in results if not r.passed]
    if failed:
        return True, getattr(failed[0], "type", None)
    return False, None


def _parked_store_path() -> Path | None:
    """This agent's park log (reason 5), or None when no agent session dir
    resolves, which turns the log off rather than writing somewhere wrong."""
    agent_dir = getattr(_paths, "AGENT_DIR", None)
    if not agent_dir:
        return None
    session = Path(agent_dir) / "session"
    return session / PARKED_STORE_NAME if session.is_dir() else None


def _read_parked(path: Path | None) -> dict:
    """{"<source>:<goal-id>": iso} from the park log. A missing or unreadable log
    reads as empty: every anchor then falls back to its own clock, which can only
    make the sweep report MORE, never hide a goal."""
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_parked(path: Path | None, data: dict) -> None:
    """Replace the park log whole. One writer: this sweep, on this agent's box."""
    if path is None:
        return
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        print(f"[recurring-starvation] WARN park log not written ({path}): {e}",
              file=sys.stderr)


def _cadence_parked(goal: dict) -> tuple[bool, str | None]:
    """(parked, reason) — mirrors goal-selector's signal-gated cadence gate.

    See suppression reason 3 in the module docstring for WHY. This calls the
    selector's own `evaluate_cadence_signal` rather than re-deriving the
    predicate, so a future change to the gate cannot make the detector and the
    selector disagree about which goals are parked (guard-2094: sweep the
    condition, not the token).

    Fail-open in the SAME direction as `_is_shelved`: on an unknown signal name
    or any probe error `evaluate_cadence_signal` returns True ("fire") once the
    goal's own interval has passed, which yields not-parked here — a misconfigured
    signal surfaces the goal for a human read rather than silently hiding it. Note
    the two fail-open directions agree only because a "fire" verdict means "not
    parked"; do not invert this without re-reading that module's contract.
    """
    signal = goal.get("cadence_signal")
    if not signal:
        return False, None
    try:
        if evaluate_cadence_signal(signal, goal):
            return False, None  # signal PRESENT -> selector fires it; not parked
    except Exception as e:  # noqa: BLE001 — mirror _is_shelved's visible swallow
        print(f"[recurring-starvation] WARN cadence signal eval failed for "
              f"{goal.get('id')}: {e}", file=sys.stderr)
        return False, None

    fallback_days = goal.get("cadence_fallback_days")
    if fallback_days is None:
        return True, f"signal-gate:{signal}"  # pure gate, signal absent -> skipped
    try:
        floor_h = float(fallback_days) * 24.0
    except (TypeError, ValueError):
        print(f"[recurring-starvation] WARN unreadable cadence_fallback_days on "
              f"{goal.get('id')}: {fallback_days!r} — treating as NOT parked",
              file=sys.stderr)
        return False, None
    age_h = _hours_since(goal.get("lastAchievedAt"))
    if age_h is not None and age_h < floor_h:
        return True, f"hybrid-floor:{signal}"
    # Hybrid floor elapsed (or never achieved): the selector WILL fire it, so a
    # goal still sitting here is genuinely overdue. Report it.
    return False, None


def _read_active(source: str) -> list:
    """Aspirations via the daemon (authoritative), fail-open to []."""
    try:
        raw = _rt.aspirations_read(source=source, active=True)
    except Exception as e:  # noqa: BLE001
        print(f"[recurring-starvation] WARN read failed for source={source}: {e}",
              file=sys.stderr)
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        return raw.get("aspirations") or ([raw] if raw.get("goals") else [])
    return []


def _sources():
    yield "world"
    if os.environ.get("MIND_AGENT", "").strip():
        yield "agent"


def scan(multiplier: float, breaks: dict | None = None,
         parked_store: Path | None = None, trace: dict | None = None,
         persist_parked: bool = True) -> tuple[list, dict]:
    """Return (starved_rows, stats). Pure enough to unit-test via `breaks`.

    `parked_store` is the reason-5 park log. None (the default) neither reads nor
    writes it, so a caller that passes none keeps the pre-log behaviour.

    `trace`, when a dict is passed, is filled with one entry per goal the loop
    reaches, keyed "<source>:<goal-id>", that names the disposition the loop gave
    it (`starved`, or the reason it was passed over). `--explain` reads it, so the
    packet reports the detector's own verdict and not a second implementation of
    it (g-115-16927). Without it nothing is recorded.

    `persist_parked=False` still READS the park log but never writes it, so a
    diagnostic run cannot change what the next real sweep sees.
    """
    starved: list = []
    stats = {"examined": 0, "shelved": 0, "cadence_parked": 0,
             "deferred_parked": 0, "box_local_parked": 0, "recently_parked": 0,
             "asleep": 0, "gates_unevaluatable": 0,
             "no_interval": 0, "basis_suppressed": 0, "shelve_anchored": 0,
             "unreadable_anchor": 0, "sources_seen": 0, "sources_unreadable": 0,
             "sources_empty_or_absent": 0, "sources_backend_fallback": 0,
             "sources_enumerate_failed": 0, "standing_late": []}
    # stats is threaded INTO the loader so per-source skips are counted rather
    # than swallowed ( defect 3). An injected `breaks` (unit tests)
    # bypasses the loader, so source counts stay 0 — which is why the caveat
    # below keys on `> 0` and never on `== 0`.
    # : the fleet pool answers for world goals only. The agent source
    # below is the BOUND agent's own queue (_sources), whose ids repeat in every
    # other agent's queue, so it is judged on the bound agent's own samples.
    if breaks is not None:
        break_actuals = own_actuals = breaks
    else:
        by_agent: dict = {}
        break_actuals = _load_break_actuals(stats=stats, by_agent=by_agent)
        own_actuals = by_agent.get(os.environ.get("MIND_AGENT", "").strip(), {})
    run_start = _run_start()
    run_h = _hours_since(run_start)
    parked_at = _read_parked(parked_store)
    parked_dirty = False
    now_iso = datetime.now().replace(microsecond=0).isoformat()

    def _why(goal: dict, source: str, disposition: str, **detail) -> None:
        # The --explain hook (): records the disposition the loop below
        # gives ONE goal, at the line that decides it. A no-op without `trace`.
        if trace is not None:
            trace[f"{source}:{goal.get('id')}"] = {"disposition": disposition,
                                                   **detail}

    for source in _sources():
        for asp in _read_active(source):
            for goal in (asp.get("goals") or []):
                if not goal.get("recurring"):
                    _why(goal, source, "not-recurring")
                    continue
                if goal.get("status") in SKIP_STATUSES:
                    _why(goal, source, "skip-status", status=goal.get("status"))
                    continue
                if goal.get("defer_reason"):
                    _why(goal, source, "defer-reason")
                    continue  # visibly deferred, not silently starved
                if goal.get("claimed_by"):
                    # Someone is executing it RIGHT NOW. A claim does not
                    # advance lastAchievedAt until the goal closes, so a
                    # claimed goal still looks stale — and filing against a
                    # partner mid-execution is the  race class.
                    # `claimed_by` is authoritative here, not status: the claim
                    # can land before the status flip. Caught in pre-completion
                    # review — the filed description asserts "not claimed", and
                    # shipping that assertion without the check would have made
                    # the artifact state something unverified.
                    _why(goal, source, "claimed", claimed_by=goal.get("claimed_by"))
                    continue
                interval = goal.get("interval_hours")
                if not isinstance(interval, (int, float)) or interval <= 0:
                    stats["no_interval"] += 1
                    _why(goal, source, "no-interval", interval_hours=str(interval))
                    continue
                stats["examined"] += 1

                anchor_field = "lastAchievedAt"
                anchor = goal.get("lastAchievedAt")
                if anchor and str(anchor) == str(goal.get("last_shelved_at") or ""):
                    # : recurring-precondition-sweep stamps lastAchievedAt
                    # when it SHELVES a goal (shelved, not achieved). The age below is
                    # then time since the shelve, never since an achievement: name the
                    # clock truthfully on the row and count it, so a reader can tell.
                    anchor_field = "last_shelved_at"
                    stats["shelve_anchored"] += 1
                if not anchor:
                    # Never fired. Anchor on creation so the threshold stays
                    # meaningful (mirrors the sibling's treat-as-overdue
                    # posture without firing the instant a goal is created).
                    anchor_field = "created_at"
                    anchor = goal.get("created_at")
                age_h = _hours_since(anchor)
                if age_h is None:
                    # COULD-NOT-READ, not found-nothing (guard-1753/guard-1091),
                    # and a swallow inside a resilience loop must stay visible
                    # (guard-1893). Without this the goal drops out of the sweep
                    # SILENTLY and permanently — a blind spot inside the detector
                    # built to end blind spots. Live trigger: a tz-AWARE stamp
                    # (`...+00:00`) makes the subtraction raise, because the
                    # framework mandates naive UTC and this compares against a
                    # naive now(). Measured 2026-07-30: 0 of 127 live recurring
                    # timestamps carry an offset, so this is LATENT — kept
                    # because latent-and-silent is exactly how the 5-day
                    # starvation went unnoticed.
                    stats["unreadable_anchor"] += 1
                    print(f"[recurring-starvation] WARN unreadable {anchor_field} "
                          f"on {goal.get('id')}: {anchor!r} — goal EXCLUDED from "
                          f"this sweep (not a clean result)", file=sys.stderr)
                    _why(goal, source, "unreadable-anchor",
                         anchor_field=anchor_field, anchor=str(anchor))
                    continue

                p50 = _recent_actual_p50(
                    goal.get("id", ""),
                    own_actuals if source == "agent" else break_actuals)
                basis_h = float(interval)
                basis_reason = "interval"
                # basis_reason="interval" covers TWO cases a reader must not
                # conflate: no usable samples (p50 is None -> the basis is the
                # DECLARED cadence and is UNMEASURED), and samples exist but the
                # declared cadence already covers them. Only the first is the
                # cry-wolf class the basis gate exists to prevent, and reporting
                # both identically is why a reader cannot tell an assumed cadence
                # from a demonstrated one ( defect 3).
                #
                # Carried as a SEPARATE boolean rather than a new basis_reason
                # value on purpose: six live assertions pin basis_reason ==
                # "interval" exactly (test_streak_break_canary_basis L78/85/110/119,
                # test_recurring_starvation_check L89/156), and this is a REPORTING
                # fix — widening the enum would break them for no gain in signal.
                basis_measured = p50 is not None
                if p50 is not None and p50 > basis_h:
                    basis_h = float(p50)
                    basis_reason = "recent_actual_p50"
                elif p50 is None:
                    # No break samples: use the goal's own lifetime cadence, and
                    # only to RAISE the basis (max with the declared interval), so a
                    # goal that normally fires faster than declared still alarms
                    # at the declared pace (guard-4035).
                    life_h = _lifetime_average_hours(goal)
                    if life_h is not None and life_h > basis_h:
                        basis_h = float(life_h)
                        basis_reason = "lifetime_average"
                        basis_measured = True

                home = standing_subject.in_home(asp, goal)
                limit_h = limit_hours(float(interval), basis_h, multiplier, home)
                if age_h <= limit_h:
                    declared_limit_h = limit_hours(float(interval), float(interval), multiplier, home)
                    if age_h > declared_limit_h:
                        # Would have fired on the declared interval alone;
                        # the demonstrated cadence explains it. Count it so
                        # the suppression is visible, not invisible.
                        stats["basis_suppressed"] += 1
                    _why(goal, source, "within-threshold",
                         age_hours=round(age_h, 1), limit_hours=round(limit_h, 1),
                         basis_hours=round(basis_h, 2),
                         basis_reason=basis_reason, basis_measured=basis_measured,
                         basis_suppressed=age_h > declared_limit_h)
                    continue

                park_key = f"{source}:{goal.get('id')}"
                parked, park_reason = _cadence_parked(goal)
                if parked:
                    # Deliberately parked by the selector's cadence gate, not
                    # starved. Counted so the suppression is visible, never
                    # invisible (same posture as basis_suppressed above).
                    stats["cadence_parked"] += 1
                    if parked_store is not None:  # reason 5
                        parked_at[park_key] = now_iso
                        parked_dirty = True
                    _why(goal, source, "cadence-parked", reason=park_reason)
                    continue

                if has_future_deferred_until(goal):
                    # Parked by a future deferred_until: the selector filters
                    # the goal out of COLLECT while now < deferred_until, so it
                    # is not starved (:  was parked to
                    # 2026-12-11 by the owner-approved triage and reported
                    # starved). Counted so the suppression stays visible.
                    stats["deferred_parked"] += 1
                    _why(goal, source, "deferred-until",
                         deferred_until=str(goal.get("deferred_until")))
                    continue

                # Box-local gates first, as recurring-precondition-sweep.py judges
                # them: one that fails here parks the goal on THIS box without
                # shelving the shared record (reason 5).
                gates = _structured_gates(goal)
                box_gates = [p for p in gates if p.get("box_local") is True]
                if box_gates and _is_shelved(goal, box_gates)[0]:
                    stats["box_local_parked"] += 1
                    if parked_store is not None:
                        parked_at[park_key] = now_iso
                        parked_dirty = True
                    _why(goal, source, "box-local-parked")
                    continue

                shelved, gate_type = _is_shelved(
                    goal, [p for p in gates if p.get("box_local") is not True])
                if shelved:
                    stats["shelved"] += 1
                    _why(goal, source, "shelved", gate_type=gate_type)
                    continue

                # The selector goes by this age, whichever clock is started below.
                elapsed_h = age_h
                # Reason 5: not parked now, but a park seen on this box after the
                # anchor bounds how long the goal has had work to do.
                park_ts = parked_at.get(park_key)
                since_park = _hours_since(park_ts) if park_ts else None
                if since_park is not None and since_park < age_h:
                    if since_park <= limit_h:
                        stats["recently_parked"] += 1
                        _why(goal, source, "recently-parked", parked_at=park_ts,
                             hours_since_park=round(since_park, 1))
                        continue
                    anchor_field, anchor, age_h = "parked_at", park_ts, since_park

                # This goal is about to be reported STARVED. If it carries a
                # prose precondition, nothing in this sweep evaluated it, so
                # "starved" here means "past its time gate and not shelved by a
                # gate we can read" — NOT "definitely has work to do". Count and
                # carry the strings so the reader can tell the two apart; the
                # classification is deliberately unchanged ( remedy a).
                prose = _prose_gates(goal)
                if home:
                    # Late, and said so, but no goal is filed about it: see
                    # standing_subject.py. Out of `starved` so the battery does
                    # not hand the Mind a finding to disposition either.
                    stats["standing_late"].append({
                        "goal_id": goal.get("id"), "age_hours": round(age_h, 1),
                        "ratio": round(age_h / basis_h, 2),
                        "interval_hours": interval,
                        "anchor_field": anchor_field, "anchor": anchor})
                    _why(goal, source, "standing-in-home",
                         age_hours=round(age_h, 1), basis_hours=round(basis_h, 2))
                    continue
                awake_h = _awake_hours(anchor)
                slept = awake_h is not None and awake_h < age_h
                if slept:
                    # Reason 7: a home's sleep is in that age, so only the hours
                    # awake count. Within the limit: counted, so it stays visible.
                    if awake_h <= limit_h:
                        stats["asleep"] += 1
                        _why(goal, source, "asleep", age_hours=round(age_h, 1),
                             awake_hours=round(awake_h, 1), limit_hours=round(limit_h, 1))
                        continue
                    if run_h < age_h:
                        anchor_field, anchor = "run_started", run_start
                    age_h = awake_h
                if prose:
                    stats["gates_unevaluatable"] += 1

                _why(goal, source, "starved")
                starved.append({
                    "goal_id": goal.get("id"),
                    "aspiration_id": asp.get("id"),
                    "source": source,
                    "title": (goal.get("title") or "")[:70],
                    "age_hours": round(age_h, 1),
                    # The preconditions this sweep could NOT evaluate (plain
                    # strings). Empty for a goal whose gates were all readable.
                    # Non-empty means "starved" is an upper bound for this row.
                    "unevaluatable_preconditions": prose,
                    "anchor_field": anchor_field,
                    # The anchor VALUE, not just its field name: it is the
                    # EPISODE identity the dedup key is built from
                    # (). The row carried only `anchor_field` before,
                    # so a reader — and the dedup — could see WHICH clock was
                    # used but never WHEN, and the key could not encode the
                    # episode it was deduping.
                    "anchor": anchor,
                    # Reason 7: age_hours leaves out hours in which this home slept.
                    "slept": slept,
                    "interval_hours": interval,
                    "basis_hours": round(basis_h, 2),
                    "basis_reason": basis_reason,
                    "ratio": round(age_h / basis_h, 2),
                    "declared_ratio": round(age_h / float(interval), 2),
                    "basis_measured": basis_measured,
                    # The scale the scorer's exemption ACTUALLY uses (
                    # defect 2). goal-selector.py score_goal computes
                    #     overdue_ratio = max((elapsed - interval) / interval, 0.0)
                    # which is exactly declared_ratio - 1. Neither ratio above sits
                    # on that scale, so a "5.9x" headline reads as comfortably past
                    # a documented exemption while the scorer sees 4.94 and demotes
                    # anyway. Emitting the scorer's own number stops a diagnosing
                    # reader starting from the wrong one.
                    #
                    # DO NOT rewrite this as "compared against 5.0". The bar is NOT
                    # one constant, and asserting one is the same confident-wrong
                    # shape this goal was filed about. goal-selector.py
                    # overdue_exemption_level takes THREE knobs and returns a GRADED
                    # fraction in [0,1]: the pure-ratio arm divides by
                    # substantive_demotion_overdue_exempt_ratio (5.0), but a
                    # monitor-class goal (0 < interval <= short_interval_hours, 6.0)
                    # takes the larger of that and ratio/short_interval_exempt_ratio
                    # (1.0) — so a short-interval goal is fully exempt at 1x excess,
                    # not 5x. apply_substantive_demotion consumes `>= 1.0` as a
                    # binary; recurring_saturation consumes the graded value. Hence
                    # the filed body names no number for the bar and tells the reader
                    # to compare against the selector's exemption itself.
                    "selector_excess_ratio": round(
                        max(elapsed_h - float(interval), 0.0) / float(interval), 2),
                    "intended_agent": goal.get("intended_agent"),
                    # The dispatch lane the goal opted into (, which
                    # covers ): "always-run:<agent>" goals are pinned
                    # to one agent's lane, so the Unblock's routing hypothesis is
                    # the OWNER, not a widen-the-routing question. Absent on goals
                    # that never opted in — _file_unblock treats absent as "no
                    # lane pin" and degrades to the pre- text.
                    "dispatch_lane": goal.get("dispatch_lane"),
                })

    if parked_dirty and persist_parked:
        _write_parked(parked_store, parked_at)
    starved.sort(key=lambda r: -r["ratio"])
    return starved, stats


def _anchor_token(anchor) -> str | None:
    """Compact, colon-free EPISODE token from a starvation anchor timestamp.

    Digits only, so the key stays greppable and carries no `:` that a reader
    could mistake for the `unblock:` prefix boundary. Returns None for a blank
    or unusable anchor so `_origin_signal()` falls back to the un-anchored form
    rather than minting `...-None` — same posture as the blank-agent fallback
    below (a key that READS qualified while colliding is worse than the bug).
    """
    if not anchor:
        return None
    digits = "".join(ch for ch in str(anchor) if ch.isdigit())
    return digits or None


def _cadence_token(row: dict) -> str:
    """Short digest of the row's CADENCE inputs ().

    WHY (g-115-15745): the episode key is anchor(lastAchievedAt)-qualified, on the premise
    that a closed Unblock means the goal fired and the anchor moved. A close by
    CADENCE EDIT does not fire the goal: the anchor stays put, so a completed
    Unblock silenced a live stall forever (the defect this goal files). The
    declared interval_hours is the cadence a closer edits; basis_hours is the
    detector's own effective threshold (a p50 or lifetime correction changes it
    too). Folding both into the key makes an edited cadence mint a DIFFERENT
    episode, so the detector re-reports while the goal is still over its
    corrected threshold and stays quiet once it is under — the anchor alone
    still carries episode identity, the cadence carries resolution identity.

    Digits-only, colon-free, like _anchor_token, so the key stays greppable and
    carries no `:` that could be mistaken for the `unblock:` prefix boundary.
    Fail-open: on any error the empty string is returned and the key falls back
    to its pre-g-115-15745 shape (a stale key is the old bug; a crash is worse).
    """
    try:
        parts = (
            str(row.get("interval_hours")),
            str(row.get("basis_hours")),
            str(row.get("anchor")),
        )
        digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
        return digest[:6]
    except Exception:  # noqa: BLE001
        return ""


def _origin_signal(goal_id: str, source: str, agent: str | None = None,
                   anchor: str | None = None, cadence: str | None = None) -> str:
    """The dedup key for one starvation Unblock. SINGLE SOURCE for both users.

    WHY THE ANCHOR IS IN THE KEY (g-115-6398). Without it the key encodes no
    EPISODE, so once any Unblock for an anchor goes terminal the anchor can
    never be reported starved again — `_existing_origin_signals()` matches ANY
    status, so a completed or SKIPPED holder silences it forever. The docstring
    on that function defends any-status by arguing a completed Unblock means
    "the goal fired, so its age reset and it cannot be starved again on the
    same anchor" — true, but the key it was defending could not express it: a
    genuinely NEW starvation minted the IDENTICAL key and was deduped against
    the old episode. Keying on the anchor implements that stated intent
    directly. Within one episode `lastAchievedAt` is constant, so re-filing is
    still deduped; once the anchor fires it moves, and the next episode mints a
    fresh key automatically — the lease releases itself with no close-on-clear
    branch to forget (guard-3419).

    Measured live 2026-08-16 (alpha): of 5 starved recurring goals, 2
    were silenced by terminal-only holders — g-326-85 by a COMPLETED g-326-293
    and g-326-84 by a SKIPPED g-326-135. The skipped case is the sharper one:
    a skipped Unblock is precisely where the anchor did NOT fire, so the
    any-status rationale does not even hold on its own terms there.

    There are exactly two consumers — the pre-file dedup check in `main()` and
    the payload built in `_file_unblock()` — and they MUST agree. They were
    independently-written f-strings before g-115-4241; qualifying one without
    the other would make the local dedup miss its own prior filing and re-file
    every run, which is the failure the fix is meant to prevent. Grep every
    publisher before changing a key at one call site (rb-3879).

    WHY AGENT-SOURCE KEYS ARE QUALIFIED. Per-agent asp-001 queues REUSE the
    `g-001-NN` id space: every agent has its own `g-001-02`, so `g-001-02`
    names five different goals across the fleet. An unqualified key therefore
    collides. The collision is invisible locally and fatal remotely, because
    the two dedup scopes differ: `_existing_origin_signals()` reads only THIS
    agent's queues, while `goal-duplication` scans EVERY agent's. So the local
    check passes, the filing is attempted, and the gate refuses it — meaning
    only the FIRST agent in the fleet to detect a starved `g-001-NN` can ever
    file, and every later agent's starvation is permanently un-filable while
    the sweep prints REFUSED on every run. Measured twice independently: echo
    on one box (g-001-02 starved 154.1h, g-001-05 145.3h, both refused against
    foxtrot's identically-keyed g-001-61), and bravo on another box (g-001-01
    refused against alpha's g-001-349 and zeta's g-001-70).

    WHY WORLD-SOURCE KEYS ARE LEFT ALONE (g-001-61). World goal ids are already
    globally unique, so they never collide. Re-keying them would orphan every Unblock
    already filed under the old form — the dedup would stop matching its own
    history and re-file each one exactly once. Unchanged is the correct and
    smaller change.

    A blank/unresolvable agent falls back to the legacy unqualified key rather
    than minting `...-<blank>-<id>`: that would read as qualified while
    colliding fleet-wide in a NEW way, which is strictly worse than the bug.
    """
    legacy = f"unblock:recurring-starved-{goal_id}"
    if source != "agent":
        base = legacy
    else:
        owner = (agent if agent is not None
                 else os.environ.get("MIND_AGENT", "")).strip()
        base = legacy if not owner else (
            f"unblock:recurring-starved-{owner}-{goal_id}")
    token = _anchor_token(anchor)
    key = base if token is None else f"{base}-{token}"
    # : the CADENCE qualifier. The anchor alone cannot express a
    # close by cadence edit — the goal has not fired, so its anchor never
    # moved, and an any-status match on the old key silenced the stall. When
    # the caller supplies a cadence digest the key changes with the cadence,
    # so an edited cadence mints a fresh episode instead of inheriting the
    # old one's terminal holder. Empty/absent cadence keeps the pre-fix shape.
    if cadence:
        key = f"{key}-{cadence}"
    return key


def _existing_origin_signals() -> set:
    """Every origin_signal already present across both queues, any status.

    Any-status is deliberate AND now safe, but it was not safe on its own. The
    argument is: if the Unblock was completed, the goal fired, so its age reset
    and it cannot be starved again on the same anchor; re-filing would only be
    possible after a genuinely new starvation, which carries a fresh age. That
    holds ONLY because `_origin_signal()` now puts the anchor IN the key, so a
    fresh starvation really does mint a fresh key (g-115-6398). Before that the
    key carried no age and this any-status match silenced the anchor forever.

    Keeping any-status here is the guard-895 half — within ONE episode a
    completed or skipped Unblock must still suppress a duplicate. The
    across-episode release is the key's job, not this function's.
    """
    seen = set()
    for source in _sources():
        for asp in _read_active(source):
            for goal in (asp.get("goals") or []):
                sig = goal.get("origin_signal")
                if sig:
                    seen.add(sig)
    return seen


# Statuses at which a starvation Unblock will never be acted on again.
# DELIBERATELY NOT `SKIP_STATUSES`, which answers a different question (which
# recurring ANCHORS to scan) and includes `blocked`/`in-progress` — both of
# which are live work whose Unblock SHOULD still suppress a duplicate. Also
# deliberately local: the tree carries four disagreeing `TERMINAL_STATUSES`
# constants (_goal_census, _dependency_graph, events), so importing one would
# bind this dedup to a vocabulary chosen for another purpose.
TERMINAL_HOLDER_STATUSES = {"completed", "skipped", "expired", "archived"}


def _open_origin_signals() -> set:
    """Signals with at least ONE non-terminal holder.

    Used only for the LEGACY un-anchored key. That key cannot distinguish
    episodes, so matching it any-status is exactly the permanent-silence bug:
    a terminal pre-fix Unblock would suppress every future episode forever.
    Matching it open-only keeps the transition safety it exists for (do not
    re-file an Unblock this agent already has OPEN) while letting a terminal
    one release (guard-3419: a lease with no release path is a one-shot).

    A goal carrying no status at all counts as OPEN — the fail-safe direction
    here is to suppress, since a missing status is a read problem and filing a
    duplicate on the strength of one is the worse error.
    """
    seen = set()
    for source in _sources():
        for asp in _read_active(source):
            for goal in (asp.get("goals") or []):
                sig = goal.get("origin_signal")
                if sig and (goal.get("status") or "") not in TERMINAL_HOLDER_STATUSES:
                    seen.add(sig)
    return seen


def _summarize_refusal(raw) -> str:
    """Render a gate refusal as a readable one-liner naming the FAILING check
    and its matches, instead of a head-truncated blob.

    WHY THIS EXISTS (g-115-4205, measured 2026-07-31). The prior form was
    ``(body or str(e)).strip()[:300]``. A goal-duplication refusal serializes
    its checks in a fixed order and the PASSING ones come first, so 300 chars
    lands inside ``recent_completions`` — a check that PASSED. The operator
    therefore saw ``"passed": true, "reason": "no blocking overlap ..."`` cut
    mid-word, and nothing at all about the check that actually blocked. That is
    worse than no detail: it displays a green check as though it were the
    refusal reason.

    The cost was not hypothetical. It produced a HIGH goal asserting the gate
    matched "a COMPLETED goal and a phantom id" — both claims false. The real
    matches were ``g-001-60`` in FOXTROT's queue and ``g-001-69`` in ZETA's,
    each carrying the exact same ``origin_signal``: three agents had
    independently detected the same starved goal and the gate was correctly
    refusing a third duplicate. The gate's own output labels every match with
    ``source`` (``agent:foxtrot``), so the disambiguating field was present and
    truncated away. Goal ids of the form ``g-001-NN`` are PER-AGENT-QUEUE, not
    global — ``g-001-60`` names three different goals across three agents — so
    a reader who cannot see ``source`` will resolve the id against their OWN
    queue and reach a confidently wrong conclusion.

    Fail-open: anything that does not parse as the expected gate shape falls
    back to the raw text (truncated far more generously than before), so a
    non-gate exception is never swallowed.
    """
    text = raw if isinstance(raw, str) else str(raw)
    try:
        data = json.loads(text)
    except Exception:  # noqa: BLE001
        return text.strip()[:1000]
    if not isinstance(data, dict):
        return text.strip()[:1000]
    checks = ((data.get("gate_output") or {}).get("checks") or [])
    failing = [c for c in checks if isinstance(c, dict) and not c.get("passed")]
    if not failing:
        return text.strip()[:1000]
    parts = []
    for c in failing:
        bits = []
        for m in (c.get("matches") or [])[:6]:
            if not isinstance(m, dict):
                continue
            # `source` is the load-bearing field — it names WHICH agent's queue
            # the matched id lives in. Never drop it.
            bits.append(f"{m.get('goal_id')}[{m.get('source')}"
                        f"{'/' + m['match_strategy'] if m.get('match_strategy') else ''}]")
        parts.append(f"{c.get('name')}: {c.get('reason')}"
                     + (f" -- matches: {', '.join(bits)}" if bits else ""))
    return f"{data.get('error', 'refused')} | " + " | ".join(parts)


def _file_unblock(row: dict, errors: list | None = None) -> str | None:
    """File one Unblock. Returns filed goal id, or None on failure.

    `errors`, when given, collects `{goal_id, reason}` for each refusal so the
    caller can surface the reason on stdout. Optional and defaulted so every
    existing call site and test keeps working unchanged.

    The description deliberately does NOT name this script or quote schema
    field names. The duplication gate's `target_state` check resolves target
    files from identifiers in the description, and a description that cited
    this detector plus the fields it reads scored hit_ratio=1.0 against this
    detector's OWN source — verdict `already_present`, refused. The refusal was
    correct on its own terms and the fix is not an override: a starvation
    Unblock should describe the goal that stopped firing, not the instrument
    that noticed. (Measured 2026-07-30 while wiring g-115-3921.)
    """
    goal_id = row["goal_id"]
    # Both notes default to the PRE- rendering when the field is absent,
    # because rows are also hand-built by callers and tests
    # (test_recurring_starvation_dedup_key.py builds one literally). A missing
    # field must degrade to the old text, never to a wrong claim.
    basis_note = "" if row.get("basis_measured", True) else (
        "; UNMEASURED — no demonstrated cadence is on record, so this is the "
        "cadence the goal DECLARES, not one it has been observed to keep"
    )
    # ROUTING IS THE FIRST HYPOTHESIS (, measured 2026-09-02). It used
    # to be the LAST line of the description, phrased as "confirm that agent is
    # live" — and that check answers YES in the case that actually happens, so
    # the reader ruled routing out and went looking elsewhere. A LIVE but busy
    # owner starves a recurring goal exactly like a dormant one, and it is the
    # MORE likely of the two here: a dormant owner opens the selector's
    # idle-reallocation escape, so a goal still starving is evidence its owner
    # is awake. Same degrade-to-old-text discipline as basis_note above — rows
    # are hand-built by callers and tests, so an absent field must produce the
    # ruled-out wording, never a claim about a value nobody supplied.
    _ia = str(row.get("intended_agent") or "").strip()
    # LANE-PINNED FIRST (, covering ; foxtrot's datum in
    # , example ). A goal whose dispatch_lane is
    # "always-run:<agent>" is pinned to ONE agent by design — each agent holds
    # its own per-agent copy of the ritual — so the widen remedy below is not
    # merely unhelpful for it, it is wrong: widening a pinned copy cannot help,
    # and the real stall (the claim-gate lane_pin refusal, or the owner's
    # ranking) goes unexamined. The pin check runs BEFORE the specific-agent
    # branch and is deliberately narrower: only a PARSED "always-run:<agent>"
    # value takes this branch. Bare "always-run" stays lane-eligible for any
    # agent, so it falls through to the existing branches untouched. An absent
    # or malformed field degrades to the pre- text — never to a
    # confident claim about a pin nobody supplied (same discipline as basis_note
    # and _anchor_token above).
    _dl_raw = row.get("dispatch_lane")
    _dl_owner = None
    if isinstance(_dl_raw, str) and _dl_raw.startswith("always-run:"):
        _tail = _dl_raw[len("always-run:"):]
        if _tail:
            _dl_owner = _tail.strip()
    if _dl_owner:
        routing_note = (
            f"FIRST HYPOTHESIS — LANE-PINNED ROUTING. This goal carries "
            f"dispatch_lane={_dl_raw}: it is pinned to {_dl_owner}'s lane by "
            f"design (each agent holds its own per-agent copy of the ritual), "
            f"so a non-owner Body can neither run it nor widen it. Do NOT "
            f"change intended_agent — widening a pinned copy cannot help, and "
            f"measured 2026-11-16 the remedy 'widen to intended_agent=either' "
            f"was filed against goals like g-353-179 whose stall was at the "
            f"claim gate (lane_pin_refused) and whose copy is pinned on purpose. "
            f"Check {_dl_owner}'s RANKING of it, NOT {_dl_owner}'s liveness — "
            f"a live-but-busy owner and a dormant one are indistinguishable "
            f"from the goal's side — and read {_dl_owner}'s claim-gate refusal "
            f"for this goal: a not_my_lane or lane-pin refusal there names the "
            f"real stall. Route the work to {_dl_owner}.\n\n"
        )
    elif _ia and _ia != "either":
        routing_note = (
            f"FIRST HYPOTHESIS — SINGLE-AGENT ROUTING. This goal carries "
            f"intended_agent={_ia}, so no other Body can select it: every peer "
            f"classifies it block_reason=routed_to_agent. Check {_ia}'s RANKING "
            f"of it, NOT {_ia}'s liveness. A live-but-busy owner and a dormant "
            f"one are indistinguishable from the goal's side, and the busy case "
            f"is the more likely one here — a dormant owner would have opened "
            f"the idle-reallocation escape and some other Body would have run "
            f"it. Measured: g-353-04 stopped 144h and g-115-8602 stopped 9h at "
            f"ranks 1097/1180 on a live owner's queue, recurring_urgency already "
            f"AT the urgency_max clamp so no further waiting could raise them. "
            f"Remedy: widen to intended_agent=either and READ THE FIELD BACK "
            f"(guard-2980 — omission does not mean unrouted; the capability-route "
            f"gate re-stamps an owner).\n\n"
        )
    elif _ia == "either":
        # STATUS CANDIDATE IS THE CAUSE, NOT ROUTING (). Routing is
        # checked first because it is the most common cause — but a goal sitting
        # at status=candidate is not selectable by ANYONE regardless of routing:
        # the selector only ranks pending/in-progress rows, so "intended_agent=
        # either, every Body can select it" is false the moment the row is a
        # candidate. Measured:  sat at status candidate from its
        # 2026-11-15 rehome to 2026-11-24 and this detector read it as merely
        # unpicked ("no blocker, no defer, no claim") and filed "Routing is NOT
        # the cause". The status check runs BEFORE the routing negative so the
        # reader is told the row cannot be selected at all. An absent or other
        # status degrades to the pre- routing negative — never a
        # confident claim about a status nobody supplied (same discipline as
        # basis_note and the lane-pin branch).
        _st = str(row.get("status") or "").strip()
        if _st == "candidate":
            routing_note = (
                "STATUS CANDIDATE IS THE CAUSE — no Body can select this goal. "
                "This row sits at status=candidate, and the selector only ranks "
                "selectable (pending / in-progress) rows, so intended_agent= "
                "either does NOT make it claimable: no Body can pick it up until "
                "it is promoted to pending. Routing is checked first because it "
                "is the most common cause (g-115-8700), but here it is not even "
                "the question — the row is outside the selectable pool entirely. "
                "Measured: g-374-1102 sat at status candidate from its 2026-11-15 "
                "rehome to 2026-11-24 and this detector read it as merely unpicked "
                "and filed 'Routing is NOT the cause'. Remedy: promote the row to "
                "pending (the groomer or the starvation fail-safe), NOT widen its "
                "routing — widening a candidate cannot help.\n\n"
            )
        else:
            routing_note = (
                "Routing is NOT the cause: intended_agent=either, so every Body can "
                "select this goal. (Routing is checked first because it is the most "
                "common cause — see g-115-8700 — so this line records a measured "
                "negative rather than a silence.)\n\n"
            )
    else:
        routing_note = (
            "Routing was NOT measured for this row: no intended_agent value was "
            "supplied. Read the field off the goal before ruling routing out — "
            "an absent value in THIS report is a gap in the report, not evidence "
            "the goal is unrouted.\n\n"
        )
    _sel = row.get("selector_excess_ratio")
    selector_note = "" if _sel is None else (
        f"On the scorer's own scale this is {_sel}x overdue. Compare THAT number "
        f"against the selector's overdue exemption, not the ratios above: those "
        f"are elapsed/cadence and sit exactly 1.0 higher than the excess ratio "
        f"the scorer computes, so a headline ratio can clear a documented "
        f"exemption the scorer never sees at that value.\n\n"
    )
    stamp = row["anchor_field"].replace("_", " ")
    began = "when its present run began" if stamp == "run started" else f"the goal's {stamp} stamp"
    since = (f"has not run in the {row['age_hours']}h that this home's Mind has been awake "
             f"since {row['anchor']} ({began})" if row.get("slept") else
             f"last ran {row['age_hours']}h ago, measured from its {stamp} stamp")
    payload = {
        "title": f"Unblock: recurring goal {goal_id} has stopped firing "
                 f"({row['age_hours']}h = {row['ratio']}x its expected cadence)",
        "description": (
            f"{goal_id} ('{row['title']}') {since}.\n\n"
            f"That is {row['ratio']}x a {row['basis_hours']}h expected cadence "
            f"(basis: {row['basis_reason'].replace('_', ' ')}{basis_note}), and "
            f"{row['declared_ratio']}x the {row['interval_hours']}h cadence the "
            f"goal declares for itself.\n\n"
            f"{routing_note}"
            f"{selector_note}"
            f"From {DEFAULT_MULTIPLIER - 1:g} times the declared cadence on, the "
            f"selector's drain lane puts the most overdue goal first, at most once "
            f"every few picks.\n\n"
            f"No blocker, no defer, no claim, and no failing structured gate was "
            f"found. That is what was checked, and it does NOT establish that "
            f"nothing is parking this goal: the scorer can deliberately cap a "
            f"recurring goal's score beneath the best substantive candidate, and "
            f"this detector never consults the scorer. Rule that out before "
            f"concluding the goal has simply not been picked.\n\n"
            f"Ask why it is not being selected. Whether its declared cadence is "
            f"realistic is part of the question: a cadence the goal has never "
            f"actually met is itself a data-quality defect worth correcting — "
            f"but a cadence correction alone does NOT close this Unblock "
            f"(g-115-15745): the goal has not fired, so its anchor never moved, "
            f"and the correction only changes this episode's dedup key so the "
            f"detector re-reports under the corrected threshold. Close on a run "
            f"after this anchor, or on the detector reading the goal as "
            f"no-longer-starved under the corrected cadence — not on the edit. "
            f"Routing is addressed above and is the first thing to rule out — "
            f"do not re-check it by asking whether the owner is alive."
        ),
        "priority": "HIGH",
        "participants": ["agent"],
        "category": "infrastructure",
        "work_class": "hygiene",
        "verification": {
            "outcomes": [
                f"{goal_id} has either run once (advancing its anchor past this "
                f"episode's), or been retired with a recorded reason. A cadence "
                f"correction alone does not resolve this Unblock: it changes the "
                f"episode key, so the detector re-reports while the goal is "
                f"still over its corrected threshold and stays quiet once it is "
                f"under. Close on the corrected reading, not on the edit."
            ],
            "checks": [],
            "preconditions": [],
        },
        # rb-3879: this payload and main()'s pre-file dedup are the two
        # consumers of the key and MUST agree. Both pass the anchor AND the
        # cadence digest (), so an edited cadence mints a fresh
        # episode here and there alike.
        "origin_signal": _origin_signal(goal_id, row["source"],
                                        anchor=row.get("anchor"),
                                        cadence=_cadence_token(row)),
    }
    # An agent-queue Unblock lives in a store only its owner can write, so the
    # queue owner is the one agent that can execute it. Say so ().
    # With no routing in the payload the daemon's capability router classifies
    # by CONTENT and stamps whichever agent the starved goal's title reads as;
    # the agent-queue routing gate then refuses that stamped filing as
    # unclaimable by construction, so the sweep reports file_failures=1 on every
    # run for the one goal it most needs to rescue. A caller-set intended_agent
    # skips the router (rb-4879). World rows keep the router's stamp: every
    # agent can claim from the world store, so a stamp there is reachable.
    # MIND_AGENT is the owner (_sources() scans the agent queue only when it
    # is set); "either" is the gate-safe value for a hand-built row with none.
    if row["source"] == "agent":
        payload["intended_agent"] = (
            os.environ.get("MIND_AGENT", "").strip() or "either")
    try:
        rec = _rt.aspirations_add_goal(row["aspiration_id"], payload,
                                      source=row["source"])
    except Exception as e:  # noqa: BLE001
        body = getattr(e, "body", None)
        detail = _summarize_refusal(body or str(e))
        print(f"[recurring-starvation] WARN filing failed for {goal_id}: {detail}",
              file=sys.stderr)
        # Also hand the reason back to the caller so it can reach STDOUT.
        # stderr alone is not enough: the summary line used to say "see the
        # WARN line(s) above", which points at a channel many callers drop
        # (`2>/dev/null`, stdout-only capture, a log tail). Same split-channel
        # class as guard-1680.
        if errors is not None:
            errors.append({"goal_id": goal_id, "reason": detail})
        return None
    # EVERY return-None path below must record a reason. `failed` is now
    # len(errors), so a path that returns None silently is a failure the run
    # reports as zero — and with nothing filed and nothing deduped the summary
    # block matches no branch and prints NOTHING. That is less visible than the
    # `failed += 1` counter this replaced, i.e. a regression in exactly the
    # property this function was changed to provide. Caught by fresh-eyes on
    # the same iteration that introduced it ().
    def _fail(reason: str) -> None:
        print(f"[recurring-starvation] WARN filing failed for {goal_id}: {reason}",
              file=sys.stderr)
        if errors is not None:
            errors.append({"goal_id": goal_id, "reason": reason})
        return None

    if isinstance(rec, str):
        try:
            rec = json.loads(rec)
        except json.JSONDecodeError:
            return _fail(f"unparseable response (str, {len(rec)} chars): "
                         f"{rec.strip()[:200]}")
    if isinstance(rec, dict):
        new_id = rec.get("id") or (rec.get("goal") or {}).get("id")
        if new_id:
            return new_id
        return _fail(f"response carried no goal id; keys={sorted(rec)[:12]}")
    return _fail(f"unexpected response type {type(rec).__name__}")


# -- --explain: the one-page triage packet for ONE goal (, gap-398) --
#
# A "recurring goal X has stopped firing" Unblock used to be triaged by hand from
# about eight scattered lessons, and every encounter re-read the same things: the
# goal's routing and holds, its gate fields and the cadence signal's value, its
# last run, what the detector itself says about it, the always-run lane's view and
# its rank beside a control. This mode prints them in one call.
#
# READ-ONLY, and it decides nothing. It reports facts and the detector's OWN
# disposition (the trace hook in scan()), never a remedy. A goal's own run command
# is the goal's act, so the packet names it and never runs it. Unlike the sweep it
# does not fail open: a goal it cannot find, or a section it cannot read, says so,
# because an empty packet reads exactly like a clean one (guard-1091).

EXPLAIN_TERMS_SHOWN = 12

_EXPLAIN_MEANING = {
    "starved": "STARVED: past the threshold, and nothing this sweep can read is "
               "parking it",
    "within-threshold": "NOT starved: its age is within the threshold",
    "cadence-parked": "NOT starved: the selector's own cadence gate parks it, so "
                      "the selector drops it before scoring, by design",
    "deferred-until": "NOT starved: deferred_until is in the future, so the "
                      "selector drops it until then",
    "box-local-parked": "NOT starved: a box-local gate fails on this box",
    "shelved": "NOT starved: a structured gate fails, so the goal is shelved",
    "recently-parked": "NOT starved: parked on this box within the threshold",
    "standing-in-home": "LATE, but no goal is filed: it is a home's standing "
                        "subject goal, and the sweep writes a line instead",
    "asleep": "NOT starved: a home is switched off between its runs and its Mind may "
              "rest inside one, and it has not yet been awake for the threshold",
    "claimed": "NOT starved: claimed, and a claim does not advance "
               "lastAchievedAt until the close",
    "defer-reason": "NOT starved: carries a defer_reason, a visible and owned stall",
    "skip-status": "NOT examined: the sweep skips terminal, blocked and "
                   "in-progress goals",
    "no-interval": "NOT examined: no usable interval_hours",
    "unreadable-anchor": "NOT examined: its last-run stamp is unreadable (a failed "
                         "read, not a clean result)",
    "not-recurring": "NOT examined: not a recurring goal",
}
# Dispositions in which a gate keeps the selector from ever handing the goal out.
_EXPLAIN_GATED = ("cadence-parked", "deferred-until", "box-local-parked", "shelved")


def _explain_fmt(value, limit: int = 60) -> str:
    if value is None or value == "" or value == [] or value == {}:
        return "-"
    text = (",".join(str(v) for v in value)
            if isinstance(value, (list, tuple)) else str(value))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _explain_h(value) -> str:
    return "-" if value is None else f"{value}h"


def _explain_x(value) -> str:
    return "-" if value is None else f"{value}x"


def _explain_find(goal_id: str, only_source: str | None) -> tuple[list, dict]:
    """([(source, aspiration, goal)], {source: {"aspirations": n, "goals": n}}).

    Agent-queue ids repeat across agents, so one id can sit in the world queue and
    in this agent's own queue: every match is returned and each is labelled by
    queue. The read counts ride along so a not-found can say what it looked at.
    """
    hits: list = []
    read: dict = {}
    for source in _sources():
        if only_source and source != only_source:
            continue
        asps = _read_active(source)
        read[source] = {"aspirations": len(asps),
                        "goals": sum(len(a.get("goals") or []) for a in asps)}
        for asp in asps:
            for goal in (asp.get("goals") or []):
                if goal.get("id") == goal_id:
                    hits.append((source, asp, goal))
    return hits, read


def _explain_signal(goal: dict):
    """PRESENT / ABSENT from the selector's own evaluate_cadence_signal, or ERROR."""
    signal = goal.get("cadence_signal")
    if not signal:
        return None
    try:
        return "PRESENT" if evaluate_cadence_signal(signal, goal) else "ABSENT"
    except Exception as exc:  # noqa: BLE001 -- shown, never read as a value
        return f"ERROR {type(exc).__name__}"


def _explain_gate_rows(goal: dict) -> list:
    rows = []
    for gate in _structured_gates(goal):
        row = {"type": gate.get("type"), "box_local": gate.get("box_local") is True}
        if gate.get("selector_skip"):
            row["reads"] = "skipped (selector_skip)"
        else:
            try:
                results = evaluate_all([gate], mode="all", include_skippable=False)
                row["reads"] = ("passes" if all(r.passed for r in results)
                                else "FAILS")
            except Exception as exc:  # noqa: BLE001 -- shown, never read as a pass
                row["reads"] = f"ERROR {type(exc).__name__}"
        rows.append(row)
    return rows


def _explain_lane(goal: dict, source: str, now: datetime, agent: str) -> dict:
    """The always-run lane's own predicate, asked about this one goal.

    A goal that has not opted in is asked AS IF it had, and the answer is marked
    hypothetical. dispatch_when is named, never run: it executes a script.
    """
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "always_run_lane_explain", str(HERE / "always-run-lane.py"))
        lane = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(lane)
        opted, owner = lane.lane_owner(goal.get("dispatch_lane"))
        probe = dict(goal, source=source)
        if not opted:
            probe["dispatch_lane"] = lane.LANE
        verdict = lane.decide([probe], now, agent)
        overdue = lane.overdue_multiple(goal, now)
    except Exception as exc:  # noqa: BLE001 -- shown, never read as "not eligible"
        return {"read": False, "error": type(exc).__name__}
    return {
        "read": True,
        "dispatch_lane": goal.get("dispatch_lane"),
        "opted_in": opted,
        "owner": owner,
        "hypothetical": not opted,
        "would_pin_now": verdict.get("pin") == goal.get("id"),
        "overdue_x": (None if overdue is None
                      else "never" if overdue == float("inf") else round(overdue, 2)),
        "dispatch_when": goal.get("dispatch_when"),
    }


def _explain_selection(goal: dict, source: str, aspiration_id,
                       path: str | None) -> dict | None:
    """Rank, breakdown and a same-aspiration control from a SAVED select run.

    The file is the output of goal-selector.sh select (read-only with --probe): a
    list of scored rows, best first. Only its base name is reported, because a
    scratch path can carry a session id.
    """
    if not path:
        return None
    p = Path(path)
    try:
        rows = json.loads(p.read_text(encoding="utf-8"))
        age_min = round((datetime.now().timestamp() - p.stat().st_mtime) / 60.0, 1)
    except (OSError, ValueError) as exc:
        return {"read": False, "file": p.name, "error": type(exc).__name__}
    if (not isinstance(rows, list) or not rows
            or not all(isinstance(r, dict) for r in rows)):
        return {"read": False, "file": p.name,
                "error": "not a non-empty list of scored rows"}

    def score(r: dict) -> float:
        try:
            return float(r.get("score"))
        except (TypeError, ValueError):
            return float("-inf")

    def noise(r: dict) -> float:
        value = (r.get("breakdown") or {}).get("exploration_noise")
        return float(value) if isinstance(value, (int, float)) else 0.0

    complete = all(isinstance(r.get("breakdown"), dict) for r in rows)
    order = sorted(range(len(rows)), key=lambda i: (-score(rows[i]), i))
    rank = {i: n + 1 for n, i in enumerate(order)}
    out = {"read": True, "file": p.name, "age_minutes": age_min,
           "rows": len(rows), "complete": complete}
    mine = [i for i, r in enumerate(rows)
            if r.get("goal_id") == goal.get("id") and r.get("source") == source]
    if not mine:
        out["present"] = False
        return out
    i = mine[0]
    row = rows[i]
    out["present"] = True
    out["rank"] = rank[i]
    out["score"] = row.get("score")
    top = rows[order[0]]
    out["rank1"] = {"goal_id": top.get("goal_id"), "source": top.get("source"),
                    "score": top.get("score")}
    if complete:
        free = {j: score(rows[j]) - noise(rows[j]) for j in range(len(rows))}
        free_order = sorted(range(len(rows)), key=lambda j: (-free[j], j))
        out["noise"] = noise(row)
        out["noise_free_score"] = round(free[i], 2)
        out["noise_free_rank"] = free_order.index(i) + 1
        terms = [(k, v) for k, v in (row.get("breakdown") or {}).items()
                 if isinstance(v, (int, float)) and not isinstance(v, bool) and v]
        terms.sort(key=lambda kv: -abs(kv[1]))
        out["terms"] = terms[:EXPLAIN_TERMS_SHOWN]
        out["terms_nonzero"] = len(terms)
        out["exploration_params"] = row.get("exploration_params")
    same = [j for j in order if j != i
            and rows[j].get("aspiration_id") == aspiration_id
            and rows[j].get("source") == source]
    out["same_aspiration_rows"] = len(same) + 1
    if same:
        c = rows[same[0]]
        out["control"] = {"goal_id": c.get("goal_id"), "rank": rank[same[0]],
                          "score": c.get("score"), "recurring": c.get("recurring")}
    return out


def _explain_goal(source: str, asp: dict, goal: dict, detector: dict,
                  selection_path: str | None, now: datetime, agent: str) -> dict:
    interval = goal.get("interval_hours")
    usable = (isinstance(interval, (int, float)) and not isinstance(interval, bool)
              and interval > 0)
    age = _hours_since(goal.get("lastAchievedAt"))
    parked, park_reason = _cadence_parked(goal)
    life = _lifetime_average_hours(goal)
    signal = goal.get("cadence_signal")
    return {
        "source": source,
        # Agent-queue ids repeat across agents: always say whose queue this is.
        "queue_owner": agent if source == "agent" else None,
        "aspiration_id": asp.get("id"),
        "goal_id": goal.get("id"),
        "title": (goal.get("title") or "")[:90],
        "status": goal.get("status"),
        "priority": goal.get("priority"),
        "routing": {k: goal.get(k) for k in (
            "participants", "intended_agent", "dispatch_lane", "dispatch_when",
            "executable_by_role", "requires_capability")},
        "holds": {
            "claimed_by": goal.get("claimed_by"),
            "defer_reason": goal.get("defer_reason"),
            "deferred_until": goal.get("deferred_until"),
            "deferred_until_future": bool(has_future_deferred_until(goal)),
            "blocked_by": goal.get("blocked_by"),
            "blocker_ref": goal.get("blocker_ref"),
        },
        "gates": {
            "cadence_signal": signal,
            "cadence_fallback_days": goal.get("cadence_fallback_days"),
            "signal_value": _explain_signal(goal),
            "selector_cadence_gate": (f"PARKED ({park_reason})" if parked
                                      else "open" if signal else "no cadence signal"),
            "structured": _explain_gate_rows(goal),
            "prose_preconditions": len(_prose_gates(goal)),
        },
        "last_run": {
            "recurring": bool(goal.get("recurring")),
            "interval_hours": interval,
            "lastAchievedAt": goal.get("lastAchievedAt"),
            "age_hours": None if age is None else round(age, 1),
            "achievedCount": goal.get("achievedCount"),
            "last_shelved_at": goal.get("last_shelved_at"),
            "last_outcome_origin": goal.get("last_outcome_origin"),
            "created_at": goal.get("created_at"),
            "substantive_hits": goal.get("substantive_hits"),
            "substantive_runs": goal.get("substantive_runs"),
            "declared_ratio": (round(age / interval, 2)
                               if usable and age is not None else None),
            "selector_excess_ratio": (round(max(age - interval, 0.0) / interval, 2)
                                      if usable and age is not None else None),
            "lifetime_average_hours": None if life is None else round(life, 2),
        },
        "detector": detector,
        "lane": _explain_lane(goal, source, now, agent),
        "selection": _explain_selection(goal, source, asp.get("id"), selection_path),
        "control_run": {"skill": goal.get("skill"), "run_by_packet": False},
    }


def build_packet(goal_id: str, only_source: str | None = None,
                 multiplier: float = DEFAULT_MULTIPLIER,
                 selection_path: str | None = None,
                 breaks: dict | None = None) -> dict:
    """The packet for one goal id, one entry per queue that holds it."""
    hits, reads = _explain_find(goal_id, only_source)
    packet: dict = {"goal_id": goal_id, "multiplier": multiplier,
                    "queues_read": reads, "found": []}
    if not hits:
        return packet
    trace: dict = {}
    starved_by_key: dict = {}
    scan_error = None
    try:
        starved, _stats = scan(multiplier, breaks=breaks, trace=trace,
                               parked_store=_parked_store_path(),
                               persist_parked=False)
        starved_by_key = {f"{r['source']}:{r['goal_id']}": r for r in starved}
    except Exception as exc:  # noqa: BLE001 -- the packet says so, never reads clean
        scan_error = type(exc).__name__
    now = datetime.now()
    agent = os.environ.get("MIND_AGENT", "").strip()
    for source, asp, goal in hits:
        key = f"{source}:{goal.get('id')}"
        if scan_error:
            detector = {"read": False, "note": f"the sweep raised {scan_error}"}
        elif key not in trace:
            detector = {"read": False,
                        "note": "the sweep run did not reach this goal (the queue "
                                "changed between the two reads)"}
        else:
            detector = {"read": True, "multiplier": multiplier, **trace[key]}
            row = starved_by_key.get(key)
            if row is not None:
                detector["row"] = {k: row.get(k) for k in (
                    "age_hours", "ratio", "basis_hours", "basis_reason",
                    "basis_measured", "declared_ratio", "anchor_field")}
        packet["found"].append(_explain_goal(
            source, asp, goal, detector, selection_path, now, agent))
    return packet


def _explain_render_selection(sel: dict | None, gated: bool,
                              due: bool | None) -> list:
    lines = ["RANK AND BREAKDOWN"]
    if sel is None:
        lines.append("  NOT READ: no --selection file. Save one read-only with "
                     "goal-selector.sh select --probe > FILE (minutes), then run "
                     "this again with --selection FILE.")
        return lines
    if not sel.get("read"):
        lines.append(f"  NOT READ: {sel.get('file')} ({sel.get('error')})")
        return lines
    head = (f"{sel['file']}, {sel['rows']} rows, saved {sel['age_minutes']} min ago, "
            f"{'full' if sel['complete'] else 'COMPACT (no breakdown)'}")
    if not sel.get("present"):
        if sel["complete"]:
            lines.append(f"  ABSENT from {head}.")
            if gated:
                lines.append("  Absent by design: a gate keeps the selector from "
                             "handing it out, and drops it before scoring "
                             "(guard-5917).")
            elif due is False:
                lines.append("  Absent by design: its interval has not elapsed, and "
                             "a recurring goal is a candidate only when due "
                             "(guard-3426).")
            else:
                lines.append("  The selector dropped it before scoring or routes it "
                             "away from this vantage (guard-5917): read "
                             "goal-selector.sh blocked for its block reason.")
        else:
            lines.append(f"  UNKNOWN: {head}. A compact file lists only the top rows, "
                         "so absence from it proves nothing.")
        return lines
    lines.append(f"  {head}")
    line = f"  rank {sel['rank']} of {sel['rows']} | score {sel['score']}"
    if "noise_free_rank" in sel:
        line += (f" | exploration noise {sel['noise']} -> noise-free score "
                 f"{sel['noise_free_score']} = rank {sel['noise_free_rank']}")
    lines.append(line)
    if sel.get("terms"):
        lines.append("  terms (" + str(sel["terms_nonzero"]) + " non-zero, largest "
                     "first): " + ", ".join(f"{k} {v}" for k, v in sel["terms"]))
    top = sel["rank1"]
    lines.append(f"  rank 1: {top['goal_id']} [{top['source']}] score {top['score']}")
    ctl = sel.get("control")
    if ctl:
        lines.append(f"  same-aspiration control ({sel['same_aspiration_rows']} rows "
                     f"of this aspiration in the file): {ctl['goal_id']} rank "
                     f"{ctl['rank']} score {ctl['score']} recurring {ctl['recurring']}")
    else:
        lines.append("  same-aspiration control: none (it is the only row of its "
                     "aspiration in the file)")
    if gated:
        lines.append("  Rank does not bear on this goal while a gate keeps the "
                     "selector from handing it out.")
    return lines


def _explain_render_goal(g: dict) -> list:
    f = _explain_fmt
    who = (f"agent queue of {g['queue_owner']}" if g["source"] == "agent"
           else "world queue")
    r, h, gt, lr = g["routing"], g["holds"], g["gates"], g["last_run"]
    det = g["detector"]
    gated = ((bool(det.get("read")) and det.get("disposition") in _EXPLAIN_GATED)
             or str(gt["selector_cadence_gate"]).startswith("PARKED"))
    due = None if lr["declared_ratio"] is None else lr["declared_ratio"] >= 1.0
    lines = [f"PACKET {g['goal_id']} [{who}, {g['aspiration_id']}] "
             f"{f(g['status'])} {f(g['priority'])}",
             f"  title: {g['title']}",
             "ROUTING AND HOLDS",
             f"  participants {f(r['participants'])} | intended_agent "
             f"{f(r['intended_agent'])} | executable_by_role "
             f"{f(r['executable_by_role'])} | requires_capability "
             f"{f(r['requires_capability'])}",
             f"  claimed_by {f(h['claimed_by'])} | defer_reason "
             f"{f(h['defer_reason'], 100)} | deferred_until "
             f"{f(h['deferred_until'])}{' (FUTURE)' if h['deferred_until_future'] else ''}"
             f" | blocked_by {f(h['blocked_by'])} | blocker_ref {f(h['blocker_ref'])}",
             "GATE FIELDS"]
    if gt["cadence_signal"]:
        lines.append(f"  cadence_signal {gt['cadence_signal']} | "
                     f"cadence_fallback_days {f(gt['cadence_fallback_days'])}")
        lines.append(f"  signal value (selector's own function, this process, now): "
                     f"{gt['signal_value']} | selector cadence gate: "
                     f"{gt['selector_cadence_gate']}")
    else:
        lines.append("  cadence_signal - (no cadence gate on this goal)")
    rows = gt["structured"]
    lines.append("  structured gates: " + (", ".join(
        f"{x['type']}{' [box-local]' if x['box_local'] else ''} {x['reads']}"
        for x in rows) if rows else "none")
        + f" | prose preconditions (the sweep never evaluates them): "
          f"{gt['prose_preconditions']}")
    subs = (f"{f(lr['substantive_hits'])}/{f(lr['substantive_runs'])}"
            if lr["substantive_runs"] is not None else "-")
    lines += ["LAST RUN",
              f"  lastAchievedAt {f(lr['lastAchievedAt'])} "
              f"({_explain_h(lr['age_hours'])} ago)"
              f" | achievedCount {f(lr['achievedCount'])} | last_shelved_at "
              f"{f(lr['last_shelved_at'])} | last_outcome_origin "
              f"{f(lr['last_outcome_origin'])} | substantive {subs}",
              f"  interval {_explain_h(lr['interval_hours'])} -> "
              f"{_explain_x(lr['declared_ratio'])} declared | selector excess ratio "
              f"{f(lr['selector_excess_ratio'])} | lifetime average "
              f"{_explain_h(lr['lifetime_average_hours'])}"]
    if not det.get("read"):
        lines += ["DETECTOR", f"  NOT READ: {det.get('note')}"]
    else:
        disp = det["disposition"]
        lines.append(f"DETECTOR (this run, N={det['multiplier']}, park log read and "
                     f"not written): {disp}")
        lines.append(f"  {_EXPLAIN_MEANING.get(disp, 'unrecognised disposition')}")
        extra = {k: v for k, v in det.items()
                 if k not in ("read", "multiplier", "disposition", "row")}
        if extra:
            lines.append("  " + " | ".join(f"{k} {f(v)}" for k, v in extra.items()))
        row = det.get("row")
        if row:
            tag = "" if row.get("basis_measured", True) else "; UNMEASURED"
            lines.append(f"  starved row: {row['age_hours']}h = {row['ratio']}x basis "
                         f"{row['basis_hours']}h ({row['basis_reason']}{tag}) | "
                         f"declared {row['declared_ratio']}x | clock "
                         f"{row['anchor_field']}")
    ln = g["lane"]
    lines.append("LANE (always-run, g-353-137)")
    if not ln.get("read"):
        lines.append(f"  NOT READ: {ln.get('error')}")
    else:
        pin = "yes" if ln["would_pin_now"] else "no"
        if ln["opted_in"]:
            lines.append(f"  dispatch_lane {ln['dispatch_lane']} (opted in; owner "
                         f"{ln['owner'] or 'any agent'}) | would pin now: {pin} | "
                         f"overdue {f(ln['overdue_x'])}x (needs 1.0 or more)")
        else:
            lines.append(f"  dispatch_lane - (not opted in). Asked as if it had: "
                         f"would pin now: {pin} | overdue {f(ln['overdue_x'])}x "
                         f"(needs 1.0 or more)")
        if ln.get("dispatch_when"):
            lines.append(f"  dispatch_when {ln['dispatch_when']} (named, not run)")
        if gated:
            lines.append("  The lane replaces the score, never a gate "
                         "(always-run-lane.py): a goal the selector drops before "
                         "scoring is not pinned.")
    lines += _explain_render_selection(g["selection"], gated, due)
    skill = g["control_run"]["skill"]
    lines.append("CONTROL RUN")
    lines.append(f"  NOT RUN by this packet (a goal's own command is its own act). "
                 f"skill: {f(skill, 140)}"
                 + ("" if skill else " (no skill field: its run command is named "
                    "in the goal's description)"))
    lines.append("  Run it once and read the rc before diagnosing selection "
                 "(guard-3529, rb-9046)."
                 + (" While a gate parks the goal the selector never hands it out, "
                    "so a control run does not bear on why it has not fired."
                    if gated else ""))
    return lines


def render_packet(packet: dict) -> str:
    out: list = []
    for g in packet["found"]:
        out.extend(_explain_render_goal(g))
        out.append("")
    return "\n".join(out).rstrip("\n")


def _explain_main(args) -> int:
    if args.apply:
        print("[recurring-starvation] --explain is read-only and cannot be "
              "combined with --apply", file=sys.stderr)
        return 2
    # Predicates run live and write no cache, exactly as goal-selector.sh --probe.
    os.environ["MIND_GOAL_SELECTOR_PROBE"] = "1"
    packet = build_packet(args.explain, args.source, args.multiplier, args.selection)
    if not packet["found"]:
        read = packet["queues_read"]
        parts = [f"{s}: {c['aspirations']} aspirations, {c['goals']} goals"
                 + (" (READ FAILED OR EMPTY)" if not c["goals"] else "")
                 for s, c in read.items()]
        if "agent" not in read:
            parts.append("agent: NOT read (no MIND_AGENT, or --source world)")
        print(f"[recurring-starvation] {args.explain} NOT FOUND in the active queues "
              f"read ({'; '.join(parts)}). This is NOT an all-clear: an archived or "
              f"closed-aspiration goal is not in an active queue.", file=sys.stderr)
        return 2
    if args.output == "json":
        print(json.dumps(packet, indent=2, default=str))
    else:
        print(render_packet(packet))
    return 0


def _report_standing_late(row: dict, persist: bool) -> None:
    """Say that a home's standing subject goal is late, instead of filing about it.

    The line goes to stderr on every run (stdout may be the battery's JSON). With
    --apply it is also kept once per episode (goal + anchor) in STANDING_LATE_LOG,
    because the battery shows a lane's stderr only when the lane fails. That file
    is the record a person reads after a run; no code reads it but this function.
    """
    line = (f"[recurring-starvation] LATE {row['goal_id']}: {row['age_hours']}h = "
            f"{row['ratio']}x its cadence (interval {row['interval_hours']}h, "
            f"{row['anchor_field']} {row['anchor']}). No goal filed: it is this "
            f"home's standing subject goal, the next pick is the remedy.")
    print(line, file=sys.stderr)
    if not persist:
        return
    try:
        # json.dumps writes the key the same way each time, so a text match finds it
        # and a torn or foreign line cannot stop the keeping.
        key = json.dumps({"key": f"{row['goal_id']}@{row['anchor']}"})[1:-1]
        kept = STANDING_LATE_LOG.read_text(encoding="utf-8", errors="replace") if STANDING_LATE_LOG.exists() else ""
        if key in kept:
            return
        STANDING_LATE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(STANDING_LATE_LOG, "a", encoding="utf-8") as f:
            f.write(("\n" if kept and not kept.endswith("\n") else "") + "{" + key + ", " + json.dumps(
                {"at": datetime.now().replace(microsecond=0).isoformat(), "line": line})[1:] + "\n")
    except OSError as e:
        print(f"[recurring-starvation] WARN late line not kept: {e}", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(description="Detect silently-starved recurring goals.")
    ap.add_argument("--multiplier", type=float, default=DEFAULT_MULTIPLIER,
                    help=f"Starved past N declared intervals and past {PACE_MULTIPLIER:g} x "
                         f"basis (default N {DEFAULT_MULTIPLIER:g}); an N of "
                         f"{PACE_MULTIPLIER:g} or less is N x basis.")
    ap.add_argument("--apply", action="store_true",
                    help="File Unblock goals for the worst offenders.")
    ap.add_argument("--max-file", type=int, default=1,
                    help="Max Unblocks to file per run (default 1).")
    ap.add_argument("--output", choices=("human", "json"), default="human")
    ap.add_argument("--explain", metavar="GOAL_ID", default=None,
                    help="Print the one-page triage packet for ONE goal and exit. "
                         "Read-only; cannot be combined with --apply.")
    ap.add_argument("--source", choices=("world", "agent"), default=None,
                    help="With --explain: read only this queue.")
    ap.add_argument("--selection", metavar="FILE", default=None,
                    help="With --explain: a saved goal-selector.sh select JSON "
                         "(select --probe is read-only), for rank and breakdown.")
    args = ap.parse_args()
    if args.explain:
        return _explain_main(args)
    if args.source or args.selection:
        print("[recurring-starvation] --source and --selection need --explain",
              file=sys.stderr)
        return 2

    try:
        starved, stats = scan(args.multiplier, parked_store=_parked_store_path())
    except Exception as e:  # noqa: BLE001
        print(f"[recurring-starvation] WARN sweep failed: {e}", file=sys.stderr)
        return 0

    for row in stats.get("standing_late", ()):
        _report_standing_late(row, persist=args.apply)

    filed = []
    deduped = 0
    failures: list[dict] = []
    if args.apply and starved:
        existing = _existing_origin_signals()
        open_sigs = _open_origin_signals()
        for row in starved:
            if len(filed) >= max(0, args.max_file):
                break
            sig = _origin_signal(row["goal_id"], row["source"],
                                 anchor=row.get("anchor"),
                                 cadence=_cadence_token(row))
            # Also honour the LEGACY unqualified key during the transition, so
            # the first post-fix run does not re-file every Unblock this agent
            # already has.
            #
            # WHY THAT IS SAFE, stated precisely — the obvious reason is WRONG.
            # `existing` is NOT "this agent's queues only": _existing_origin_signals
            # walks _sources(), which ALWAYS yields "world" (the queue every agent
            # shares) plus this agent's private queue. What actually keeps a
            # PARTNER's legacy key out of this set is a ROUTING property one call
            # below — _file_unblock passes `source=row["source"]`, so an
            # agent-source Unblock is filed into the filing agent's OWN private
            # queue and never into world. Agent-scoped legacy keys therefore
            # cannot reach another agent's `existing`. Verified 2026-07-31: of 17
            # starvation-keyed goals in the shared world queue, 0 carry a
            # per-agent g-001-NN id.
            #
            # SO: if agent-source Unblocks are ever routed to world (or this
            # dedup starts reading partner queues), this fallback silently
            # becomes a cross-agent suppressor and reintroduces the exact bug
            #  fixed — a partner's pre-fix legacy key would block us
            # again. Revisit this branch with that change, not after it.
            # THERE ARE THREE KEY GENERATIONS, not two, and missing one
            # re-files against a live open Unblock. (1) bare unqualified,
            # (2) agent-qualified (), (3) anchored ().
            # `unanchored` is generation 2 for an agent-source row and
            # generation 1 for a world-source row — derived from
            # _origin_signal() rather than re-typed, so it cannot drift from
            # the real format (rb-3879). `bare` additionally covers an
            # agent-source row whose holder predates .
            #
            # Measured 2026-08-16 before this line existed: checking only
            # `bare` left  and  — both deduped by OPEN
            # holders ( pending,  in-progress) — reading as
            # WOULD FILE, because their holders carry the agent-qualified
            # form that `bare` does not match.
            unanchored = _origin_signal(row["goal_id"], row["source"])
            legacy = f"unblock:recurring-starved-{row['goal_id']}"
            # TWO SCOPES, TWO STATUS RULES — the asymmetry is the whole fix.
            #
            # `sig` carries the anchor, so it names ONE episode. Matching it at
            # ANY status is correct and is the guard-895 half: a completed or
            # skipped Unblock for THIS episode must still suppress a duplicate.
            #
            # `legacy` carries no anchor, so it names EVERY episode this goal
            # will ever have. Matching it at any status is what made the first
            # filing the last one, forever (guard-3419). It is matched OPEN-only
            # — enough to keep the transition safety it was added for, while a
            # terminal pre-fix holder releases instead of silencing.
            #  NOTE: a dedup hit on an OPEN legacy/agent-qualified
            # key (while this episode's own cadence-qualified key is absent)
            # means a pre-fix holder exists. Closing THAT holder by editing the
            # cadence does not release it — the open-only match needs a terminal
            # status — and closing it by firing moves the anchor, which mints a
            # new episode anyway. Say so, so a reader does not mistake the
            # suppression for "the stall is resolved".
            if (sig not in existing
                    and (unanchored in open_sigs or legacy in open_sigs)):
                print(f"[recurring-starvation] NOTE {row['goal_id']}: an OPEN "
                      f"pre-fix Unblock holder exists and suppresses this run; "
                      f"a cadence-edit close of it will NOT release the "
                      f"suppression (g-115-15745).", file=sys.stderr)
            if sig in existing or unanchored in open_sigs or legacy in open_sigs:
                deduped += 1
                continue
            before = len(failures)
            new_id = _file_unblock(row, errors=failures)
            if new_id:
                filed.append({"goal_id": row["goal_id"], "filed_as": new_id})
            elif len(failures) == before:
                # Structural net, not a second implementation of the reason.
                # `failed` is len(failures), so any future return-None path
                # that forgets to record would be counted as ZERO and vanish
                # from both the JSON and the human summary. Making the caller
                # enforce "None implies a recorded failure" keeps the count
                # honest without every future author having to remember.
                failures.append({"goal_id": row["goal_id"],
                                 "reason": "filing returned no goal id and "
                                           "recorded no reason (unrecorded "
                                           "failure path in _file_unblock)"})
    failed = len(failures)

    if args.output == "json":
        print(json.dumps({"starved": starved, "stats": stats, "filed": filed,
                          "deduped": deduped, "file_failures": failed,
                          "file_failure_details": failures,
                          "multiplier": args.multiplier}, indent=2))
        return 0

    # A non-zero unreadable count qualifies EVERY headline below — including a
    # zero-starved one, which would otherwise read as an all-clear the sweep
    # cannot vouch for.
    # Every could-not-measure condition qualifies EVERY headline below,
    # including a zero-starved one — which would otherwise read as an all-clear
    # the sweep cannot vouch for (guard-1091: a failed measurement is not a
    # zero).  extended this from the single unreadable-timestamp case
    # to the three source-level ones, which had NO signal at all.
    warnings = []
    if stats["unreadable_anchor"]:
        warnings.append(f"{stats['unreadable_anchor']} goal(s) EXCLUDED on an "
                        f"unreadable timestamp")
    if stats.get("sources_unreadable"):
        warnings.append(f"{stats['sources_unreadable']} basis sample source(s) "
                        f"UNREADABLE")
    if stats.get("sources_backend_fallback"):
        warnings.append(f"{stats['sources_backend_fallback']} source(s) fell back "
                        f"to a LOCAL read after a backend error "
                        f"({stats.get('backend_fallback_reason', '?')}) — those are "
                        f"the under-sampled reads this sweep exists to avoid")
    if stats.get("sources_enumerate_failed"):
        warnings.append("the agent-dir enumeration FAILED, so basis samples are "
                        "from no source at all")
    caveat = (f" [WARNING: {'; '.join(warnings)} — this result is INCOMPLETE]"
              if warnings else "")

    if not starved:
        # examined==0 is NOT an all-clear: it means the sweep evaluated nothing,
        # which a total read failure produces while returning cleanly (defect 2).
        # Reported as UNKNOWN so a vacuous zero can never read as "no drift".
        if stats["examined"] == 0:
            print(f"[recurring-starvation] UNKNOWN — 0 goals examined, so this "
                  f"is NOT an all-clear: nothing was measured "
                  f"(sources_seen={stats.get('sources_seen', 0)} "
                  f"sources_unreadable={stats.get('sources_unreadable', 0)})"
                  f"{caveat}")
            return 0
        print(f"[recurring-starvation] no starved recurring goals "
              f"({stats['examined']} examined, {stats['shelved']} shelved, "
              f"{stats.get('box_local_parked', 0)} box-local-parked, "
              f"{stats.get('recently_parked', 0)} recently-parked, "
              f"{stats.get('asleep', 0)} asleep, "
              f"{stats['basis_suppressed']} basis-suppressed, "
              f"basis_sources={stats.get('sources_seen', 0)}){caveat}")
        return 0

    print(f"[recurring-starvation] {len(starved)} starved of {stats['examined']} "
          f"examined (shelved={stats['shelved']} "
          f"cadence_parked={stats.get('cadence_parked', 0)} "
          f"box_local_parked={stats.get('box_local_parked', 0)} "
          f"recently_parked={stats.get('recently_parked', 0)} "
          f"asleep={stats.get('asleep', 0)} "
          f"deferred_parked={stats.get('deferred_parked', 0)} "
          f"gates_unevaluatable={stats.get('gates_unevaluatable', 0)} "
          f"basis_suppressed={stats['basis_suppressed']} N={args.multiplier} "
          f"basis_sources={stats.get('sources_seen', 0)}){caveat}")
    for row in starved[:10]:
        # basis_reason=="interval" means TWO different things and this line used
        # to render them identically — the same conflation  fixed for
        # the NOTIFICATION path (basis_note, ~L750) and missed here, on the line
        # an operator actually reads. Measured cost (, 2026-09-06): a
        # reviewer saw "basis 18.0h (interval)" beside basis_sources=5 and 128
        # streak-break rows for  and filed a HIGH Unblock for a defect
        # that does not exist — the p50 was 13.61h, BELOW the 18.0h declared
        # cadence, so keeping the interval is correct and is pinned by
        # test_streak_break_canary_basis L107-110. Same default-to-old-rendering
        # posture as basis_note: rows are hand-built by tests, and a missing
        # field must degrade to the old text, never to a wrong claim.
        if row.get("basis_measured", True):
            basis_tag = ("; demonstrated p50 <= declared"
                         if row.get("basis_reason") == "interval" else "")
        else:
            basis_tag = "; UNMEASURED"
        print(f"    {row['goal_id']:<14} {row['age_hours']:>7}h = {row['ratio']:>6}x "
              f"basis {row['basis_hours']}h ({row['basis_reason']}{basis_tag}) "
              f"[declared {row['interval_hours']}h -> {row['declared_ratio']}x] "
              f"{row['title'][:44]}")
    if len(starved) > 10:
        print(f"    ... and {len(starved) - 10} more")
    for f in filed:
        print(f"    FILED {f['filed_as']} for {f['goal_id']}")
    # Refusals print whenever there ARE refusals — NOT only when the run filed
    # nothing. The old `if args.apply and not filed:` gate hid every refusal
    # that shared a run with a success, and with the default --max-file 1 that
    # is reachable on the very first two rows: row 1 refused, row 2 filed, loop
    # breaks. Measured 2026-07-30 before the fix — stdout read
    # "2 starved ... FILED  for g-999-BB" with NO mention that the
    # worse-starved row had been refused, which reads as a clean partial run
    # rather than a swallowed detection. A detector whose refusals are
    # invisible is indistinguishable from one that found nothing (guard-1802).
    if failed:
        # The trailing clause only makes sense when there ARE FILED lines to
        # mis-read; on an all-refused run it would point at nothing.
        qualifier = (" — do not read the FILED lines above as the full result"
                     if filed else "")
        print(f"    {failed} attempt(s) REFUSED (detected and NOT filed"
              f"{qualifier}):")
        for e in failures:
            # NO display cap here. `reason` already came through
            # _summarize_refusal, which bounds every return path at 1000 chars,
            # so a second cut is redundant — and it re-created the exact defect
            # that function exists to fix. The summarizer puts the FAILING check
            # first and its `matches` (with the load-bearing per-agent `source`)
            # LAST, so a 200-char cut landed on the ` -- ` and dropped every
            # match, in the one block an operator actually reads. The WARN line
            # at the filing site was fixed and this summary block was not, which
            # is why the run looked repaired: the two render paths disagreed.
            # Keep the bound in ONE place (the summarizer), not two.
            print(f"      REFUSED {e['goal_id']}: {e['reason']}")
    if args.apply and not filed:
        # Name the ACTUAL reason. An earlier version printed the dedup reason
        # unconditionally, which asserted a false cause on a run where every
        # attempt had in fact been refused by a gate (verify-before-assuming:
        # a diagnostic must not claim a cause it did not establish).
        if failed:
            print(f"    (nothing filed — all {failed} attempt(s) REFUSED, "
                  f"reasons above)")
        elif deduped:
            # Say what was ACTUALLY checked. This read "already have an OPEN
            # origin_signal" while the match was any-status, so a run silenced
            # by a COMPLETED or SKIPPED holder printed the one property the
            # code did not test and read as correctly-deduped ().
            print(f"    (nothing filed — {deduped} already have a matching "
                  f"origin_signal for this starvation episode, or an OPEN "
                  f"pre-anchor one)")
        else:
            print("    (nothing filed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
