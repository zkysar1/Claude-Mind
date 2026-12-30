"""Candidate transition-table gate (, B1c — the validation half of B1).

Enforces goal-intake-management.md §2's transition table in the status-update
path, in BOTH write paths (guard-742 twin; the daemon is the live one, the
CLI mirror exists so the two cannot drift — guard-2323):

  - core/scripts/aspirations.py :: cmd_update_goal
  - mind_api/src/endpoints/aspirations_write.py :: update_goal

The table (spec §2, "Transition table (enforced in the status-update path)"):

  candidate -> pending      ALLOWED  — a recognised promoter that gives its
                                      reason (promote_check, P5): grooming
                                      promote / starvation auto-promote /
                                      kill-switch drain / the owner; ledgered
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
the grooming ledger, shaped
  {ts, agent, goal_id, verdict, evidence}
matching the §5 spec line "LEDGER: append JSONL {ts, agent, goal_id,
verdict, evidence}". The grooming recurring (B2) reads per-firing numbers
from it, and sprint-planning oversight samples >=5 verdicts/cycle (I4).
World rows go to a day segment under world/telemetry/; the file locations
are the SSOT: ledger_path, segment_path and ledger_paths below.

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
#: `cites` rides a promote only; promote_check() below reads it (P5).
CALLER_EVIDENCE_KEYS = ("promoted_by", "cites")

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
        if "cites" in raw_evidence:
            cites = raw_evidence["cites"]
            if new_status != "pending":
                return None, {}, (
                    f"BLOCKED: ledger_evidence.cites rides only a promote "
                    f"(candidate -> pending), not candidate -> {new_status}")
            if not isinstance(cites, str) or not cites.strip():
                return None, {}, (
                    "BLOCKED: ledger_evidence.cites must be one comma-separated "
                    "string of ids")
            evidence["cites"] = cites.strip()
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


# --- The promoter rule (P5, owner-approved 2026-11-29) -------------------------
#
# A promote is a commitment: the goal joins the queue every selector reads. So the
# candidate -> pending STATUS write names who promotes it and why, and
# promote_check() below refuses any other. Measured on the §5 ledger before the
# rule (2026-10-02 to 11-29): 380 of 1,055 promotes were bare status writes, and
# 102 named a promoter nothing defined. The recognised promoters:
#
#   groomer              groom.py's promote verdict, never stamped: its
#                        progress_note companion opens "GROOM promote (" and
#                        carries the NECESSITY line check_necessity() built (a
#                        HIGH goal carries none, as there).
#   starvation-failsafe  §4's fail-safe (precheck-eval.py). The stamp is NOT its
#                        reason (): a non-HIGH promote's companion
#                        carries the NECESSITY line the fail-safe measured
#                        (blocker or closing, or supply citing a parked worker's
#                        own park post, ), or opens INTAKE_NOTE_PREFIX
#                        (the candidate-intake lane, which runs only where
#                        grooming is declined); refused otherwise. Before the
#                        rule, 301 promotes in 24 h carried the stamp and no reason.
#   kill-switch-drain    §9's drain (groom.py drain); the stamp is its reason.
#   owner                the owner's own context, a world write with no agent
#                        behind it (origin_signal.world_user_context, the
#                        predicate intake reads), stamped here; or an agent that
#                        stamps it and PROVES it (owner_proof below): from the
#                        owner's interactive session, or citing a goal the owner
#                        filed that names the promoted goal (_owner_cite.names_goal).
#   priority-raise       the priority door above; a status write never carries it.
#
# A promoter name with no live caller is not added: any writer could stamp it and
# skip the groomer's budget and necessity check (bravo, 2026-11-29, ruling out a
# proposed closing-tail stamp). The PRIORITY write stays its own door (§3a).

#: the stamp of a promote the owner directed
OWNER_PROMOTER = "owner"

#: the §4 fail-safe's stamp (precheck-eval.py STARVATION_PROMOTED_BY)
STARVATION_PROMOTER = "starvation-failsafe"

#: the candidate-intake lane's companion opener (precheck-eval.py
#: INTAKE_TRIGGER_PREFIX). The lane promotes oldest-first and runs only where the
#: grooming skill is declined by configuration (an embedded Mind). This gate
#: cannot see the caller's configuration, so goal-flow-report counts every intake
#: promote as unvetted: a lane firing where it should not shows there.
INTAKE_NOTE_PREFIX = "INTAKE candidate-intake"

#: the promoted_by values a STATUS write may carry
STATUS_PROMOTERS = (OWNER_PROMOTER, STARVATION_PROMOTER, "kill-switch-drain")

#: what every refusal below names
PROMOTE_RULE = ("goal-intake-management.md §2: a promote names its promoter "
                "and its reason")

#: the necessity test of a non-HIGH promote. A COPY of groom.py's
#: NECESSITY_CLASSES and CITE_RE: the daemon imports this module, so it must not
#: import the groomer's script. test_candidate_transition_gate pins them equal.
NECESSITY_CLASSES = {
    "owner": "the owner asked for it, or it delivers an outcome the owner named",
    "blocker": "a live goal that is HIGH or in progress cannot finish without it, and its "
               "blocked_by says so (cite that goal)",
    "defect": "a measured defect that hurts somebody outside the fleet, or costs money, security, "
              "safety or data, within two weeks if nobody fixes it. A check we do not have yet is no "
              "defect, and a flaw in the fleet's own tools is one only when it does that harm",
    "closing": "remaining work of an aspiration being closed (cite the aspiration)",
    "supply": "the queue is short of ready work right now (cite the goal's aspiration). While it is "
              "full, only a parked worker's own pull takes one",
}
CITE_RE = _re.compile(r"(g-\d+-\d+(?:-[a-z0-9]+)*|asp-\d+"
                      r"|msg-\d{8}-\d{6}-[a-z][a-z0-9-]*-\d+|rb-\d+|guard-\d+)\Z")

#: the classes the §4 fail-safe can measure (precheck-eval.py _promote_reasons,
#: and supply from a parked worker's own park post, _supply_pull). A starvation
#: promote naming any other class is refused: the stamp skips the groomer's cap,
#: so a class only the groomer judges must go through the groomer.
STARVATION_CLASSES = ("blocker", "closing", "supply")

#: the supply class's window and the board-message id it reads the post's UTC
#: time and author from. COPIES of groom.py's SUPPLY_PARK_MAX_AGE_HOURS and
#: _MSG_AT_RE, for the reason NECESSITY_CLASSES is one; the test pins them equal.
SUPPLY_PARK_MAX_AGE_HOURS = 6
_MSG_AT_RE = _re.compile(r"msg-(\d{8})-(\d{6})-([a-z][a-z0-9-]*)-\d+\Z")

#: the groomer's progress_note block, as groom.py's note_block() opens it
GROOM_PROMOTE_RE = _re.compile(r"GROOM promote \(")
#: its reason line, as groom.py's check_necessity() returns it
NECESSITY_LINE_RE = _re.compile(r"NECESSITY ([a-z]+) cites ([A-Za-z0-9,-]+)")


def _promote_remedy(goal_id: str) -> str:
    """The two sanctioned promotes, named in every refusal below."""
    return (
        f"To promote it as the groomer: bash core/scripts/groom-verdict.sh "
        f"--goal {goal_id} --verdict promote --necessity "
        f"<{'|'.join(NECESSITY_CLASSES)}> --cites <ids> --evidence "
        f"\"<why it is needed now>\" (the promote cap applies; a HIGH goal names "
        f"no class). When the owner directed it, repeat this status write with "
        f"ledger_evidence {{\"promoted_by\": \"owner\"}} from the owner's interactive "
        f"session, or from anywhere with {{\"promoted_by\": \"owner\", \"cites\": "
        f"\"<id of a goal the owner filed that names {goal_id}>\"}} "
        f"(aspirations-update-goal.sh --ledger-evidence); a board post is not proof. A "
        f"groomer's cite is a goal, aspiration, board-message, rb or guard id. Work that "
        f"fits no class is nice-to-have: leave it parked.")


def _cites_error(cites: str, goal_id: str) -> Optional[str]:
    """What is wrong with a comma-separated list of cites, or None."""
    ids = [c.strip() for c in cites.split(",") if c.strip()]
    if not ids:
        return "names no id"
    bad = [c for c in ids if not CITE_RE.match(c)]
    if bad:
        return f"names {bad}, which are not goal, aspiration, board-message, rb or guard ids"
    if goal_id in ids:
        return "cites the goal it promotes"
    return None


def _utc_now():
    """Naive UTC now, the clock a board-message id is stamped on."""
    return _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)


def _supply_cite_error(cites: str, goal: Optional[Dict[str, Any]]) -> Optional[str]:
    """What is wrong with a starvation promote's supply cites, or None ().

    groom.py check_necessity's supply test: a board message from the last
    SUPPLY_PARK_MAX_AGE_HOURS (its id carries its UTC time and author), a goal a
    worker may execute, and a routed goal cites its own agent's post. The fail-safe
    cites the park post the parked Body recorded (precheck-eval.py _supply_pull).
    """
    now = _utc_now()
    window = _dt.timedelta(hours=SUPPLY_PARK_MAX_AGE_HOURS)
    parked = set()
    for cite in (c.strip() for c in cites.split(",")):
        m = _MSG_AT_RE.match(cite)
        if not m:
            continue
        try:
            at = _dt.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
        except ValueError:
            continue
        if _dt.timedelta(0) <= now - at <= window:
            parked.add(m.group(3))
    if not parked:
        return (f"names NECESSITY supply but cites no board message from the last "
                f"{SUPPLY_PARK_MAX_AGE_HOURS} h (a parked worker's park post)")
    goal = goal or {}
    if str(goal.get("executable_by_role") or "").strip().lower() == "reducer":
        return "names NECESSITY supply for a goal only the reducer may execute"
    routed = str(goal.get("intended_agent") or "").strip().lower()
    if routed not in ("", "either", "any") and routed not in parked:
        return (f"names NECESSITY supply for a goal routed to {routed}, and no cited "
                f"park post is {routed}'s")
    return None


def _starvation_reason_error(progress: Optional[str], goal_id: str,
                             goal: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """What is wrong with a non-HIGH starvation-failsafe promote's reason, or None.

    The reason is the progress_note companion (precheck-eval.py writes it on every
    promote): a NECESSITY line naming a class and its cites, or the intake lane's
    opener. Pure; it builds strings only, so a refusal cannot raise (guard-3803).
    """
    if not isinstance(progress, str):
        return "carries no progress_note companion, so it names no reason"
    if progress.startswith(INTAKE_NOTE_PREFIX + ":"):
        return None
    line = NECESSITY_LINE_RE.search(progress)
    if line is None:
        return "names no NECESSITY class in its progress_note companion"
    if line.group(1) not in STARVATION_CLASSES:
        return (f"names NECESSITY {line.group(1)!r}, and the fail-safe measures only "
                f"{', '.join(STARVATION_CLASSES[:-1])} and {STARVATION_CLASSES[-1]}")
    err = _cites_error(line.group(2), goal_id)
    if err:
        return f"has a NECESSITY line that {err}"
    if line.group(1) == "supply":
        return _supply_cite_error(line.group(2), goal)
    return None


def promote_check(goal: Dict[str, Any], evidence: Dict[str, Any],
                  progress: Optional[str], owner_context: bool, owner_proof=None):
    """Decide who promotes one candidate, and why. No I/O of its own.

    `goal` is the locked read of the candidate, `evidence` the validated
    caller_channel() half of its row, `progress` the validated progress_note
    companion or None, `owner_context` origin_signal.world_user_context() for
    this write, and `owner_proof(goal, cites)` the caller's answer to "is this
    promoted_by owner the owner's?": an interactive session, or a cite naming a goal
    the owner filed that names this one (_owner_cite.names_goal). It is called only
    for promoted_by owner outside the owner's context; missing or raising, it proves
    nothing. Returns (evidence, error): the evidence for the §5 row, stamped
    promoted_by owner in the owner's own context, or a refusal that names the rule
    and the two sanctioned promotes. Both write paths call it inside the lock,
    after caller_channel(), for a candidate -> pending status write only.
    """
    gid = str(goal.get("id") or "<id>")
    who = evidence.get("promoted_by")
    cites = evidence.get("cites")
    remedy = _promote_remedy(gid)
    if who == PRIORITY_PROMOTER:
        return None, (f"BLOCKED: {gid}: promoted_by {PRIORITY_PROMOTER} is the "
                      f"priority door's own stamp, never a status write's "
                      f"({PROMOTE_RULE}). {remedy}")
    if who is not None and who not in STATUS_PROMOTERS:
        return None, (f"BLOCKED: {gid}: promoted_by {who!r} is not a recognised "
                      f"promoter; a status write may name "
                      f"{', '.join(STATUS_PROMOTERS)} ({PROMOTE_RULE}). {remedy}")
    if cites is not None:
        err = _cites_error(cites, gid)
        if err:
            return None, f"BLOCKED: {gid}: ledger_evidence.cites {err} ({PROMOTE_RULE})"
    if who is None:
        if isinstance(progress, str) and GROOM_PROMOTE_RE.match(progress):
            line = NECESSITY_LINE_RE.search(progress)
            if line is None:
                if str(goal.get("priority") or "").upper() == "HIGH":
                    return dict(evidence), None
                return None, (f"BLOCKED: {gid}: this GROOM promote block names no "
                              f"NECESSITY class, and only a HIGH goal is promoted "
                              f"without one ({PROMOTE_RULE}). {remedy}")
            if line.group(1) not in NECESSITY_CLASSES:
                return None, (f"BLOCKED: {gid}: NECESSITY {line.group(1)!r} is not "
                              f"one of {', '.join(NECESSITY_CLASSES)} "
                              f"({PROMOTE_RULE}). {remedy}")
            err = _cites_error(line.group(2), gid)
            if err:
                return None, (f"BLOCKED: {gid}: the NECESSITY line {err} "
                              f"({PROMOTE_RULE}). {remedy}")
            return dict(evidence), None
        if owner_context:
            return {**evidence, "promoted_by": OWNER_PROMOTER}, None
        return None, (f"BLOCKED: {gid}: candidate -> pending names no recognised "
                      f"promoter ({PROMOTE_RULE}). {remedy}")
    if who == STARVATION_PROMOTER and str(goal.get("priority") or "").upper() != "HIGH":
        err = _starvation_reason_error(progress, gid, goal)
        if err:
            return None, (f"BLOCKED: {gid}: this {STARVATION_PROMOTER} promote {err} "
                          f"({PROMOTE_RULE}; g-353-13767). The fail-safe promotes a "
                          f"non-HIGH candidate only with a measured need: \"NECESSITY "
                          f"blocker cites <the open goals that wait on it>\", \"NECESSITY "
                          f"closing cites <its aspiration>\", or on a parked worker's call "
                          f"\"NECESSITY supply cites <its park post from the last "
                          f"{SUPPLY_PARK_MAX_AGE_HOURS} h>\"; the candidate-intake lane "
                          f"opens its note \"{INTAKE_NOTE_PREFIX}: \". {remedy}")
    if who == OWNER_PROMOTER and not owner_context:
        try:
            proven = owner_proof is not None and bool(owner_proof(goal, cites))
        except Exception:  # noqa: BLE001 - a proof it cannot read proves nothing
            proven = False
        if not proven:
            return None, (f"BLOCKED: {gid}: promoted_by owner from a session the owner "
                          f"is not at needs a cite that proves the owner asked for this "
                          f"goal: the id of a goal the owner filed (stamped interactive, "
                          f"cited or user_context) whose title or description names {gid}. "
                          f"A board post proves nothing, because any agent can post one "
                          f"({PROMOTE_RULE}). {remedy}")
    return dict(evidence), None


# --- The ledger (spec §5) ----------------------------------------------------
#
# The world store's rows go to one segment per day, telemetry/candidate-grooming-
# ledger-YYYY-MM-DD.jsonl (, the seam of ): the own-cloud
# store PUTs the whole object on every append, so one ever-growing file
# re-uploaded its whole history per row. The old single file stays, read and no
# longer appended. An agent store (the daemon ledgers an agent-queue promote
# there) keeps its one file: it is small and its readers glob that name.
# telemetry/ already merges as a line union by its prefix, so a segment needs no
# registry row. The writer rule (segment_path) and the reader rule (ledger_paths)
# sit together so they cannot drift: a reader that misses segments reports a
# short ledger as the whole one.

LEDGER_NAME = "candidate-grooming-ledger.jsonl"
SEGMENT_DIR = "telemetry"
#: the EXACT segment shape, never a prefix glob: a sibling sharing the stem is not a segment
_SEGMENT_RE = _re.compile(r"^candidate-grooming-ledger-\d{4}-\d{2}-\d{2}\.jsonl$")


def ledger_path(world_dir: Path) -> Path:
    """The single file: an agent store's ledger, and the world's pre-segment file."""
    return Path(world_dir) / LEDGER_NAME


def segment_path(world_dir: Path, day=None) -> Path:
    """The world store's segment for `day` (a date; default today, the clock of the rows' ts)."""
    day = day or _dt.datetime.now().date()
    return Path(world_dir) / SEGMENT_DIR / f"candidate-grooming-ledger-{day.isoformat()}.jsonl"


def ledger_paths(world_dir: Path) -> list:
    """Every file holding a store's rows, oldest first: the single file, then the
    day segments in date order. A missing file or directory is not an error."""
    base = Path(world_dir)
    paths = [p for p in (base / LEDGER_NAME,) if p.is_file()]
    seg_dir = base / SEGMENT_DIR
    if seg_dir.is_dir():
        paths += sorted(p for p in seg_dir.glob("candidate-grooming-ledger-*.jsonl")
                        if _SEGMENT_RE.match(p.name) and p.is_file())
    return paths


def append_ledger(world_dir: Path, *, goal_id: str, new_status: str,
                  agent: str = "unknown",
                  verdict: Optional[str] = None,
                  evidence: Optional[Dict[str, Any]] = None,
                  from_status: str = CANDIDATE) -> bool:
    """Append one §5-shaped row for an ALLOWED candidate transition: to today's
    world segment, or to an agent store's single file.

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
    from _paths import is_under_agent_dir
    now = _dt.datetime.now()  # one clock for the row's ts and its segment's day
    record = {
        "ts": now.strftime("%Y-%m-%dT%H:%M:%S"),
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
        base = Path(world_dir)
        path = ledger_path(base) if is_under_agent_dir(base) else segment_path(base, now.date())
        locked_append_jsonl(str(path), record)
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
