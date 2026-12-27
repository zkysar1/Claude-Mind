"""iteration-open — the bash-driven loop ENTRY, twin of iteration-close ().

WHY THIS EXISTS. The framework already solved this shape for the BACK half of an
iteration: `iteration-close.sh --phase verify|state-update|learning-gate|
productivity-check` is bash-driven with a small LLM contribution, and
Skill(aspirations-verify/state-update/learning-gate) were invoked 0 times in 25h
without harm. The FRONT half is the outlier -- 41 lanes still driven by a
174 KB SKILL.md, invoked in 12 of 52 iterations over 25h. Measured on a fleet box's
reducer transcript (session ed59f154, 6 days, 203 autocompacts): what survives
compaction is what a SCRIPT enumerates (orchestrator-entry-battery 95%,
precheck-sentinel-battery 80%), what dies is what the LLM must remember to READ
(loop digest 28%, Skill(aspirations-select) 12%). So the fix is not more prose
telling the LLM to run the lanes; it is one command that runs them and prints
what needs judgment.

COMPOSE, NEVER RE-IMPLEMENT -- there is exactly ONE lane registry per lane set.
This script runs NO lane directly. It dispatches the existing batteries, each of
which owns its own lanes:

    orchestrator-entry-battery.sh   entry checks (READ-ONLY by contract)
    precheck-sentinel-battery.sh    the 4 always-run lanes with no standalone script
    precheck-always-run-battery.sh  the 5 always-run lanes that do have one

Folding those registries in here would create a second definition of the same
lane set, which drifts the first time one side is edited and nothing fails when
it does (guard-2676, the no-transcription contract). The surface boundary was
worked out on the coordination board before this file existed
(msg-20260817-162235-alpha-5364 / ...-164703-alpha-5373).

THE TIER TABLE IS THE LANE SSOT, AND IT IS PARSED, NOT COPIED. `--dry-run` reads
the `| Phase | Sweep name | Tier | Invocation |` table out of
aspirations-precheck/SKILL.md and prints every row it finds. A lane added to that
table therefore shows up here immediately, and a lane this script does not yet
dispatch is printed as `not-yet-wired` rather than silently omitted -- that is the
loud diff the goal's check asks for. Copying the 41 rows into a Python tuple would
have made the diff silent, which is the failure this check exists to catch.

A ZERO-ROW PARSE IS AN ERROR, NEVER AN EMPTY TABLE (guard-1641/2421). If the
SKILL.md moves or its table is reformatted, `parse_tier_table` raises and the
report carries the reason. A registry that silently reads as empty would render
as "0 lanes, all clean" -- the exact unreachable-vs-empty collapse guard-4093
names, and the reason `status` and `completeness` stay orthogonal here as they do
in the always-run battery.

STAGE 1 IS THE ALWAYS-RUN 9, DELIBERATELY. The goal prescribes a strangler, not a
rewrite: ship the always-run tier first, confirm precheck-gap-check reads 0 across
3 compactions, then bring the 7 medium and 25 deferrable lanes under the meter.
So `coverage` in the report names wired vs unwired counts explicitly. Reporting
only what ran is guard-1760's blind spot; this script reports what it declined to
look at too.

STEP 3 (g-115-8001) IS THE `deferrable-battery` STAGE, the same move one tier
further. precheck-deferrable-battery.sh owns the deferrable lane registry and runs it
INSIDE this script's meter window (the stage sits before the `end --keep-state`
below, which is the "move the meter boundary to enclose them" half of that goal --
the old precheck-SKILL.md load flipped the zone to tight between this script's close
and the first deferrable `meter check`, so the tier dropped wholesale 10 times in 14
on one box). It bounds itself with its own wall-clock budget, so a slow box reports
a PARTIAL stage rather than a killed one (g-115-7844), and it is reducer-side only:
a worker Body gets a SKIPPED row, never a clean one.

WHY THE METER STAMPS MATTER MORE THAN THEY LOOK. `precheck-gap-check` reads
exactly the meter's `start` and `end` stamps. Measured on the reducer: `start`
fired ~105% of closes and `end` 82% -- start-without-end is the abbreviated-
precheck signature. A battery that runs the lanes but skips the stamps leaves the
banner firing forever; one that writes them clears it by construction.

THE `end` HERE IS `--keep-state`, AND THE FLAG IS THE WHOLE POINT (g-115-9009).
Writing the stamp and CLOSING the metering window are two different acts, and
this script must do only the first. The meter `start` above opens the window;
the 23 deferrable `meter check` calls that consult it live in
aspirations-precheck-digest*.md and execute in the LLM's own turns, AFTER this
function has returned. A bare `end` unlinks the state file, so before this flag
existed every one of those checks hit the no-state-file fail-open and returned
`run` regardless of zone -- the meter's only remaining drop path, inert.
guard-2832 measured the signature independently: 92 precheck-end records, zone
`fresh` on all 92, sweeps_ran averaging 3.3 against ~27 metered-tier sweeps.
Deleting this call instead would fix the window and REGRESS the stamp back to
82%; `--keep-state` keeps both. The real unlink is the precheck SKILL.md's own
closing `end` (bare, no flag).

STEP 4 (g-374-504) IS THE `precheck_skill` VERDICT. Every table lane runs here, so
the only reason left to load Skill(aspirations-precheck) -- ~34k tokens a load, on
a served resident whose window compacts every few minutes -- is the residue the
table does not hold. A clean, complete entry whose skill last reached its Phase 0.5
within _PRECHECK_SKILL_MAX_AGE_MIN says `skip`; anything else, and every doubt,
says `required` (what the digest did unconditionally before). The stamp is the
skill's OWN output (the `skill_stamp_at` field of the consolidation_health slot,
which only the skill's `--write` sets; the `consolidation-health` stage refreshes
the snapshot beside it and never the stamp), never a step anyone has to remember.
Reducer-side only: a worker Body runs no precheck.
Configuration can also decline the load: ITERATION_OPEN_PRECHECK_SKILL=skip says
`skip` whatever the entry found and names the doubts it overrode. It is a policy and
never an identity, so every tree reads it alike (rb-11257); unset, it changes nothing.

STEP 5 (g-115-12270) IS THE UNCHANGED-SINCE LEDGER. Standing findings re-fire with the
same content, and each entry re-derived the same no-op by re-running the lane. A battery
may attach `fp` (a content fingerprint of everything the lane reported) to a finding; the
reducer records `--dispose '<stage>/<name>=<reason>'` against the fingerprint it read, and
the next entry prints a finding that still matches as one `UNCHANGED` row carrying that
reason. It prints in full again when the content moves, when the record passes
ITERATION_OPEN_LEDGER_MAX_AGE_H (24 h), when it has been printed collapsed for
ITERATION_OPEN_LEDGER_MAX_RUNS (3) entries running (guard-6142), or when the battery
supplied no `fp`. The
fingerprint, the file and the classification live in finding_ledger.py (the file is
`<agent>/session/iteration-open-ledger.json`, REDUCER-SIDE ONLY like the meter); this
script only wires them, and a fault there prints every finding in full, as before.
`--dispose` is a ledger write, not a report: the wrapper does not save its output as the
entry report. Why each choice: core/config/rationale/iteration-open-ledger.md.

STEP 6 (g-115-7285) IS THE HOLDING CLASS. A lane whose finding is a mechanism working as
designed (a digest not yet due, every candidate in its escalation backoff, every dependency
under a declared owner-decided park) says so: its battery attaches `holding: <reason>` to the
finding when the lane's own payload shows it. This script prints that finding under a HOLDING
heading, keeps it out of the ledger, counts it out of "N finding(s) need disposition" and out of
the PRECHECK-SKILL verdict's findings to dispose, and names the holding count on the verdict
line. Nothing is dropped: the row prints every entry, and a payload that no longer shows the
mechanism holding (one candidate off cooldown, a digest now due) is an ordinary finding. What the
class excludes, and when to re-measure it: core/config/rationale/iteration-open-ledger.md
section "The HOLDING class".

STEP 7 (item 368) IS THE PHASE-0 START MARKER. `--phase-marker` writes the loop's
`phase_start phase-0-precheck` diary row as this run's first act, through
execution-diary.py's own writer in this process, so the row is the one
`execution-diary.sh phase-start phase-0-precheck` writes. Only the loop digest's
Phase 0-1 call passes the flag; the precheck skill's own call does not. A re-run in
the same iteration finds the start still open and writes none, and a write that fails
is printed (PHASE MARKER line, `phase_marker` key), never skipped in silence.

Output (guard-424 fail-loud-on-stderr; guard-614 structured on every exit path):
  default -- a per-STAGE rc table first (so a stage that did not run is visible),
             then FINDINGS ONLY, then selection candidates, then the verdict
             line `[iteration-open] PRECHECK-SKILL: skip|required -- <reasons>`,
             then the imperative:
      [iteration-open] NEXT ACTION REQUIRED: ...
  --json  -- {checked_at, mode, status, completeness, stages, findings, blind,
              coverage, candidates, held_goal, ledger, precheck_skill?, phase_marker?, error?}

Fail-open throughout: every stage is independently timed and trapped, a timeout
renders as rc=124 in the table, and the script exits 0 even when a stage dies. It
must never block the loop entry -- an entry gate that can refuse entry is worse
than the drift it corrects.

Invocation: `bash core/scripts/iteration-open.sh [--apply] [--phase-marker] [--json] [--dry-run]`.

Read-only side mode (g-378-16816): `py -3 core/scripts/iteration-open.py --medium-rows` prints the
medium-tier rows of the budget meter's state, the run start first, and runs no stage. Run it on
the .py, never on the wrapper: the wrapper saves whatever it prints as THE report of the entry,
so it would replace the very report these rows are read against.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

TIER_TABLE_MD = (
    PROJECT_ROOT / ".claude" / "skills" / "aspirations-precheck" / "SKILL.md"
)

# Measured 2026-12-07 on this box: goal-selector.sh 18.7 s / 123 candidates;
# foxtrot 2026-10-02: 201.8 s / 2,971 candidates (rb-11729, ).
# The selector is 10-25x the always-run battery's slowest lane (7.9 s), NOT
# comparable. 360 s per STAGE gives the selector headroom on a 3,000-candidate
# queue without letting one wedged stage hold loop entry open indefinitely.
_STAGE_TIMEOUT_S = 360


def _crumb(msg):
    """One live progress breadcrumb on STDERR. The ONE thing that survives a kill.

    g-115-7844. This wrapper's whole report — the STAGE rc table included — is
    printed by _emit() at the END, and iteration-open.sh CAPTURES stdout to a temp
    file so it can count the bytes. So when the caller's bound expires mid-run
    (`timeout 110 ... ` -> rc=124, or the harness backgrounding the command at its
    120s default), the process is killed before a single byte of that report is
    written, and BOTH of the wrapper's own alarms — `wrapper_failed` and `SILENT
    RUN — ZERO bytes` — are downstream of the kill and never execute. Measured on
    2026-08-31: a clean run emitted stdout 2,648 bytes / stderr 0 bytes, so
    there was nothing whatsoever to distinguish "killed at 68s" from "ran clean".
    Zero bytes on both streams is exactly what a quiet clean pass looks like.

    STDERR specifically, and that is the load-bearing detail: iteration-open.sh
    redirects only stdout (`> "$_OUT"`), so stderr is already un-captured and
    reaches the caller LIVE. A breadcrumb here needs no change to the wrapper's
    capture design and cannot be swallowed by it. flush=True because Python
    block-buffers to a pipe, and an unflushed breadcrumb dies with the process it
    was meant to outlive.

    Cost is ~10 short lines per run. It does not touch stdout, so --json consumers
    are unaffected.
    """
    print(f"[iteration-open] {msg}", file=sys.stderr, flush=True)


# THE UNFINISHED-STAGE MARKER (). iteration-open.sh passes a temp-file
# path in this env var and reads it back after this process exits. A stage key is
# written immediately before the stage is dispatched and cleared only after its
# `done` crumb, so a process that dies mid-stage leaves the key behind and the
# wrapper exits 4 naming it, instead of passing a half-run off as rc=0 success.
# Deliberately a file THIS PROCESS writes from its own stage returns, never a scan
# of captured output: a severed caller capture looks exactly like a death on the
# output side, so an output-side check would fire on runs that completed
# (guard-6058, guard-6060). Unset (a direct python run, the unit tests) = off.
_STAGE_MARKER_ENV = "ITERATION_OPEN_STAGE_MARKER"


def _mark_in_flight(stage_key):
    """Record `stage_key` as the stage in flight ("" = none). Never raises."""
    import os
    path = os.environ.get(_STAGE_MARKER_ENV)
    if not path:
        return
    try:
        Path(path).write_text(stage_key, encoding="utf-8")
    except OSError as exc:
        # An unwritable marker is a BLIND check, not a clean one (guard-1091): say
        # so, rather than let a later death read as "nothing was in flight".
        if stage_key:
            _crumb(f"stage marker unwritable ({exc}) -- the unfinished-stage check is BLIND this run")

_METER = "aspirations-precheck-budget-meter.sh"


# --- the stage registry ------------------------------------------------------
# Stages, NOT lanes. Each entry names a battery that owns its own lane registry;
# `covers` lists the tier-table sweep names that battery dispatches, and is used
# ONLY to compute coverage in the report -- never to run anything. Keeping it
# declarative means a newly-wired battery is a data edit here and a registry edit
# there, with the coverage arithmetic catching any disagreement between the two.
STAGES = (
    {
        "key": "entry-checks",
        "script": "orchestrator-entry-battery.sh",
        "args": ("--json",),
        "apply_flag": False,
        "covers": (),
        "note": "read-only by contract",
    },
    {
        "key": "sentinel-battery",
        "script": "precheck-sentinel-battery.sh",
        "args": ("--json",),
        "apply_flag": False,
        "covers": (
            "tree-debt-gate",
            "experience-archival-gate",
            "evolution-finalize-gate",
            "fresh-eyes-code-gate",
        ),
        "note": "the 4 always-run lanes with no standalone script",
    },
    {
        "key": "always-run-battery",
        "script": "precheck-always-run-battery.sh",
        "args": ("--json",),
        "apply_flag": True,
        "covers": (
            "inbox-alert-age-check",
            "user-blocker-escalation-check",
            "dependency-timeout-check",
            "handoff-aging-check",
            "completed-not-closed-drain",
            # Registered by the battery since  but absent from this
            # tuple until . The STAGES header promises "the coverage
            # arithmetic catching any disagreement between the two" — nothing
            # actually compared them, so the lane RAN every iteration while
            # `--dry-run` printed it unwired and not_yet_wired_count was inflated
            # by one. Now pinned by test_iteration_open_stage_registry_parity.
            "world-script-crlf-check",
            # . Added HERE in the same change that registered it in
            # precheck-always-run-battery.LANES -- the two must not drift, and
            # test_iteration_open_stage_registry_parity fails if they do.
            "close-phase-skip-check",
            # Same pairing, third occurrence. Registered in
            # precheck-always-run-battery.LANES and named in the
            # aspirations-precheck tier table as Phase 0.5b.1d, but absent from
            # this tuple -- so the lane RAN while COVERAGE reported it unwired,
            # exactly the under-report world-script-crlf-check produced. Caught
            # by test_iteration_open_stage_registry_parity rather than by a
            # reader, which is the arithmetic doing its job.
            "directive-mix-check",
            # FOURTH occurrence of the identical drift, and the pattern is now
            # the finding: registering a lane in precheck-always-run-battery.LANES
            # is TWO edits, and the second one has been forgotten every single
            # time. inbound-drain (Phase 0.5b.1e, the Pattern B executable hook
            # slot) was wired 2026-09-07 and ran from that moment, while COVERAGE
            # reported it unwired and `--dry-run` printed it as not-yet-wired —
            # an under-report of the always-run tier, which is the one tier that
            # may never be silently short. Caught by
            # test_iteration_open_stage_registry_parity, which is the only reason
            # any of the four were caught at all; no reader has ever spotted one.
            "inbound-drain",
            # -d. Added in the same change that registered it in
            # precheck-always-run-battery.LANES, the pairing the occurrences
            # above say is forgotten when it is left for later.
            "board-ask-age-check",
            #  u5, registered in the same change as the battery lane.
            "pending-questions-migrate",
            # , registered in the same change as the battery lane.
            "tree-write-conflict-check",
            # , registered in the same change as the battery lane.
            "booked-run",
        ),
        # Count re-derived from the tuple, never re-typed: the sibling battery's
        # own docstring records seven stale "five lanes" claims from doing that.
        "note": "the always-run lanes that have a standalone script",
    },
    {
        # Strangler step 2 (). The medium tier ran nowhere between
        # 2026-08-17 (the day this script landed and took over loop entry) and
        # this stage: 208h dark on one box, 94.3h on another, with sweeps_ran ==
        # always_run_count on every row of the final 24h. The cause was NOT that
        # anyone disagreed the tail should run -- SKILL.md Step 0-open says to
        # resume at it in prose. The cause is that prose and a `Bash:` line are
        # the same enforcement class (guard-399 amendment 2): both need a model to
        # elect them, and the imperative below elects SELECTION instead. Moving
        # the call into a script the flow already runs is the only remedy that
        # changes WHO executes it. ~16.1 s for all 7 lanes, measured.
        "key": "medium-battery",
        "script": "precheck-medium-battery.sh",
        "args": ("--json",),
        "apply_flag": True,
        "covers": (
            "aspirations-recover-recurring",
            "monitor-stale-check",
            "precheck-eval",
            "blocker-recheck",
            "defer-recheck",
            "precondition-defer-recheck",
            "recurring-starvation-check",
            # FIFTH occurrence of the drift the four comments above narrate, and
            # the FIRST in the medium battery -- so it is not an always-run-battery
            # quirk, it is a property of registering a lane anywhere ().
            # Registered in precheck-medium-battery.LANES by  and absent
            # here, so the lane RAN while COVERAGE reported it unwired. Caught by
            # test_iteration_open_stage_registry_parity during an UNRELATED scoped
            # suite run on 2026-09-21 (zeta), which is the cost worth naming:
            # this red sits in the scoped selection for broad changes, so every
            # agent closing deep code reads VERDICT: FAIL and must hand-attribute
            # it before claiming anything.
            #
            # IT IS ALSO ABSENT FROM THE TIER TABLE, which parse_tier_table calls
            # the lane SSOT -- so this drift is THREE edits, not the two the
            # comments above describe, and the third has been silently missing for
            # this lane since it was wired. Consequence: the COVERAGE denominator
            # counts tier-table rows, so a lane that RUNS is not in the total at
            # all and every "N of 72 dispatched / 52 unwired" figure quoted from
            # this script is off by one.
            #
            # CLOSED 2026-09-22 (echo, ). The third edit was made:
            # the row now exists in the tier table, under an audited
            # `size-budget-override` trailer, alongside the row for the lane below
            # -- one override for both, because paying the audited cost twice for
            # two rows of the same table is the reason the half-fix looked
            # rational. The COVERAGE denominator is correct again.
            "defer-citation-parity-check",
            # The consumer of precondition-defer-recheck's OTHER skipped
            # population (`skipped_free_form`). Built 2026-08-09 under 
            # and wired 2026-09-22 under  -- it had zero call sites for
            # the whole interval, which is the same "built and never elected"
            # class the strangler note above describes, one layer down.
            "defer-scope-coverage",
        ),
        # NO SPELLED-OUT COUNT: this said "the 8 medium-tier lanes" and went
        # stale the moment a 9th was registered -- the identical defect the
        # always-run battery's docstring records seven times over, and which
        # precheck-medium-battery._NOT_COVERED explicitly refuses to repeat.
        # `iteration-open.sh --dry-run` prints the live number.
        "note": "the medium-tier lanes",
    },
    {
        # Strangler step 3 (). The deferrable tier ran only when a model
        # remembered to hand-run it: 4 of 14 iterations on one box, ~25k tokens of
        # reducer context to read 44 raw outputs. Moving the call into a stage is the
        # same remedy as the medium tier's (guard-399 amendment 2: change WHO runs it).
        # `covers` is the tier-table sweep names the battery accounts for -- 1:1 with
        # its lanes except the cadence battery, which stands for the seven cadence rows
        # -- and test_iteration_open_stage_registry_parity pins it to the battery.
        "key": "deferrable-battery",
        "script": "precheck-deferrable-battery.sh",
        "args": ("--json",),
        "apply_flag": True,
        "covers": (
            "parent-supersession-sweep", "unblock-parent-status-sweep",
            "routing-audit-target-status-sweep", "credential-defer-recheck",
            "defer-drift-check", "reason-less-blocked-check", "fresh-eyes-cadence",
            "fresh-eyes-program-cadence", "fresh-eyes-tree-cadence", "strategic-scan-cadence",
            "felt-sense-cadence", "curriculum-cadence", "evolution-cadence",
            "l1-skew-cadence", "scar-tissue-cadence", "completed-not-closed-cadence",
            "blocked-signal-resolution-check", "reclaim-defer-audit", "reclaim-user-participant-audit",
            "human-blocked-defer-join", "dependency-cycle-check", "hypothesis-terminal-goal-check",
            "locus-sweep", "self-blocked-defer-sweep", "phantom-goal-audit",
            "hardcoded-scope-audit", "closed-against-own-note-check", "abandoned-claim-check",
            "detector-audit-resolution-sweep",
            "recurring-precondition-sweep", "health-regression-cadence", "check-stderr-json-merge",
            "check-uncommitted-edits-log-freshness", "role-multiplier-coverage-audit",
            "verify-rb-type-parity", "hand-command-audit", "check-agents-parent-dir-sync",
            "fromisoformat-idiom-guard", "hook-slot-contract-check", "narrative-clobber-audit",
            "guardrail-pair-audit", "dropped-field-audit", "unchecked-write-ratchet",
            "tree-last-updated-drift-check", "goal-field-census-ratchet", "check-tests-no-live-agent-wm",
            "embedded-python-audit", "tree-adjudication-scan", "displaced-id-audit",
            "repo-hygiene-sweep", "stalled-goal-ratchet", "domain-term-ratchet",
            "domain-leak-marker-ratchet", "domain-leak-hostname-ratchet",
            "override-text-goal-id-check",
        ),
        # No spelled-out count, for the reason the medium note above gives.
        "note": "the deferrable-tier lanes (reducer-side, self-bounded)",
    },
    {
        # The consolidation_health snapshot (). Its only writer was the
        # precheck SKILL's Phase 0.5, which no stage dispatches, so the slot read
        # stale or null on a box whose loop followed this script's NEXT ACTION
        # line, and three consumers (create-aspiration's consolidation-gate,
        # aspirations-select's near-complete bias, aspirations-evolve's
        # fragmentation refusal) all fail open on a missing slot. Phase 0.5 is not
        # a tier-table row, so `covers` stays empty. `--stage` refreshes the DATA
        # and carries `skill_stamp_at` forward untouched: that field is the skill's
        # own reached-Phase-0.5 mark (see _precheck_skill_verdict) and only the
        # skill's `--write` may set it.
        "key": "consolidation-health",
        "script": "consolidation-health.sh",
        "args": ("--stage",),
        "apply_flag": True,
        "covers": (),
        "note": "consolidation_health snapshot refresh (reducer-side; never sets the skill stamp)",
    },
)

# The rows of the first stage are steps that are due (a run's first aspire, an owed close), or checks that could not
# run: no no-op settles one.
_ENTRY_CHECKS = "entry-checks/"


def _now_iso() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


# --- the phase-0 start marker (item 368) ---------------------------------------
_PHASE0 = "phase-0-precheck"
# A start younger than this that is still the diary's newest phase marker is this
# iteration's own: the wrapper's documented remedy for a run the harness backgrounded
# is a second run, and that must not write a second start. An older one is left from
# an entry that died, and a fresh start keeps the wedge and stall detectors (65 and 60
# minutes) reading this entry's age, not that one's.
_PHASE0_REOPEN_S = 15 * 60
_DIARY_TAIL_BYTES = 65536


def _load_diary():
    """execution-diary.py as a module, so its writer runs here without a process."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "execution_diary_writer", SCRIPT_DIR / "execution-diary.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _phase0_open_at(diary_path, now=None):
    """The timestamp of a goal-less phase-0 start that is the diary's newest phase
    marker and younger than _PHASE0_REOPEN_S, else None. Reads the tail only; a tail
    it cannot read is None, so the start is written (a duplicate, never a miss)."""
    try:
        with open(diary_path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - _DIARY_TAIL_BYTES))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    if size > _DIARY_TAIL_BYTES:
        lines = lines[1:]  # the first line of a cut tail may be partial
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("entry_type") not in ("phase_start", "phase_end"):
            continue
        if (row["entry_type"] != "phase_start" or row.get("phase") != _PHASE0
                or row.get("goal_id")):
            return None
        try:
            age = ((now or _dt.datetime.now())
                   - _dt.datetime.fromisoformat(str(row.get("timestamp")))).total_seconds()
        except (TypeError, ValueError):
            return None
        return row["timestamp"] if 0 <= age < _PHASE0_REOPEN_S else None
    return None


def _phase_marker(diary=None, now=None):
    """Write the phase-0 start marker once per iteration. Never raises.

    Returns {"status": written|already-open|observer|failed, ...}. A failure prints
    one stderr crumb here and a PHASE MARKER line in the report."""
    try:
        mod = diary or _load_diary()
        open_at = _phase0_open_at(mod.DIARY_PATH, now)
        if open_at:
            return {"status": "already-open", "at": open_at}
        entry = mod.write_phase_marker("phase_start", _PHASE0)
        if entry is None:
            return {"status": "observer"}
        return {"status": "written", "at": entry["timestamp"]}
    except Exception as exc:
        err = "%s: %s" % (type(exc).__name__, str(exc)[:160])
        _crumb("phase-0-precheck start marker NOT written (%s)" % err)
        return {"status": "failed", "error": err}


def parse_tier_table(md_path=None):
    """Return the tier table's rows as dicts: {phase, sweep, tier, invocation}.

    The table is the lane SSOT. Raises on a zero-row parse rather than returning
    [] -- an empty registry that renders as "all clean" is the unreachable-vs-empty
    collapse this whole script is built to avoid (guard-1641/2421/4093).
    """
    p = Path(md_path) if md_path else TIER_TABLE_MD
    if not p.exists():
        raise FileNotFoundError(f"tier table source not found: {p}")

    rows = []
    # Header is `| Phase | Sweep name (for `meter check`) | Tier | Invocation ...`
    # Rows are matched on the TIER cell, which is a closed vocabulary -- far more
    # stable than counting pipes, since the invocation column contains pipes of
    # its own inside backticked commands.
    tier_re = re.compile(r"^\|([^|]+)\|([^|]+)\|\s*(always-run|medium|deferrable)\s*\|(.*)$")
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        m = tier_re.match(line.strip())
        if not m:
            continue
        rows.append({
            "phase": m.group(1).strip(),
            "sweep": m.group(2).strip(),
            "tier": m.group(3).strip(),
            "invocation": m.group(4).strip().rstrip("|").strip(),
        })
    if not rows:
        raise ValueError(
            f"tier table parsed to ZERO rows from {p} — the table moved or was "
            f"reformatted. Refusing to report an empty registry as a clean one."
        )
    return rows


def _run_bash(argv, timeout):
    """Run a core/scripts bash script.
    Return (rc, stdout, elapsed_ms, err_or_None, stage_stderr).

    err set == the stage could not be RUN at all (timeout / spawn failure). That is
    a BLIND stage, not a clean one -- the caller must never fold it into a zero.

    The 5th slot is the STAGE's OWN stderr, the same fix in the same shape as
    precheck-medium-battery._run_bash (guard-2586). This runner captured stderr
    and then discarded it, so a selector that RAN and FAILED reached the model as
    "unparseable selector output: Expecting value: line 1 column 1 (char 0)" -- a
    string that names the JSON parser and never the cause. Measured 2026-09-19 on
    a served loop in a never-initialized world: the selector failed 9 of 9 and its
    reason never crossed this boundary.

    Injected runners (tests, runner=) still return the historical 4 slots; every
    caller unpacks defensively, so this stays backward-compatible. Never index
    [4] unconditionally.
    """
    from _runtime_bash import bash_cmd  # guard-580 + guard-581

    full = bash_cmd(SCRIPT_DIR / argv[0], *argv[1:])
    t0 = time.time()
    try:
        r = subprocess.run(
            full, cwd=str(PROJECT_ROOT),
            capture_output=True, text=True, timeout=timeout,
        )
        return r.returncode, r.stdout, int((time.time() - t0) * 1000), None, r.stderr
    except subprocess.TimeoutExpired:
        # rc=124 is the shell's timeout convention; printing it in the table is
        # the goal's explicit requirement that a lane rc != 0 is never swallowed.
        return 124, "", int((time.time() - t0) * 1000), f"{argv[0]}: timeout after {timeout}s", ""
    except Exception as exc:
        return None, "", int((time.time() - t0) * 1000), f"{argv[0]}: {exc}", ""


def _is_worker_body(env=None):
    """True when this process is a worker Body rather than the reducer.

    Same predicate and same signal as agent-watchdog.is_worker_body -- BODY_ROLE,
    injected by the PreToolUse bash hook and already consumed by six scripts. Read
    directly rather than imported because agent-watchdog is a 3k-line module whose
    import is not free; this is a one-line env read of an established signal, not a
    second definition of the role.
    """
    import os
    e = env if env is not None else os.environ
    return (e.get("BODY_ROLE") or "").strip().lower() == "worker"


def _meter(action, runner, sweep=None):
    """Call the budget meter. Telemetry only -- precheck-gap-check reads these
    stamps, so skipping them leaves its banner firing forever. Fail-open.

    REFUSED ON A WORKER BODY, and this is not a courtesy. The state file is
    `agents/<agent>/session/precheck-budget-state.json` -- agent-wide, and MEASURED
    SYNCABLE (owncloud_sync._is_machine_local returns False for it, checked
    2026-08-17 on a fleet box). `end` UNLINKS that file. So a worker Body running this
    battery would destroy the REDUCER's in-flight meter session cross-box, and the
    damage lands on precheck-gap-check's stamps -- the very signal outcome 2 of
    this goal measures. Same family as the standing rule that a worker Body must
    never write the agent-wide working memory.

    This is the answer to the goal's design input (g), "check whether iteration-open
    applies to worker Bodies too; do not assume": the LANES are safe to run from
    either role, the agent-wide METER WRITE is not. A worker gets the findings and
    the selection candidates; the reducer additionally gets the stamps.
    """
    if _is_worker_body():
        return "skipped-worker-body"
    argv = [_METER, action] + ([sweep] if sweep else [])
    rc, out, _ms, err = runner(argv, 30)[:4]  # 5th slot (stderr) unused here
    return None if err is not None else (out or "").strip() or None


_MEDIUM_STAGE_KEY = "medium-battery"


def _medium_lanes():
    """(meter name, invocations) per medium lane, read from the battery's own registry."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "precheck_medium_battery_registry", SCRIPT_DIR / "precheck-medium-battery.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return [(lane["meter_name"], len(lane.get("variants") or ((),))) for lane in mod.LANES]


def _meter_state_path():
    """$AGENT_DIR/session/precheck-budget-state.json, honouring the MIND_AGENT_DIR test seam."""
    import os

    override = (os.environ.get("MIND_AGENT_DIR") or "").strip()
    if override:
        return Path(override) / "session" / "precheck-budget-state.json"
    from _paths import AGENT_DIR

    return Path(AGENT_DIR) / "session" / "precheck-budget-state.json" if AGENT_DIR else None


# --- the per-entry stage/lane wall ring () --------------------------
# WHY THIS EXISTS. The per-iteration stage and lane walls of the precheck batteries
# were persisted NOWHERE: the saved entry report (iteration-open.sh _REPORT) and the
# meter state each held ONLY the newest iteration, so a cap-margin reading was a race
# for the newest file, not a read. One whole entry was measured at 325.4 s of stage
# walls on a peer box with no other per-entry file to compare against. This ring is the
# bounded per-entry history that makes a margin-trend check possible.
#
# THE BOUND IS STATED HERE, NOT IMPLICIT (outcome 3). RING_MAX_ROWS is the bound the
# writer enforces: after each append the file is rewritten keeping only the newest
# RING_MAX_ROWS rows, so it never grows past it. A reader can trust the count.
RING_MAX_ROWS = 200


# --- the checks of the entry just before, in a member's home () ----------------
# A Mind with a body opens its loop again each time its context is cut, often two or three times
# for one goal, and each time these two stages took about 12 s to find the same (measured
# 2026-12-24: 9 of 16 entries of one run). So such a Mind reads them once between two closes and
# at most every _SAVED_CHECKS_MIN minutes. What can stop, change or choose its next step is read
# fresh in EVERY entry: the entry checks, the sentinels, and the selector. Any doubt runs them, and
# so does a word of the member that waits: only the first of the two stages applies it.
_SAVED_CHECKS = "iteration-open-checks.json"
_SAVED_CHECKS_MIN = 10
_SAVED_STAGES = ("always-run-battery", _MEDIUM_STAGE_KEY)


def _closes_mark(agent_dir, world_dir):
    """What changes with every close, in either queue of this Mind; None when no goal was read."""
    import body_manners
    from aspirations import TERMINAL_GOAL_STATUSES

    goals = [(source, g) for source, root in (("world", world_dir), ("agent", agent_dir))
             for a in body_manners._read_queue(Path(root) / "aspirations.jsonl")
             for g in a.get("goals") or [] if isinstance(g, dict)]
    if not goals:
        return None
    return sorted([source, str(g.get("id")), str(g.get("lastAchievedAt") or ""),
                   str(g.get("status")) if g.get("status") in TERMINAL_GOAL_STATUSES else ""]
                  for source, g in goals if g.get("lastAchievedAt") or g.get("status") in TERMINAL_GOAL_STATUSES)


def _inbox_waits():
    """True while a word of the member (a goal, one taken back) lies in the spool the inbound drain reads:
    the same two variables and the same names. An inbox that cannot be listed raises: the stages run."""
    import os

    root, key = os.environ.get("INBOUND_SPOOL_ROOT"), os.environ.get("INBOUND_ENVIRONMENT_KEY")
    inbound = Path(root) / key / "inbound" if root and key else None
    return bool(inbound and inbound.is_dir()
                and any(n.endswith(".json") and not n.startswith(".") for n in os.listdir(inbound)))


def _saved_checks(apply, now=None):
    """(path, the closes as they are now, minutes since the stages ran, {stage: its output}) in a Mind with
    a body: the last two are None and {} when the stages have to run. (None, None, None, {}) everywhere
    else, and nothing is saved there."""
    try:
        import body_manners

        if not apply or _is_worker_body() or not body_manners.body_present():
            return None, None, None, {}
        from _paths import AGENT_DIR, WORLD_DIR

        if not AGENT_DIR or not WORLD_DIR:
            return None, None, None, {}
        closes = _closes_mark(AGENT_DIR, WORLD_DIR)
        path = body_manners._session_file(AGENT_DIR, _SAVED_CHECKS)
        saved = body_manners._json_file(path)
        at, stages = body_manners._when(saved.get("at")), saved.get("stages")
        age = ((now or body_manners._now()) - at).total_seconds() / 60 if at else -1
        if (0 <= age < _SAVED_CHECKS_MIN and isinstance(stages, dict) and set(stages) == set(_SAVED_STAGES)
                and closes is not None and saved.get("closes") == closes and not _inbox_waits()):
            return path, closes, age, stages
        return path, closes, None, {}
    except Exception:  # noqa: BLE001 - a check that cannot be looked up is a check that runs
        return None, None, None, {}


def _save_checks(path, closes, outputs):
    """Keep the two stages for the next entry, only when BOTH ran and were read in this one. `closes` was
    read BEFORE they ran: a goal that closed while they ran makes the next entry run them again."""
    if path is None or set(outputs) != set(_SAVED_STAGES):
        return
    try:
        import body_manners

        body_manners._write_json(path, {"at": body_manners._iso(body_manners._now()),
                                        "closes": closes, "stages": outputs})
    except Exception as exc:  # noqa: BLE001 - the next entry runs them again
        print(f"[iteration-open] the checks were not kept for the next entry: {exc}", file=sys.stderr)


def _ring_path():
    """$AGENT_DIR/session/precheck-stage-wall-ring.jsonl, honouring the MIND_AGENT_DIR
    test seam exactly as _meter_state_path does. None when no agent dir is bound, so a
    test or an unbound run simply writes no ring (fail-open, never a stray file)."""
    import os

    override = (os.environ.get("MIND_AGENT_DIR") or "").strip()
    if override:
        return Path(override) / "session" / "precheck-stage-wall-ring.jsonl"
    from _paths import AGENT_DIR

    return Path(AGENT_DIR) / "session" / "precheck-stage-wall-ring.jsonl" if AGENT_DIR else None


def _ring_lane_wall(report, run_start_ms):
    """The per-lane wall for this entry, and where it came from.

    PRIMARY source is the meter's admission stamps: the sweeps rows the budget meter
    wrote during THIS run carry elapsed_ms (the wall each lane's admission recorded),
    and the precheck-end summary's total_elapsed_ms is the lane's own wall. Both are
    read from the meter state, which this run just wrote.

    FALLBACK (a worker Body, where _meter refuses to write the agent-wide state): the
    stage table's elapsed_ms sum is the wall this entry actually spent. Recorded with
    its source so a reader never mistakes a stage-sum for a meter wall (guard-4093:
    a source that says "not measured" is never a zero)."""
    import os

    state_path = _meter_state_path()
    if state_path is not None:
        try:
            state = json.loads(Path(state_path).read_text(encoding="utf-8"))
            if not state.get("disabled"):
                sweeps = [r for r in state.get("sweeps") or [] if isinstance(r, dict)]
                # Admission stamps: elapsed_ms on the run/drop decision rows of THIS run.
                admitted = [int(r["elapsed_ms"]) for r in sweeps
                            if r.get("decision") in ("run", "drop")
                            and r.get("elapsed_ms") is not None]
                if admitted:
                    return {
                        "lane_wall_ms": max(admitted),
                        "lane_wall_source": "meter-admission-stamps",
                        "lane_admissions": len(admitted),
                    }
        except Exception:
            pass  # fall through to the stage sum; an unread state is not "no wall"
    stage_ms = [int(s["elapsed_ms"]) for s in report.get("stages", [])
                if s.get("elapsed_ms") is not None]
    if stage_ms:
        return {
            "lane_wall_ms": sum(stage_ms),
            "lane_wall_source": "stage-elapsed-sum",
            "lane_admissions": None,
        }
    return {"lane_wall_ms": None, "lane_wall_source": "not-measured",
            "lane_admissions": None}


def _ring_cleared_count():
    """The defer-recheck lane's cleared count, read from the newest run_summary row of
    its metrics log (the lane's own wall metric, which now also carries wall_s). None
    when the log is absent, unreadable, or holds no run_summary -- a count that was not
    measured is null, never zero (guard-4093)."""
    try:
        from _paths import WORLD_DIR
    except Exception:
        return None
    metrics = Path(WORLD_DIR) / "precondition-defer-recheck-metrics.jsonl" \
        if WORLD_DIR else None
    if metrics is None or not metrics.exists():
        return None
    try:
        last = None
        for line in metrics.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if isinstance(rec, dict) and rec.get("type") == "run_summary":
                last = rec
        if last is None:
            return None
        return last.get("cleared")
    except Exception:
        return None


def _append_ring_row(report):
    """Append ONE bounded ring row for this iteration-open entry and keep the file at
    or under RING_MAX_ROWS. Fail-open: a ring write failure is printed on stderr and
    never aborts the entry (the entry is the product; the ring is the history)."""
    import os

    path = _ring_path()
    if path is None:
        return
    wall = _ring_lane_wall(report, None)
    row = {
        "checked_at": report.get("checked_at"),
        "mode": report.get("mode"),
        "stages": [{"key": s.get("key"), "rc": s.get("rc"),
                    "elapsed_ms": s.get("elapsed_ms")}
                   for s in report.get("stages", [])],
        "lane_wall_ms": wall["lane_wall_ms"],
        "lane_wall_source": wall["lane_wall_source"],
        "lane_admissions": wall["lane_admissions"],
        "cleared": _ring_cleared_count(),
        "bound": RING_MAX_ROWS,
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        if path.exists():
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue  # a corrupt row is dropped, not fatal
        rows.append(row)
        rows = rows[-RING_MAX_ROWS:]  # THE BOUND: never grow past RING_MAX_ROWS
        tmp = path.with_suffix(".jsonl.tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                       encoding="utf-8")
        os.replace(tmp, path)  # atomic rewrite
    except Exception as exc:
        print("[iteration-open] WARN: stage/lane wall ring append failed: %s"
              % (type(exc).__name__), file=sys.stderr)


def medium_lane_split(state, lanes):
    """What the meter rows say about each medium lane. An `executed` row is written
    per invocation on the success path only, so a lane still running, or one that
    died at its own cap, reads admitted-but-not-completed."""
    rows = [r for r in state.get("sweeps") or [] if isinstance(r, dict)]
    out = []
    for name, invocations in lanes:
        seen = [r.get("decision") for r in rows if r.get("sweep") == name]
        done = seen.count("executed")
        if done >= invocations:
            status = "lane-completed"
        elif done or "run" in seen:
            status = "admitted-but-not-completed"
        elif "drop" in seen:
            status = "not admitted (dropped by the meter)"
        else:
            status = "not admitted"
        out.append({"lane": name, "status": status, "executed": done,
                    "invocations": invocations})
    return out


def medium_meter_rows(state):
    """The medium-tier rows of a meter state as printable lines, in the order the meter wrote
    them (that is not lane order: lanes interleave). The first line is the run start and both
    row counts, so an empty list reads "the meter held N rows, none of them medium" and never
    "could not look". A row prints as `<lane> <decision> <elapsed>`, with `-` where the row has
    no elapsed time (an `executed` row never has one)."""
    rows = [r for r in state.get("sweeps") or [] if isinstance(r, dict)]
    medium = [r for r in rows if r.get("tier") == "medium"]
    start_ms = int(state["start_ms"])
    started = _dt.datetime.fromtimestamp(start_ms / 1000, _dt.timezone.utc)
    lines = ["meter run start %s (start_ms %d): %d rows, %d medium-tier"
             % (started.strftime("%Y-%m-%dT%H:%M:%S"), start_ms, len(rows), len(medium))]
    for r in medium:
        elapsed = r.get("elapsed_ms")
        lines.append("%s %s %s" % (r.get("sweep"), r.get("decision"),
                                  "-" if elapsed is None else "%sms" % elapsed))
    return lines


def _medium_kill_split(meter_start, run_start_ms):
    """The lane split of a medium stage killed at its cap, or why it is unknown.
    Only this run's meter state counts: a worker Body writes none, and an older
    file belongs to an earlier entry."""
    if meter_start == "skipped-worker-body":
        return {"lanes_unknown": "a worker Body writes no meter state"}
    try:
        state = json.loads(_meter_state_path().read_text(encoding="utf-8"))
        if state.get("disabled"):
            return {"lanes_unknown": "the meter is disabled"}
        if int(state.get("start_ms") or 0) < run_start_ms - 5000:
            return {"lanes_unknown": "the meter state is older than this run"}
        return {"lanes": medium_lane_split(state, _medium_lanes())}
    except Exception as exc:
        # An unread state is unknown, never "nothing completed" (guard-1091).
        return {"lanes_unknown": f"meter state unreadable ({exc.__class__.__name__})"}


def _medium_kill_leg(blind):
    """The NEXT ACTION sentence for a medium stage killed at its cap ("" otherwise)."""
    row = next((b for b in blind if "lanes" in b or "lanes_unknown" in b), None)
    if row is None:
        return ""
    head = "For the killed medium battery: "
    if "lanes" not in row:
        return (head + f"its lane state is unknown ({row['lanes_unknown']}), so read "
                "precheck-budget-state.json before running any medium lane by hand. ")
    todo = [lane["lane"] for lane in row["lanes"] if lane["status"] != "lane-completed"]
    # Named only where the lane split was READ (): the unknown variants above have no
    # state of this run to read these rows against, and already send the reader to the file.
    rows_leg = ("The meter's own medium-tier rows are printed by "
                "`py -3 core/scripts/iteration-open.py --medium-rows`: the run start, then "
                "lane, decision and elapsed ms per row, in the order the meter wrote them. "
                "Read it straight after this print and compare only with that read, because "
                "rows can still arrive later. ")
    if not todo:
        return head + "every medium lane completed, so run none of them again. " + rows_leg
    return (head + f"run by hand ONLY the lanes it did not complete ({', '.join(todo)}), "
            "re-reading precheck-budget-state.json first because the killed battery "
            "may still be running them. " + rows_leg)


def _findings_from(stage_key, payload):
    """Lift the findings a composed battery already computed. This script does not
    re-derive them: each battery owns the semantics of its own lanes, and a second
    interpretation here would be the duplicate-registry defect in another costume."""
    out = []
    if not isinstance(payload, dict):
        return out
    for f in payload.get("findings", []) or []:
        if isinstance(f, dict):
            name = f.get("name") or f.get("sentinel") or f.get("lane") or stage_key
            detail = f.get("detail") or f.get("reason") or f.get("message") or ""
            if isinstance(detail, list):
                detail = ", ".join(str(d) for d in detail)
            item = {"stage": stage_key, "name": name, "detail": str(detail)}
            if f.get("fp"):
                # The battery's content fingerprint (). Carried through
                # untouched: only the battery that owns the lane can say what its
                # finding consists of. Absent == this finding always prints in full.
                item["fp"] = str(f["fp"])
            if f.get("holding"):
                # The battery's verdict that this finding is a mechanism working as designed,
                # with the reason it read (). Carried through untouched for the same
                # reason as `fp`: only the battery that owns the lane can say so. Absent ==
                # this finding needs a disposition.
                item["holding"] = str(f["holding"])
            out.append(item)
        else:
            out.append({"stage": stage_key, "name": stage_key, "detail": str(f)})
    return out


def _blind_from(stage_key, payload):
    """Lift a battery's blind lanes -- AND its dropped ones.

    A budget-dropped lane did not run, so this script did not see what it would
    have found. The drop was deliberate; the resulting ignorance is not, and
    folding it into a `complete` report is precisely the guard-4093 collapse
    ("found nothing" rendering identically to "could not look"). Only the medium
    battery emits `dropped` today, so this is a no-op for every other stage.
    """
    out = []
    if not isinstance(payload, dict):
        return out
    for d in payload.get("dropped", []) or []:
        if isinstance(d, dict):
            out.append({
                "stage": stage_key,
                "name": d.get("name", stage_key),
                "reason": "dropped: " + str(d.get("reason", "budget meter")),
            })
        else:
            out.append({
                "stage": stage_key, "name": stage_key, "reason": f"dropped: {d}",
            })
    for b in payload.get("blind", []) or []:
        if isinstance(b, dict):
            out.append({
                "stage": stage_key,
                "name": b.get("name", stage_key),
                "reason": str(b.get("reason", "")),
            })
        else:
            out.append({"stage": stage_key, "name": stage_key, "reason": str(b)})
    # A lane that RAN but has no finding spec was not READ, and a lane held by a run
    # MODE (not a standing registry decision) did not run: neither may read as clean.
    for u in payload.get("uninterpreted", []) or []:
        if isinstance(u, dict):
            out.append({"stage": stage_key, "name": u.get("name", stage_key),
                        "reason": "ran but has no finding spec (sig: %s)" % u.get("sig", "")})
    for h in payload.get("held", []) or []:
        if isinstance(h, dict) and not h.get("standing"):
            out.append({"stage": stage_key, "name": h.get("name", stage_key),
                        "reason": "held: " + str(h.get("reason", ""))})
    return out


def _held_from(stage_key, payload):
    """Lanes a battery registered but deliberately did not run, as HELD rows."""
    out = []
    if isinstance(payload, dict):
        for h in payload.get("held", []) or []:
            if isinstance(h, dict):
                out.append({"stage": stage_key, "name": h.get("name", stage_key),
                            "reason": str(h.get("reason", ""))})
    return out


def _coverage(rows):
    """Which tier-table lanes this script currently dispatches, and which it does
    not. Reporting only what ran is guard-1760's blind spot -- name the rest."""
    wired = set()
    for s in STAGES:
        wired.update(s["covers"])
    by_tier = {}
    for r in rows:
        by_tier.setdefault(r["tier"], []).append(r["sweep"])
    unwired = [r["sweep"] for r in rows if r["sweep"] not in wired]
    return {
        "table_rows": len(rows),
        "wired": sorted(wired),
        "wired_count": len(wired),
        "not_yet_wired_count": len(unwired),
        "by_tier": {k: len(v) for k, v in sorted(by_tier.items())},
        "stage": "always-run + medium + deferrable (strangler steps 1-3)",
    }


# --- when the precheck SKILL still has to load () --------------------
# Every tier-table lane runs in the stages above, so Skill(aspirations-precheck)
# carries only what the table does not: the partner snapshot, the partner-belief
# contradiction counter, the stash/branch/boredom surfaces, the Phase 0 hygiene
# checks, the aspiration-health write, the self-drift and signal-refresh hooks
# and the Phase 0.5a guardrail pass. The skill is ~34k tokens a load; a served
# resident (163,840-token window, compaction at 139,264) loaded it on 19 of 27
# and 13 of 29 passes, and skill text is ~70% of what it appends.
#
# The verdict says WHEN that load is due, from evidence the skill itself leaves:
# the `skill_stamp_at` field of the `consolidation_health` slot, which only the
# skill's Phase 0.5 call (the health script's `--write` mode) sets. The slot's
# `computed_at` is NOT that evidence since : the `consolidation-health`
# stage above refreshes the snapshot on every entry, so `computed_at` is always
# fresh and would read "the skill ran a moment ago" on a box that never loaded it.
# The stage carries `skill_stamp_at` forward untouched, so the field is the last
# time the skill REACHED that phase -- not a stamp this script, or a step somebody
# must remember, could set by running. Every doubt falls toward LOADING: a missing,
# unreadable, future-dated or stale stamp, a slot written before the field existed,
# a skill that died before Phase 0.5, a dead daemon. `skip` is the one state that
# must be earned, `required` is the digest's old unconditional behaviour.
#
# THE BOUND IS A CAP ON DARKNESS, NOT A MEASUREMENT: nothing measured picks 30
# minutes, it limits how long the residue may go unrun on an entry that is
# otherwise clean. The skip RATE is unmeasured too -- it depends on how often a
# real entry is clean, which no run saved before the all-lanes entry can say.
#
# Phase 0.5a (the pre-selection guardrail pass) is deliberately NOT a due-reason:
# its predicate matched 976 guardrails (2.1 MB, ~10 s; 2026-10-06), so it
# discriminates nothing and would pin the verdict to `required` forever.
_PRECHECK_SKILL_MAX_AGE_MIN = 30
_PRECHECK_SKILL_STAMP_SLOT = "consolidation_health"
_PRECHECK_SKILL_STAMP_FIELD = "skill_stamp_at"

# CONFIGURATION CAN DECLINE THE LOAD (). A deployment whose window cannot
# afford ~34k tokens for residue it never runs sets this to `skip`; the verdict then
# says so and prints the doubts it overrode. It is a POLICY, never an identity: no
# value says which harness or deployment is running, so every tree reads it the same
# way (rb-11257). The name carries no MIND_/MIND_ prefix, so the seed export's G2
# rename leaves it alone and dev, staging and production spell it identically
# (guard-5584) -- a pin holds that. Unset, the verdict above is unchanged byte for
# byte; a value other than `skip` is named as a doubt and the skill loads.
_PRECHECK_SKILL_POLICY_ENV = "ITERATION_OPEN_PRECHECK_SKILL"


def _precheck_skill_stamp_age(runner, now=None):
    """Minutes since the skill last reached its Phase 0.5, as (age, None). A stamp
    that cannot be read as a plain past timestamp is (None, why), never an age."""
    rc, out, _ms, err = runner(
        ["wm-read.sh", _PRECHECK_SKILL_STAMP_SLOT, "--json"], 30)[:4]
    if err is not None:
        return None, "stamp unreadable (%s)" % err
    if rc not in (0, None):
        return None, "stamp unreadable (wm-read.sh rc=%s)" % rc
    try:
        slot = json.loads(out)
    except Exception:
        return None, "stamp unparseable (reader output is not JSON)"
    if not isinstance(slot, dict) or _PRECHECK_SKILL_STAMP_FIELD not in slot:
        # An absent slot prints `null` at rc 0 (measured 2026-10-06). A slot with a
        # fresh `computed_at` and no stamp is the stage's work, not the skill's.
        return None, "stamp slot is empty or carries no %s" % _PRECHECK_SKILL_STAMP_FIELD
    try:
        stamped = _dt.datetime.fromisoformat(str(slot[_PRECHECK_SKILL_STAMP_FIELD]))
        age = ((now or _dt.datetime.now()) - stamped).total_seconds() / 60.0
    except Exception as exc:
        return None, "stamp unparseable (%s)" % type(exc).__name__
    if age < 0:
        return None, "stamp is %.0f min in the future (clock skew)" % -age
    return age, None


def _precheck_skill_verdict(report, runner, now=None, env=None):
    """Is Skill(aspirations-precheck) due this iteration? `skip` only when nothing
    in this entry needs the skill AND the skill's own last run is recent -- or when
    configuration declines the load (_PRECHECK_SKILL_POLICY_ENV)."""
    due = []
    cov = report.get("coverage")
    if not cov:
        due.append("the tier table was not read")
    elif cov.get("not_yet_wired_count"):
        due.append("%d tier-table lane(s) are not dispatched by this entry"
                   % cov["not_yet_wired_count"])
    # : the findings a reader must still read are the ones printed in FULL. One the
    # ledger collapses to an UNCHANGED row is already dispositioned, so it does not on its own
    # make the skill due. A finding with no ledger state (a cadence entry, an unfingerprinted
    # lane), a moved one and an expired one all print in full and keep the reason (guard-1387).
    # A HOLDING finding () needs no disposition, so it is not one to dispose either.
    findings = [f for f in (report.get("findings") or []) if not f.get("holding")]
    in_full = [f for f in findings if (f.get("ledger") or {}).get("state") != "unchanged"]
    if in_full:
        due.append("%d finding(s) to dispose" % len(in_full)
                   + (" (%d more collapsed UNCHANGED)" % (len(findings) - len(in_full))
                      if len(in_full) != len(findings) else ""))
    if report.get("completeness") != "complete":
        due.append("%d stage(s)/lane(s) were not read" % len(report.get("blind") or []))
    if (report.get("candidates") or {}).get("all_blocked"):
        due.append("every goal is blocked")
    age, no_stamp = _precheck_skill_stamp_age(runner, now)
    ran = ("the skill last ran %.0f min ago (bound %d)"
           % (age, _PRECHECK_SKILL_MAX_AGE_MIN)) if age is not None else None
    if no_stamp:
        due.append(no_stamp)
    elif age > _PRECHECK_SKILL_MAX_AGE_MIN:
        due.append(ran)
    import os
    policy = ((env if env is not None else os.environ).get(_PRECHECK_SKILL_POLICY_ENV)
              or "").strip()
    if policy and policy.lower() != "skip":
        due.append("%s=%r is not a defined policy (only 'skip' is)"
                   % (_PRECHECK_SKILL_POLICY_ENV, policy))
    out = {
        "verdict": "required" if due else "skip",
        "reasons": due or ["entry clean and complete; " + ran],
        "stamp_age_min": None if age is None else round(age, 1),
        "max_age_min": _PRECHECK_SKILL_MAX_AGE_MIN,
    }
    if policy.lower() == "skip":
        out.update(verdict="skip", policy="skip", reasons=[
            "%s=skip: the load is declined by configuration" % _PRECHECK_SKILL_POLICY_ENV
        ] + (["doubts it overrides (%d): %s" % (len(due), "; ".join(due[:3]))] if due else []))
    return out


# --- the unchanged-since ledger () ----------------------------------
# finding_ledger.py owns the fingerprint, the file and the classification; this is
# the wiring. REDUCER-SIDE: the file is agent-wide state, so a worker Body gets no
# ledger at all (the meter above makes the same split). FAIL-OPEN AND LOUD: a fault
# here prints every finding in full, which is what the entry did before the ledger
# existed, and says so on stderr -- never a silent skip (guard-1977).
def _apply_ledger(report, write):
    """Annotate report["findings"] with each finding's ledger state; when `write`,
    also record this run so a later --dispose has a fingerprint to attach to."""
    summary = {"enabled": False}
    try:
        if _is_worker_body():
            summary["off_reason"] = "worker Body"
            return summary
        import finding_ledger
        path = finding_ledger.ledger_path()
        if path is None:
            summary["off_reason"] = "no ledger path (agent unset, ledger off, or a test run)"
            return summary
        doc, problem = finding_ledger.load(path)
        if problem:
            _crumb("%s -- every finding prints in full this run" % problem)
        bound = finding_ledger.max_age_hours()
        runs = finding_ledger.max_collapsed_runs()
        # A HOLDING finding () has nothing to disposition, so it stays out of the
        # ledger: no row to collapse, no fingerprint for a `--dispose` to attach to, and no
        # share of the counts below.
        rows = [f for f in report["findings"] if not f.get("holding")]
        states = finding_ledger.classify(rows, doc, max_age_h=bound, max_runs=runs)
        for f, st in zip(rows, states):
            if st["state"] in ("unchanged", "changed", "expired"):
                f["ledger"] = st
        summary.update(enabled=True, max_age_h=bound, max_runs=runs,
                       unchanged=sum(1 for s in states if s["state"] == "unchanged"),
                       fingerprinted=sum(1 for s in states if s["state"] != "no-fp"),
                       refuses=sorted({finding_ledger.finding_key(f)
                                       for f, s in zip(rows, states) if s["state"] == "no-fp"}))
    except Exception as exc:
        for f in report.get("findings", []):
            f.pop("ledger", None)
        _crumb("ledger unavailable (%s: %s) -- every finding prints in full"
               % (type(exc).__name__, str(exc)[:120]))
        return {"enabled": False, "error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}
    if write:
        # A failed WRITE does not unsay the classification above: the rows it
        # produced are true. It only means --dispose has nothing fresh to attach to.
        try:
            finding_ledger.record_run(
                doc, rows, report["checked_at"], states=states,
                others=[finding_ledger.finding_key(r) for r in
                        [f for f in report["findings"] if f.get("holding")]
                        + report.get("blind", []) + report.get("held", [])])
            finding_ledger.save(path, doc)
            summary["recorded"] = True
        except Exception as exc:
            summary["recorded"] = False
            _crumb("ledger not written (%s: %s) -- --dispose has nothing from this run to attach to"
                   % (type(exc).__name__, str(exc)[:120]))
    return summary


def _finding_line(f):
    """One FINDINGS row. A finding still matching its recorded disposition is one
    `UNCHANGED` line carrying the stored reason; one that was dispositioned and then
    moved or aged out prints in full WITH what it was last dispositioned as, because
    that is the best starting point for the new disposition."""
    base = "%s/%s: %s" % (f["stage"], f["name"], f["detail"])
    led = f.get("ledger") or {}
    state = led.get("state")
    if state == "unchanged":
        return ("  ▸ UNCHANGED %s -- since %s (%s h ago; collapsed entry %d of %d), "
                "dispositioned: %s" % (base, led.get("disposed_at"), led.get("age_h"),
                                       led.get("collapsed", 0) + 1, led.get("max_runs"),
                                       led.get("reason")))
    if state in ("changed", "expired"):
        why = ("its content changed" if state == "changed" else
               "the record is past its bound" if led.get("why") == "age" else
               "it has been collapsed for %d entries running -- read it again before "
               "you re-disposition it" % led.get("collapsed", 0))
        return "  ▸ %s  [last dispositioned %s (%s h ago): %s -- %s]" % (
            base, led.get("disposed_at"), led.get("age_h"), led.get("reason"), why)
    return "  ▸ %s" % base


def _emit(report, as_json):
    if report.get("error"):
        print(f"[iteration-open] {report['error']}", file=sys.stderr)
    if as_json:
        print(json.dumps(report, ensure_ascii=False))
        return

    # (1) Per-stage rc table FIRST. A stage that did not run must be visible
    # before any findings are read (guard-1760).
    print("STAGE                 rc   elapsed   note")
    for s in report.get("stages", []):
        rc = "-" if s.get("rc") is None else str(s["rc"])
        print("%-20s %4s %7sms   %s" % (
            s["key"], rc, s.get("elapsed_ms", "?"), s.get("note", "")))

    cov = report.get("coverage") or {}
    if cov:
        print("\nCOVERAGE: %d/%d tier-table lanes dispatched (%s); %d not yet wired"
              % (cov.get("wired_count", 0), cov.get("table_rows", 0),
                 cov.get("stage", ""), cov.get("not_yet_wired_count", 0)))

    pm = report.get("phase_marker") or {}
    if pm.get("status") == "failed":
        print("PHASE MARKER: the %s start was NOT written (%s). Write it: bash "
              "core/scripts/execution-diary.sh phase-start %s" % (_PHASE0, pm.get("error"), _PHASE0))
    elif pm.get("status") == "already-open":
        print("PHASE MARKER: the %s start of %s is still open; not written again."
              % (_PHASE0, pm.get("at")))
    elif pm.get("status") == "observer":
        print("PHASE MARKER: not written -- this session is an observer beside the runner.")

    met = report.get("meter") or {}
    if met.get("start") == "skipped-worker-body":
        print("METER: stamps SKIPPED — worker Body. The state file is agent-wide "
              "and syncable, and `end` unlinks it, so writing it here would "
              "destroy the reducer's in-flight meter session cross-box. "
              "precheck-gap-check is a REDUCER-side measurement.")

    # (2) FINDINGS ONLY — silent for clean lanes. A HOLDING finding () is a mechanism
    # working as designed: it prints under its own heading below and never counts here.
    findings = [f for f in report.get("findings", []) if not f.get("holding")]
    holding = [f for f in report.get("findings", []) if f.get("holding")]
    blind = report.get("blind", [])
    if findings or blind:
        print("\nFINDINGS")
        for f in findings:
            print(_finding_line(f))
        led = report.get("ledger") or {}
        if findings and led.get("enabled"):
            # The ledger's own positive control: "0 of N carry a fingerprint" says the
            # fingerprint path is dead, which would otherwise read as "no dispositions".
            print("  ledger: %d of %d finding(s) carry a fingerprint; %d unchanged since a "
                  "recorded disposition" % (led.get("fingerprinted", 0), len(findings),
                                            led.get("unchanged", 0)))
        for b in blind:
            print("  ▸ BLIND %s/%s: %s" % (b["stage"], b["name"], b["reason"]))
            for lane in b.get("lanes", []):
                runs = ("" if lane["invocations"] == 1
                        else " (%d of %d runs)" % (lane["executed"], lane["invocations"]))
                print("      lane %s: %s%s" % (lane["lane"], lane["status"], runs))
            if "lanes_unknown" in b:
                print("      lanes unknown: %s" % b["lanes_unknown"])

    if holding:
        print("\nHOLDING (a mechanism working as designed: no action is available on these now; "
              "printed every entry so a change shows, and counted out of the findings that "
              "need disposition)")
        for f in holding:
            print("  ▸ %s/%s: %s -- holding: %s" % (f["stage"], f["name"], f["detail"],
                                                    f["holding"]))

    # HELD lanes are registered, named and deliberately not run (a standing decision
    # with its reason); they stay out of `blind` so one held lane does not make every
    # run read "UNREACHABLE", but they are printed every time (guard-1760).
    held = report.get("held", [])
    if held:
        print("\nHELD BY DECISION (registered, named, did not run)")
        for h in held:
            print("  ▸ %s/%s: %s" % (h["stage"], h["name"], h["reason"]))

    # (3) Selection candidates.
    for g in report.get("given_back") or []:
        print("\n[iteration-open] %s (%s): %s, %s" % (
            g["goal_id"], g["source"], g["why"], "and its claim could not be given back (%s)." % g["error"] if g["error"] else
            "so its claim was given back and the selector offers it again%s." % (" from %sZ" % g["until"] if g["until"] else "")))
    cands = report.get("candidates")
    held_goal = report.get("held_goal")
    body_rest = None
    if held_goal:
        print("\nSELECTION: NOT RUN: this session still holds %s (%s queue)%s"
              % (held_goal["goal_id"], held_goal["source"], _body_owes()))
    if cands is not None:
        resting = cands.get("count") == 0 or bool(cands.get("waits"))
        owes = _body_owes(resting)
        body_rest = _body_rest(cands.get("waits")) if resting else None
        if body_rest:
            # : a character's Mind rests while nothing is offered, also when each goal left is blocked: the
            # all-blocked handler files new goals and buys research. Run 5's Mind made 29 passes in ten minutes over "0
            # candidate(s); top: (none)", the one line of this report it read. What the body is owed comes first. A goal
            # that only waits for its aspire's entry is named by its id alone, so that the call stays within that line's cut.
            print("\nSELECTION: %s candidate(s); top: %s%s; %s%s"
                  % (cands["count"], "%s (its aspire waits)" % cands["waits"] if cands.get("waits") else "(none)",
                     owes, ("then " if owes else "") + body_rest[1], _blocked_words(cands)))
        elif cands.get("all_blocked"):
            # Every goal is blocked. Surface the routing information the
            # all-blocked handler needs (blocked_count / by_reason) instead of
            # printing "0 candidate(s); top: (none)", which reads as a quiet
            # nothing-to-do and hides the fact that the queue is wedged.
            by_reason = cands.get("by_reason") or {}

            def _n(v):
                return v.get("count", 0) if isinstance(v, dict) else (v or 0)

            # Sort by count so the 5 shown are the LARGEST reasons, not the
            # first 5 in dict order -- and say so when the rest are elided. A
            # silently-truncated list reads as the complete picture, which is
            # exactly wrong when the operator is deciding how a wedged queue
            # got that way.
            ordered = sorted(by_reason.items(), key=lambda kv: -_n(kv[1]))
            shown, rest = ordered[:5], ordered[5:]
            top_reasons = ", ".join("%s=%s" % (k, _n(v)) for k, v in shown) \
                or "(none reported)"
            if rest:
                top_reasons += " (+%d more reason(s) not shown)" % len(rest)
            print("\nSELECTION: ALL BLOCKED — %s blocked goal(s); by_reason: %s%s"
                  % (cands.get("blocked_count", "?"), top_reasons, owes))
            print("[iteration-open] every goal is blocked — route to the "
                  "all-blocked handler (Skill(aspirations-all-blocked)), not to "
                  "a claim.")
        elif cands.get("error"):
            # NEVER RENDER AN UNREAD STAGE AS A CANDIDATE COUNT ().
            # `count` is None on every _selection() error path -- deliberately,
            # so a failed measurement stays distinguishable from a measured
            # zero -- but `.get("count", "?")` returns that None rather than
            # the "?" default (the key is PRESENT), so the format string
            # rendered it as `SELECTION: None candidate(s); top: (none)`: a
            # line whose shape says "the selector ran and there is no work".
            # The MEASURED zero still prints its `0 candidate(s)` in the
            # branch below and MUST keep doing so -- that is the positive
            # control this branch is defined against (guard-4166), not a case
            # to fold in here.
            print("\nSELECTION: BLIND%s -- the selector stage did not return: %s"
                  % (owes, cands["error"]))
            print("[iteration-open] the candidate list is UNMEASURED, not "
                  "empty. Do NOT read it as 'no work' and do NOT route to the "
                  "all-blocked handler. Re-run goal-selector.sh directly -- "
                  "raising the bound if it timed out (it is O(queue size)) -- "
                  "before disposing anything.")
        else:
            top = cands.get("top") or "(none)"
            print("\nSELECTION: %s candidate(s); top: %s%s%s"
                  % (cands.get("count", "?"), top,
                     _body_next_due() if cands.get("count") == 0 else "", owes))
            # PREMISE-SUPERSESSION CHECK on the top candidate (gap-142, satisfied
            # by extension rather than by SKILL.md #130 against a 100-skill cap).
            # Placed HERE for the reason the medium-battery comment above gives:
            # prose and a `Bash:` line are the same enforcement class, so the only
            # remedy that changes WHO executes it is a call inside a script the
            # flow already runs. A goal's cited measurement is a premise with an
            # expiry; this surfaces the citations and their age at the one moment
            # the reader is deciding whether to claim.
            # FAIL-OPEN by contract: loop entry must never break on this.
            m = re.match(r'\s*(g-\d+-\d+)', str(top))
            if m:
                try:
                    r = subprocess.run(
                        [sys.executable,
                         str(SCRIPT_DIR / "premise_supersession_check.py"),
                         m.group(1), "--json", "--root", str(PROJECT_ROOT)],
                        capture_output=True, text=True, timeout=45)
                    # A NON-ZERO CHILD IS A FAILURE THE PARENT MUST VOICE
                    # ( fresh-eyes F-001). The child is LOUD BY
                    # CONTRACT — on any load failure it writes its diagnostic to
                    # STDERR and exits 2 with stdout EMPTY. Gating only on
                    # `stdout.strip()` therefore printed NOTHING on every such
                    # failure, and the `except` below never fires because
                    # subprocess.run itself succeeded. That is byte-identical to
                    # a dead call site — the precise failure this whole advisory
                    # exists to prevent, reproduced in its own caller. It is not
                    # hypothetical: the child's bare-`.sh` argv[0] (F-002, fixed
                    # alongside) makes rc=2 the PERMANENT state on any box where
                    # Windows CreateProcess cannot exec a shell script.
                    if r.returncode not in (0, 1) or not r.stdout.strip():
                        why = (r.stderr or "").strip().splitlines()
                        print("[premise-supersession] check FAILED (rc=%s) — the top "
                              "candidate's premise is UNVERIFIED, not clean.%s"
                              % (r.returncode,
                                 ("  " + why[0]) if why else ""))
                    else:
                        d = json.loads(r.stdout)
                        if d.get("verdict") == "RE-MEASURE-BEFORE-EXECUTING":
                            print("[premise-supersession] %s: filed %s (%sd ago) with "
                                  "%d cited measurement(s) — RE-MEASURE BEFORE EXECUTING."
                                  % (d["goal_id"], d.get("filed") or "?",
                                     d.get("age_days"), d["cited_measurement_count"]))
                            for c in d["cited_measurements"][:6]:
                                print("    cites: %s" % c)
                            if d.get("commits_touching_named_paths_since_filing"):
                                print("    %d commit(s) touched its named paths since "
                                      "filing — may already be remediated."
                                      % len(d["commits_touching_named_paths_since_filing"]))
                        elif d.get("own_record_fields_present"):
                            print("[premise-supersession] %s carries %s — read it before "
                                  "any scope reasoning (guard-2803)."
                                  % (d["goal_id"],
                                     ", ".join(d["own_record_fields_present"])))
                        else:
                            # THE QUIET BRANCH IS PRINTED ON PURPOSE ().
                            # Without this line the clean case emits nothing, which is
                            # byte-identical to the block never executing — and the
                            # handler below is fail-open, so a dead call site produces
                            # no error either. Measured: on the first live --apply entry
                            # after wiring, the top candidate was 0d old with no
                            # outcome_note, both branches above were correctly silent,
                            # and there was no way to tell working from dead. An
                            # advisory built to fight "green is its only observable
                            # state" must not itself have only one observable state.
                            print("[premise-supersession] %s: %dd old, %d cited "
                                  "measurement(s), no prior execution note — nothing to "
                                  "re-measure." % (d["goal_id"], d.get("age_days") or 0,
                                                   d.get("cited_measurement_count", 0)))
                except Exception as e:
                    # FAIL-OPEN, NOT SILENT. A bare `pass` here already hid one
                    # real defect during authoring (a missing import raised
                    # NameError and the check simply never fired, with green as
                    # its only observable state — guard-1977). Behaviour stays
                    # fail-open: loop entry is never blocked. But say so.
                    print("[premise-supersession] check did not run (%s: %s) — "
                          "the top candidate's premise is UNVERIFIED, not clean."
                          % (type(e).__name__, str(e)[:120]))

    # (4) The imperative, mirroring iteration-close's ═══ ITERATION COMPLETE ═══.
    n_find = len(findings)      # not HOLDING: the findings a disposition can still apply to
    n_hold = len(holding)
    # A finding still matching its recorded disposition () is printed, but
    # it is not OPEN: the verdict counts what still needs a decision.
    n_open = sum(1 for f in findings if (f.get("ledger") or {}).get("state") != "unchanged")
    comp = report.get("completeness")
    if n_find == 0 and n_hold == 0 and comp == "complete":
        verdict = "no findings; all dispatched lanes clean"
    elif n_find == 0 and n_hold == 0:
        # guard-4093: this sentence must NOT read like an all-clear.
        verdict = ("NO FINDINGS REACHED — %d stage(s)/lane(s) blind, so this is "
                   "UNREACHABLE, not clean" % len(blind))
    elif n_find == 0:
        # Only HOLDING rows (). "No findings" would be false and "clean" worse: say what
        # is there, and keep guard-4093's blind clause.
        verdict = "no finding needs disposition; %d holding (no action available now)" % n_hold
        if comp != "complete":
            verdict += ("; %d stage(s)/lane(s) blind, so the rest is UNREACHABLE, not clean"
                        % len(blind))
    elif n_open == 0:
        verdict = "no new findings; %d unchanged since a recorded disposition" % n_find
        if comp != "complete":
            # guard-4093 again: "no new" must not read like an all-clear either.
            verdict += ("; %d stage(s)/lane(s) blind, so the rest is UNREACHABLE, not clean"
                        % len(blind))
    elif n_open < n_find:
        verdict = ("%d finding(s) need disposition; %d more unchanged since a recorded "
                   "disposition" % (n_open, n_find - n_open))
    else:
        verdict = "%d finding(s) need disposition" % n_find
    if n_hold and n_find:
        verdict += "; %d holding (no action available now)" % n_hold

    print("\n[iteration-open] ═══ ITERATION OPEN ═══ (%s)" % verdict)
    # Name the residue, ABOVE the imperative. The imperative must remain the
    # LAST line (test_terminal_line_is_the_next_action_imperative pins it as
    # the line that survives summarization), so this states what did not run
    # without displacing what to do next.
    #
    # It does not ASK for anything. This line does not ASK for anything -- asking is what
    # failed for 208h (guard-399 amendment 2: re-wording an instruction does not
    # change who executes it), and the tiers above now run without being asked.
    # What it prevents is the reader concluding, from an imperative that mentions
    # only SELECTION, that loop entry is COMPLETE. It is not whenever a tier-table
    # lane is still unwired: a reader who wants those lanes must invoke them
    # deliberately (guard-1760 -- report what did NOT run).
    unwired = (cov or {}).get("not_yet_wired_count")
    if unwired:
        print("[iteration-open] NOT COVERED BY THIS ENTRY: %d tier-table lane(s) "
              "remain unwired. They did not run and nothing "
              "above reflects them — `--dry-run` lists them by name." % unwired)
    # Whether the precheck SKILL is in the chain at all is the verdict's call
    # (), and the loop digest says so: two surfaces that name one chain
    # must name the SAME chain (rb-10068; the digest side is pinned by
    # test_the_digest_defers_the_precheck_skill_to_the_printed_verdict). A worker
    # Body has no verdict and no precheck leg.
    ps = report.get("precheck_skill")
    if ps:
        print("[iteration-open] PRECHECK-SKILL: %s — %s"
              % (ps["verdict"], "; ".join(ps["reasons"])))
    if ps and ps["verdict"] == "required":
        precheck_leg = ("PRECHECK-SKILL is required (reasons above): run Phase "
                        "0-1: Skill(aspirations-precheck) for the residue the "
                        "tier table does not hold — it does NOT re-run the "
                        "lanes this entry ran. THEN ")
    elif ps:
        precheck_leg = ("PRECHECK-SKILL says skip: do NOT load "
                        "Skill(aspirations-precheck) this iteration. THEN ")
    else:
        precheck_leg = "THEN "
    # A no-op is recorded where the next entry can see it (). Offered only
    # when the ledger is on and something is still open: a worker's entry has no ledger.
    # And only for what --dispose takes: a finding without a fingerprint takes no record, and
    # in a small world the open ones are often all of that kind ().
    led = report.get("ledger") or {}
    refuses = led.get("refuses") or []
    bare = [k for k in refuses if not k.startswith(_ENTRY_CHECKS)]
    dispose_leg = ""
    if led.get("enabled") and n_open:
        takes_none = all("%s/%s" % (f["stage"], f["name"]) in refuses for f in findings
                         if (f.get("ledger") or {}).get("state") != "unchanged")
        if not takes_none:
            dispose_leg = ("A no-op is recorded with `bash core/scripts/iteration-open.sh "
                           "--dispose '<stage>/<name>=<reason>'`: the next entry then prints "
                           "that finding as one UNCHANGED line while its content holds, for "
                           "at most %d entries or %g h. " % (led["max_runs"], led["max_age_h"]))
        if takes_none and bare == refuses:
            dispose_leg = ("None of the open ones takes a record (no fingerprint), so a no-op "
                           "on one needs no command. ")
        elif bare:
            dispose_leg += ("These take no record (no fingerprint), so a no-op on one "
                            "needs no command: %s. " % ", ".join(bare))
    # A HOLDING row asks for nothing (). Said once, and only when one printed, so the
    # imperative stays byte-identical on an entry without any.
    hold_leg = ("HOLDING rows above need no disposition: no action is available on them now. "
                if holding else "")
    medium_leg = _medium_kill_leg(blind)
    # The chain below MUST name Skill(aspirations-select) between the precheck
    # tail and Skill(aspirations-execute). Until 2026-09-03 it read "claim from
    # SELECTION and enter execution — Skill(aspirations-execute)", and a reducer
    # read SELECTION as the candidates printed above: measured on a downstream
    # deployment, 6 consecutive precheck-led iterations with 0 select
    # invocations, while 5 findings tagged insight_trigger +
    # requires_action_by:<it> sat unread — the directive ack/honor, the
    # insight-trigger scan, self-abstention and the deviation check live ONLY in
    # aspirations-select (Phase 2.07 / 2.55 / 2.94), so skipping the Skill
    # skips all four, silently. test_iteration_open pins the order.
    # The one entry without them is the rest of a character's Mind (): with
    # nothing offered, the digest's branch for an empty queue would file new goals.
    if held_goal:
        select_leg = ("RESUME %(goal_id)s: this session claimed it before and it is still open, so no Skill(aspirations-select), "
                      "no goal-selector.sh and no new claim. Read its record (`bash core/scripts/aspirations-query.sh --goal-field "
                      "id %(goal_id)s --full`), see what of it is already done, and go on with the rest: "
                      "Skill(aspirations-execute). Only if it cannot go on now, give it back (`bash core/scripts/"
                      "aspirations-release.sh --source %(source)s %(goal_id)s`) and run this script again: it then selects."
                      % held_goal)
    elif body_rest:
        select_leg = ("Phase 2: the selector offers nothing" + (" but the goal whose aspire waits" if cands.get("waits") else "")
                      + ", so this round is a rest, with no "
                      "Skill(aspirations-select) and no Skill(aspirations-execute). "
                      + ("First run `bash core/scripts/body-manners.sh act` and do what it prints. Then run "
                         if owes else "Run ")
                      + body_rest[0] + ": it waits inside the call until a goal comes due or a wake ends it. When it "
                      "returns, go into the next round: Skill('aspirations') with args='loop'.")
    else:
        select_leg = ("Phase 2: Skill(aspirations-select) — the candidates printed above "
                      "are its INPUT, not a substitute: directive ack/honor, the "
                      "insight-trigger scan of the findings board, self-abstention and the "
                      "deviation check run ONLY inside that Skill, and claiming the top "
                      "candidate here skips all four. Only after select returns a goal, "
                      "enter execution — Skill(aspirations-execute). A worker Body runs NO "
                      "precheck tail and NO select: dispose, then worker-loop Phase 2 CLAIM.")
    print("[iteration-open] NEXT ACTION REQUIRED: dispose the findings above "
          "(each becomes a goal, a defer, or an explicit no-op). " + dispose_leg + hold_leg +
          "This entry ran "
          "the always-run, medium AND deferrable tiers, so there is no table-lane "
          "tail to resume; a BLIND or DROPPED lane above falls back to its "
          "tier-table Invocation (g-115-8001). " + medium_leg + precheck_leg + select_leg)


def _give_back(runner):
    """Give back this Mind's claim on each goal whose last try is over without a proof (body_manners.py left_claims), so that the
    selector, asked next, offers it again. [{"goal_id", "source", "why", "until", "error"}]; [] for every Mind that is not one
    character's, for a worker Body, and on a failed read: the round goes on as before."""
    try:
        import body_manners
        from _paths import AGENT_DIR, WORLD_DIR
        left = body_manners.left_claims(AGENT_DIR, WORLD_DIR) if body_manners.rests() and not _is_worker_body() else []
    except Exception:  # noqa: BLE001 - the round is never broken by this read
        return []
    given = []
    for source, goal_id, why, until in left:
        rc, _out, _ms, err = runner(["aspirations-release.sh", "--source", source, goal_id, "--no-announce"], _STAGE_TIMEOUT_S)[:4]
        given.append({"goal_id": goal_id, "source": source, "why": why, "until": until, "error": err or (f"rc={rc}" if rc else None)})
    return given


def _held_goal():
    """The goal this session claimed and has not finished, {"goal_id", "source"}, or None ().

    A compaction sends the loop back here in the middle of a goal. The selector offers no claimed goal, so ranking anew
    dropped the one in hand, and it stayed claimed and unfinished for the rest of the run: on 2026-12-25 a member's first
    goal was claimed 15 s before a compaction and never taken up again. Positive evidence only: the iteration checkpoint
    names the goal, and its record is live, claimed by THIS session and not deferred. A worker Body has a loop of its own.
    A goal whose own aspire waits is left to the rest of a character's Mind. Any doubt or failed read means selecting."""
    import importlib.util
    import os
    try:
        if _is_worker_body():
            return None
        from _paths import AGENT_DIR, WORLD_DIR, agent_state_dir
        from _executing_goal import read_reducer_sid
        spec = importlib.util.spec_from_file_location("postcompact_restore", SCRIPT_DIR / "postcompact-restore.py")
        restore = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(restore)
        anchor = restore._read_iteration_checkpoint() or {}
        goal_id, source = anchor.get("goal_id"), anchor.get("source")
        sid = (os.environ.get("MIND_SID") or "").strip() or read_reducer_sid(agent_state_dir(AGENT_DIR.name))
        if not goal_id or source not in ("world", "agent") or anchor.get("cross_agent_owner") or not sid:
            return None
        live = restore._goal_live_status(goal_id, source)
        if (live["status"] not in ("pending", "in-progress") or live["claimed_by_sid"] != sid or live["defer_reason"]):
            return None
        import body_manners
        if body_manners.rests() and goal_id in [w[1] for w in body_manners.open_waits(AGENT_DIR, WORLD_DIR, None, body_manners._now())]:
            return None
        return {"goal_id": goal_id, "source": source}
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - loop entry is never blocked by this read
        _crumb(f"held goal not read ({type(exc).__name__}: {str(exc)[:120]}); selecting")
        return None


def _selection(runner):
    """goal-selector.sh candidates. Its wrapper already fails LOUD on the
    g-115-6146 silent-empty signature, so an empty stdout here is its error, not
    a legitimate 'no candidates' -- do not paper over it."""
    # Defensive unpack: _run_bash yields 5 slots (the 5th is the selector's own
    # stderr, see its docstring), injected runners in tests the historical 4.
    _res = runner(["goal-selector.sh"], _STAGE_TIMEOUT_S)
    rc, out, _ms, err = _res[:4]
    sel_stderr = _res[4] if len(_res) > 4 else ""
    if err is not None:
        return {"count": None, "top": None, "error": err}
    # RAN AND FAILED is its own case, checked BEFORE the parse. A non-zero selector
    # prints nothing on stdout, so falling through to json.loads reported every
    # failure as "unparseable selector output" -- true of the bytes, silent on the
    # cause. The selector's stderr carries the cause and, for a world that was
    # never initialized (rc=10), the remedy; 800 chars keeps both its state line
    # and its remedy line, where the sibling battery's 300 would keep only one.
    if rc not in (0, None):
        tail = (sel_stderr or "").strip()[-800:]
        reason = f"goal-selector.sh exited rc={rc} (stage cap {_STAGE_TIMEOUT_S}s)"
        if tail:
            reason += f" | selector stderr: {tail}"
        return {"count": None, "top": None, "error": reason}
    try:
        d = json.loads(out)
    except Exception as exc:
        return {"count": None, "top": None, "error": f"unparseable selector output: {exc}"}
    # goal-selector cmd_select emits TWO legitimate top-level shapes. Normal case:
    # a bare LIST of ranked candidates. ALL-BLOCKED case: a DICT carrying
    # all_blocked/blocked_count/by_reason (goal-selector.py cmd_select, the
    # collect_blocked branch). Rejecting the dict made this stage report an ERROR
    # in exactly the state whose signal the iteration most needs -- every goal
    # blocked -- and the all-blocked routing information was discarded with it
    # (; settled as a legitimate branch, NOT producer drift, by
    # ). Shape check precedes any type-specific .get() call (guard-3075).
    #
    # count 0 here is a MEASURED zero (the selector ran and found no eligible
    # candidates), and it must stay distinguishable from the count None returned
    # on every error path above and below -- a failed measurement is not a
    # measurement of zero (guard-1091). That is why this branch sets count and
    # never sets "error".
    if isinstance(d, dict) and d.get("all_blocked"):
        cands = d.get("candidates") or []
        return {
            "count": len(cands),
            "top": None,
            "all_blocked": True,
            "blocked_count": d.get("blocked_count"),
            "by_reason": d.get("by_reason"),
        }
    if not isinstance(d, list):
        # Still an error for genuinely unexpected shapes -- a dict WITHOUT
        # all_blocked is not a shape either producer branch emits.
        return {"count": None, "top": None, "error": f"expected a list, got {type(d).__name__}"}
    top = d[0] if d else None
    # Index 0 may be a deliberate HOIST rather than the argmax: three lanes in
    # goal-selector.py promote one goal to the head, each stamping its own marker
    # key on it (guard-5135; core/config/rationale/selector-index-0-is-a-hoist.md).
    # Rendering only goal_id/score made a hoist and a true argmax BYTE-IDENTICAL on
    # this line, so a reader who noticed the divergence could only tell them apart
    # by sampling across iterations -- and the drain lane is rate-limited by a
    # counter that EVERY goal-selector.sh invocation mutates (guard-2331,
    # invocations_since_pick vs k in drain-lane-state.json), so that sampling
    # perturbs the very thing it measures. The marker answers it in ONE draw; an
    # absent marker is equally a reading (index 0 IS the argmax). .
    hoist = next((m for m in ("drain_lane_pick", "strategic_focus_pick",
                              "reducer_only_pick") if top and top.get(m)), None)
    return {
        "count": len(d),
        "top": ("%s (%.2f)%s %s" % (top.get("goal_id"), top.get("score", 0.0),
                                    (" [HOIST: %s]" % hoist) if hoist else "",
                                    str(top.get("title", ""))[:70])) if top else None,
        "waits": _only_the_wait(d),
    }


def _only_the_wait(rows):
    """The id of the first row, when the selector offers a character's Mind only goals whose own aspire waits (body_manners.py
    only_the_wait), else None: also for every other Mind, and on a failed read."""
    try:
        import body_manners
        from _paths import AGENT_DIR, WORLD_DIR
        return rows[0]["goal_id"] if body_manners.rests() and body_manners.only_the_wait(AGENT_DIR, WORLD_DIR, rows) else None
    except Exception:  # noqa: BLE001 - the line is never broken by this read
        return None


def _body_rest(waits=None):
    """(call, line) of the rest a character's Mind takes while nothing is offered (body_manners.py rest), counted from the
    moment it is printed; None for every other Mind (body_manners.py rests), for a worker Body, which has a loop of its own, on
    a failed read, and when the wait of the goal `waits` ended after the selector ran: that goal is on offer again."""
    try:
        import body_manners
        from _paths import AGENT_DIR, WORLD_DIR
        if not body_manners.rests() or _is_worker_body():
            return None
        if waits and waits not in [goal_id for _, goal_id, _ in body_manners.open_waits(AGENT_DIR, WORLD_DIR, None, body_manners._now())]:
            return None
        return body_manners.rest(AGENT_DIR, WORLD_DIR)
    except Exception:  # noqa: BLE001 - the line is never broken by this read
        return None


def _body_next_due():
    """"; next due: ..." for a measured zero in a Mind with a body that does not rest (), else "": it then has no
    reason to open its own queue file to learn why nothing is offered. A rest's own line says it (body_manners.py rest)."""
    try:
        import body_manners
        from _paths import AGENT_DIR, WORLD_DIR
        due = body_manners.next_due(AGENT_DIR, WORLD_DIR) if body_manners.body_present() else None
        return "; next due: %s at %sZ" % (body_manners.named_goals([due[1:]]), body_manners._iso(due[0])) if due else ""
    except Exception:  # noqa: BLE001 - the line is never broken by this read
        return ""


def _blocked_words(cands):
    """"; blocked: 2 (deferred=1, dependency=1)" for the goals a rest leaves behind it, else ""."""
    counts = {reason: n.get("count", 0) if isinstance(n, dict) else n for reason, n in (cands.get("by_reason") or {}).items()}
    words = ", ".join("%s=%s" % (reason, n) for reason, n in sorted(counts.items(), key=lambda kv: -(kv[1] or 0)) if n)
    return "; blocked: %s (%s)" % (cands.get("blocked_count", "?"), words) if words else ""


def _body_owes(resting=False):
    """" | body owes: ..." for the SELECTION line of a Mind that has a body and is owed something, else "" (): the one
    line every cut of this report keeps. A Mind without a body gets the same bytes as before; a failed read says nothing."""
    try:
        import body_manners
        if not body_manners.body_present():
            return ""
        from _paths import AGENT_DIR
        words = body_manners.owes(AGENT_DIR, resting=resting)
    except Exception:  # noqa: BLE001 - the line is never broken by this read
        return ""
    return " | " + words if words else ""


def run(as_json=False, apply=False, runner=None, md_path=None, marker=None) -> int:
    """Run every wired stage under the meter; report rc table, findings, candidates.
    `marker` is the result of _phase_marker() when --phase-marker wrote it first."""
    runner = runner or _run_bash
    report = {
        "checked_at": _now_iso(),
        "mode": "apply" if apply else "dry_run",
        "stages": [],
        "findings": [],
        "blind": [],
        "held": [],
    }
    if marker is not None:
        report["phase_marker"] = marker
    errors = []

    try:
        rows = parse_tier_table(md_path)
        report["coverage"] = _coverage(rows)
    except Exception as exc:
        # A registry we cannot read is BLIND, never empty.
        report["coverage"] = None
        errors.append(f"tier_table: {exc}")
        report["blind"].append({
            "stage": "tier-table", "name": "lane-registry", "reason": str(exc),
        })

    # Recorded, not discarded: a skipped meter must be VISIBLE in the report, or
    # a reader cannot tell "stamps written" from "stamps deliberately not written"
    # (guard-1760 — a battery that reports only what it did is the blind spot).
    run_start_ms = int(time.time() * 1000)
    report["meter"] = {"start": _meter("start", runner)}

    saved_path, closes, saved_age, saved = _saved_checks(apply)
    outputs = {}
    for stage in STAGES:
        argv = [stage["script"], *stage["args"]]
        if apply and stage["apply_flag"]:
            argv.append("--apply")
        _crumb(f"-> {stage['key']}")
        _mark_in_flight(stage["key"])
        if stage["key"] in saved:
            rc, out, ms, err = 0, saved[stage["key"]], 0, None
        else:
            rc, out, ms, err = runner(argv, _STAGE_TIMEOUT_S)[:4]  # 5th slot unused here
        _crumb(f"   {stage['key']} done rc={rc} {ms}ms")
        _mark_in_flight("")
        row = {"key": stage["key"], "rc": rc, "elapsed_ms": ms, "note": stage["note"]}

        if err is not None:
            row["note"] = err
            blind_row = {"stage": stage["key"], "name": stage["script"], "reason": err}
            if stage["key"] == _MEDIUM_STAGE_KEY and rc == 124:
                # The battery outlives this kill, so name what its meter rows show
                # instead of leaving the whole stage unknown ().
                blind_row.update(_medium_kill_split(report["meter"]["start"], run_start_ms))
            report["blind"].append(blind_row)
            errors.append(err)
            report["stages"].append(row)
            continue

        try:
            payload = json.loads(out)
        except Exception as exc:
            # Unparseable output is BLIND, never clean — the battery broke or
            # changed shape, and either way its findings were not seen.
            reason = f"unparseable output (rc={rc}): {exc}"
            row["note"] = reason
            report["blind"].append({
                "stage": stage["key"], "name": stage["script"], "reason": reason,
            })
            errors.append(f"{stage['key']}: {reason}")
            report["stages"].append(row)
            continue

        report["findings"].extend(_findings_from(stage["key"], payload))
        blind = _blind_from(stage["key"], payload)
        report["blind"].extend(blind)
        if stage["key"] in saved:
            row["note"] = (f"NOT RUN AGAIN: no goal closed since it ran {saved_age:.0f} min ago; "
                           "what it found then is repeated below")
        elif stage["key"] in _SAVED_STAGES and rc == 0 and not blind \
                and isinstance(payload, dict) and not payload.get("skipped"):
            outputs[stage["key"]] = out
        report["held"].extend(_held_from(stage["key"], payload))
        if isinstance(payload, dict) and payload.get("skipped"):
            # A battery that REFUSED to run (a worker Body) says so in its stage row.
            row["note"] = "SKIPPED — " + str(payload["skipped"])[:120]
        report["stages"].append(row)

    if not saved:
        _save_checks(saved_path, closes, outputs)

    # SELECTION IS A STAGE AND WAS NEVER IN THE STAGE TABLE (). It runs
    # here, outside the STAGES loop, and _selection() takes the runner's elapsed_ms
    # only to discard it — so the table a reader consults to judge headroom omitted
    # the single most expensive thing the run does. Measured on a fleet box 2026-08-31:
    # 68,205 ms wall against a 42,190 ms table sum, i.e. 26,015 ms — 38% of the run
    # — invisible; goal-selector.sh alone timed 23,442 ms as the positive control.
    # Anyone sizing a timeout off the table therefore under-shoots by more than a
    # third, which is precisely how a 110s bound was chosen for a run that cannot
    # fit in it on a slower box. Timed here rather than inside _selection so its
    # five return paths stay untouched.
    _sel_t0 = time.perf_counter()
    _crumb("-> selection (goal-selector.sh)")
    _mark_in_flight("selection")
    if apply:
        report["given_back"] = _give_back(runner)
    report["held_goal"] = held_goal = _held_goal()   # after the give-back: a claim given back is not held
    report["candidates"] = None if held_goal else _selection(runner)
    _sel_ms = int((time.perf_counter() - _sel_t0) * 1000)
    if not held_goal:
        report["candidates"]["elapsed_ms"] = _sel_ms
    report["stages"].append({
        "key": "selection",
        "rc": 1 if not held_goal and report["candidates"].get("error") else 0,
        "elapsed_ms": _sel_ms,
        "note": ("NOT RUN: this session still holds %s" % held_goal["goal_id"] if held_goal
                 else "goal-selector.sh candidates (outside the STAGES registry)"),
    })
    _crumb(f"   selection done {_sel_ms}ms")
    _mark_in_flight("")
    if not held_goal and report["candidates"].get("error"):
        errors.append("selector: " + report["candidates"]["error"])
        # A SELECTOR THAT COULD NOT BE READ IS A BLIND STAGE, NOT A QUIET
        # QUEUE (). Selection runs OUTSIDE the STAGES loop, so
        # nothing routes it through _blind_from() and report["blind"] stayed
        # empty on every selector failure -- which meant the guard-4093 line
        # below read completeness=complete off that empty list while the
        # single most decisive stage of the run never returned. Measured
        # 2026-09-09 (foxtrot, laptop-host): a 180s rc=124 printed
        # `SELECTION: None candidate(s); top: (none)` beside
        # completeness=complete and status=clean, with the whole explanation
        # on a stderr line no caller parses. guard-1091: a FAILED
        # measurement is not a measurement of zero.
        report["blind"].append({
            "stage": "selection",
            "name": "goal-selector",
            "reason": report["candidates"]["error"],
        })

    # --keep-state (): write the precheck-end SUMMARY stamp here --
    # precheck-gap-check reads it and start-without-end is the abbreviated-
    # precheck signature -- but do NOT unlink the state file. The 23 deferrable
    # `meter check` calls in aspirations-precheck-digest*.md run AFTER this
    # function returns, in the LLM's own turns; closing the window here made
    # every one of them hit the no-state-file fail-open, so no sweep could ever
    # drop no matter what the zone was (guard-2832: zone=fresh on 92/92
    # precheck-end records). The precheck SKILL.md's closing `end` (Phase 2,
    # bare, no flag) does the real unlink.
    report["meter"]["end"] = _meter("end", runner, "--keep-state")

    # : persist THIS entry's stage/lane walls to the bounded ring so a
    # cap-margin reading is a read and not a race for the newest file. Written after
    # the meter end stamp (so the admission stamps this entry produced are on disk)
    # and before _emit (so the ring never clobbers a stranding note the emit carries).
    _append_ring_row(report)

    # guard-4093: two ORTHOGONAL fields, never collapsed. ANY blind -> partial.
    report["completeness"] = "partial" if report["blind"] else "complete"
    report["status"] = "findings" if report["findings"] else "clean"
    # The skill-load verdict (). A worker Body runs no precheck, so it gets
    # no verdict. Fail-open AND loud: a verdict that raised is `required` with the
    # exception named -- never a skip (guard-1977: a silent `pass` hides the defect).
    if not _is_worker_body():
        try:
            report["precheck_skill"] = _precheck_skill_verdict(report, runner)
        except Exception as exc:
            report["precheck_skill"] = {
                "verdict": "required",
                "reasons": ["verdict raised %s: %s"
                            % (type(exc).__name__, str(exc)[:80])],
                "stamp_age_min": None,
                "max_age_min": _PRECHECK_SKILL_MAX_AGE_MIN,
            }
    if errors:
        report["error"] = "stage_errors: " + "; ".join(errors)

    # The unchanged-since ledger (). Annotation happens in every non-worker
    # mode; the write happens only on the printing path, because a --json run is a
    # read for a script and must not change what a later --dispose can attach to.
    report["ledger"] = _apply_ledger(report, write=not as_json)

    _emit(report, as_json)
    return 0


def dry_run(as_json=False, md_path=None) -> int:
    """List every lane in the tier table with its wiring status, and the count.

    The count is what makes a missing lane a loud diff: it is derived from the
    table on every call, never from a copy kept here.
    """
    try:
        rows = parse_tier_table(md_path)
    except Exception as exc:
        print(f"[iteration-open] tier table unreadable: {exc}", file=sys.stderr)
        if as_json:
            print(json.dumps({"error": str(exc), "lanes": [], "lane_count": 0}))
        return 1  # a registry we cannot read is a hard error in dry-run

    wired = set()
    for s in STAGES:
        wired.update(s["covers"])
    lanes = [{**r, "wired": r["sweep"] in wired} for r in rows]

    if as_json:
        print(json.dumps({
            "lane_count": len(lanes),
            "wired_count": sum(1 for l in lanes if l["wired"]),
            "lanes": lanes,
        }, ensure_ascii=False))
        return 0

    print("PHASE            TIER         WIRED  SWEEP")
    for l in lanes:
        print("%-16s %-12s %-6s %s" % (
            l["phase"][:16], l["tier"], "yes" if l["wired"] else "-", l["sweep"]))
    print("\n[iteration-open] %d lanes in the tier table; %d dispatched by this "
          "battery (always-run + medium + deferrable)"
          % (len(lanes), sum(1 for l in lanes if l["wired"])))
    return 0


def _dispose_refusal(key, reason, near, takes):
    """Why --dispose refused `key`, with the one command to type instead (: a Mind met this
    refusal three times or more in one run, and it named no command that works)."""
    if not takes:
        return ("no finding of the last entry takes a record, so a no-op on one needs no command: "
                "go on.")
    why = ("it needs your reason, which the next entry shows." if key in takes else
           "the last entry printed no finding of that name that takes a record. These do: %s."
           % ", ".join(takes))
    spec = "%s=%s" % (near or "<one of these>", reason.strip() or "<why nothing is to be done>")
    return "%s The command: bash core/scripts/iteration-open.sh --dispose %s" % (why, shlex.quote(spec))


def dispose_cli(specs):
    """--dispose STAGE/NAME=REASON (repeatable, ): record a no-op against the
    fingerprint the LAST entry printed for that finding. One line per spec; rc 2 when
    any spec is refused, so a refused disposition never reads as a recorded one.

    Refused, never guessed: a name the last entry did not print, a spec with no reason, a
    worker Body (it has no ledger), a ledger that is off or unreadable. A refused spec is
    answered with the command that is taken. A row the last entry did print and that takes no
    record (no fingerprint; blind, held, holding) is not refused: nothing is recorded and
    nothing has to be. The specs that do attach are written in one save."""
    try:
        if _is_worker_body():
            print("[iteration-open] --dispose refused: the ledger is reducer-side, and a "
                  "worker Body's entry prints every finding in full.", file=sys.stderr)
            return 2
        import finding_ledger
        path = finding_ledger.ledger_path()
        if path is None:
            print("[iteration-open] --dispose refused: the ledger is off (no agent bound, "
                  "ITERATION_OPEN_LEDGER_PATH=off, or a test run).", file=sys.stderr)
            return 2
        doc, problem = finding_ledger.load(path)
        if problem:
            print("[iteration-open] --dispose refused: %s." % problem, file=sys.stderr)
            return 2
        last = doc.get("last_run") or {}
        takes, bare = sorted(last.get("findings") or {}), list(last.get("no_record") or [])
        attached = refused = 0
        whole = []
        for word in specs:
            # The shell hands over a reason typed without quotes word by word: a word that names no row belongs to it.
            if whole and not ("=" in word or "/" in word or finding_ledger.meant(word, takes + bare)):
                whole[-1] += " " + word
            else:
                whole.append(word)
        for spec in whole:
            key, _, reason = spec.partition("=")
            key = key.strip()
            near = finding_ledger.meant(key, takes + bare)
            if near and near + ":" in key:
                key, reason = near, ""  # a row pasted whole: behind its "=" stands its own detail, no reason
            if near in bare:
                print("[iteration-open] nothing to record for %s: %s" % (
                    near, "a no-op does not settle an entry check. Do what its row asks."
                    if near.startswith(_ENTRY_CHECKS) else
                    "it takes no record, so it prints in full at every entry, and a no-op on it "
                    "needs no command. Do what its row asks, or go on."))
                continue
            try:
                row = finding_ledger.dispose(doc, key, reason)
            except (KeyError, ValueError):
                refused += 1
                print("[iteration-open] refused %s: %s" % (
                    key or "(no name)", _dispose_refusal(key, reason, near, takes)), file=sys.stderr)
            else:
                attached += 1
                print("disposed %s (fp %s, entry %s): %s"
                      % (key, row["fp"], row.get("entry"), row["reason"]))
        if attached:
            finding_ledger.save(path, doc)
        return 2 if refused else 0
    except Exception as exc:
        print("[iteration-open] --dispose failed (%s: %s); nothing was recorded."
              % (type(exc).__name__, str(exc)[:120]), file=sys.stderr)
        return 2


def medium_rows_cli():
    """--medium-rows (): print the medium-tier rows of the meter state and nothing
    else. It reads one file and runs no stage, so it is safe beside a live entry. rc 0 with the
    rows; rc 1 with ONE `meter rows unknown:` line when the state cannot be read or the meter is
    disabled, so a failed look never reads as an empty list. Both go to stdout, the stream a
    caller keeps: a zero-byte rc 1 would read as nothing found."""
    try:
        state = json.loads(_meter_state_path().read_text(encoding="utf-8"))
        if state.get("disabled"):
            print("meter rows unknown: the meter is disabled")
            return 1
        print("\n".join(medium_meter_rows(state)))
        return 0
    except Exception as exc:
        print(f"meter rows unknown: meter state unreadable ({exc.__class__.__name__})")
        return 1


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--json", action="store_true", help="emit one JSON object")
    p.add_argument("--apply", action="store_true",
                   help="pass --apply to the batteries whose lanes escalate "
                        "(default: dry-run). The loop entry path uses this.")
    p.add_argument("--dry-run", action="store_true",
                   help="list every tier-table lane and its wiring status; run nothing")
    p.add_argument("--tier-table", default=None,
                   help="override the tier-table source path (tests only)")
    p.add_argument("--dispose", action="extend", nargs="+", metavar="STAGE/NAME=REASON", default=None,
                   help="record a no-op disposition for a finding the LAST entry printed; "
                        "the next entry shows it as one UNCHANGED line while its content "
                        "holds (g-115-12270). Repeatable. Runs nothing else.")
    p.add_argument("--medium-rows", action="store_true",
                   help="print the medium-tier rows of the budget meter's state, the run start "
                        "first, and nothing else (g-378-16816). Read-only; run it on this "
                        "script, not on the wrapper.")
    p.add_argument("--phase-marker", action="store_true",
                   help="write the loop's phase_start phase-0-precheck diary row first, once "
                        "per iteration (item 368). The entry run only: --dry-run, --dispose "
                        "and --medium-rows write none.")
    args = p.parse_args()

    if args.dispose:
        return dispose_cli(args.dispose)
    if args.medium_rows:
        return medium_rows_cli()
    if args.dry_run:
        return dry_run(as_json=args.json, md_path=args.tier_table)
    marker = _phase_marker() if args.phase_marker else None
    try:
        return run(as_json=args.json, apply=args.apply, md_path=args.tier_table, marker=marker)
    except Exception as exc:  # fail-open: loop entry must never be blocked
        rep = {
            "checked_at": _now_iso(), "mode": "apply" if args.apply else "dry_run",
            "stages": [], "findings": [], "blind": [], "coverage": None,
            "candidates": None, "completeness": "partial", "status": "clean",
            "error": f"iteration_open_failed: {exc}",
        }
        if marker is not None:
            rep["phase_marker"] = marker
        _emit(rep, args.json)
        return 0


if __name__ == "__main__":
    sys.exit(main())
