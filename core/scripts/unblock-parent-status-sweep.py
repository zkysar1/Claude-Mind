#!/usr/bin/env python3
# pyright: strict
r"""Unblock-Parent-Status Sweep (g-250-76, rb-908).

Layer D of the capability-routing-enforcement pattern fires
`capability-gate.py --suggest-unblock` synchronously at defer-time, filing
an `Unblock: <verb> — <parent title>` goal with origin_signal
`unblock:<parent-id>` (titles before 2026-12-11 read
`Unblock: <verb> for <parent-id>`) via cmd_update_goal. When the
parent goal subsequently lands in a terminal non-execution state — skipped
(WRONG LAYER finding), completed (resolved without the Unblock), superseded
(sibling decomposition closed the intent), or archived — the Layer D Unblock
survives as actionable work even though its premise has dissolved.

Canonical incident (rb-908):
    g-250-73 'Unblock: behavior for g-250-69' filed 2026-05-13T09:45:14 from
    capability-gate keyword-match on "behavior". g-250-69 was SKIPPED 72
    seconds later (09:46:25) with WRONG LAYER finding ("bumping
    AspirationalModule weights would violate TestAspirationalModuleInvariants:461;
    fix routes through IntentEngineVerticle.scoreCandidate fallback instead").
    g-250-73 should have been auto-skipped at parent-skip time. No mechanism
    existed to detect the parent transition. Resolution required manual
    inspection during /reflect.

This sweep closes the gap as a companion to the rb-428 family:
    - blocker-recheck.py  — Layer C for participants:[user] blockers
    - defer-recheck.py    — explicit dep-chain narrative defers
    - precondition-defer-recheck.py — structured precondition_unmet
    - monitor-stale-check.py — Monitor proc-NNN goals past current run_dir
    - parent-supersession-sweep.py — sibling decomposition supersession
    - unblock-parent-status-sweep.py — THIS sweep (Layer D parent terminal)

Heuristic (conservative for v1 — title-anchored):
    For each candidate Unblock goal U:
        - title starts with "Unblock:" (Layer D canonical title format)
        - status in (pending, in-progress)
        - parent_id parseable from one of three signals (priority order):
            1. origin_signal == "unblock:<g-id>"  (Layer D capability-gate
               emits this exact form via _build_suggestion in capability-gate.py)
            2. title regex r"\bfor\s+(g-\d+-\d+)\b"  (legacy Layer D title
               shape before 2026-12-11: "Unblock: <verb> for <parent-id>")
            3. discovered_by field == "<g-id>"  (legacy/manual unblock) —
               ADDITIONALLY guarded by _provenance_fp_guard (rb-3887,
               g-115-2534): sweeps ONLY when the Unblock's created_at
               PREDATES the parent's completion. discovered_by is also the
               sq-013 PROVENANCE field (the completed goal whose audit
               discovered the work); an Unblock created after its parent
               completed cannot be waiting on it, and sweeping it auto-skips
               brand-new work (proven FP: g-115-2530/2531).
        - age (created_at OR defer_reason_set_at) >= --max-age-hours
          (default 0 — fire immediately; tunable for testing)
    Parent status lookup (guard-1890 — resolve against the ARCHIVE, not just
    the active queues):
        - Read parent across world + agent ACTIVE queues.
        - If absent there, read world + agent ARCHIVED aspirations. Being
          archived IS the supersession signal, so a parent found there is
          treated as terminal regardless of the status it froze with (its
          aspiration is closed; nobody is advancing it).
        - If absent from BOTH: a dangling reference. NOT swept — we cannot
          confirm the parent ever reached a terminal state, and skipping a
          live Unblock on an unresolvable id is the expensive direction.
        - If the archive read DEGRADED, absence is ambiguous (archived vs.
          unreadable), so we fall back to the pre-guard-1890 behaviour and
          skip. Reported as `archive_degraded` so a dangling list is never
          read as authoritative.
    Parent in terminal state set: TERMINAL_STATES (below), or found in the
    archive. If either holds, U is a sweep candidate -- subject to TWO
    final guards on the shared path to the mark:
        - _successor_marker_guard (g-115-6252 + g-115-6223, unified): a
          candidate DECLARING itself a successor / residual scope is never
          swept. For that class the terminal parent is the goal's
          PRECONDITION, not its discharge -- the sweep's core premise
          inverts. A second, INDEPENDENT guard rather than a tuning of
          _provenance_fp_guard, which reads this exact shape backwards
          (it clears the sweep more confidently the longer the parent took
          to close). Aliased as _successor_scope_guard.
        - _provenance_fp_guard (rb-3887/g-115-2674/g-115-2681): the
          timestamp guard described at priority 3 above.

Action modes:
    --report (default): print JSON, no mutation
    --apply: mark each candidate as status=skipped with outcome_note
        "parent resolved without action needed (parent_id=<X>, parent.status=<Y>)"
        -- or, when the Unblock carries execution history (it was claimed and
        worked, and that claim has since been released), "parent resolved;
        this Unblock was worked (...)", which credits that work instead of
        recording the resolution as needing no action (g-306-510). A goal
        whose claim is still LIVE is not written at all (g-115-7410).
        Idempotent: a goal carrying either note AND a terminal status is not
        rewritten (g-115-5097). An outcome_note that stood there before is
        kept below this sweep's own, worked or not (guard-4033).
    --apply-healed: mark ONLY the alarms about a recurring parent that is not
        late (any more), by the rule of the detector that filed them; every
        other candidate is reported as without a flag. This is the form a
        battery may run unattended (g-391-421): such an alarm asks for work on
        a goal that needs none, and it is ranked as a HIGH Unblock, so while it
        stands it is chosen before the very goal that it is about. The ones it
        closed are named in `healed`, never in `candidates`: a candidate is
        what still waits for somebody.

Single-writer / fail-quiet (rb-428 family):
    - One Python pass over active queues per call
    - Metric writes use locked_append_jsonl — fail-open on metric error
    - Update failures log but do not abort the sweep
    - Always exits 0 (reporting tool)

Exit: 0 always. JSON result:
    {
      "scanned": N,        # total Unblock:-titled goals examined
      "eligible": N,       # passed age + parent_id parse filters
      "candidates": [...], # parent in terminal state (recommend skip)
      "healed": [...],     # closed by --apply-healed, same shape (else empty)
      "applied": N,        # Unblocks marked skipped (either apply mode)
      "details": [...],    # per-goal trace incl. parent status
    }

CLI:
    unblock-parent-status-sweep.py [--max-age-hours N]
                                   [--apply | --apply-healed]
                                   [--output json|human]
                                   [--metrics-log PATH | --metrics-log ""]
"""

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_ROOT = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_ROOT.parent

from _paths import WORLD_DIR  # noqa: E402
from _fileops import locked_append_jsonl  # noqa: E402

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from _dt import parse_naive_iso  # noqa: E402  (shared tzinfo-stripping naive-ISO parse, )
import _rt  # canonical Python -> daemon client (post-cutover; see _rt.py)


# Title must start with literal "Unblock:" — Layer D canonical
UNBLOCK_TITLE_PATTERN = re.compile(r"^\s*Unblock\s*:", re.IGNORECASE)
# `(?:-[a-z])?` on the ANCHORED patterns below matches the SSOT (aspirations.py
# GOAL_ID_RE) — . Every one of them feeds a PARENT-STATUS LOOKUP, so
# a shape narrower than the SSOT does not fail loudly: the anchored patterns
# silently decline a suffixed id and hand it to the unanchored fallbacks, which
# then truncate it to a parent that may not exist and answer a status question
# about the wrong record. Keep them in lockstep with the SSOT — the sibling
# sweep (routing-audit-target-status-sweep.py) carries the same fix.
# GOAL_ID_EMBEDDED_PATTERN is deliberately EXEMPT: its slug-context truncation
# is a documented choice (see its comment), and rules 4-5 refuse on ambiguity
# rather than guessing, so the suffix question routes to the anchored rules.
# origin_signal: exact form emitted by capability-gate._build_suggestion
ORIGIN_SIGNAL_PATTERN = re.compile(r"^unblock:(g-\d+-\d+(?:-[a-z])?)\s*$")
# Legacy title pattern (Layer D titles before 2026-12-11): "Unblock: <verb> for <parent-id>"
TITLE_FOR_PATTERN = re.compile(r"\bfor\s+(g-\d+-\d+(?:-[a-z])?)\b")
# Bare goal-id check
GOAL_ID_PATTERN = re.compile(r"^g-\d+-\d+(?:-[a-z])?$")
# Embedded goal-id scan, for the  fallback rules 4-5. Unanchored on
# purpose. Note it stops at the first non-digit, so a slugified possessive
# ("...--s-user-leg-...") yields  and not -s.
GOAL_ID_EMBEDDED_PATTERN = re.compile(r"g-\d+-\d+")
# Agent-qualified starvation key: "unblock:recurring-starved-<owner>-<goal-id>"
# (recurring-starvation-check._origin_signal, agent-source form).
AGENT_QUALIFIED_STARVED_PATTERN = re.compile(
    r"^unblock:recurring-starved-([a-z][a-z0-9-]*?)-(g-\d+-\d+(?:-[a-z])?)\s*$")

# Parent states that imply "no Unblock action is needed"
#  (zeta allowlist audit D1): synced to the SSOT
# aspirations.TERMINAL_GOAL_STATUSES. This is the mirror-source the two
# insight-trigger scripts reference; it carried the identical drift (missing
# expired+decomposed, bogus archived). Parity enforced by
# tests/test_terminal_goal_states_parity.py.
TERMINAL_STATES = {"completed", "skipped", "expired", "decomposed", "superseded"}

#  — close-sequence tolerance for the _provenance_fp_guard.
#
# The  guard tested `created < parent_completed` and called ANY
# earlier creation a "genuine wait". That boundary is wrong at the margin: an
# Unblock filed DURING its parent's close sequence (Phase 4 surfaces a finding
# -> the agent files the follow-up -> verify/state-update/learning-gate then
# stamp the parent terminal) is created SECONDS-to-MINUTES *before* the parent
# completes, and is a FOLLOW-UP, not a wait. Measured FPs, all re-swept under
# the bare test:  (28s lead),  (93s),  (97s) — each
# description literally opens "MEASURED during <parent>", i.e. the parent's
# completion is their PRECONDITION, not what moots them.
#
# Direction of the asymmetry (rb-4149): a wrongly-swept goal leaves BOTH the
# candidate list and the blocked list, so it is invisible; a wrongly-KEPT goal
# just stays pending and visible. Guard generously.
#
# 900s is ~an order of magnitude above the observed leads while staying far
# below the genuine-wait population (a real Layer-D defer-time Unblock is filed
# while the parent is still PENDING — typically hours to days ahead), so the
# sweep's reach is preserved. Tunable for a domain with slower closes.
CLOSE_SEQUENCE_WINDOW_S = int(os.environ.get("UNBLOCK_CLOSE_WINDOW_S", "900"))


def _resolve_metrics_log(cli_path):
    """Resolve metrics log path. Mirrors parent-supersession-sweep convention."""
    if cli_path == "":
        return None
    if cli_path is not None:
        return Path(cli_path)
    return Path(WORLD_DIR) / "unblock-parent-status-sweep-metrics.jsonl"


def _append_metric(path, record):
    """Append one metric record. Fail-open by design."""
    if path is None:
        return
    try:
        locked_append_jsonl(str(path), record)
    except Exception as e:
        print(f"[unblock-parent-status-sweep] WARN: metrics append failed: {e}",
              file=sys.stderr)


def _run(argv, input_text=None):
    result = subprocess.run(argv, input=input_text, capture_output=True,
                            text=True, encoding="utf-8", errors="replace")
    return result.returncode, result.stdout, result.stderr


def _py(args, input_text=None):
    return _run([sys.executable] + args, input_text=input_text)


def _tolerant_decode(source, raw):
    """-tolerant decode for daemon aspirations_read body.

    Mirrors consolidation-health.py::_tolerant_decode (landed via g-115-796)
    and parent-supersession-sweep::_tolerant_decode (A4), adapted for
    unblock-parent-status-sweep's expected aggregate shapes: dict with
    "aspirations" key OR bare list.

    Contract per g-115-797-A5 / guard-383 / rb-774:
      - Empty / whitespace-only body: return None (caller maps to []).
      - Valid JSON (list OR dict with "aspirations" key): return as-is.
      - Valid prefix + trailing garbage (g-115-766 shape): raw_decode
        returns the prefix; recovery is NOT a source error.
      - JSONDecodeError: ONE stderr diagnostic + sys.exit(1).
      - Non-dict-and-non-list aggregate (e.g. string, number): stderr +
        sys.exit(1).
    guard-383 mandates source errors are FATAL for the N>=2 aggregator
    pattern (_read_aspirations is called once for "world" and once for
    "agent" then merged at line 263-264); returning [] on corruption
    would poison the merged aggregate with a complete-looking lie.
    """
    stripped = (raw or "").lstrip()
    if not stripped:
        return None  # genuinely empty queue — valid state, not source error
    try:
        obj, _consumed = json.JSONDecoder().raw_decode(stripped)
    except json.JSONDecodeError as exc:
        body_prefix = stripped[:120].replace("\n", "\\n")
        print(
            f"unblock-parent-status-sweep: {source} JSONDecodeError ({exc}); "
            f"body prefix: {body_prefix!r}",
            file=sys.stderr,
        )
        sys.exit(1)  # guard-383: source error is fatal
    if not isinstance(obj, (dict, list)):
        body_prefix = stripped[:120].replace("\n", "\\n")
        print(
            f"unblock-parent-status-sweep: {source} non-dict-and-non-list "
            f"aggregate (type={type(obj).__name__}); body prefix: {body_prefix!r}",
            file=sys.stderr,
        )
        sys.exit(1)  # guard-383: corrupt aggregate shape
    return obj


def _read_aspirations(source):
    """Return list of (aspiration_dict, source_str) tuples.

    Uses _rt.aspirations_read (daemon client) — the aspirations.py read CLI
    was deleted in the 2026-05-14 cutover. Parse path is g-115-766-tolerant
    via _tolerant_decode — see that helper for the contract.
    """
    try:
        raw = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        # guard-383: source error is FATAL for the N>=2-source aggregator
        # pattern (lines 263-264 merge "world" + "agent"). A silent [] would
        # poison the merged aggregate with a complete-looking lie.
        print(f"unblock-parent-status-sweep: {source} read failed: {e.body or e}",
              file=sys.stderr)
        sys.exit(1)
    data = _tolerant_decode(source, raw)
    if data is None:
        return []
    aspirations = data.get("aspirations") if isinstance(data, dict) else data
    return [(asp, source) for asp in (aspirations or [])]


def _read_archived_aspirations(source):
    """Goals inside ARCHIVED aspirations for one source (guard-1890).

    Returns a list of (aspiration, source) tuples, or None when the read
    FAILED (degraded).

    DEGRADES, never fatal — and the asymmetry with _read_aspirations above is
    deliberate, mirroring the sibling sweeps (dependency-cycle-check.py,
    blocked-signal-resolution-check.py). Losing the ARCHIVE falls back to
    exactly the pre-guard-1890 behaviour (an archived parent reads as
    unresolvable, so the Unblock is left alone) — a false-NEGATIVE direction:
    the sweep does less, visibly. Losing an ACTIVE source instead would make a
    still-pending parent look absent and could sweep a live Unblock, so that
    path stays guard-383 fatal.

    An EMPTY archive is a valid state (fresh world), NOT a failure — returning
    None there would make every clean world look degraded.
    """
    try:
        raw = _rt.aspirations_read(source=source, archive=True)
    except _rt.RtError as e:
        print(f"unblock-parent-status-sweep: {source} archive read failed "
              f"(degrading): {e.body or e}", file=sys.stderr)
        return None
    data = _tolerant_decode(f"{source} archive", raw)
    if data is None:
        return None
    aspirations = data.get("aspirations") if isinstance(data, dict) else data
    return [(asp, source) for asp in (aspirations or [])]


def _build_archived_id_set(archived_aspirations):
    """Return {goal_id} for every goal living in an ARCHIVED aspiration.

    A SET, not a status map, on purpose: the parent's own frozen status is not
    the signal here — its ASPIRATION being archived is. A goal that froze as
    `pending` inside a retired aspiration is just as dead as one that froze as
    `completed`, so keying on membership avoids re-deriving the terminal
    question from a status that stopped being maintained.
    """
    ids = set()
    for asp, _src in archived_aspirations:
        for g in (asp.get("goals") or []):
            gid = g.get("id")
            if gid:
                ids.add(gid)
    return ids


def _age_hours(ts):
    if not ts:
        return None
    try:
        t = parse_naive_iso(ts)
        return (dt.datetime.now() - t).total_seconds() / 3600
    except Exception:
        return None


def _is_unblock_goal(g):
    return bool(UNBLOCK_TITLE_PATTERN.match(g.get("title", "") or ""))


def _foreign_agent_owner(origin_signal):
    """Owner name if this starvation key names ANOTHER agent, else None.

    THE g-001-NN ID SPACE IS NOT UNIQUE ACROSS THE FLEET. Per-agent asp-001
    queues reuse it: every agent has its own `g-001-02`, so that id names five
    different goals fleet-wide. recurring-starvation-check._origin_signal
    qualifies agent-source keys precisely for this reason
    ("unblock:recurring-starved-<owner>-<goal-id>"); world-source keys are left
    bare because world ids ARE globally unique.

    This guard exists because the new fallback rules would otherwise strip that
    qualifier away and hand back a bare `g-001-02`, and BOTH downstream
    outcomes are wrong: `_build_status_index` covers world + THIS agent's
    queues, so a foreign id either resolves against OUR identically-numbered
    goal (wrong status, silently) or is absent — and absence defaults to
    "archived", which is IN TERMINAL_STATES, so the sweep would mark the
    Unblock resolved on the strength of a goal it never read. The failure is
    worse than the gap it closes: not-parsing costs one un-swept Unblock,
    mis-parsing closes a live one against a stranger's status.

    Not reachable via rules 1-3 (none of them parse this shape), so this only
    ever gates the g-115-5647 fallbacks.
    """
    m = AGENT_QUALIFIED_STARVED_PATTERN.match(origin_signal or "")
    if not m:
        return None
    owner = m.group(1)
    me = (os.environ.get("MIND_AGENT") or "").strip()
    # No binding => cannot prove the key is ours, so treat it as foreign. The
    # fail-safe direction: skip rather than resolve against an unknown queue.
    return None if (me and owner == me) else owner


def _sole_goal_id(text):
    """The one goal-id in `text`, or None if there are zero or several.

    SKIP RATHER THAN GUESS (g-115-5647). Zero and ambiguous both return None,
    deliberately: an Unblock reading "... blocked by g-A, needed for g-B" has
    two referents and no way to rank them here, and picking either would sweep
    a goal against the wrong parent's status. The `for` anchor above is what
    disambiguates that case; when it is absent and the text carries more than
    one id, the honest answer is "unparseable", which the caller already
    reports.

    Measured on the live corpus at fix time: 0 of 20 non-terminal Unblocks had
    a multi-id title, so this guard costs nothing today. It is here for the
    corpus this rule will meet later — guard-2201, do not widen a matcher over
    a live corpus without bounding what it admits.
    """
    ids = set(GOAL_ID_EMBEDDED_PATTERN.findall(text or ""))
    return ids.pop() if len(ids) == 1 else None


def _parse_parent_id(g):
    """Extract parent goal-id from Layer D shape. Returns goal-id or None.

    Priority order (matches Layer D capability-gate emission):
      1. origin_signal "unblock:<g-id>" — exact form
      2. Title "Unblock: <verb> for <g-id>" — legacy Layer D title (before 2026-12-11)
      3. discovered_by "<g-id>" — legacy/manual unblock. NOTE: the main
         loop additionally applies _provenance_fp_guard to priority-3
         links (rb-3887) — this parser stays permissive by design.
      4. origin_signal carrying exactly ONE embedded id (g-115-5647)
      5. Title carrying exactly ONE id, no `for` anchor (g-115-5647)

    RULES 4-5 ARE APPENDED BELOW THE ORIGINAL THREE, NOT MERGED INTO THEM, so
    every previously-parseable goal resolves through exactly the same rule as
    before and this change can only ADD recoveries.

    WHY THEY WERE NEEDED. Rule 1 requires the id to FOLLOW "unblock:" AND be
    end-anchored; rule 2 requires the literal word "for". The framework's own
    filers emit neither shape. origin_signal is auto-derived from the title
    slug, and recurring-starvation-check._origin_signal emits
    "unblock:recurring-starved-<goal-id>" (or "...-<owner>-<goal-id>" for
    agent-source), where the id is at the END but not immediately after the
    prefix — rejected by rule 1 on the prefix requirement, and by rule 2 for
    want of a "for". Two components each working as designed, structurally
    unable to talk to each other (guard-1802 narrow-predicate class).

    RE-DERIVED baseline on this box, which DIFFERS from the goal record and is
    recorded rather than inherited (guard-1835): 20 non-terminal Unblocks, of
    which 3 parsed — all three via rule 3 (discovered_by), none via 1 or 2. The
    goal's headline of "0 of 21" does not reproduce; the actionable gap does:
    10 recoverable single-id goals, 0 ambiguous.
    """
    os_ = (g.get("origin_signal") or "").strip()
    m = ORIGIN_SIGNAL_PATTERN.match(os_)
    if m:
        return m.group(1)
    title = g.get("title") or ""
    mm = TITLE_FOR_PATTERN.search(title)
    if mm:
        return mm.group(1)
    db = (g.get("discovered_by") or "").strip()
    if GOAL_ID_PATTERN.match(db):
        return db
    if _foreign_agent_owner(os_):
        # Cross-agent id-space collision — resolving this locally would be
        # WORSE than not resolving it. See _foreign_agent_owner.
        return None
    return _sole_goal_id(os_) or _sole_goal_id(title)


def _build_status_index(all_aspirations):
    """Return {goal_id: status} across world + agent active queues."""
    idx = {}
    for asp, _src in all_aspirations:
        for g in (asp.get("goals") or []):
            gid = g.get("id")
            if gid:
                idx[gid] = g.get("status")
    return idx


def _build_recurrence_index(all_aspirations):
    """{goal_id: (interval_hours, lastAchievedAt)} for RECURRING goals only.

    Non-recurring goals are omitted entirely, so membership in this index IS
    the "is the parent recurring" test at the call site.
    """
    idx = {}
    for asp, _src in all_aspirations:
        for g in (asp.get("goals") or []):
            gid = g.get("id")
            if gid and g.get("recurring"):
                idx[gid] = (g.get("interval_hours"),
                            g.get("lastAchievedAt"))
    return idx


def _build_recurring_goal_index(all_aspirations):
    """{goal_id: (goal record, queue)} for RECURRING goals only.

    Companion to _build_recurrence_index: that one keeps the 2-tuple the old
    cadence predicate needed; this keeps the WHOLE record because the detector's
    basis needs the goal's own achievedCount/created_at/lastAchievedAt for its
    lifetime-average fallback (g-115-14443 Cause B). The queue, "world" or
    "agent", decides whose late runs that basis is taken from. Membership is the
    same "is the parent recurring" test.
    """
    idx = {}
    for asp, src in all_aspirations:
        for g in (asp.get("goals") or []):
            gid = g.get("id")
            if gid and g.get("recurring"):
                idx[gid] = (g, src)
    return idx


def _is_starvation_unblock(g):
    """True when THIS Unblock was filed by recurring-starvation-check.

    THE CADENCE PREDICATE BELOW IS ONLY VALID FOR THIS POPULATION, and
    `_recurring_parent_resolved`'s own docstring already says so: "for a
    starvation Unblock the status test can still come out right ... it would
    come out WRONG for any other Unblock about a recurring parent." The code
    did not gate on it, so every Unblock whose parent happened to be recurring
    was resolved by a threshold denominated in the starvation population's unit
    (guard-4946: a constant carried across a population split is still in the
    OLD unit — the fix is to restrict the population, never to retune).

    WHY IT MATTERS, MEASURED (alpha, 2026-08-31/09-01). g-306-284's
    close was returning HTTP 500 while the write LANDED, so each failed retry
    advanced `lastAchievedAt`. Two successive Unblock goals filed to
    investigate that exact defect (g-115-8485, then g-115-8501 sixty seconds
    after filing) were auto-skipped here with "recurring cadence has resumed" —
    the defect's own symptom read as evidence the defect had resolved. Neither
    was a starvation Unblock; neither was asking whether the cadence had
    resumed. Encoded as guard-5708.

    Both origin_signal forms emitted by recurring-starvation-check._origin_signal
    are matched by the shared prefix: world "unblock:recurring-starved-<goal-id>"
    and agent "unblock:recurring-starved-<owner>-<goal-id>"
    (AGENT_QUALIFIED_STARVED_PATTERN). Prefix rather than either full pattern on
    purpose — this gate must ADMIT the whole starvation population, and a
    tightened id-shape here would silently eject rows the detector still files
    (guard-1802: a downstream predicate narrower than the gate that creates the
    population reports clean forever).
    """
    return (g.get("origin_signal") or "").strip().startswith(
        "unblock:recurring-starved-")


def _recurring_parent_resolved(interval_hours, last_achieved, basis_hours=None):
    """(resolved: bool|None, reason: str) for a RECURRING parent.

    STATUS IS THE WRONG PREDICATE FOR A RECURRING PARENT (g-115-5647). A
    recurring goal cycles pending -> completed -> pending, sitting at
    "completed" only between a fire and aspirations-recover-recurring flipping
    it back. So `status in TERMINAL_STATES` samples a TRANSIENT state: it is
    true for a few minutes per cycle and false the rest of the time, and which
    one the sweep sees is down to when it happened to run.

    For a starvation Unblock ("recurring goal g-X has stopped firing") the
    status test can still come out right, but for the wrong reason, and it
    would come out WRONG for any other Unblock about a recurring parent. The
    question that actually matters is whether the cadence has RESUMED.

    THRESHOLD IS BORROWED, NOT INVENTED. recurring-starvation-check.py filed
    these Unblocks at `age_h > limit_hours(interval, basis)`, so the honest
    resolution predicate is the negation of the filing predicate, asked of that
    same function: resolved once the parent is no longer starved by the rule that
    declared it starved. A stricter threshold would strand Unblocks the
    detector would no longer file; a looser one would close Unblocks it still
    would.

    THE BASIS IS THE DETECTOR'S, NOT THE DECLARED INTERVAL (g-115-14443
    Cause B). The detector computes its basis as
    `max(interval_hours, recent_actual_p50)` — the DECLARED cadence OR the
    goal's demonstrated cadence, whichever is larger — and files at that
    basis. A downstream predicate narrower than the gate that creates the
    population reports clean forever (guard-1802). The pre-fix code used the
    DECLARED interval alone, so a parent whose demonstrated cadence is SLOWER
    than its declared one (g-001-10: declared 2.7h, demonstrated p50 ~16.5h)
    read "still starved" at an age the detector itself would never file
    (18.2h, little more than one 16.5h cadence). `basis_hours` carries the detector's
    own basis; None (no samples, or the caller did not compute one) falls back
    to the declared interval — the pre-fix behaviour, kept for backward
    compatibility and as the fail-safe direction. The reason string names the
    BASIS, not the declared interval, so a reader is not told "2.7h cadence"
    while the limit used 16.5h.

    A HOME'S SLEEP IS NOT AN OVERDUE (g-391-421). The detector counts a goal past
    its limit in a home only once its Mind has been awake for that long since the
    goal last ran, in the present run (its reason 7), so a parent it would not file
    now is resolved here by the same rule. A goal that really is passed over is
    filed again when a run lasts past the limit: that run is an episode of its own,
    so an alarm closed here does not silence it.

    Returns None (undecidable) rather than a guess when the fields needed are
    missing or unparseable, or the detector cannot be loaded to say its limit —
    the caller reports and skips, which is the fail-safe direction for a write
    that closes a goal.
    """
    try:
        interval = float(interval_hours)
    except (TypeError, ValueError):
        return None, "recurring parent has no usable interval_hours"
    if interval <= 0:
        return None, f"recurring parent interval_hours={interval_hours!r} is not positive"
    age_h = _age_hours(last_achieved)
    if age_h is None:
        return None, "recurring parent has no parseable lastAchievedAt"
    # The detector's basis (max of declared interval and demonstrated p50), or
    # the declared interval when no basis was supplied. Never BELOW the declared
    # interval: the detector raises the basis, never lowers it (guard-4035).
    try:
        basis = float(basis_hours) if basis_hours is not None else interval
    except (TypeError, ValueError):
        basis = interval
    if basis < interval:
        basis = interval
    detector = _load_detector()
    if detector is None:
        return None, "recurring-starvation-check.py could not be loaded, so its limit is unknown"
    limit = detector.limit_hours(interval, basis)
    if age_h <= limit:
        return True, (f"recurring cadence has resumed "
                      f"(last fired {age_h:.1f}h ago, within the {limit:.1f}h "
                      f"the detector allows a {basis:.1f}h cadence)")
    awake_h = detector._awake_hours(last_achieved)
    if awake_h is not None and awake_h <= limit:
        return True, (f"the detector would not file this now: of the {age_h:.1f}h since it last "
                      f"fired this home's Mind has been awake for {awake_h:.1f}h in its present "
                      f"run, and only more than {limit:.1f}h awake counts")
    return False, (f"recurring parent still starved "
                   f"(last fired {age_h:.1f}h ago = {age_h / basis:.2f}x "
                   f"its {basis:.1f}h cadence)")


_DETECTOR_MOD = None
_DETECTOR_MOD_FAILED = False


def _load_detector():
    """Importlib-load recurring-starvation-check.py; None when unavailable.

    THE DETECTOR IS THE SSOT FOR ITS OWN LIMIT AND BASIS. The detector files
    these Unblocks at `limit_hours(interval, max(interval, recent p50))`; the
    sweep resolves them at the same rule, so both must be COMPUTED the same way,
    not guessed. So this imports the detector's own functions (limit_hours,
    _recent_actual_p50, _lifetime_average_hours, _load_break_actuals, _awake_hours): a
    re-implementation here would drift the moment either side changes. Which
    late runs they are handed is still this file's part (_detector_basis_hours).

    Returns None when the module cannot be loaded (import error, missing
    attrs) — a recurring parent is then undecidable, and nothing is closed.
    """
    global _DETECTOR_MOD, _DETECTOR_MOD_FAILED
    if _DETECTOR_MOD is not None:
        return _DETECTOR_MOD
    if _DETECTOR_MOD_FAILED:
        return None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "recurring_starvation_check_mod",
            SCRIPT_DIR / "recurring-starvation-check.py")
        if spec is None or spec.loader is None:
            raise RuntimeError("no spec/loader for recurring-starvation-check.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except Exception:  # noqa: BLE001 — undecidable, never a guess
        _DETECTOR_MOD_FAILED = True
        return None
    required = ("limit_hours", "_recent_actual_p50", "_lifetime_average_hours",
                "_load_break_actuals", "_awake_hours")
    if any(not hasattr(mod, name) for name in required):
        _DETECTOR_MOD_FAILED = True
        return None
    _DETECTOR_MOD = mod
    return mod


def _detector_basis_hours(goal, queue):
    """The detector's filing basis for ONE goal: max(interval, p50) or None.

    Mirrors recurring-starvation-check.scan(): basis = declared
    interval, raised by the recent-actual p50 (median of the last
    BASIS_WINDOW actual_elapsed_hours, None below BASIS_MIN_SAMPLES); when
    there are no break samples the lifetime-average fallback
    (_lifetime_average_hours) may raise it further. Both raise-only
    (guard-4035): never BELOW the declared interval.

    Break samples are loaded from every agent's streak-breaks.jsonl
    (_load_break_actuals): pooled for a goal in the "world" queue, the bound
    agent's own for one in the "agent" queue, because such an id names a
    different goal in every agent's queue (g-115-8567). Fail-open throughout: an
    unreadable store can never crash the sweep.

    Returns None when no basis can be MEASURED (no samples, no lifetime data):
    the caller then uses the declared interval. Without the detector it is None
    too, and _recurring_parent_resolved closes nothing.
    """
    mod = _load_detector()
    if mod is None:
        return None
    try:
        interval = goal.get("interval_hours")
        basis_h = float(interval) if isinstance(interval, (int, float)) else 0.0
    except (TypeError, ValueError):
        return None
    if basis_h <= 0:
        return None
    try:
        by_agent: dict = {}
        break_actuals = mod._load_break_actuals(by_agent=by_agent)
        if queue == "agent":
            break_actuals = by_agent.get(
                (os.environ.get("MIND_AGENT") or "").strip(), {})
    except Exception:  # noqa: BLE001 — unreadable store: declared-interval basis
        break_actuals = {}
    try:
        p50 = mod._recent_actual_p50(goal.get("id", ""), break_actuals)
    except Exception:  # noqa: BLE001
        p50 = None
    if p50 is not None and p50 > basis_h:
        return float(p50)
    if p50 is None:
        try:
            life_h = mod._lifetime_average_hours(goal)
        except Exception:  # noqa: BLE001
            life_h = None
        if life_h is not None and life_h > basis_h:
            return float(life_h)
    return None


def _parse_ts(ts):
    """ISO timestamp/date string → NAIVE-LOCAL datetime, or None on missing/
    unparseable. Offset-aware stamps (e.g. +00:00 from a UTC-stamping box —
    the fleet is TZ-split, rb-3741) are converted to local then stripped
    naive (guard-982 pattern); without this, one aware stamp meeting a naive
    one at the `created < done` comparison raises TypeError and crashes the
    whole sweep."""
    if not ts:
        return None
    try:
        parsed = parse_naive_iso(ts)
    except Exception:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def _build_completed_ts_index(all_aspirations):
    """Return {goal_id: completed_at-or-completed_date-or-None} across queues.

    Companion index to _build_status_index (kept separate so that function's
    contract and tests stay untouched). completed_at (datetime) preferred;
    completed_date (bare date → parses as midnight) is the fallback, which
    biases the rb-3887 guard toward NOT sweeping same-day cases — the safe
    direction.
    """
    idx = {}
    for asp, _src in all_aspirations:
        for g in (asp.get("goals") or []):
            gid = g.get("id")
            if gid:
                idx[gid] = g.get("completed_at") or g.get("completed_date")
    return idx


def _build_parent_narrative_index(all_aspirations):
    """Return {goal_id: outcome_note + progress_note} across queues.

    Third companion index beside _build_status_index / _build_completed_ts_index,
    kept separate for the same reason: their contracts and tests stay untouched.
    Feeds _diagnostic_parent_guard below.

    BOTH NARRATIVE FIELDS, NOT JUST `outcome_note` (g-373-26, 2026-09-20). This
    was `_build_outcome_note_index` and read `outcome_note` alone, which is the
    field a parent is LEAST likely to record a non-discharge in: `guard-5228`
    makes `aspirations-update-goal.sh outcome_note` a REPLACE, so the framework
    steers every append-only narrative into `progress_note` via
    `goal-field-append.sh`. The guard below was therefore reading the one field
    the convention discourages writing to.

    MEASURED INSTANCE. g-373-26 closed `completed` while its own note said
    "End-to-end delivery into a live vessel's ReportApi is NOT proven by any of
    the above" — at offset 56,342 of its 70,091-char `progress_note`, with its
    8,311-char `outcome_note` containing no such statement at all. Its child
    g-373-109 (HIGH, asp-373, a BOOSTED closing lane) was auto-skipped 2026-09-20
    05:00:51 with "parent resolved without action needed", 28 minutes after a
    reclaim append to that child had recorded the non-delivery in writing.

    NEITHER HALF OF THE FIX WORKS ALONE, which is why they landed together:
    widening the field scope with the old marker list still matches only 2 of
    311 terminal goals and misses this one, and the new marker lives in the very
    field the old scope did not read. Measured before/after: 1 -> 3 of 311.

    This is the guard-1978 / guard-1242 class named in reclaim-routed-work.md
    rule 7 — "which store does the creating gate write DURABLY, and is that the
    store I am reading? Widen the READ; do not assume the WRITE widens with it."
    """
    idx = {}
    for asp, _src in all_aspirations:
        for g in (asp.get("goals") or []):
            gid = g.get("id")
            if gid:
                # str() on both halves: this index is built ONCE for the whole
                # corpus, so a single record with a non-string narrative would
                # raise at build time and take the ENTIRE sweep down — against
                # its stated fail-quiet/always-exit-0 contract. Pre-fix the same
                # bad record only broke its own parent lookup, so concatenating
                # here WIDENS the blast radius unless it is coerced. Found by
                # the fresh-eyes pass on this very change.
                #
                # The "\n" separator is load-bearing, not cosmetic: it stops a
                # marker from matching ACROSS the seam (an outcome_note ending
                # "...is not" plus a progress_note opening "proven..." must not
                # read as "is not proven"). Verified both directions.
                idx[gid] = (str(g.get("outcome_note") or "") + "\n"
                            + str(g.get("progress_note") or ""))
    return idx


# A parent that says, in its own close note, that the blocking condition still
# holds. Kept deliberately narrow and literal: every phrase here is an explicit
# statement about the DEPENDENT or the condition, not a mood word. "failed",
# "error" and friends are excluded on purpose — a parent can mention a failure
# it FIXED, and this guard must not fire on that.
_PERSISTS_MARKERS = (
    "stays blocked",
    "remains blocked",
    "still blocked",
    "unblock outcome: n/a",
    "unblock outcome was n/a",
    "unblock outcome n/a",
    "dependent goal stays blocked",
    "does not unblock",
    "did not unblock",
    "not unblocked",
    "condition persists",
    "still dark",
    #  (2026-09-20). The declarative "<the thing> is not proven" form.
    # Deliberately "is not proven" and NOT the bare "not proven": the same
    # parent also wrote "I have NOT proven what else holds it" about an
    # unrelated side question, and a first-person aside is not a statement
    # about the dependent. Measured on the live corpus (311 terminal goals
    # carrying a narrative): "is not proven" = 3, bare "unproven" = 7,
    # "still not" = 22. The tightest form that catches the instance wins
    # (guard-2201 — bound what a widened matcher admits).
    "is not proven",
)


def _diagnostic_parent_guard(parent_id, narrative_idx):
    """: a DIAGNOSTIC parent completes by CONFIRMING the problem.

    The sweep's core predicate — parent reached a terminal state, therefore the
    child Unblock is moot — assumes a parent completes by RESOLVING the blocking
    condition. A parent whose deliverable is a MEASUREMENT completes by
    confirming it. For that class the predicate is anti-correlated with what it
    is meant to detect: the child is closed at the exact moment its premise
    becomes best-evidenced.

    Rather than classify parents as diagnostic-vs-remedial (which needs a taxonomy
    nobody maintains), read what the parent SAYS about its own unblocking. In both
    confirmed instances the parent's close note stated outright that the dependent
    remained blocked.

    Returns a skip-reason string when the parent's own note says the condition
    persists; None when sweeping may proceed. Fails toward NOT sweeping, matching
    this file's stated bias: the FP direction kills live work, the miss direction
    is benign and other sweeps still cover it.

    Measured population at time of writing: TWO, both HIGH live-outage class, one
    day apart — a HIGH Unblock on an 8-day product-service outage (foxtrot,
    2026-09-01), and g-326-793 on the Environment Processor outage, swept at
    17:05 the same day, which had to be REFILED as g-326-795 because it would not
    stay reopened. Two is not a rate; the population remains unmeasured.
    """
    note = (narrative_idx.get(parent_id) or "").lower()
    if not note.strip():
        return None
    for marker in _PERSISTS_MARKERS:
        if marker in note:
            return (f"parent {parent_id} states in its own close notes "
                    f"(outcome_note or progress_note) that the blocking condition "
                    f"persists ({marker!r}) — a diagnostic parent completes by "
                    f"CONFIRMING the problem, so its completion is not evidence "
                    f"the child Unblock is moot (g-115-8586, field scope g-373-26)")
    return None


def _provenance_only_parent(g, parent_id):
    """True when parent_id came SOLELY from discovered_by (priority 3) —
    neither the origin_signal exact form nor the title 'for <g-id>' form
    matched. Mirrors _parse_parent_id's priority order."""
    if ORIGIN_SIGNAL_PATTERN.match((g.get("origin_signal") or "").strip()):
        return False
    if TITLE_FOR_PATTERN.search(g.get("title") or ""):
        return False
    return (g.get("discovered_by") or "").strip() == parent_id


def _provenance_fp_guard(g, parent_id, completed_ts_idx):
    """rb-3887 FP guard for created-after-parent-completion parent links.

    discovered_by carries TWO incompatible meanings: (1) legacy/manual
    unblock — the goal WAITS on that parent; (2) provenance — the completed
    goal whose audit DISCOVERED this work (the sq-013 work-discovery shape).
    An Unblock created AT/AFTER its parent's completion cannot have been
    waiting on it — that is shape (2), and sweeping it auto-skips brand-new
    live work (proven: g-115-2530/2531 auto-skipped within one iteration).

    Returns a skip-reason string when the link is provenance (or when the
    timestamps cannot PROVE a genuine wait — missing/unparseable stamps are
    guarded too: the FP direction kills live work, the miss direction is
    benign and other sweeps still cover it). Returns None when sweeping may
    proceed.

    g-115-2674 (2026-07-19) — TWO-TIER guard. The PROVEN test (both stamps
    present AND created >= done) now applies at ALL link priorities; the
    CONSERVATIVE test (stamps missing/unparseable) stays priority-3-only,
    exactly as before.

    Why the proven test had to widen: priority-1/2 links were fully exempt on
    the premise that "Layer D emits those at defer time by construction".
    That premise is FALSE for a hand-filed follow-up Unblock —
    `origin_signal: unblock:<parent>` is also the DOCUMENTED convention for
    filing one by hand, so the field cannot distinguish a Layer-D
    auto-conversion from an agent-authored follow-up. The hole fired: 7 live
    goals auto-skipped fleet-wide, incl. two HIGH goals killed within minutes
    of filing (g-312-09, g-318-63) and a HIGH heartbeat-writer fix
    (g-115-2182) dead 5 days.

    Why the conservative test did NOT widen: a parent whose terminal status
    is `skipped` carries no completion stamp at all, so widening the
    missing-stamp branch would guard nearly every skipped-parent pair and
    silently reduce the sweep to a near-no-op. That is a real cost with no
    matching benefit — the observed incident is fully caught by the PROVEN
    branch (g-312-08 completed_date 2026-07-19 -> midnight; child created
    08:37 -> created >= done -> guarded). Keeping the conservative branch
    scoped preserves the sweep's existing reach.

    Net: genuine Layer-D goals are unaffected (filed at defer time while the
    parent is still pending, so created < done and this returns None).
    """
    created = _parse_ts(g.get("created_at"))
    done = _parse_ts(completed_ts_idx.get(parent_id))
    if created is not None and done is not None:
        lead = (done - created).total_seconds()
        if lead > CLOSE_SEQUENCE_WINDOW_S:
            return None  # genuine wait: Unblock long predates parent completion
        if lead > 0:
            why = (f"goal created {created.isoformat()} only {lead:.0f}s before "
                   f"parent completion {done.isoformat()} — inside the "
                   f"{CLOSE_SEQUENCE_WINDOW_S}s close-sequence window")
        else:
            why = (f"goal created {created.isoformat()} at/after parent "
                   f"completion {done.isoformat()}")
    else:
        # Stamps cannot PROVE anything. Conservative guard stays scoped to
        # priority-3 (discovered_by-only) links — see docstring.
        if not _provenance_only_parent(g, parent_id):
            return None
        why = "created_at/parent-completion timestamp missing or unparseable"
    return (f"parent link is provenance, not a wait ({why}) — "
            f"rb-3887 created-after-parent-completion FP guard "
            f"(all link priorities since g-115-2674)")


# UNIFIED 2026-08-14 (merge resolution on a fleet box).  and  are
# the SAME guard, discovered independently on two Bodies from the SAME live
# instance () within hours. Git conflicted on the two function bodies
# -- the LUCKY case, because it announced itself -- while AUTO-MERGING their two
# call sites without complaint, so the merged sweep called both. That silent
# half is the damage; the conflict is not.
#
# The union takes each side's stronger half:
#   from : the [Cc][Aa][Ss][Ee] spelling (local's lowercase-only
#     `case` missed `Case A` / `CASE A`), the uppercase-A discriminator, and
#     the measured rationale below.
#   from : description/title/origin_signal coverage (the marker half
#     read description alone) and the residual/remainder/delivers-only tokens.
#
# NO GLOBAL re.IGNORECASE -- it would make the `A` case-insensitive and pull in
# ordinary English ("in which case a", "worst case a"). First letters are
# spelled as explicit classes instead.
#
# TRADE-OFF INTRODUCED BY THIS MERGE, stated rather than left to be found:
# `[Rr]emainder` subsumed `[Uu]nfinished remainder`, so the latter's
# independent-pin property (deleting the token turns a test red) was weakened --
# it passed via the broader branch.
#
# THAT BARE `[Rr]emainder` BRANCH WAS RETIRED 2026-08-15 (, alpha,
# on a fleet box). It was 3 for 3 FALSE POSITIVES on every live instance
# hand-checked, and matched ZERO genuine successors -- both real ones match on
# `[Cc]ase A`. "Remainder" is ordinary English and the matches were ordinary
# English, in prose about something else entirely:
#     "...will read fresh for the entire REMAINDER OF THE DAY..."
#     "...25 -> 1, the REMAINDER being cross-world-inject-goal.sh:109..."
#     "...whose REMAINDER is carried by successor ..."  <- about
#               a DIFFERENT goal, named only to explain what was NOT filed alongside
#
# RESIDUAL, MEASURED AND KEPT ON PURPOSE: retiring the token cleared the first
# two and NOT the third --  still flags, on `[Ss]uccessor`, because the
# same sentence names another goal's successor. So the failure mode is the TOKEN
# CLASS (ordinary prose about other goals), not one token, and `[Ss]uccessor` has
# it too. That branch stays: on the live NON-TERMINAL population it flags 1 of 30
# and that one is genuine, and the KNOWN LIMIT below needs it for reducer-filed
# successors that carry no case letter.  is `skipped`, so the sweep
# never scans it and the FP is inert THERE -- but see the second-consumer warning
# in the docstring: it was NOT inert for a restoration pass reading the same
# predicate.
#
# WHY THIS IS NOT MERELY COSMETIC, and why the asymmetry argument below does not
# excuse it: a false positive here makes an ORDINARY Unblock permanently
# undischargeable, which is exactly the  direction (the same predicate
# UNDER-discharging). 's own description predicted it in as many words
# -- "a fix that only narrows it makes  worse" -- and one token did.
# Every other token survives, so both hand-verified successors stay protected;
# `[Uu]nfinished remainder` becomes load-bearing again, which is what the pin
# above was always documenting.
SUCCESSOR_MARKER_PATTERN = re.compile(
    r"\b[Cc][Aa][Ss][Ee]\s+A\b"
    r"|\b[Ss]uccessor\b"
    r"|\b[Uu]nfinished remainder\b"
    # Narrowed replacement for the retired bare token, NOT a restoration of it.
    # 's suite pins "the remainder of the parent's outcome", and that
    # intent is right -- the successor sense of "remainder" is always OF
    # something (the parent, or the parent's goal id). The ordinary-English
    # sense that produced all three false positives never is: "remainder of the
    # DAY", "the remainder BEING <path>". Requiring the object is what separates
    # them, and it is the whole difference.
    r"|\b[Rr]emainder of (?:the parent|g-\d)"
    r"|[Ss]anctioned scope"
    r"|\b[Rr]esidual\b"
    r"|[Dd]elivers only"
)

# Checked in this order; first hit wins. description leads because the filing
# conventions (worker-loop case letter, "successor preserving ...") land there.
# origin_signal is included but outcome_note deliberately is NOT -- this sweep
# WRITES outcome_note itself, so matching it would key the guard on partly
# self-authored text.
SUCCESSOR_MARKER_FIELDS = ("description", "title", "origin_signal")


def _live_defer_guard(g):
    """A LIVE `defer_reason` says the work is PARKED, and parked is not moot.

    The sweep's premise is that a terminal parent discharges the Unblock. A
    goal carrying a defer_reason asserts the opposite on its own record: the
    work is still WANTED and is waiting on a named condition that some OTHER
    lane already owns and re-probes -- precondition-defer-recheck (precheck
    0.5b.3), defer-recheck (0.5b.4), credential-defer-recheck (0.5b.9),
    human-blocked-defer-join (0.5b.15). Two lanes deciding one row means the
    row is decided by whichever happens to run first.

    THE COST OF THE MISSING GUARD IS NOT A MISLABEL, IT IS A PERMANENT LOSS
    (guard-1690). The mark writes status=skipped, and a skipped goal holding a
    live dependency sits in a DEAD ZONE: invisible to completion math (skipped
    is not outstanding) AND invisible to the blocked-signal sweeps (0.5b.11 /
    0.5b.12 scan status=blocked, not skipped), so nothing ever resurfaces it
    when the condition lands. The same mark REPLACES outcome_note with this
    sweep's own 326-char string, destroying the text that names the condition
    -- so afterwards there is no record of what it was waiting for.

    MEASURED INSTANCE (2026-09-14, zeta, uname -r
    6.8.0-139-generic): g-326-917, a live product goal in foxtrot's game-platform
    lane, `defer_reason: "precondition_unmet: g-326-918 ..."`, outcomes 1/2/4
    verified on ppe, 6,831-char outcome_note holding that evidence. Its parent
    g-326-913 is completed, so it was this sweep's ONE candidate of 121
    scanned / 21 eligible. Only the UNRELATED field-shrink guard refused the
    note write (6831 -> 326 chars, 5% against a 25% floor), leaving applied=0
    and the status untouched -- a guard built for read-modify-write errors
    catching a semantic one by luck. It re-fires every iteration on every box,
    and a single --override-shrink discharges it.

    WORSE THAN MERELY UNGUARDED: `defer_reason_set_at` is already read here as
    an AGE BASIS (the `ref_ts` fallback in the scan loop), so a defer does not
    just fail to protect the goal -- its timestamp AGES the goal INTO
    eligibility. The one field that says "another lane owns this row" was
    wired to the threshold that admits it.

    ANY non-empty defer_reason, not just the structured prefixes: every prefix
    has an owning lane, and a prefix taxonomy here would drift out of sync
    with `gates/defer_classifier.py` (the SSOT). This matches the
    completed-not-closed slate, which excludes deferred rows for the identical
    reason. A stale defer is not a permanent exclusion -- the owning lane
    clears it and this sweep sees the row on its next run (guard-3419: a defer
    must be a lease with a release path, never a permanent exclusion).

    Like `_successor_marker_guard`, a hit here causes INACTION, so breadth is
    the safe direction and a false NEGATIVE is what kills work.
    """
    dr = g.get("defer_reason")
    if not dr:
        return None
    head = str(dr).strip().replace("\n", " ")[:120]
    return ("carries a LIVE defer_reason — parked work is not moot, and the "
            "defer lane that owns it re-probes it (precheck 0.5b.3 / 0.5b.4 / "
            "0.5b.9 / 0.5b.15). Marking it skipped would put a goal holding a "
            "live condition into guard-1690's dead zone AND clobber the note "
            f"naming that condition: \"{head}\"")


def _successor_marker_guard(g):
    """ + . A SUCCESSOR's parent being terminal is why it EXISTS.

    The whole sweep rests on one premise: the Unblock waits ON the parent, so a
    terminal parent makes it moot. For a SUCCESSOR goal that premise inverts --
    a successor is filed precisely BECAUSE the parent completed while leaving
    residual scope, so `parent.status=completed` is its PRECONDITION, not its
    discharge. Sweeping it kills live work and writes an outcome_note that
    contradicts the goal's own description.

    MEASURED INSTANCE (2026-08-14, alpha): g-350-215 carries the verbatim
    description "case A - successor preserving g-350-202 sanctioned scope" and
    the verbatim sweep note "parent resolved without action needed
    (parent_id=g-350-202, parent.status=completed)". Real product work. It was
    killed 10 minutes after its parent closed, and re-killed 162s after a
    manual re-open.

    WHY `_provenance_fp_guard` CANNOT CATCH THIS, which is the part worth
    reading before touching either guard. That guard asks whether the Unblock
    was created AT/AFTER the parent's completion; a successor filed at close
    time is created BEFORE it, because filing the successor is part of closing
    the parent and closing takes hours. Measured on the instance: successor
    created 03:35:05, parent completed 07:40:03 -- lead 14,698s against
    CLOSE_SEQUENCE_WINDOW_S=900, so that guard returns None with the reason
    "genuine wait: Unblock long predates parent completion". The failure is not
    that the temporal guard misses this case; it is that the guard reads it
    BACKWARDS, and grows MORE confident the more thorough the parent's
    execution was. Widening CLOSE_SEQUENCE_WINDOW_S cannot fix that without
    guarding nearly every pair -- the two signals are genuinely independent, so
    this is a second guard rather than a tuning of the first.

    WHY NOT `parent_id`, the obvious structural answer and the filing goal's own
    suggested remedy: measured 0 of 2072 non-terminal goals fleet-wide carry a
    populated `parent_id`. The field is never written, so a predicate built on
    it would never fire. (guard-1719 -- a goal's diagnosis and its prescribed
    remedy carry different evidentiary weight; the diagnosis was exact and the
    remedy named a field that does not exist.)

    THE ASYMMETRY INVERTS guard-1923's usual advice, deliberately. Elsewhere a
    broad token is dangerous because a hit causes ACTION; here a hit causes
    INACTION (the sweep declines), so breadth is the SAFE direction and a false
    NEGATIVE is what kills work. Breadth is still bounded, because a marker
    matching everything would silently reduce the sweep to a no-op.

    ** THAT ASYMMETRY IS A PROPERTY OF THIS CONSUMER, NOT OF THE PREDICATE, AND
    THE NEXT CONSUMER INVERTS IT BACK. ** Measured 2026-08-15 (g-115-6252): a
    RESTORATION pass -- "find goals this sweep falsely discharged and re-open
    them" -- reads this same predicate, and there a hit causes ACTION. Run over
    the 7 goals carrying the sweep's discharge note it flagged 2, and one
    (g-115-6232) was a false positive that would have re-opened a correctly
    discharged goal. Hand-verification caught it; the predicate did not, and the
    safety argument above reads as blanket reassurance right up to the moment it
    stops applying. Any second consumer of SUCCESSOR_MARKER_PATTERN must
    hand-verify hits before acting on them.

    RE-MEASURED 2026-08-15 across all three fields, closing the un-re-measured
    note this paragraph used to carry: the title/origin_signal extension adds
    ZERO flags on this population (description-alone and all-three both returned
    4 of 30 before the `[Rr]emainder` retirement). After it: 2 of 30 flagged,
    28 stay sweepable, and both flagged goals are the genuine hand-verified
    successors (g-350-215, g-115-6161) -- so the retirement removed only false
    positives and cost no coverage. Population is 30, not the 32 cited before.

    THE UPPERCASE `A` IS LOAD-BEARING -- do not "tidy" this to IGNORECASE. The
    ruling's case letter is always uppercase; the English phrase is always
    lowercase ("in which case a...", "worst case a...", "special-case a single
    filename"). Case-insensitive matching pulled 7 such English false positives
    into a 45-hit whole-population set. "case" itself varies (case/Case/CASE),
    which is why only the `A` is pinned.

    KNOWN LIMIT, stated rather than left to be discovered: the case-letter
    marker exists only because the worker-loop g-306-250 ruling obligation 1
    REQUIRES a worker to stamp it. A successor filed by the REDUCER carries no
    case letter -- the secondary tokens are the natural-language forms that
    reach those. This is a strict improvement over sweeping every successor,
    not a complete discriminator; the complete one needs a successor relation
    the schema does not currently record.

    Returns a skip-reason string when the goal declares itself a successor,
    else None.
    """
    for field_name in SUCCESSOR_MARKER_FIELDS:
        m = SUCCESSOR_MARKER_PATTERN.search(g.get(field_name) or "")
        if m:
            return (f"goal declares itself a SUCCESSOR -- {field_name} asserts "
                    f"{m.group(0)!r}: the terminal parent is this goal's "
                    f"PRECONDITION, not its discharge (g-115-6252 + g-115-6223 "
                    f"successor-marker guard; do not sweep)")
    return None


#  shipped this behaviour under its own name and its own test suite.
# The alias keeps that suite meaningful against the unified implementation
# rather than deleting one Body's work to settle a merge.
_successor_scope_guard = _successor_marker_guard


# --------------------------------------------------------------------------
# The lost-update guard (). Sits directly above _mark_skipped because
# it exists only to gate it.
# --------------------------------------------------------------------------

# IMPORTED, never redefined. `_is_owncloud_backend`'s own docstring says it
# "mirrors the dispatch in liveness_check.py so both authoritative-read paths
# agree" — a third copy here would be a second predicate for a question another
# module already owns (guard-2783), and it would drift silently the first time
# a backend name is added, in the direction that makes this guard read the
# mirror while believing it read the store.
from _team_state import (  # noqa: E402
    _is_owncloud_backend,
    PROV_AUTHORITATIVE,
    PROV_LOCAL_MIRROR,
    PROV_NONE,
)

# The refusal POLICY is shared with the sibling scan-then-write sweeps
# (routing-audit-target-status-sweep, parent-supersession-sweep). Only the
# policy moved; the authoritative READ below stays local on purpose, so the
# module-attribute stubs in test_unblock_parent_lost_update_guard.py still
# resolve at call time (guard-2385). See _sweep_write_guard's header for why
# the split falls exactly there.
from _sweep_write_guard import (  # noqa: E402
    COMPLETION_PROVENANCE_FIELDS as _COMPLETION_PROVENANCE_FIELDS,
    reread_goal_authoritative as _shared_reread_goal_authoritative,
    stale_candidate_reason as _shared_stale_candidate_reason,
)


def _reread_goal_authoritative(source, goal_id):
    """``(goal, provenance)`` from the STORE OF RECORD — thin seam over the
    shared reader in `_sweep_write_guard`.

    Both collaborators are passed EXPLICITLY and are resolved as module globals
    at call time, which is what keeps `monkeypatch.setattr(mod,
    "_read_aspirations", ...)` and `monkeypatch.setattr(mod,
    "_is_owncloud_backend", ...)` working in this file's tests (guard-2385).
    Do not "simplify" this by letting the shared module import them itself: the
    patches would still apply and would silently stop being consulted.

    See `_sweep_write_guard.reread_goal_authoritative` for WHY this is an
    authoritative read rather than a local re-read or a lock.
    """
    return _shared_reread_goal_authoritative(
        source, goal_id,
        read_aspirations=_read_aspirations,
        is_owncloud=_is_owncloud_backend,
        label="unblock-parent-status-sweep",
    )


def _authoritative_verdict(source, goal_id):
    """``(goal, reason)`` — ONE store-of-record read, and the shared verdict on it.

    `_mark_skipped` needs the RECORD as well as the verdict (g-306-510): which
    note it may write depends on the goal's execution history, and that has to
    come from the same authoritative read the write decision was made on. A
    second read could disagree with the first, and the scan-time record may be
    a mirror that never saw the claim.
    """
    goal, prov = _reread_goal_authoritative(source, goal_id)
    return goal, _shared_stale_candidate_reason(goal, prov)


def _stale_candidate_reason(source, goal_id):
    """``None`` when the write may proceed, else the refusal reason.

    Thin seam over the SHARED policy in `_sweep_write_guard`. The read stays
    here and the judgement lives there — see that module's header for why the
    split falls exactly on that line, and why moving the read too would have
    silently disarmed this file's own test stubs.

    The reader is looked up through the module namespace at CALL time (not
    captured at import), which is what keeps
    `mod._reread_goal_authoritative = ...` working in the tests.
    """
    return _authoritative_verdict(source, goal_id)[1]


# : the note for an Unblock an agent WORKED, and the one for the rest.
# Both prefixes are dedup keys (`_is_already_swept`).
_WORKED_NOTE_PREFIX = "parent resolved; this Unblock was worked"
_NO_ACTION_NOTE_PREFIX = "parent resolved without action needed"
# What stood in outcome_note before this sweep goes below its own note, after this line.
_KEPT_NOTE = "\n\nPRESERVED prior outcome_note:\n"

# Execution HISTORY, which survives a release (see `_sweep_write_guard`
# ACTIVE_CLAIM_FIELDS for the measurement) — so it is still on the record when
# this sweep arrives after the claim is gone.
_EXECUTION_HISTORY_FIELDS = ("started", "executed_by", "executed_by_sid")


def _mark_skipped(source, goal_id, parent_id, parent_status,
                  metrics_path=None, aspiration_id=None):
    """Mark Unblock goal as skipped with parent-resolved outcome_note.

    INVARIANT: uses sys.executable directly. Same rationale as
    parent-supersession-sweep._mark_superseded — bash on Windows can resolve
    to WSL bash.exe with surprising PATH semantics; aspirations-update-goal.sh
    just shells aspirations.py with the same args.

    g-115-6332: re-asserts the candidate predicate against the STORE OF RECORD
    immediately before writing, and refuses when it no longer holds. The scan
    that produced this candidate ran over the whole eligible set, so the
    scan->apply gap is unbounded in principle and was 3 seconds in the measured
    incident. See `_stale_candidate_reason` for why this is an authoritative
    read rather than a re-read or a lock.

    NOT A RARE COINCIDENCE, which is why the guard is worth its cost: for an
    Unblock goal, executing it CORRECTLY is what drives its parent terminal — so
    the success path is exactly what makes the goal an eligible candidate while
    it is still in flight. The race is structurally coupled to the good outcome.
    """
    goal, stale = _authoritative_verdict(source, goal_id)
    if stale is not None:
        print(f"[unblock-parent-status-sweep] REFUSED {goal_id}: {stale}",
              file=sys.stderr)
        # COUNT the refusal. A silent no-op is indistinguishable from never
        # having raced, which would make this guard's own effectiveness
        # unmeasurable — and an unmeasurable guard is the one that gets
        # "simplified" away later.
        _append_metric(metrics_path, {
            "type": "unblock_parent_refused_stale_candidate",
            "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
            "goal_id": goal_id,
            "source": source,
            "aspiration_id": aspiration_id,
            "parent_id": parent_id,
            "parent_status": parent_status,
            "reason": stale,
            "agent": os.environ.get("MIND_AGENT", "") or None,
        })
        return False

    # The PREFIX is a dedup key, not prose: `_is_already_swept`,
    # `_successor_marker_guard` and 6 tests all `startswith` it, so the caveat is
    # APPENDED rather than folded into the phrase. : "without action
    # needed" asserts something this sweep cannot know. It reads CURRENT state
    # and cannot see the write that produced it, so an agent fix applied minutes
    # earlier is byte-indistinguishable from self-resolution — measured on
    # , where the sweep's own tolerance test passed only because it was
    # computing against an interval_hours the agent had corrected 8 minutes
    # before. That mis-records real agent work as unattended, and it errs toward
    # UNDER-counting, which is the direction nobody notices.
    note = (f"{_NO_ACTION_NOTE_PREFIX} "
            f"(parent_id={parent_id}, parent.status={parent_status})"
            f" [verdict is about the parent's CURRENT state only: this sweep "
            f"cannot see whether an agent fix produced it, so do not read this "
            f"as evidence nobody acted — check world/changelog.jsonl around "
            f"this timestamp before recording it as self-resolved]")
    # : a WORKED Unblock must not get that note at all. Since
    #  a live claim refuses the write above, so this sweep reaches a
    # worked goal only after its claim was RELEASED, and then the record itself
    # says an agent acted on exactly this Unblock. No ordering test against the
    # parent: in the canonical incident () the fix was an
    # interval_hours rewrite, which moves no timestamp, and the parent's
    # lastAchievedAt PREDATED the claim, so ordering would credit nobody.
    worked = [f"{f}={goal[f]}" for f in _EXECUTION_HISTORY_FIELDS if goal.get(f)]
    if worked:
        note = (f"{_WORKED_NOTE_PREFIX} "
                f"(parent_id={parent_id}, parent.status={parent_status}; "
                f"{', '.join(worked)}) [credited to that work, NOT recorded "
                f"as self-resolved: its claim was released before this "
                f"sweep arrived, and the sweep reads only the parent's "
                f"CURRENT state, so it cannot rule out that this work "
                f"produced it]")
    prior = (goal.get("outcome_note") or "").strip()
    if prior.startswith(_WORKED_NOTE_PREFIX) or (
            not worked and prior.startswith(_NO_ACTION_NOTE_PREFIX)):
        # This sweep's own earlier write, whose status write then failed: it
        # says what happened and already carries anything it preserved.
        note = prior
    else:
        # Any other account that stood there is kept, never bare-replaced
        # (guard-3626, guard-4033), claimed or not: a Mind can write its finding
        # on a goal it never claimed. Measured 2026-09-26: 3 of the 9
        # worked-and-released open Unblocks had one. Of this sweep's own
        # no-action note, wrong once the goal was worked, only what it had kept
        # goes on.
        if prior.startswith(_NO_ACTION_NOTE_PREFIX):
            prior = prior.partition(_KEPT_NOTE)[2]
        if prior:
            note += f"{_KEPT_NOTE}{prior}"
    rc1, _, err1 = _py([str(SCRIPT_DIR / "aspirations.py"),
                        "--source", source, "update-goal",
                        goal_id, "outcome_note", note])
    if rc1 != 0:
        print(f"[unblock-parent-status-sweep] update outcome_note rc={rc1}: {err1.strip()}",
              file=sys.stderr)
        return False
    rc2, _, err2 = _py([str(SCRIPT_DIR / "aspirations.py"),
                        "--source", source, "update-goal",
                        goal_id, "status", "skipped"])
    if rc2 != 0:
        print(f"[unblock-parent-status-sweep] update status rc={rc2}: {err2.strip()}",
              file=sys.stderr)
        return False
    return True


def _is_already_swept(g):
    """Idempotency: the note AND a terminal status — never the note alone.

    g-115-5097. _mark_skipped performs TWO non-atomic daemon writes (note, then
    status). Keying idempotency on the note alone makes the FIRST write the
    dedup key, so a partial success — daemon hiccup, own-cloud write_conflict,
    process death between two subprocess calls — leaves the goal carrying this
    sweep's note with status STILL pending, and every later run skips it. The
    sweep's own partial success permanently seals the goal against its own
    repair, silently in both directions: the sweep reports it as already-swept
    (never as a failure) and the goal sits in pending looking like live work.

    Requiring a terminal status too means a note-without-terminal-status
    re-qualifies for retry and SELF-HEALS on the next run, including instances
    already stranded — no migration needed.

    WHY THIS READS AS ALWAYS-FALSE AT THE ONLY CALL SITE, and why that is the
    point rather than dead code: main() already skips any goal whose status is
    not pending/in-progress, one line above the call. So a FULLY swept goal
    (terminal) never reaches here at all. Which means the pre-fix guard's only
    REACHABLE effect was to skip exactly the stranded goals — it could never
    prevent a legitimate double-sweep, because the caller had already excluded
    the goals it was nominally protecting. The conjunct is retained rather than
    deleted so the function stays correct on its own terms if that pre-filter
    is ever loosened.

    DELIBERATELY NOT ALSO REORDERING THE WRITES (fix (a) in g-115-5097). The
    goal records (a) and (b) as composing; measured against the call site they
    do not. Writing status FIRST would leave a partial failure terminal-with-no-
    note, which the pending/in-progress pre-filter then excludes from the
    candidate set forever — so the note never lands and the goal never
    self-heals. Note-first + this conjunct keeps the partial state INSIDE the
    candidate set, which is the only reason the retry can reach it.
    """
    note = (g.get("outcome_note") or "")
    if not note.startswith((_NO_ACTION_NOTE_PREFIX, _WORKED_NOTE_PREFIX)):
        return False
    return (g.get("status") or "") in TERMINAL_STATES


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-age-hours", type=float, default=0.0,
                    help=("Minimum Unblock age before consideration "
                          "(default 0 — fire immediately when parent state "
                          "becomes terminal)."))
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--apply", action="store_true",
                     help=("Mark candidates as skipped with parent-resolved "
                           "outcome_note (default: report only)."))
    how.add_argument("--apply-healed", action="store_true",
                     help=("Mark only the alarms about a recurring parent that "
                           "is not late; report every other candidate."))
    ap.add_argument("--output", choices=["json", "human"], default="json")
    ap.add_argument("--metrics-log", default=None,
                    help=("Path to JSONL metrics log. Default: "
                          "<WORLD_PATH>/unblock-parent-status-sweep-metrics.jsonl. "
                          "Pass empty string to disable."))
    args = ap.parse_args()

    metrics_path = _resolve_metrics_log(args.metrics_log)

    all_aspirations = (_read_aspirations("world")
                       + _read_aspirations("agent"))
    status_idx = _build_status_index(all_aspirations)
    recurrence_idx = _build_recurrence_index(all_aspirations)
    completed_ts_idx = _build_completed_ts_index(all_aspirations)
    narrative_idx = _build_parent_narrative_index(all_aspirations)
    # {gid: (goal record, queue)} for recurring parents — the detector's basis
    # needs the goal's OWN achievedCount/created_at/lastAchievedAt for its
    # lifetime fallback ( Cause B). recurrence_idx keeps only the
    # 2-tuple the old cadence predicate needed; this keeps the whole record.
    recurring_goal_idx = _build_recurring_goal_index(all_aspirations)

    # guard-1890: resolve parent ids against the ARCHIVE too. Without this a
    # COMPLETED-then-ARCHIVED parent is indistinguishable from one that never
    # existed, and the Unblock freezes PERMANENTLY — precisely because the
    # housekeeping worked.
    archived_degraded = False
    archived_ids = set()
    for _src in ("world", "agent"):
        arch = _read_archived_aspirations(_src)
        if arch is None:
            archived_degraded = True
            continue
        archived_ids |= _build_archived_id_set(arch)

    scanned = 0
    eligible = 0
    skipped_age_uncomputable = 0
    candidates = []
    healed = []
    applied = 0
    details = []

    for asp, source in all_aspirations:
        if asp.get("status") and asp["status"] != "active":
            continue
        for g in (asp.get("goals") or []):
            if not _is_unblock_goal(g):
                continue
            scanned += 1
            if g.get("status") not in ("pending", "in-progress"):
                continue
            if _is_already_swept(g):
                # Idempotent: already swept once, leave alone
                continue
            # Set True in the recurring-cadence-resumed branch below; gates the
            # SHARED provenance guard so it does not veto a healed recurring
            # Unblock on a stale completed_date ( Cause A).
            recurring_resumed = False
            parent_id = _parse_parent_id(g)
            if parent_id is None:
                details.append({
                    "goal_id": g.get("id"),
                    "aspiration_id": asp.get("id"),
                    "action": "skipped",
                    "reason": "parent_id not parseable from origin_signal/title/discovered_by",
                })
                continue
            ref_ts = (g.get("created_at") or g.get("defer_reason_set_at")
                      or g.get("started"))
            age_h = _age_hours(ref_ts)
            if age_h is None:
                # An UNDEFINED age is not a small one. Fusing it into the
                # below-threshold branch rendered the literal string
                # "age None below threshold 24h" — a sentence that is not even
                # well-formed, let alone true — and a reader scanning `reason`
                # sees a threshold word and moves on. This goal carries NO
                # parseable created_at / defer_reason_set_at / started, so it can
                # never age into eligibility: the skip is permanent, not pending.
                # Skipping stays correct (guard-420: no arithmetic on a null);
                # only the name was wrong. See guard-2024, and  which
                # fixed the identical fusion in user-blocker-escalation-check.py.
                details.append({
                    "goal_id": g.get("id"),
                    "aspiration_id": asp.get("id"),
                    "parent_id": parent_id,
                    "age_hours": None,
                    "action": "skipped",
                    "reason": ("age_uncomputable: no parseable created_at / "
                               "defer_reason_set_at / started — this goal can "
                               "never age into eligibility"),
                })
                skipped_age_uncomputable += 1
                continue
            if age_h < args.max_age_hours:
                details.append({
                    "goal_id": g.get("id"),
                    "aspiration_id": asp.get("id"),
                    "parent_id": parent_id,
                    "age_hours": round(age_h, 1),
                    "action": "skipped",
                    "reason": f"age {age_h:.1f}h below threshold {args.max_age_hours}h",
                })
                continue
            eligible += 1
            # Resolve the parent across ACTIVE first, then the ARCHIVE.
            #
            # guard-2390: the old form was `status_idx.get(parent_id,
            # "archived")` — a SENTINEL meaning "absent" that was then tested
            # against TERMINAL_STATES and interpolated into the reason string.
            # Once  removed "archived" from TERMINAL_STATES as bogus,
            # that sentinel could no longer pass its own test, so the branch
            # this sweep's docstring calls "the supersession signal" went DEAD
            # while emitting `parent.status=archived` about goals that carry no
            # such status. Measured 2026-08-13:  skipped for 319.6h
            # against parent , which is absent from all 7,212 goals in
            # the six active statuses. The sentinel never reaches a message now.
            parent_status = status_idx.get(parent_id)
            if parent_status is not None:
                parent_terminal = parent_status in TERMINAL_STATES
            elif parent_id in archived_ids:
                # Found in an ARCHIVED aspiration. Being archived IS the
                # supersession signal — the aspiration is closed, so nobody is
                # advancing this parent whatever status it froze with.
                parent_status = "archived"
                parent_terminal = True
            else:
                parent_terminal = False

            # RECURRING PARENTS TAKE A DIFFERENT PREDICATE ENTIRELY
            # (). Membership in recurrence_idx IS the recurring test.
            # A recurring goal cycles pending -> completed -> pending, so its
            # status is transient and TERMINAL_STATES samples whichever phase
            # this run happened to catch. Ask whether the cadence resumed.
            #
            # ORDER IS LOAD-BEARING (merge of  + ): the
            # active/archive resolution above runs FIRST so this branch sees a
            # real status or None, never the old absent-sentinel — but the
            # recurring test runs BEFORE the terminal test, because for a
            # recurring parent the status is the wrong question entirely.
            if parent_id in recurrence_idx:
                interval_h, last_ach = recurrence_idx[parent_id]
                # The cadence predicate is denominated in the STARVATION
                # population's unit and answers "has this goal resumed
                # firing?". For any other Unblock about a recurring parent
                # that is the wrong question, and when the Unblock's SUBJECT
                # is the parent's own close machinery it is an actively
                # inverted one — a broken close that still persists
                # lastAchievedAt makes the parent read fresh, so the sweep
                # retires the report of the defect feeding it (guard-5708).
                # Report and skip: undecidable here, which is the same
                # fail-safe direction `resolved is not True` already takes.
                if not _is_starvation_unblock(g):
                    details.append({
                        "goal_id": g.get("id"),
                        "aspiration_id": asp.get("id"),
                        "parent_id": parent_id,
                        "parent_status": parent_status,
                        "parent_recurring": True,
                        "age_hours": round(age_h, 1),
                        "action": "skipped",
                        "reason": ("recurring parent, but this Unblock was not "
                                   "filed by recurring-starvation-check "
                                   "(origin_signal does not start with "
                                   "'unblock:recurring-starved-'), so cadence "
                                   "freshness does not answer the question it "
                                   "asks — undecidable here (guard-5708)"),
                    })
                    continue
                # THE BASIS IS THE DETECTOR'S, COMPUTED HERE (
                # Cause B). The detector files at limit_hours(interval,
                # max(interval, p50)); resolving at the declared interval alone is
                # a predicate NARROWER than the gate that created the population, so a
                # parent whose demonstrated cadence is slower than its declared
                # one reads "still starved" at an age the detector itself would
                # never file. basis_hours=None (no samples) falls back to the
                # declared interval — the pre-fix behaviour, the fail-safe direction.
                parent_goal, parent_queue = recurring_goal_idx.get(parent_id) or ({}, None)
                basis = _detector_basis_hours(parent_goal, parent_queue)
                resolved, why = _recurring_parent_resolved(
                    interval_h, last_ach, basis_hours=basis)
                if resolved is not True:
                    details.append({
                        "goal_id": g.get("id"),
                        "aspiration_id": asp.get("id"),
                        "parent_id": parent_id,
                        "parent_status": parent_status,
                        "parent_recurring": True,
                        "age_hours": round(age_h, 1),
                        "action": "skipped",
                        "reason": why,
                    })
                    continue
                # Cadence resumed → fall through to the mark, carrying the
                # freshness reason rather than a status. `or "absent"` because
                # parent_status is now None for a dangling parent, and
                # "recurring/None" would read as a real status.
                #
                # recurring_resumed marks the lane so the SHARED provenance
                # guard below is SKIPPED for it ( Cause A): for a
                # recurring parent whose cadence just resumed, the cadence test
                # IS the honest resolution predicate. The provenance guard's
                # premise ("created at/after the parent's completion cannot be
                # waiting on it") is about a ONE-SHOT parent's completion stamp —
                # a recurring parent's "completion" advances lastAchievedAt and
                # its completed_date is a stale bare-date fallback, so the guard
                # reads created>=done and wrongly vetoes the healed Unblocks.
                parent_status = f"recurring/{parent_status or 'absent'} — {why}"
                recurring_resumed = True
            elif not parent_terminal:
                if parent_status is None:
                    reason = ("parent not found in active or archived queues "
                              "(dangling reference)")
                    if archived_degraded:
                        reason += (" — NOTE: the archive read DEGRADED, so this "
                                   "absence is ambiguous (archived vs unreadable); "
                                   "not swept, per the fail-safe direction")
                else:
                    reason = (f"parent not in terminal state "
                              f"(parent.status={parent_status})")
                details.append({
                    "goal_id": g.get("id"),
                    "aspiration_id": asp.get("id"),
                    "parent_id": parent_id,
                    "parent_status": parent_status,
                    "age_hours": round(age_h, 1),
                    "action": "skipped",
                    "reason": reason,
                })
                continue
            #  +  (unified 2026-08-14). ONE call site: the
            # two goals shipped the same guard under two names, and the merge
            # that conflicted on their bodies AUTO-MERGED their call sites, so
            # the sweep briefly ran both back to back. Either firing means "do
            # not discharge", so the duplicate was harmless-but-confusing; the
            # order affects only which reason gets reported.
            #
            # It runs FIRST, before the provenance guard — it is the sharper
            # semantic signal and must not depend on that guard's timestamp
            # reach (a successor created hours before its parent completed
            # passes every timestamp test;  did). Placed on the shared
            # path so BOTH lanes into the mark — the terminal-parent lane and
            # the recurring-cadence-resumed lane — pass through it.
            # Runs before the successor guard: it is the cheapest signal
            # (one field, no timestamp reach, no index lookup) and the only
            # one whose miss is UNRECOVERABLE — the successor guard's miss
            # writes a wrong note on a findable goal, this one's miss hides
            # the goal from every sweep that could resurface it (guard-1690).
            # Shared path, so both lanes into the mark pass through it.
            defer_reason_skip = _live_defer_guard(g)
            if defer_reason_skip:
                details.append({
                    "goal_id": g.get("id"),
                    "aspiration_id": asp.get("id"),
                    "parent_id": parent_id,
                    "parent_status": parent_status,
                    "age_hours": round(age_h, 1),
                    "action": "skipped",
                    "reason": defer_reason_skip,
                })
                continue
            succ_reason = _successor_marker_guard(g)
            if succ_reason:
                details.append({
                    "goal_id": g.get("id"),
                    "aspiration_id": asp.get("id"),
                    "parent_id": parent_id,
                    "parent_status": parent_status,
                    "age_hours": round(age_h, 1),
                    "action": "skipped",
                    "reason": succ_reason,
                })
                continue
            # NOT FOR A RECURRING PARENT ( follow-up, measured). The
            # diagnostic guard's premise is about a parent's CLOSE note — "a
            # diagnostic parent COMPLETES by confirming the problem". A
            # recurring parent never closes: it cycles, and its progress_note
            # is a rolling multi-run log, so substring-matching a close-note
            # predicate against it is a category error. Recurring parents reach
            # this line only via the cadence-resumed fall-through above, and
            # that population is the sweep's LARGEST legitimate workload
            # (starvation Unblocks — 13 of the 15 live rule-4 links).
            #
            # MEASURED FALSE POSITIVE, found by retro-scanning the fix's own
            # blast radius rather than declaring it done:  and
            #  are starvation Unblocks for , a 6h-interval
            # recurring parent that had fired 8h earlier. Widening the index to
            # progress_note made 'stays blocked' (@81613) and 'still blocked'
            # (@82166) match — both incidental prose about an unrelated gated
            # Groq-key retirement, inside a 49,858-char rolling log. The guard
            # would have declined to sweep two correctly-resolvable Unblocks.
            # Restrict the population, never retune the constant (guard-4946);
            # membership in recurrence_idx IS the recurring test.
            diag_reason = (None if parent_id in recurrence_idx
                           else _diagnostic_parent_guard(parent_id, narrative_idx))
            if diag_reason:
                details.append({
                    "goal_id": g.get("id"),
                    "aspiration_id": asp.get("id"),
                    "parent_id": parent_id,
                    "parent_status": parent_status,
                    "age_hours": round(age_h, 1),
                    "action": "skipped",
                    "reason": diag_reason,
                })
                continue
            # NOT FOR THE RECURRING CADENCE-RESUMED LANE ( Cause A).
            # The provenance guard's premise is about a ONE-SHOT parent's
            # completion stamp: "an Unblock created at/after its parent's
            # completion cannot have been waiting on it". A recurring parent
            # never truly completes — it cycles, and its completed_date is a
            # stale bare-date fallback while lastAchievedAt advances — so the
            # guard reads created>=done and vetoes the healed Unblocks this lane
            # exists to sweep. The cadence test already proved the parent is
            # alive, so the guard adds no signal here, only false vetoes.
            if not recurring_resumed:
                fp_reason = _provenance_fp_guard(g, parent_id, completed_ts_idx)
                if fp_reason:
                    details.append({
                        "goal_id": g.get("id"),
                        "aspiration_id": asp.get("id"),
                        "parent_id": parent_id,
                        "parent_status": parent_status,
                        "age_hours": round(age_h, 1),
                        "action": "skipped",
                        "reason": fp_reason,
                    })
                    continue
            entry = {
                "goal_id": g.get("id"),
                "aspiration_id": asp.get("id"),
                "source": source,
                "parent_id": parent_id,
                "parent_status": parent_status,
                "age_hours": round(age_h, 1),
                "title": g.get("title", ""),
                "action": "would_mark",
            }
            row = {
                "goal_id": g.get("id"),
                "aspiration_id": asp.get("id"),
                "parent_id": parent_id,
                "parent_status": parent_status,
            }
            ok = False
            if args.apply or (args.apply_healed and recurring_resumed):
                ok = _mark_skipped(source, g.get("id"), parent_id, parent_status,
                                   metrics_path=metrics_path,
                                   aspiration_id=asp.get("id"))
                entry["action"] = "marked" if ok else "mark_failed"
                if ok:
                    applied += 1
                    _append_metric(metrics_path, {
                        "type": "unblock_parent_resolved",
                        "timestamp": dt.datetime.now().isoformat(
                            timespec="seconds"),
                        "goal_id": g.get("id"),
                        "source": source,
                        "aspiration_id": asp.get("id"),
                        "parent_id": parent_id,
                        "parent_status": parent_status,
                        "age_hours_at_mark": round(age_h, 2),
                        "agent": os.environ.get("MIND_AGENT", "") or None,
                    })
            # A refused or failed close still waits, so it stays a candidate.
            (healed if args.apply_healed and ok else candidates).append(row)
            details.append(entry)

    mode = ("apply" if args.apply else "apply-healed" if args.apply_healed
            else "report")
    _append_metric(metrics_path, {
        "type": "run_summary",
        "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
        "scanned": scanned,
        "eligible": eligible,
        "candidates": len(candidates),
        "applied": applied,
        "mode": mode,
        "agent": os.environ.get("MIND_AGENT", "") or None,
    })

    result = {
        "scanned": scanned,
        "eligible": eligible,
        "candidates": candidates,
        "healed": healed,
        "applied": applied,
        "skipped_age_uncomputable": skipped_age_uncomputable,
        # guard-1890: when the archive read degraded, an "absent" parent is
        # ambiguous (archived vs unreadable). Callers MUST NOT read the
        # dangling-reference entries in `details` as authoritative on a
        # degraded run.
        "archive_degraded": archived_degraded,
        "archived_ids_resolved": len(archived_ids),
        "details": details,
    }

    if args.output == "human":
        print(f"unblock-parent-status-sweep: scanned={scanned} "
              f"eligible={eligible} candidates={len(candidates)} "
              f"applied={applied} mode={mode}")
        print(f"  skipped_age_uncomputable={skipped_age_uncomputable}")
        for c in candidates:
            print(f"  {c['goal_id']} → parent {c['parent_id']} "
                  f"(status={c['parent_status']})")
        for c in healed:
            print(f"  closed {c['goal_id']} → parent {c['parent_id']} "
                  f"(status={c['parent_status']})")
    else:
        print(json.dumps(result, indent=2))

    # An uncomputable age hits `continue` BEFORE the swept-marking, so the
    # row is re-scanned and re-skipped every precheck iteration forever.
    # A count buried in details[] is invisible; say it where the operator
    # reads. Mirrors user-blocker-escalation-check.py's `unknown_age`.
    if skipped_age_uncomputable:
        sys.stderr.write(
            "unblock-parent-status-sweep: %d goal(s) carry no parseable "
            "created_at / defer_reason_set_at / started — they can never age "
            "into eligibility and are re-skipped every sweep\n"
            % skipped_age_uncomputable)

    return 0


if __name__ == "__main__":
    sys.exit(main())
