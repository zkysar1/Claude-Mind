"""Would-block observation for the daemon's close chokepoints ().

WHY THIS EXISTS
---------------
Measured 2026-08-06 over 644 goals completed in six days: 369 carried a
verification block, and a gate requiring a closure note whenever verification
exists would have refused 268 of them (73 percent), most of them `deep` work.
A gate refused that often is overridden by reflex, and the reflex outlives the
gate that trained it. So the enforcement decision (g-115-5160) must be made
from a measured refusal rate, not a feared one.

The rate that decision needs is NOT the rate on the path that already enforces.
`closure-evidence-gate.py` runs inside `iteration-close.sh do_verify` and
refuses a bad table there (gate-stats, 30 days to 2026-10-31: noop 4,417, pass
3,502, block 420, fail_open 78, override 0). The population nobody measures is
the one that never reaches do_verify:

  * `update_goal` called directly with status=completed. The daemon runs its
    completion-artifact and residual-work gates there and nothing that reads the
    closure note.
  * `complete_by`. The daemon runs NO closure gate on it at all, and its
    non-recurring branch sets status=completed outright. Recurring cycles close
    here too.

This module answers "what would a closure-evidence gate have refused on this
close", at those two chokepoints, and refuses nothing.

WHAT IT MEASURES, AND WHAT IT DOES NOT
--------------------------------------
Verdict: the STRUCTURAL half of `gates.closure_evidence.evaluate` run on the
note that is on the record at write time: an evidence table exists, every
verification outcome has exactly one row, a MET row carries a measured value, a
NOT MET row names a carrier, a time bound cites two timestamps. The path-exists
and carrier-liveness checks are skipped on purpose (`basis: structural`): they
stat the disk and query the store, and this runs inside the goal-store lock on
the fleet's hot write path. So `would_block` is a LOWER BOUND on what the real
gate would refuse. It is the right bound for the question asked, which is how
many closes carry no usable table at all.

One known mismatch, so a reader does not mistake it for a defect: a do_verify
close that passes `--summary` with no stored note lands the summary AFTER the
status write. This module sees an empty note there. The report separates that
case by joining each close to the real gate's own firing for the same goal
(same `payload_hash`), which is why the log row hashes `{"goal_id": ...}`
exactly as `closure-evidence-gate.py` does.

POPULATION: WHO CLOSED IT
-------------------------
`population` is decided from the claim, because the goal record cannot say
whether a sweep or an agent wrote the status:

  holder        the request's session is the session holding the claim. This is
                an agent closing the unit it executed, and it is the only
                population the headline rate counts.
  non_holder    the goal is claimed by another session than the caller. Recovery
                sweeps close and reopen foreign goals by design (rb-428, and the
                over-fix trap noted in the update-goal takeover guard), so this
                bucket is excluded from the rate.
  unattributed  the record carries no claim session, so no one can be named.
                Also excluded. This under-counts agent closes of unclaimed
                goals, and that is the safe error: an absent attribution beats
                a wrong one, and a sweep counted as an agent would justify
                enforcing against work no agent did.

The CLI door (`aspirations.py cmd_update_goal`) is deliberately NOT observed.
`aspirations-update-goal.sh` and `aspirations-complete-by.sh` are daemon-only,
so the CLI is reached only by sweeps, monitors and detectors that invoke it as
a subprocess. Instrumenting it would measure exactly the population this module
excludes.

REPORT-ONLY BY CONSTRUCTION AT THIS STAGE
-----------------------------------------
The result key is `would_block`, NOT `blocked`, so a caller cannot mistake an
observation for a refusal verdict by autocomplete. There is no branch, flag or
environment variable that turns this into a refusal: enforcement, if it comes,
is a separate gate with its own override header and its own review (rb-10452,
"ship observe-only and make enforce unreachable").

PROMOTION CRITERION, recorded at birth (guard-769)
--------------------------------------------------
Promote a close chokepoint to a refusal only when the report shows, over 20+
`holder` closes on that path that the real gate did not see, a would-block rate
the override reflex can survive, and the refusal ships with an override header
whose invited rationale is reachable in every branch that can emit it
(guard-5593). A path where nearly every close would be refused is a path whose
authors need the table template first, not a path to arm.

DESIGN NOTES
------------
No try/except anywhere in this module, deliberately (same rationale as
`goal_count_census.py` and `field_shrink.py`, guard-3803): a fail-open handler
inside a verdict function also covers the code that composes the verdict, and a
bug there becomes an all-clear. The daemon wraps the CALL and logs a `fail_open`
firing when it raises, so a skipped observation is counted rather than silent.

The evaluator takes `roots` and `probe` as arguments. Passing a probe that says
every path exists keeps it free of disk and store access; `Path("/")` as the
project root only feeds `classify()`, which does string and path arithmetic.

Public API:
    population(goal, request_sid) -> str
    evaluate(goal, *, closure_path, request_sid=None, closer_role="") -> dict

`evaluate` return shape (every branch sets `decision_path`, guard-502):
    {
      "would_block": bool,
      "decision_path": str,      # would-block:no-table | would-block:defective-table
                                 # | would-pass | no-outcomes
      "closure_path": str,       # update_goal | complete_by
      "population": str,         # holder | non_holder | unattributed
      "recurring": bool,         # complete_by cycles are judged as a one-shot close
      "has_outcomes": bool,
      "n_outcomes": int,
      "eval_decision": str,      # the evaluator's own: noop | pass | block
      "no_table": bool,          # outcomes exist and the note carries no OUTCOME row
      "n_problems": int,
      "note_chars": int,
      "closer_role": str,        # X-Mind-Body-Role as sent, lowercased; "" when absent
      "hypothesis_goal": bool,   # the goal carries a hypothesis_id
      "origin_kind": str,        # origin_signal prefix before the colon ("" when none)
      "basis": "structural",
    }

`hypothesis_goal` and `origin_kind` are there because the first measurement
showed them to be the dimensions that matter (live store, 2026-10-31: of 33
goals with outcomes that carried no usable table, 12 were hypothesis goals and
7 came from a pending question). They are structural fields of the record, not
a parse of the title.
"""
from __future__ import annotations

from pathlib import Path

from gates.closure_evidence import evaluate as _evaluate_closure_note
from gates.closure_evidence import parse_rows as _parse_rows

GATE_ID = "closure-would-block"

PATH_UPDATE_GOAL = "update_goal"
PATH_COMPLETE_BY = "complete_by"
CLOSURE_PATHS = (PATH_UPDATE_GOAL, PATH_COMPLETE_BY)

POP_HOLDER = "holder"
POP_NON_HOLDER = "non_holder"
POP_UNATTRIBUTED = "unattributed"

BASIS = "structural"

# classify() joins this with a framework-relative token and nothing touches the
# result, because `_path_exists` below never looks at it.
_NO_IO_ROOTS = {"project": Path("/")}


def _path_exists(_path, _kind) -> dict:
    """The no-I/O probe: every path a note cites is treated as present."""
    return {"local": True, "store": True, "machine_local": False, "is_dir": False}


def population(goal: dict, request_sid) -> str:
    """Who closed it, from the claim: holder, non_holder or unattributed."""
    held = str(goal.get("claimed_by_sid") or "").strip()
    if not held:
        return POP_UNATTRIBUTED
    sid = str(request_sid or "").strip()
    return POP_HOLDER if sid and sid == held else POP_NON_HOLDER


def evaluate(goal: dict, *, closure_path: str, request_sid=None, closer_role="") -> dict:
    """What a closure-evidence gate would decide for closing `goal` now.

    Call it BEFORE the write pops the claim, with the goal as it will be stored
    (a companion outcome_note already applied). A recurring goal is judged as if
    it were a one-shot close, because the real gate returns noop for recurring
    goals and a cycle close would otherwise never be measured.
    """
    note = goal.get("outcome_note")
    note = note if isinstance(note, str) else ""
    recurring = bool(goal.get("recurring"))
    judged = dict(goal, recurring=False) if recurring else goal
    verdict = _evaluate_closure_note(
        judged, note, roots=_NO_IO_ROOTS, probe=_path_exists, carrier_status=None)

    eval_decision = verdict["decision"]
    n_outcomes = int(verdict.get("required") or 0)
    problems = verdict.get("problems") or []
    would_block = eval_decision == "block"
    parsed = _parse_rows(note)
    no_table = (n_outcomes > 0 and not parsed["rows"] and not parsed["malformed"])

    if would_block:
        decision_path = "would-block:no-table" if no_table else "would-block:defective-table"
    elif eval_decision == "pass":
        decision_path = "would-pass"
    else:
        decision_path = "no-outcomes"

    return {
        "would_block": would_block,
        "decision_path": decision_path,
        "closure_path": closure_path,
        "population": population(goal, request_sid),
        "recurring": recurring,
        "has_outcomes": n_outcomes > 0,
        "n_outcomes": n_outcomes,
        "eval_decision": eval_decision,
        "no_table": no_table,
        "n_problems": len(problems),
        "note_chars": len(note),
        "closer_role": str(closer_role or "").strip().lower()[:16],
        "hypothesis_goal": bool(goal.get("hypothesis_id")),
        "origin_kind": str(goal.get("origin_signal") or "").split(":", 1)[0].strip()[:24],
        "basis": BASIS,
    }
