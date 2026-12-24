#!/usr/bin/env python3
"""Advance lastAchievedAt on recurring goals whose preconditions fail.

Part 1 of the cargo-cult calibration fix (2026-04-21). Fixes the
"shape-recurring trap": a recurring goal with a structured precondition that
consistently fails (e.g., "at least one unreflected hypothesis exists") never
reaches aspirations-execute, so `lastAchievedAt` never advances. The goal-
selector's urgency formula then inflates `overdue_ratio = (elapsed - interval)
/ interval` unboundedly. When the precondition finally unlocks, the goal
fires with massive urgency on trivially-met evidence, closes routine, and
feeds cargo-cult.

Fix: every iteration, sweep every recurring goal past its time gate.
Evaluate its structured preconditions. If any fail, advance `lastAchievedAt`
to now so overdue_ratio resets. The goal still waits the full interval
before re-evaluation; if the precondition is met by then, it fires normally.

This script is unconditional — no feature flag. It's a data-layer cleanup
that pairs with the cargo_cult auto-extend feature (both land 2026-04-21).

Does NOT increment consecutive_routine: the goal was never actually closed,
only shelved by the precondition filter.

Box-local gates (g-115-11190): the world queue is SHARED, so a sweep running
on a box that can never satisfy a gate (a hostname test, a local daemon, a
local file tree) used to shelve the goal anyway and restart the clock for the
one box that can run it. A predicate that declares `box_local: true` says its
verdict depends on WHICH box (or which agent, for a command that reads
MIND_AGENT) evaluates it; when one fails here the goal is left untouched.
Predicates without the marker keep the shelve behavior.

Time gates (g-115-7126): an `after_time` gate that has not opened yet is a KNOWN
unlock time, not a world condition that might stay false. Shelving on it pushes the
clock to now, so the goal then waits a full interval from the shelve; on a long
interval that lands far past the unlock (measured: a 1080 h roll goal shelved on
2026-11-21 by a gate opening 2026-11-28 would not have been due again until
2027-01-05, after its own 2026-12-14 deadline). Neither reason to shelve applies:
the goal was not neglected (so no urgency runaway to reset), and an `after_time`
check is a clock comparison (so there is no costly re-evaluation to space out).
A goal held only by a closed time gate is left untouched and counted `waiting`;
its other gates are evaluated once the time gate opens. An `after_time` gate the
evaluator cannot read (bad anchor) is not a known unlock and keeps the shelve.

Launch failures (fresh-eyes review, 2026-12-06): a gate whose command could not
launch (rc 126/127: a missing script or interpreter) measured nothing. A shelve
would stamp a fresh lastAchievedAt every interval, so a goal that never runs
would read as kept. Such a goal is left untouched and counted `unmeasured`, so
it stays overdue where the starvation checks can see it until the gate is fixed.
A gate that ran and failed still shelves.

Wake gates (g-378-17277, 2026-12-12): a Body releases a RECURRING goal not-due
with a stored command_succeeds wait — a probe for an answer or an event, often
carrying a --safety-after net inside its command. The shelve used to defeat the
worker's wake: shelving on the wait's first failure stamps lastAchievedAt = now,
so the goal reads not-due for a full interval even when the wait passes minutes
later (measured twice on g-370-09: shelved 2026-11-29 and 2026-12-11 with
last_shelve_reason precondition:command_succeeds while the wait had passed). A
command gate that declares `wake: true` says its failure means "still waiting",
not "stale": the record is left untouched and the goal counted `waiting`, the
same treatment a closed after_time gate gets. A `wake_after` field (an ISO time)
is the safety net: once it has passed, the wake is no longer pending and the
shelve re-arms, so a wake that never gets its answer still resets the clock
eventually. Unmarked command gates keep the shelve behavior — the sweep's
contract is unchanged.

Usage:
    py core/scripts/recurring-precondition-sweep.py [--dry-run]
    py core/scripts/recurring-precondition-sweep.py --shelve <goal-id> --source <world|agent>
      (one goal whose STRING precondition the selector judged unmet: same time
      gate, same shelve trace; prints one JSON line)

Exits 0 always (fail-open). Warnings to stderr.
Invoked from aspirations-precheck Phase 0 before goal selection.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
import _paths  # noqa: E402
from predicate import evaluate_all, normalize_check  # noqa: E402

# Sentinel `id` stamped onto the fire_when predicate so the failing gate can be
# resolved by IDENTITY rather than by predicate TYPE ().
#
# The prior test — `failed[0].type == fire_when.get("type")` — mislabels a
# failing PRECONDITION as `fire_when` whenever the two happen to share a
# predicate type (two `file_check`s, say). That was cosmetic while it only fed
# one stdout line, but  promoted it into the DURABLE
# `last_shelve_reason` field that guard-2197 sends readers to.
#
# Index-by-position is NOT a safe alternative here: `evaluate_all(...,
# include_skippable=False)` `continue`s past any predicate carrying
# `selector_skip`, so `results[i]` does not correspond to `pcs[i]`. Identity is
# the only resolution that survives that. All 8 predicate handlers populate
# `PredicateResult.predicate_id` from `p.get("id")` (verified), including the
# unknown-type and evaluator-error paths in `predicate.evaluate`, so the
# sentinel propagates on every branch.
FIRE_WHEN_PID = "__fire_when__"


def _pending_wake(failed, pcs) -> bool:
    """True iff a failing command gate is a PENDING WAKE ().

    A command gate carrying `wake: true` is the goal's release mechanism (its
    probe for an answer or an event, often with a --safety-after net inside the
    command): a failure means "still waiting", not "stale", and must not reset
    the clock (module docstring, Wake gates). Resolved by IDENTITY against the
    failed result, never by list position — evaluate_all may `continue` past
    predicates carrying `selector_skip` (the FIRE_WHEN_PID comment above).

    A `wake_after` field (ISO time) is the safety net: once it has passed the
    wake is no longer pending and the shelve re-arms. A time it cannot parse is
    not a known net: it fails closed (the shelve keeps its behavior). Strict
    `is True`, not truthiness, so a stray "true" string cannot switch the
    exemption on (the box_local precedent above).
    """
    r = failed[0]
    if getattr(r, "type", None) != "command_succeeds":
        return False
    # Resolved against the goal's pcs list (the fire_when copy carries the
    # FIRE_WHEN_PID sentinel id, which is exactly r.predicate_id).
    # The id must single out one gate of the failed result's type: with no ids, None
    # matched the first id-less gate, which may be a passing wake gate, so a goal whose
    # failing gate was a plain one was counted waiting and never shelved (research
    # desk, 2026-12-13). An id that names no gate or several is not resolved: fail
    # closed, shelve as before.
    # r.type is the canonical type, a stored gate may use an alias (`command_check` is the
    # commonest spelling, predicate.TYPE_ALIASES), so its type is normalized before comparing.
    same = [p for p in pcs
            if p.get("id") == r.predicate_id and normalize_check(p).get("type") == r.type]
    if len(same) != 1:
        return False
    wake_pc = same[0]
    if wake_pc.get("wake") is not True:
        return False
    wake_after = wake_pc.get("wake_after")
    if wake_after is None:
        return True
    try:
        # Python 3.10 cannot read a trailing Z, only +00:00.
        net_dt = datetime.fromisoformat(str(wake_after).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return False  # unreadable net: fail closed, shelve as before
    # A net written with a zone is an aware time; a naive now() beside it raises TypeError,
    # which aborted the whole sweep. Compare like with like.
    now = datetime.now(net_dt.tzinfo) if net_dt.tzinfo is not None else datetime.now()
    return now < net_dt  # net still ahead: keep waiting


def _hours_since(iso_ts: str | None) -> float | None:
    if not iso_ts:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_ts))
    except (ValueError, TypeError):
        return None
    delta = datetime.now() - dt
    return delta.total_seconds() / 3600.0


def _source_paths():
    """Yield (source_name, path) for world and (if agent bound) agent queues."""
    yield "world", _paths.WORLD_DIR / "aspirations.jsonl"
    agent = os.environ.get("MIND_AGENT", "").strip()
    if agent:
        yield "agent", _paths.agent_dir(agent) / "aspirations.jsonl"


def _iter_recurring_past_gate(src_path: Path):
    """Yield goals that are recurring AND past their time gate."""
    if not src_path.exists():
        return
    with src_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                asp = json.loads(line)
            except json.JSONDecodeError:
                continue
            for g in asp.get("goals", []):
                if not g.get("recurring"):
                    continue
                if g.get("status") in ("completed", "skipped", "expired", "in-progress"):
                    continue
                interval = g.get("interval_hours")
                if interval is None or interval <= 0:
                    continue
                la = g.get("lastAchievedAt")
                # No lastAchievedAt yet → treat as overdue (pending first fire).
                # Time gate passes; let precondition evaluation decide.
                if la is not None:
                    elapsed = _hours_since(la)
                    if elapsed is None or elapsed < float(interval):
                        continue
                yield g


def _update_goal_field(goal_id: str, source: str, field: str, value: str, dry_run: bool) -> bool:
    """Write one field on a goal record via aspirations.py update-goal.

    Generalized from `_advance_last_achieved_at` (g-005-28, 2026-07-31) because
    a shelve now writes THREE fields, not one — see the shelve-trace comment at
    the call site for why. The env plumbing below (guard-879) is the reason this
    is parameterized rather than duplicated per field.
    """
    if dry_run:
        return True
    cmd = [
        sys.executable, str(HERE / "aspirations.py"),
        "--source", source, "update-goal",
        goal_id, field, value,
    ]
    # guard-879: aspirations.py's own-cloud write-lock resolves its governed
    # root map from MIND_WORLD/MIND_META (or the *_PATH fallbacks) in the
    # SUBPROCESS env ONLY (OwnCloudBackend._resolve_root_map). This script runs
    # as a direct `py` call (aspirations-precheck Phase 0.5c) with NO _paths.sh
    # preamble, so on env-only own-cloud hosts the inherited env lacks those
    # vars and the update-goal WRITE aborts BEFORE the lock ("cannot map a
    # governed path to a root"; ) — advanced=0 skipped_on_error=1,
    # silently, every iteration a goal actually needs advancing. The READ side
    # above already resolved WORLD_DIR/META_DIR via _paths.py's
    # .mind-data/local-paths.conf fallback, so propagate them under the names
    # from_env reads. Let an already-set MIND_* win (guard-879 / guard-652);
    # skip a None-able root (guard-551). Local backend ignores all four.
    env = os.environ.copy()
    # Fill each alias on FALSY (unset OR empty-string), not merely-missing:
    # _resolve_root_map's `or` treats "" as unset (owncloud_backend.py), and guard-879's
    # idiom is ${MIND_WORLD:-$WORLD_DIR} — so an ambient MIND_WORLD="" must still be
    # filled (setdefault would leave it empty and the child would still abort). An
    # already-set TRUTHY value wins (guard-879/652); a None-able root is skipped
    # (guard-551).
    for key, root in (
        ("MIND_WORLD", _paths.WORLD_DIR), ("WORLD_PATH", _paths.WORLD_DIR),
        ("MIND_META", _paths.META_DIR), ("META_PATH", _paths.META_DIR),
    ):
        if root is not None and not env.get(key):
            # as_posix(), not str(): the value crosses into env consumed by
            # Path() in the child AND by ${MIND_WORLD:-...} shell idioms —
            # forward slashes are the conf/env convention on every platform
            # (local-paths.conf, _transplant_pack.py). On POSIX identical to
            # str(); on Windows avoids backslash-escape hazards in shell.
            env[key] = root.as_posix()
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env)
    if r.returncode != 0:
        sys.stderr.write(
            f"recurring-precondition-sweep: update-goal failed for {goal_id}: {r.stderr}"
        )
        return False
    return True


def _write_shelve(goal_id: str, source: str, reason: str, now_iso: str, dry_run: bool) -> bool:
    """Write the shelve trace, then advance lastAchievedAt (the order: SHELVE TRACE
    comment in main). A trace-write failure stays soft; returns whether the advance
    landed."""
    for _f, _v in (("last_shelved_at", now_iso), ("last_shelve_reason", reason)):
        if not _update_goal_field(goal_id, source, _f, _v, dry_run):
            sys.stderr.write(
                f"recurring-precondition-sweep: shelve-trace {_f} "
                f"failed for {goal_id} (advance still attempted)\n"
            )
    return _update_goal_field(goal_id, source, "lastAchievedAt", now_iso, dry_run)


def _shelve_one(goal_id: str, source: str, reason: str, dry_run: bool) -> dict:
    """Shelve ONE recurring goal whose string precondition the selector judged
    unmet (aspirations-select, STRING-PC-FAIL). The judgment stays the model's;
    the time gate and the writes are this script's, so the record carries the same
    shelve trace as a structured-gate shelve. Gate: lastAchievedAt set AND elapsed
    >= interval_hours (else remind_days * 24, else 24). Never touches achievedCount
    or consecutive_routine."""
    out = {"goal_id": goal_id, "source": source, "shelved": False}
    path = dict(_source_paths()).get(source)
    goal = None
    if path is not None and path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                asp = json.loads(line)
            except json.JSONDecodeError:
                continue
            for g in asp.get("goals", []) if isinstance(asp, dict) else []:
                if isinstance(g, dict) and g.get("id") == goal_id:
                    goal = g
    if goal is None:
        out["skipped"] = "goal not found"
        return out
    if not goal.get("recurring"):
        out["skipped"] = "not recurring"
        return out
    if goal.get("status") in ("completed", "skipped", "expired", "in-progress"):
        out["skipped"] = f"status {goal.get('status')}"
        return out
    elapsed = _hours_since(goal.get("lastAchievedAt"))
    if elapsed is None:
        out["skipped"] = "never ran (no readable lastAchievedAt)"
        return out
    interval = goal.get("interval_hours") or (goal.get("remind_days") or 0) * 24 or 24
    out["elapsed_hours"] = round(elapsed, 1)
    out["interval_hours"] = interval
    if elapsed < float(interval):
        out["skipped"] = "time gate not elapsed"
        return out
    now_iso = datetime.now().replace(microsecond=0).isoformat()
    if _write_shelve(goal_id, source, reason, now_iso, dry_run):
        out["shelved"] = True
        out["lastAchievedAt"] = now_iso
    else:
        out["skipped"] = "write failed"
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="Report what would be advanced; do not write.")
    ap.add_argument("--shelve", metavar="GOAL_ID",
                    help="Shelve one goal whose string precondition failed; prints JSON.")
    ap.add_argument("--source", choices=("world", "agent"), default="world",
                    help="Queue holding the --shelve goal (default world).")
    ap.add_argument("--reason", default="precondition:string",
                    help="last_shelve_reason for --shelve (default precondition:string).")
    args = ap.parse_args()
    if args.shelve:
        print(json.dumps(_shelve_one(args.shelve, args.source, args.reason, args.dry_run)))
        return 0

    advanced = 0
    skipped = 0
    ineligible = 0
    waiting = 0
    unmeasured = 0
    now_iso = datetime.now().replace(microsecond=0).isoformat()

    for source, path in _source_paths():
        for g in _iter_recurring_past_gate(path):
            # Gather structured gates: verification.preconditions + fire_when
            # (Magic Wand #4, alpha session-60). fire_when is a single
            # structured precondition specific to recurring goals — sugar
            # for "fire only when this upstream signal is present." Same
            # evaluator (predicate.evaluate_all) so any predicate type works.
            pcs = [p for p in (g.get("verification", {}).get("preconditions") or [])
                   if isinstance(p, dict) and "type" in p]
            fire_when = g.get("fire_when")
            if isinstance(fire_when, dict) and "type" in fire_when:
                # Shallow COPY + sentinel id. The copy matters: `pcs` holds
                # references into the live goal record, and stamping an `id`
                # onto the original would mutate the goal's own fire_when.
                fw = dict(fire_when)
                fw["id"] = FIRE_WHEN_PID
                pcs.append(fw)
            if not pcs:
                continue  # no gates; nothing to short-circuit on
            # BOX-LOCAL GATES FIRST (). A failing `box_local`
            # predicate means THIS box cannot run the goal; the shelve below
            # writes the SHARED record, so it would restart the clock for the
            # box that can (measured: a hostname-gated goal shelved every
            # interval by boxes that were never eligible, hiding that no
            # eligible box was running it). These are evaluated before every
            # other gate, whatever their list position: under fail_fast a state
            # gate listed first would otherwise fail first and be shelved from
            # the wrong box. The selector needs no matching change — it
            # evaluates the same gates and already keeps the goal out of this
            # box's candidates. Strict `is True`, not truthiness: a stray
            # "false" string must not switch the safety shelve off.
            box_pcs = [p for p in pcs if p.get("box_local") is True]
            if box_pcs:
                pcs = [p for p in pcs if p.get("box_local") is not True]
                box_failed = [r for r in evaluate_all(box_pcs, mode="fail_fast",
                                                      include_skippable=False)
                              if not r.passed]
                if box_failed:
                    ineligible += 1
                    print(
                        f"[precondition-sweep] {('DRY-RUN ' if args.dry_run else '')}"
                        f"ineligible {g.get('id', '<unknown>')} ({source}): box-local "
                        f"precondition {box_failed[0].predicate_id or box_failed[0].type} "
                        f"fails on this box; shelve skipped, shared clock untouched"
                    )
                    continue
                if not pcs:
                    continue  # only box-local gates, all pass here; goal fires normally
            # TIME GATES NEXT (; why: the module docstring). A closed
            # after_time gate leaves the record untouched, whatever the other gates
            # say: a shelve would push the next due time a full interval past now,
            # and the gate already names when the goal can run. Evaluated apart from
            # the rest because fail_fast stops at the first failure, so a command
            # gate listed first would otherwise fail first and shelve the goal.
            # `evaluable is not False` keeps an unreadable anchor on the shelve path.
            time_pcs = [p for p in pcs if p.get("type") == "after_time"]
            if time_pcs:
                closed = [r for r in evaluate_all(time_pcs, mode="fail_fast",
                                                  include_skippable=False)
                          if not r.passed and r.evaluable is not False]
                if closed:
                    waiting += 1
                    print(
                        f"[precondition-sweep] {('DRY-RUN ' if args.dry_run else '')}"
                        f"waiting {g.get('id', '<unknown>')} ({source}): time gate "
                        f"{closed[0].predicate_id or closed[0].type} not open "
                        f"({closed[0].reason}); not shelved, clock untouched"
                    )
                    continue
            results = evaluate_all(pcs, mode="fail_fast", include_skippable=False)
            failed = [r for r in results if not r.passed]
            if not failed:
                continue  # all gates pass; let the goal fire normally
            goal_id = g.get("id", "<unknown>")
            if getattr(failed[0], "launch_failed", False):
                unmeasured += 1  # nothing was measured: no shelve (module docstring, Launch failures)
                print(
                    f"[precondition-sweep] {('DRY-RUN ' if args.dry_run else '')}"
                    f"unmeasured {goal_id} ({source}): precondition "
                    f"{failed[0].predicate_id or failed[0].type} could not launch "
                    f"({failed[0].reason}); not shelved, clock untouched"
                )
                continue
            # PENDING WAKE GATES (; why: the module docstring, Wake
            # gates). A failing command gate carrying `wake: true` is the goal's
            # release mechanism: its failure means the wait is still pending, not
            # that the goal went stale. Shelving it would stamp lastAchievedAt =
            # now and make the goal read not-due for a full interval even when
            # the wait passes minutes later — the shelve DEFEATS the worker's
            # wake (measured twice on ). Same treatment as a closed
            # after_time gate: record untouched, counted `waiting`. A `wake_after`
            # safety net re-arms the shelve once the net time has passed.
            if _pending_wake(failed, pcs):
                waiting += 1
                print(
                    f"[precondition-sweep] {('DRY-RUN ' if args.dry_run else '')}"
                    f"waiting {goal_id} ({source}): wake gate "
                    f"{failed[0].predicate_id or failed[0].type} pending "
                    f"({failed[0].reason}); not shelved, clock untouched"
                )
                continue
            # Distinguish gate type in the log AND in the durable shelve trace
            # below. Resolved by IDENTITY — the FIRE_WHEN_PID sentinel stamped
            # onto the fire_when copy above — NOT by predicate type. The prior
            # `failed[0].type == fire_when.get("type")` test mislabels a failing
            # PRECONDITION as `fire_when` whenever the two merely SHARE a type
            # (two `file_check`s, say), and  promoted that label from a
            # transient stdout line into the durable `last_shelve_reason` field.
            # PredicateResult exposes `.predicate_id` and `.type` — not `.ptype`;
            # see core/scripts/predicate.py. (`.ptype` bug caught by
            # test_recurring_precondition_sweep_fire_when.py.)
            gate_kind = "fire_when" if failed[0].predicate_id == FIRE_WHEN_PID else "precondition"

            # ── SHELVE TRACE (, 2026-07-31) ────────────────────────────
            # Advancing lastAchievedAt is NOT an achievement — this sweep never
            # touches achievedCount. But the goal record afterwards is
            # INDISTINGUISHABLE from one that genuinely closed: lastAchievedAt is
            # fresh and `last_outcome_origin` still reads whatever the last REAL
            # close wrote (recurring-close.sh is its only writer), so a stale
            # "genuine" sits beside a fresh timestamp and reads as a recent genuine
            # close. Discriminating without these fields needs TWO readings of
            # achievedCount across time; a single read cannot do it. Measured on
            # : lastAchievedAt advanced ~40h (>=5 intervals) while
            # achievedCount sat at 91, and a goal addendum written off that record
            # inferred "roughly 11 genuine deep closes with zero evidence" from what
            # was actually zero closes. Same class as rb-245 / the frozen-numerator
            # trap — a field that MOVES read as proof of an event a different field
            # says did not happen.
            # Single-read discriminator this enables:
            #     lastAchievedAt == last_shelved_at  =>  shelved, not achieved
            #
            # WRITE ORDER IS LOAD-BEARING (). The trace is written FIRST
            # and lastAchievedAt LAST. These are three separate subprocess writes
            # with no transaction around them, so a crash — or a daemon failure on
            # write 2 of 3 — can land any PREFIX of them:
            #   trace-LAST (the original order): lastAchievedAt lands fresh while
            #     last_shelved_at still holds a PRIOR value, so the discriminator
            #     reads NOT-EQUAL => "genuine close". That is the exact false
            #     reading this trace exists to prevent, manufactured by the trace's
            #     own write order. Fail-DANGEROUS.
            #   trace-FIRST (this order): last_shelved_at lands fresh while
            #     lastAchievedAt still holds its OLD value, so the discriminator
            #     reads NOT-EQUAL => "not shelved this cycle" — which is TRUE, the
            #     advance never landed. Fail-SAFE.
            # Trace-write failure stays SOFT (logged, never counted as skipped):
            # resetting overdue_ratio is this sweep's actual contract, and a goal
            # left un-advanced because its trace could not be written would
            # re-inflate urgency every cycle — the very trap this script exists for.
            if _write_shelve(goal_id, source, f"{gate_kind}:{failed[0].type}",
                             now_iso, args.dry_run):
                advanced += 1
                print(
                    f"[precondition-sweep] {('DRY-RUN ' if args.dry_run else '')}"
                    f"advanced {goal_id} ({source}): lastAchievedAt -> {now_iso} "
                    f"(failing {gate_kind}: {failed[0].type}) [shelved, not achieved]"
                )
            else:
                skipped += 1

    if advanced == 0 and skipped == 0 and ineligible == 0 and waiting == 0 and unmeasured == 0:
        print("[precondition-sweep] no recurring goals with failing preconditions past their time gate")
    else:
        extra = f" ineligible={ineligible}" if ineligible else ""
        extra += f" waiting={waiting}" if waiting else ""
        extra += f" unmeasured={unmeasured}" if unmeasured else ""
        print(f"[precondition-sweep] advanced={advanced} skipped_on_error={skipped}{extra}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
