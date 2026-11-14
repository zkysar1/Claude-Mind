"""Candidate transition-table gate (, B1c — the validation half of B1).

Enforces goal-intake-management.md §2's transition table in the status-update
path, in BOTH write paths (guard-742 twin; the daemon is the live one, the
CLI mirror exists so the two cannot drift — guard-2323):

  - core/scripts/aspirations.py :: cmd_update_goal
  - mind_api/src/endpoints/aspirations_write.py :: update_goal

The table (spec §2, "Transition table (enforced in the status-update path)"):

  candidate -> pending      ALLOWED  — grooming promote / starvation
                                      auto-promote / owner/manual; ledgered
  candidate -> superseded   ALLOWED  — grooming MERGE (outcome_note names the
                                      surviving consolidated goal); ledgered
  candidate -> skipped      ALLOWED  — grooming rb-route (outcome_note carries
                                      rb-id) or close-moot; ledgered
  candidate -> in-progress  FORBIDDEN — must pass through pending
  candidate -> completed    FORBIDDEN — must pass through pending

Scope is DELIBERATELY the candidate row only. Non-candidate goals are not
this module's concern: their status transitions are owned by the other
guards in the two write paths (notably the blanket "no direct
status=superseded" refusal, which this module carves out for candidate
prev-status and leaves intact for every other prev-status — the
g-353-62 intent-satisfaction evidence gate still owns those).

The table keys on a STATUS write, and a goal also reaches HIGH by a PRIORITY
write. priority_route() below takes that second write through the
candidate -> pending row, so §3a's "HIGH is never parked" holds in the write
path as well as at filing (g-115-13783).

Ledger (spec §5): every ALLOWED candidate transition appends one row to
world/candidate-grooming-ledger.jsonl shaped
  {ts, agent, goal_id, verdict, evidence}
matching the §5 spec line "LEDGER: append JSONL {ts, agent, goal_id,
verdict, evidence}". The grooming recurring (B2) reads per-firing numbers
from this file, and sprint-planning oversight samples >=5 verdicts/cycle
(I4). The file location is the SSOT: LEDGER_NAME below.

FAIL-OPEN for the ledger, FAIL-CLOSED for the table:
  - a table refusal must never be skipped because a helper read failed —
    both call sites therefore re-evaluate the table INSIDE their write
    lock, against the locked goal read, and the pre-lock checks there
    (daemon) are only fail-fast copies;
  - a ledger APPEND failure must never block an allowed transition —
    the gate's job is the refusal; the audit row is best-effort and its
    failure is logged to stderr, never raised.

Selector invisibility (spec §2: "a candidate is invisible to goal-selector")
is NOT what this table relies on, and it is not what keeps a candidate from
being worked. g-353-82 once admitted candidates to the selector's scoring list
(spec §11b row 23a), g-353-165 restored §2, and
test_goal_selector_candidate_tier_visibility.py pins the restored state. The
table lives in the status-update path because a status write never passes
through the selector at all: an ungated write could take a candidate straight
to in-progress, silently turning intake back into an ordinary queue.
"""

import datetime as _dt
import os as _os
import re as _re
from pathlib import Path
from typing import Any, Dict, Optional

# --- The table (spec §2) ----------------------------------------------------

CANDIDATE = "candidate"

#: new-status -> default ledger verdict for an ALLOWED transition.
#: `skipped` is ambiguous between the two §5 verdicts (rb-route and
#: close-moot); the default is "close-moot" and a writer that performed an
#: rb-route passes verdict="rb-route" explicitly to append_ledger() (the
#: spec says outcome_note carries the rb-id — the evidence dict here
#: captures outcome_note, so the distinction is recoverable either way).
ALLOWED_TRANSITIONS = {
    "pending": "promote",
    "superseded": "merge",
    "skipped": "close-moot",
}

#: FORBIDDEN new-statuses from candidate (spec §2 last row).
FORBIDDEN_TRANSITIONS = ("in-progress", "completed")

#: The §2 rule, verbatim-ish, for the refusal message. The goal requires the
#: error to NAME the rule.
RULE = (
    "goal-intake-management.md §2 candidate transition table: candidate "
    "-> in-progress/completed is FORBIDDEN — a candidate must pass through "
    "pending first (grooming promote / starvation auto-promote / owner)"
)


def evaluate(prev_status: Optional[str], new_status: Optional[str]) -> Dict[str, Any]:
    """Decide one candidate-row transition. Pure; no I/O.

    Returns a dict:
      allowed: bool — False only for a FORBIDDEN candidate transition.
      ledger:  bool — True when the transition is an ALLOWED candidate
               transition that must append a ledger row.
      verdict: str | None — default ledger verdict (see
               ALLOWED_TRANSITIONS); None when no row is due.
      message: str | None — refusal text naming the rule (allowed=False).
      candidate: bool — whether prev_status is candidate (call sites use
               this to know the table applied, for carve-outs).
    """
    out: Dict[str, Any] = {
        "allowed": True,
        "ledger": False,
        "verdict": None,
        "message": None,
        "candidate": prev_status == CANDIDATE,
    }
    if prev_status != CANDIDATE:
        return out  # not the candidate row — other guards own this write
    if new_status in FORBIDDEN_TRANSITIONS:
        out["allowed"] = False
        out["message"] = (
            f"BLOCKED: candidate -> {new_status} is a forbidden transition "
            f"({RULE}). Promote it to pending first, then claim and work it."
        )
        return out
    if new_status in ALLOWED_TRANSITIONS:
        out["ledger"] = True
        out["verdict"] = ALLOWED_TRANSITIONS[new_status]
        return out
    # candidate -> candidate, candidate -> blocked, candidate -> deferred...
    # not in the §2 table: the spec's table lists the grooming verdicts and
    # the forbidden row, and nothing else is defined. Treat undefined as
    # REFUSED (fail-closed): the table is closed, and an undefined row
    # silently passing would be the same class of hole  was filed
    # to close.
    out["allowed"] = False
    out["message"] = (
        f"BLOCKED: candidate -> {new_status} is not a row in the §2 "
        f"candidate transition table (allowed: "
        f"{', '.join(ALLOWED_TRANSITIONS)}; forbidden: "
        f"{', '.join(FORBIDDEN_TRANSITIONS)}). {RULE}."
    )
    return out


# --- The priority door () -----------------------------------------
#
# §3a's ruling, HIGH is never parked, was written for the FILING door
# (route_intake). A goal also becomes HIGH after it is filed, by a priority
# write on a candidate, and nothing routed that write: the gate above runs for
# field == "status" only, so the goal read HIGH and stayed at status candidate,
# where collect_candidates() (status == pending) never sees it. Both live
# writers do this: GitDriftProbe's band-rise raise and
# dependency-timeout-check's _boost_priority. The route lives here, in the
# write path, so a third writer needs no change of its own.
#
# The route is the §2 candidate -> pending row taken implicitly: the same
# locked write sets the status and appends the same ledger row (verdict
# promote). The row is stamped promoted_by=priority-raise, which groom.py's
# promote cap does not count (UNCAPPED_PROMOTERS): a HIGH promote is never
# capped (§3a), so a probe's raise must not spend a groomer's slots.

PRIORITY_FIELD = "priority"

#: the promoted_by stamp of the implicit row
PRIORITY_PROMOTER = "priority-raise"


def priority_route(prev_status: Optional[str], prev_priority: Optional[str],
                   field: Optional[str], value: Any) -> Dict[str, Any]:
    """Decide whether one PRIORITY write also promotes a candidate. Pure; no I/O.

    HIGH is read the way route_intake reads it (`_is_high`): case-insensitive on
    the value. Returns a dict:
      promote:  bool — True only for field == "priority", a HIGH value, and a
                stored status of candidate.
      status:   str | None — the status the same write sets ("pending").
      verdict:  str | None — the ledger verdict for the row ("promote").
      evidence: dict — merged into the row's evidence; the call sites hand it
                to append_ledger() unchanged.
    """
    out: Dict[str, Any] = {"promote": False, "status": None, "verdict": None,
                           "evidence": {}}
    if (field != PRIORITY_FIELD or prev_status != CANDIDATE
            or str(value or "").upper() != "HIGH"):
        return out
    out.update(
        promote=True,
        status="pending",
        verdict=ALLOWED_TRANSITIONS["pending"],
        # priority_from / priority_to, not from / to: append_ledger spreads the
        # evidence AFTER its own keys, so a "from"/"to" here would overwrite them.
        evidence={"promoted_by": PRIORITY_PROMOTER,
                  "priority_from": prev_priority, "priority_to": value},
    )
    return out


# --- The caller channel () ------------------------------------------
#
# A status write may carry two companion keys beside its value, the way
# outcome_note does: {"value": "pending", "ledger_evidence": {...},
# "ledger_verdict": "..."}. Both write paths hand them to caller_channel()
# below, so the policy exists once. An older daemon ignores both keys and
# writes the ordinary row, so the channel is harmless to it.

#: §5 verdicts a writer may NAME on its status write, keyed by the new status.
#: The default (ALLOWED_TRANSITIONS) stays the fallback; a writer whose verdict
#: differs from it says so — rb-route lands as `skipped`, whose default label
#: is close-moot.
VERDICTS_FOR_STATUS = {
    "pending": ("promote",),
    "superseded": ("merge",),
    "skipped": ("close-moot", "rb-route"),
}

#: Evidence keys a writer may stamp on its own row. A closed list: the row's
#: from/to/rule keys stay the table's, and nothing else rides in unreviewed.
CALLER_EVIDENCE_KEYS = ("promoted_by",)

# \Z, not $: with .match() a `$` also matches before a trailing newline, so
# "starvation-failsafe\n" would pass and be stamped, and the exact-equality
# readers (groom's promote-cap exclusion) would then miss it (guard-1283).
_PROMOTER_RE = _re.compile(r"^[a-z0-9][a-z0-9-]{0,63}\Z")


def caller_channel(new_status: Optional[str], raw_evidence: Any = None,
                   raw_verdict: Any = None):
    """Validate the writer-supplied half of one §5 row. Pure; no I/O.

    Returns (verdict, evidence, error). `verdict` is None when the writer named
    none, so the table default applies. `evidence` is the dict to merge into
    the row's evidence. `error` is a refusal message, or None. Both write paths
    call this only when a row is due, so a channel on a write that owes no row
    is ignored, not refused. The wording is transport-neutral: the same text
    is served over the CLI and the HTTP endpoint (guard-1189).
    """
    evidence: Dict[str, Any] = {}
    if raw_evidence is not None:
        if not isinstance(raw_evidence, dict):
            return None, {}, (
                f"BLOCKED: ledger_evidence must be an object, got "
                f"{type(raw_evidence).__name__}")
        unknown = sorted(str(k) for k in raw_evidence
                         if k not in CALLER_EVIDENCE_KEYS)
        if unknown:
            return None, {}, (
                f"BLOCKED: ledger_evidence key(s) {unknown} are not allowed "
                f"(allowed: {', '.join(CALLER_EVIDENCE_KEYS)})")
        if "promoted_by" in raw_evidence:
            who = raw_evidence["promoted_by"]
            if not isinstance(who, str) or not _PROMOTER_RE.match(who):
                return None, {}, (
                    "BLOCKED: ledger_evidence.promoted_by must be a "
                    "lowercase kebab-case name of at most 64 characters")
            evidence["promoted_by"] = who
    verdict = None
    if raw_verdict is not None:
        allowed = VERDICTS_FOR_STATUS.get(new_status, ())
        if raw_verdict not in allowed:
            return None, {}, (
                f"BLOCKED: ledger_verdict {raw_verdict!r} does not fit "
                f"candidate -> {new_status} (allowed: "
                f"{', '.join(allowed) or 'none'})")
        verdict = raw_verdict
    return verdict, evidence, None


# --- The progress_note companion () -------------------------------
#
# A status write may also carry {"progress_note": "<text>"} beside its value.
# The text is APPENDED to the goal's progress_note inside the same locked write
# (the outcome_note companion REPLACES its field), and a ledger row due records
# it as evidence.progress_note. It exists for the one transition that leaves a
# goal OPEN, candidate -> pending: a promote's audit block used to ride the
# outcome_note companion, and the completed-not-closed slate admits any open
# goal with a non-empty outcome_note, so every promoted goal read as finished
# work. Both write paths hand the key to these two helpers, so the policy
# exists once.
#
# An older daemon ignores the key like the ledger channel above: the status
# flips and the text is NOT stored. A writer reads the stored goal back before
# it believes the text landed (guard-5505).

def progress_companion(raw: Any):
    """Validate the writer's progress_note companion. Pure; no I/O.

    Returns (text, error). `text` is None when the writer sent none.
    """
    if raw is None:
        return None, None
    if not isinstance(raw, str) or not raw.strip():
        return None, ("BLOCKED: the progress_note companion on a status write "
                      "must be a non-empty string")
    return raw, None


def append_progress(prior: Any, text: str):
    """The progress_note value after the companion lands. Pure; no I/O.

    Returns (value, error). PRIOR, a blank line, TEXT: the shape
    goal-field-append composes, so a block written here and one written there
    read alike. A structured prior is refused, never replaced (guard-2444).
    """
    if prior is None or prior == "":
        return text, None
    if not isinstance(prior, str):
        return None, (f"BLOCKED: progress_note holds {type(prior).__name__}, not "
                      f"text; the companion appends to text and will not "
                      f"replace a structured value")
    return f"{prior}\n\n{text}", None


# --- The ledger (spec §5) ----------------------------------------------------

LEDGER_NAME = "candidate-grooming-ledger.jsonl"


def ledger_path(world_dir: Path) -> Path:
    """SSOT for the §5 ledger location: world/candidate-grooming-ledger.jsonl."""
    return Path(world_dir) / LEDGER_NAME


def append_ledger(world_dir: Path, *, goal_id: str, new_status: str,
                  agent: str = "unknown",
                  verdict: Optional[str] = None,
                  evidence: Optional[Dict[str, Any]] = None,
                  from_status: str = CANDIDATE) -> bool:
    """Append one §5-shaped row for an ALLOWED candidate transition.

    Row shape (spec §5): {ts, agent, goal_id, verdict, evidence}.

    `from_status` is the row's evidence.from. Every transition the write path
    ledgers leaves candidate, so it defaults to candidate; the one row that
    ENTERS the tier, groom.py's demote (pending -> candidate), passes "pending".

    FAIL-OPEN by contract: any error (missing dir, lock contention, bad
    world_dir) is logged to stderr and returns False; the caller's
    transition still stands. The audit row is best-effort, never a
    blocker — same posture as the uncommitted-work override ledger
    (gates/uncommitted_work.py), which is the closest sibling idiom.

    `verdict` defaults to ALLOWED_TRANSITIONS[new_status]; pass an explicit
    one for the ambiguous `skipped` row (rb-route vs close-moot).

    Returns True when a row was appended OR the append was waived by
    pytest suppression (a waiver is not a failure — the transition stands
    either way); False only on a real append error.
    """
    # Pytest suppression () — the guard-1041 writer-side pattern
    # this module's contract promises (see _pytest_suppressed below and
    # _gate_log's GATE_LOG_ALLOW_PYTEST, ). An incidental allowed
    # candidate transition inside an unrelated e2e test must not append a
    # live ledger row — and with an unpinned MIND_WORLD that row would
    # land in the PRODUCTION world. Tests that assert rows opt in with
    # GATE_LOG_ALLOW_PYTEST=1.
    if _pytest_suppressed():
        return True
    from _fileops import locked_append_jsonl  # local: _fileops is heavy
    record = {
        "ts": _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "agent": agent or "unknown",
        "goal_id": goal_id,
        "verdict": verdict or ALLOWED_TRANSITIONS.get(new_status, "close-moot"),
        "evidence": {
            "from": from_status,
            "to": new_status,
            "rule": "goal-intake-management.md §2 transition table",
            **(evidence or {}),
        },
    }
    try:
        locked_append_jsonl(str(ledger_path(world_dir)), record)
        return True
    except Exception as exc:  # noqa: BLE001 — fail-open is the contract
        import sys as _sys
        print(f"[candidate-transition] ledger append failed for "
              f"{goal_id} -> {new_status}: {exc}", file=_sys.stderr)
        return False


def _pytest_suppressed() -> bool:
    """Pytest suppression () — the guard-1041 writer-side pattern,
    same shape as _gate_log's GATE_LOG_ALLOW_PYTEST (g-248-102): importing
    this module under pytest must not make live ledger writes from
    incidental code paths. Tests that need a row pass GATE_LOG_ALLOW_PYTEST=1.
    """
    return ("PYTEST_CURRENT_TEST" in _os.environ
            and "GATE_LOG_ALLOW_PYTEST" not in _os.environ)
