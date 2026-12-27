#!/usr/bin/env python3
"""Defer-Drift Check — flag goals whose deferred_until has gone STALE (PAST)
while a structured-unmet defer marker persists (g-115-1406).

THE GAP THIS FILLS (the complement of precondition-defer-recheck.py):
precondition-defer-recheck.py SKIPS a goal while its `deferred_until` is in the
FUTURE ("structured time gate is the authoritative scheduler signal;
defer_reason is parallel narrative until the date arrives"). It used to skip any
goal carrying the field; since g-115-14202 a PAST date no longer shields a goal
from it, and a past-dated goal whose structured predicates all pass is cleared
there. What reaches this check is the rest: predicates still failing, or no
structured predicate to test. A goal with BOTH a structured defer marker AND a
FUTURE `deferred_until` is owned by the time gate. But nothing
re-probes the time gate itself for drift. When `deferred_until` falls into the
PAST while the precondition it represents is still unmet, goal-selector's
`deferred_readiness` criterion reads the expired gate as "defer just expired,
re-evaluate now" and BOOSTS the not-ready goal to selector-top instead of
filtering it (free-text defer_reason does not self-enforce).

Canonical incident (2026-06-12, asp-304 Layer-5 cohort): g-304-11 carried
`defer_reason "precondition_unmet: ... 30-day window completes ~2026-07-11"`
but `deferred_until=2026-05-26` — a date set 16 days IN THE PAST relative to
its own `defer_reason_set_at`. The selector surfaced it at score 8.84 despite
~18h of the required 30 days of telemetry. g-304-15 had the same shape
(`deferred_until=2026-06-11` from a pre-repair start date). Four goals were
hand-re-gated; this guard makes the drift VISIBLE so it never lingers
undetected again. See the reasoning-bank entry "deferred_until drift from
defer_reason prose makes goal-selector deferred_readiness boost data-immature
goals to top" + the asp-304 Maintain goal for the lineage.

DETECTIVE + SELF-CONTAINED FILING (g-115-11720). The guard CANNOT
auto-CORRECT the gate: the correct future date lives in the defer_reason
PROSE, which it cannot parse reliably ENOUGH to pick the exact re-gate date
(parsing "~2026-07-11" out of free text is brittle, and clearing the defer
would wrongly surface a genuinely not-ready goal). So it SURFACES drift for
re-gate-by-judgment — exactly the fix a human/agent applies in ~30s once the
drift is known. The FILING moved into this script (g-115-11720): --apply
files ONE deduplicated re-gate Investigate (origin_signal
"investigate:defer-drift-audit") listing the drifted goals — the action the
precheck digest's Phase 0.5b.10 used to leave to LLM prose. An LLM WARN is
the exact drift class g-115-2595 scripted away in the sibling lane, so the
filing is bash-enforced, not left to LLM memory (rb-428 self-contained-apply
family, like reason-less-blocked-check.py). (It DOES extract prose dates for
one coarser purpose — telling an on-schedule expiry apart from genuine
drift, see on_schedule_expiry below — but that is a same-day proximity
check, not the exact-date parse it declines to trust for correction.)

DEDUP IS PER MEMBER, on the SAME read (guard-487 fail-closed by
construction). An open audit (origin_signal == "investigate:defer-drift-audit",
status pending/in-progress) covers a drifted id IFF it NAMES that id in its
title or description (audit_open_coverage.uncovered_ids — the shared
naming-surface rule both precheck filing lanes use). The old dedup skipped a
fresh filing while ANY open class-keyed audit existed — even one that named
none of the goals currently drifted. That fold was the 55-day latch behind
g-115-5132 (opened 2026-08-06, title still naming a goal absent from every
metrics run since; 9 drift reports from 3 agents folded into it, 0 re-gates
run, members flagged up to 518 h). Now: an id any open audit names is NOT
re-filed (that audit owns its members); an id no open audit names is
UNCOVERED and gets a fresh filing — at most ONE new audit per run, naming
exactly the uncovered ids. An unreadable (empty-title-and-description)
audit is treated as covering: a cross-box duplicate never self-heals, so
skip-on-uncertainty stays correct (guard-487).

ON-SCHEDULE EXPIRY (g-115-1541). A defer whose deferred_until was deliberately
set TO its own prose maturity date (e.g. defer_reason "...completes ~2026-06-18"
with deferred_until 2026-06-18T13:00) and simply elapsed is NOT drift — it is a
satisfied calendar-defer the normal deferred_readiness path should surface for
selection. Such goals are classified "on_schedule_expiry" and kept OUT of
drifted[] (into a separate on_schedule_expiry[] list), so the precheck files no
spurious drift Investigate. Genuine drift is the OPPOSITE shape: the prose
maturity date is well AFTER a stale deferred_until (the canonical g-304-11: prose
~2026-07-11 vs deferred_until 2026-05-26, ~46 days apart).

Eligibility (a "drifted" goal — ALL must hold):
  - status in (pending, in-progress)            # non-terminal
  - deferred_until is set AND parses to a PAST datetime
  - defer_reason starts with a structured-defer prefix
    (precondition_unmet: / blocked_on_dependency / Circuit breaker: /
    human_blocked: / member_paused:)
    — the STRUCTURED_DEFER_PREFIXES (defer_classifier.py)

Each drifted goal is annotated with its structured-precondition status (when
structured preconditions exist, evaluate_all distinguishes "ready" — gate is
merely stale, a clear candidate — from "still_unmet" — genuine drift to
re-gate; prose-only defers are reported "prose" since the condition is
unverifiable here). A `selector_skip` probe (too heavy for a hot path) is NOT run
here (g-115-12860): with one left unrun and nothing else failing, the status is
"skipped_heavy", never "ready".

Never edits a drifted goal. --apply ADDS at most one audit Investigate goal and
RETIRES moot audit goals (below). Exit always 0 except guard-383 fatal on a
source read error (a silent empty-aggregate would hide drift behind a "0
drifted" lie — same fatal-source-read contract as precondition-defer-recheck.py /
parent-supersession-sweep.py).

MOOT-AUDIT RETIREMENT (g-378-15802). A filed audit stays open after every goal
it lists has been re-gated, and then sits in the candidate pool waiting for a
Body to claim it. --apply closes such an audit as skipped, oldest first, at most
--retire-limit per run (as many refusals also end the run), and starts none after
--retire-budget-seconds. Moot means ALL of:
  - status candidate or pending, unclaimed, no defer or blocker of its own;
  - it lists at least one goal (the title ids and the "  - <id> [asp]" lines);
  - no listed goal is drifted or lapsed-on-schedule now (an on-schedule lapse
    still needs a probe);
  - no listed goal is drifted in any metrics-ledger run of the last
    --retire-quiet-hours, and the ledger must hold at least two runs inside that
    window plus one older (one clean reading is not a recovery).
Retirement is skipped when the ledger cannot cover the window, or when
--min-hours-past narrows the flagged set. Each write first re-reads the audit
from the store of record and refuses if it changed (_sweep_write_guard). Status
and outcome_note go in one write; the note names the rule and its evidence and
keeps any prior note. A listed
goal that drifts again, with no open audit naming it, is filed afresh.

JSON output:
  {
    "scanned": N,
    "drift_count": N,                  # genuine drift only (on-schedule excluded)
    "drifted": [
      {"goal_id", "source", "aspiration_id", "deferred_until",
       "hours_past": float, "defer_prefix", "precondition_status",
       "title", "classification": "drift"}
    ],
    "on_schedule_expiry_count": N,     # : defers that expired on their
    "on_schedule_expiry": [            # own prose maturity date — NOT drift, so
      {..., "classification": "on_schedule_expiry", "prose_date": "YYYY-MM-DD"}
    ],                                 # the precheck files no drift Investigate
    "uncovered_ids": [...],            # : drifted ids NO open audit
                                       # names in its title/description — the
                                       # filing predicate (non-empty -> file)
    "open_audit_goal_ids": [...],      #   the open class-keyed audits (pending /
    "open_audit_exists": bool,         #   in-progress / candidate), for the human report
    "investigate_filed": str | None,   #   goal_id filed this run (--apply only)
    "investigate_covered_by": str | None,  # open audit this filing folded into ()
    "audits_moot": [...],              # open audits eligible for retirement
    "audits_retired": [{"goal_id", "members"}],   # closed this run (--apply)
    "audit_retire_refused": [{"goal_id", "reason"}],
    "audits_kept": {reason: count},    # open audits left open, by reason
    "retire_skipped": str | None,      # why no retirement was judged
    "actions_taken": "dry-run" | "apply",
    "now": iso,
  }

Sibling pattern (rb-428 bash-consolidation family): defer-recheck.py,
precondition-defer-recheck.py, unblock-parent-status-sweep.py. Guards honored:
guard-420 (datetime arithmetic — fromisoformat + Z-strip + exception-tolerant),
guard-645 (field-path reads — every field .get() with a default),
guard-614 (structured JSON output), guard-365 (bash wrapper consolidation).
Reference: g-115-1406.
"""

import argparse
import collections
import datetime as dt
import json
import os
import re
import socket
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_ROOT = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_ROOT.parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from _dt import parse_naive_iso  # noqa: E402  (shared tzinfo-stripping naive-ISO parse, )
import _rt  # canonical Python -> daemon client (post-cutover; see _rt.py)

# Canonical path + fileop primitives (same SSOT as the writing siblings
# precondition-defer-recheck.py / defer-recheck.py — rb-468 family).
from _paths import AGENT_DIR, WORLD_DIR  # noqa: E402
from _fileops import locked_append_jsonl  # noqa: E402
# The retirement write guard shared with the sibling scan-then-write sweeps.
from _sweep_write_guard import (  # noqa: E402
    reread_goal_authoritative,
    stale_candidate_reason,
)
from _team_state import _is_owncloud_backend  # noqa: E402
from storage_backend import get_backend  # noqa: E402

# : never hardcode the escalation aspiration —  is the UPSTREAM
# deployment's queue and does not exist elsewhere, so a literal files nothing.
# (Same resolver block as the sibling self-contained filer,
# reason-less-blocked-check.py.)
try:
    from _escalation_target import resolve as _resolve_asp, source_flag as _asp_source
    ESCALATION_ASP, _ESCALATION_ASP_VIA = _resolve_asp(CORE_ROOT, WORLD_DIR, AGENT_DIR)
    ESCALATION_SOURCE = _asp_source(ESCALATION_ASP, WORLD_DIR, AGENT_DIR)
except Exception:
    ESCALATION_ASP, _ESCALATION_ASP_VIA, ESCALATION_SOURCE = (
        "asp-115", "fallback:import-failed", "world")

# : the open-audit dedup moved from the precheck digest's LLM
# prose into this script (the rb-428 self-contained-apply family — an LLM
# WARN is the exact drift class  scripted away in the sibling
# lane), and it became PER MEMBER: an open audit covers a drifted id only
# if it NAMES it. The fold (any open class-keyed audit suppresses every
# fresh filing) was the 55-day latch behind .
from audit_open_coverage import open_audits, uncovered_ids  # noqa: E402
from gates.goal_title import compose_title  # noqa: E402  (goal-title standard)

# The stable filing key. MUST keep the "investigate:" prefix: the
# origin-signal-gate ALLOWED_PREFIXES has no bare "defer-drift-audit" form,
# so an unprefixed key gets Layer-D auto-derive REWRITTEN to
# investigate:<title-slug> at filing time and the exact-match dedup goes
# vacuous (, second instance 2026-07-17  — the value,
# not the flag).
AUDIT_ORIGIN_SIGNAL = "investigate:defer-drift-audit"

# Retirement of moot audits (docstring: MOOT-AUDIT RETIREMENT). "in-progress"
# is left out on purpose: someone is working that audit.
RETIRABLE_STATUSES = ("candidate", "pending")
RETIRE_PREFIX = "RETIRED AS MOOT by defer-drift-check"
DEFAULT_RETIRE_LIMIT = 10
DEFAULT_RETIRE_QUIET_HOURS = 24.0
# The lane runs inside a shared precheck time budget. One goal write took 28 s
# here under load (2026-11-26), so a count limit alone does not bound the run.
DEFAULT_RETIRE_BUDGET_SECONDS = 20.0
# Member ids as the filer writes them: in the title, and at the head of each
# listing line in the description. Other ids in the prose are not members.
_TITLE_ID_RE = re.compile(r"\bg-\d+-\d+(?:-[a-z]\d*)?\b")
_MEMBER_LINE_RE = re.compile(
    r"^\s*-\s+(g-\d+-\d+(?:-[a-z]\d*)?)\s+\[", re.MULTILINE)

# The STRUCTURED_DEFER_PREFIXES (single source of truth:
# core/scripts/gates/defer_classifier.py). Imported when available so a future
# prefix addition there flows here automatically; literal fallback keeps this
# guard self-contained if the import path shifts.
try:
    from gates.defer_classifier import STRUCTURED_DEFER_PREFIXES
except Exception:
    STRUCTURED_DEFER_PREFIXES = (
        "precondition_unmet:",
        "blocked_on_dependency",
        "Circuit breaker:",
    )

# evaluate_all is optional enrichment — used only to annotate drifted goals
# that carry structured preconditions. A missing import must never break
# detection (the dominant g-304 case is prose-only, no structured pcs).
try:
    from predicate import evaluate_all
except Exception:
    evaluate_all = None


# Box-local split (, SSOT: precondition-defer-recheck.py). A
# predicate declaring `box_local: true` has a verdict that depends on WHICH
# box evaluates it, so evaluating it here (a detective on one box) reads the
# pin's failure as genuine drift and sends a goal that is ready except for
# its host pin to a by-judgment re-gate. The split rule — only a JSON `true`
# marks a predicate box-local — lives in the sibling; importing it keeps one
# source of truth (guard-2676: call the shared component, never transcribe).
# The hyphenated filename is not a module name, so the import goes through
# importlib by path (the same shape precondition-defer-recheck.py uses in
# _load_sibling). A missing import must never break detection either: fall
# back to None and leave the pre-fix behaviour intact.
def _load_split_box_local():
    """(callable) or None: precondition-defer-recheck.py's _split_box_local by path."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "precondition_defer_recheck_pdc",
            str(SCRIPT_DIR / "precondition-defer-recheck.py"))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, "_split_box_local", None)
        return fn if callable(fn) else None
    except Exception:
        return None


_split_box_local = _load_split_box_local()


def _tolerant_decode(source, raw):
    """-tolerant decode for the daemon aspirations_read body.
    Thin wrapper around _rt.tolerant_decode_aggregate (guard-383 contract:
    empty -> None, raw_decode recovery, fatal on JSONDecodeError / non
    dict-or-list). Prefixes the script name onto the stderr diagnostic."""
    return _rt.tolerant_decode_aggregate(f"defer-drift-check: {source}", raw)


def _read_aspirations(source):
    """Active aspirations of one queue, via the daemon. Raises RtError."""
    out = _rt.aspirations_read(source=source, active=True)
    data = _tolerant_decode(source, out)
    if data is None:
        return []
    return (data.get("aspirations") if isinstance(data, dict) else data) or []


def _read_goals(source):
    """Read all active goals from world or agent queue via the daemon.

    guard-383 fatal symmetry (rb-987): a per-source read error in an N>=2
    source aggregator MUST be fatal — a silent `return []` writes a
    complete-looking lie into the merged aggregate (drift hidden behind
    "0 drifted"). The single fail-open boundary is the shell wrapper's
    `|| echo WARN`, never inside this aggregator. Mirrors
    precondition-defer-recheck.py / parent-supersession-sweep.py.
    """
    try:
        aspirations = _read_aspirations(source)
    except _rt.RtError as e:
        print(f"[defer-drift-check] {source} read failed: {e.body or e}",
              file=sys.stderr)
        sys.exit(1)  # guard-383: source error fatal
    goals = []
    for asp in aspirations:
        for g in asp.get("goals", []) or []:
            g["_source"] = source
            g["_aspiration_id"] = asp.get("id")
            goals.append(g)
    return goals


def _parse_iso(ts):
    """Tolerant ISO parse (guard-420). Returns datetime or None — never raises.
    Strips a trailing Z (the records are local-time naive per the repo
    convention; a 'Z' would only ever be spurious)."""
    if not ts:
        return None
    try:
        return parse_naive_iso(ts)
    except Exception:
        return None


# YYYY-MM-DD date token — the form defer_reason prose uses for maturity dates
# (e.g. "30-day window completes ~2026-07-11"). Matches a calendar date anywhere
# in the free text.
_PROSE_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


def _extract_prose_dates(reason):
    """Extract calendar dates (YYYY-MM-DD) from defer_reason prose.

    Returns a list of date objects; tolerant (guard-420) — tokens that are not
    real calendar dates (e.g. 2026-13-45) are skipped, never raised. Used ONLY
    to distinguish an on-schedule defer expiry (prose maturity date ~=
    deferred_until) from genuine drift (prose date well after deferred_until).
    """
    out = []
    for m in _PROSE_DATE_RE.finditer(reason or ""):
        try:
            out.append(dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except (ValueError, TypeError):
            continue
    return out


def _is_on_schedule_expiry(reason, deferred_until_dt, window_days=1, set_at_dt=None):
    """True when defer_reason prose carries a maturity date within window_days
    of deferred_until — i.e. the defer was set TO its own maturity date and
    simply expired on schedule. This is NOT drift; it is a satisfied
    precondition-defer that the normal deferred_readiness path should surface
    for selection (or that a human clears), NOT a drift Investigate.

    Discriminator (calibrated from the g-115-1541 incident, guard-594 — pick the
    threshold from real data, not intuition):
      - on-schedule FP:  prose '~2026-06-18' vs deferred_until 2026-06-18T13:00
                         -> delta 0 days  (<= window)
      - genuine drift:   prose '~2026-07-11' vs deferred_until 2026-05-26
                         -> delta ~46 days (>> window)
    A 1-day window cleanly separates the two (0 vs 46 days).

    Returns (True, closest_prose_date) when on-schedule, else (False, None).
    """
    if deferred_until_dt is None:
        return (False, None)
    prose_dates = _extract_prose_dates(reason)
    if set_at_dt is not None:
        # A maturity date lies after the day the defer was written; a date on or before it is
        # evidence the author cited (a probe date, a data range), never a schedule ().
        prose_dates = [d for d in prose_dates if d > set_at_dt.date()]
    if not prose_dates:
        return (False, None)
    du_date = deferred_until_dt.date()
    closest = min(prose_dates, key=lambda d: abs((d - du_date).days))
    if abs((closest - du_date).days) <= window_days:
        return (True, closest)
    return (False, None)


def _defer_prefix(reason):
    """Return the matched structured-defer prefix, or None."""
    for pfx in STRUCTURED_DEFER_PREFIXES:
        if reason.startswith(pfx):
            return pfx
    return None


def _precondition_status(goal):
    """Annotate a drifted goal's structured-precondition state.

    Returns one of:
      "prose"        — no structured (dict+type) preconditions: the condition
                       lives in free text, unverifiable here. Re-gate by
                       judgment (the canonical g-304-11 shape).
      "ready"        — has structured preconditions AND every one ran and passed:
                       the gate is merely stale, the goal is actually ready
                       (clear candidate).
      "still_unmet"  — has structured preconditions, >=1 that ran fails: genuine
                       drift.
      "skipped_heavy" — nothing that ran failed, but >=1 precondition is marked
                       `selector_skip` and was NOT run here. Never "ready": an
                       unrun probe says nothing. precondition-defer-recheck runs
                       it and owns the clearing.
      "uncheckable"  — has structured preconditions but evaluate_all unavailable.

    `selector_skip` probes stay unrun on purpose (g-115-12860): this lane runs in
    the reducer's deferrable battery under one shared 100 s budget, and the
    drifted goals' command probes were 94.9 of its 101.0 profiled seconds,
    which starved every lane queued behind it.

    BOX-LOCAL SPLIT (g-115-16126): a predicate declaring `box_local: true` has a
    verdict that depends on WHICH box evaluates it, so this box must not judge it
    here — the split (precondition-defer-recheck.py _split_box_local, the SSOT)
    sets them aside BEFORE evaluation. A goal whose only failing predicate is a
    pin to another box then reads "ready" (the gate is merely stale), not
    "still_unmet" (genuine drift). A goal whose structured preconditions are ALL
    box-local reads "box_pinned": this box judged nothing, so the status is
    neither genuine drift nor ready (the sibling sweep skips such a defer as
    free-form — "nothing left to judge"). A genuine failure among the decidable
    predicates outranks a set-aside pin and still reads "still_unmet".
    """
    pcs_raw = (goal.get("verification") or {}).get("preconditions") or []
    struct_pcs = [p for p in pcs_raw if isinstance(p, dict) and "type" in p]
    if not struct_pcs:
        return "prose"
    if evaluate_all is None:
        return "uncheckable"
    decidable = struct_pcs
    if _split_box_local is not None:
        decidable, set_aside = _split_box_local(struct_pcs)
        if not decidable:
            # Every structured precondition is box_local: this box's verdict
            # depends on the pin, so judge nothing (vacuous-ready guard:
            # evaluate_all([]) -> [] -> all([]) is True would read ready with
            # nothing tested).
            return "box_pinned"
    try:
        results = evaluate_all(decidable, mode="all", include_skippable=False)
    except Exception:
        return "uncheckable"
    if not all(r.passed for r in results):
        return "still_unmet"
    return "ready" if len(results) == len(decidable) else "skipped_heavy"


def _classify_drift(goal, now, min_hours_past=0.0, on_schedule_window_days=1):
    """Pure eligibility test for ONE goal. Returns an entry dict when the goal
    is time-gate-expired (non-terminal + structured-defer prefix +
    deferred_until set, parseable, and >= min_hours_past in the past), else
    None. The entry's "classification" field is:
      "drift"              — genuine drift (deferred_until is stale relative to
                             the defer_reason maturity date, or no prose date is
                             present). main() routes these to drifted[].
      "on_schedule_expiry" — the prose maturity date is within
                             on_schedule_window_days of deferred_until: the
                             defer expired on its OWN schedule (g-115-1541 FP).
                             main() routes these OUT of drifted[] into the
                             on_schedule_expiry[] list, so the precheck files no
                             drift Investigate for them.

    Pure (no I/O, no daemon) so the full eligibility ladder is unit-testable
    with synthetic goals — the daemon read in main() is the only impure part.
    """
    if goal.get("status") not in ("pending", "in-progress"):
        return None
    reason = goal.get("defer_reason") or ""
    prefix = _defer_prefix(reason)
    if prefix is None:
        return None
    du = _parse_iso(goal.get("deferred_until"))
    if du is None:
        # No (or unparseable) deferred_until — NOT time-gated, so this is
        # precondition-defer-recheck's domain, not ours.
        return None
    if du >= now:
        return None  # gate still in the future — working as intended
    hours_past = (now - du).total_seconds() / 3600
    if hours_past < min_hours_past:
        return None
    # On-schedule-expiry discrimination (): a defer whose prose
    # maturity date ~= deferred_until expired on its own schedule — that is a
    # satisfied calendar-defer, NOT drift. Classify it distinctly so main()
    # keeps it OUT of drifted[] (and thus out of the precheck's drift
    # Investigate); the normal deferred_readiness path surfaces it for
    # selection or clearing.
    on_schedule, prose_date = _is_on_schedule_expiry(
        reason, du, on_schedule_window_days, _parse_iso(goal.get("defer_reason_set_at")))
    entry = {
        "goal_id": goal.get("id"),
        "source": goal.get("_source"),
        "aspiration_id": goal.get("_aspiration_id"),
        "deferred_until": goal.get("deferred_until"),
        "hours_past": round(hours_past, 1),
        "defer_prefix": prefix,
        "precondition_status": _precondition_status(goal),
        "title": (goal.get("title") or "")[:80],
        "classification": "on_schedule_expiry" if on_schedule else "drift",
    }
    if on_schedule and prose_date is not None:
        entry["prose_date"] = prose_date.isoformat()
    return entry


# --- Metrics logging (mirrors precondition-defer-recheck.py — rb-468 family) -
#
# WHY THIS EXISTS (, 2026-08-25). This script was the ONLY member of
# the defer-recheck detective family with no metrics ledger: its three writing
# siblings all append to world/*-metrics.jsonl, while this one emitted to stdout
# and discarded every observation. Hypothesis
# 2026-08-18_drifted-defers-enriched-for-permanent-premises needs n>=8 DISTINCT
# drifted goals accumulated over time to resolve; drift is rare (measured
# scanned=2926 drift_count=0 on 2026-08-25), so the population can only ever be
# built by accumulation. With no writer, n could never leave 0 and the
# hypothesis was unresolvable BY CONSTRUCTION, not by rarity — the failure mode
# it was filed to study.
#
# The record carries drifted[] only (usually empty) plus scalar counts, so a
# ledger written on every precheck stays small: the siblings that log full
# populations are already 1.3 MB.


def _resolve_metrics_log(cli_path):
    """Resolve metrics log path. cli_path=='' -> disabled; None -> default."""
    if cli_path == "":
        return None
    if cli_path is not None:
        return Path(cli_path)
    return Path(WORLD_DIR) / "defer-drift-metrics.jsonl"


def _append_metric(path, record):
    """Append one record to metrics JSONL. Fail-open: a write failure stays
    visible on stderr but never aborts the sweep (this is a detective; losing
    a datapoint must not cost the caller its drift verdict)."""
    if path is None:
        return
    try:
        locked_append_jsonl(str(path), record)
    except Exception as e:
        print(f"[defer-drift-check] WARN: metrics append failed: {e}",
              file=sys.stderr)


def _build_investigate(entries):
    """Build the re-gate audit Investigate naming EXACTLY the uncovered
    drifted goals (the ids no open audit covers — the per-member dedup,
    g-115-11720). Every affected goal id lands in the description's member
    listing (the naming surface audit_open_coverage reads back next run), so
    the per-id coverage rule can see this audit's own members.

    The title names no goal id (goal-title standard rule 3, 2026-12-11): it
    says how many defer dates passed and quotes the most overdue goal's title,
    through compose_title, which cuts before any id that title carries. Audits
    filed before then also list their ids in the title; _audit_members still
    reads those."""
    lines = []
    for e in entries:
        lines.append(
            f"  - {e['goal_id']} [{e['aspiration_id']}] "
            f"({e['source']}): deferred_until={e['deferred_until']} "
            f"{e['hours_past']}h past | {e['defer_prefix']} | "
            f"pc={e['precondition_status']} | {e['title']}")
    listing = "\n".join(lines)
    head = ("Investigate: defer date passed" if len(entries) == 1
            else f"Investigate: {len(entries)} defer dates passed")
    title = compose_title(head, entries[0]["title"] if entries else "")
    # NOTE: no goal ids as PROSE in this text — the title+description IS the
    # naming surface the per-member dedup reads back (audit_open_coverage),
    # so an incidental id mention would accidentally "cover" that id on the
    # next run. This description therefore cites the lane, never a goal.
    description = (
        f"{len(entries)} goal(s) have a PAST deferred_until while a "
        f"structured-defer marker persists (deferred_readiness selector "
        f"pollution; detection: defer-drift-check.py, aspirations-precheck "
        f"Phase 0.5b.10). This audit names exactly the drifted goal(s) no "
        f"OLDER open re-gate audit covers (per-member dedup, g-115-11720): "
        f"do NOT fold a later drift onto this audit unless it names that "
        f"goal — an audit that names none of the current set is stale and "
        f"must not suppress a fresh filing.\n\n"
        f"Drifted goals (most-overdue first):\n{listing}\n\n"
        f"RE-GATE each by judgment (the ~30s fix the detective cannot make: "
        f"the exact future date lives in the defer_reason prose): "
        f"pc=prose -> re-gate deferred_until to the correct future date from "
        f"the defer_reason; pc=ready -> the gate is merely stale, clear the "
        f"defer; pc=still_unmet -> re-gate; pc=skipped_heavy -> a heavy probe "
        f"was not run here, so run it before clearing and re-gate if it "
        f"fails; pc=box_pinned -> every structured precondition is box_local, "
        f"so this box judged nothing: re-gate by judgment on the pin's own "
        f"box, never clear on this box's verdict (g-115-16126). "
        f"On a goal that carries resolves_by, store the wait on the "
        f"settling event or a genuine deadline -- NEVER set deferred_until "
        f"from resolves_by, which is the deadline and not the workable date "
        f"(guard-3208@ayoai-mind; the inverted-window sibling, "
        f"inverted-window-check.py). Route lane-owned goals to their owning "
        f"agent's vertical rather than appropriating them."
    )
    return {
        "title": title,
        "description": description,
        "priority": "MEDIUM",
        "participants": ["agent"],
        "category": "framework-architecture",
        "tags": ["defer-drift", "deferred-readiness", "learning-health"],
        "origin_signal": AUDIT_ORIGIN_SIGNAL,
    }


def _covered_by_open_audit(body):
    """The duplication gate's detector_repeat check () refused this filing because an open audit
    already names every member it names: append the occurrence note to that audit and return
    "<already-covered:g-...>" (the finding has an owner, guard-4986). None for any other refusal."""
    try:
        from gates import detector_repeat as _dr
        rep = _dr.extract_repeat(body)
        if rep is None:
            return None
        ok, detail = _dr.fold(rep)
    except Exception:  # noqa: BLE001 - a fold problem leaves the original refusal path intact
        return None
    if not ok:
        print(f"[defer-drift-check] occurrence note not appended to {rep['survivor']}: {detail}",
              file=sys.stderr)
    return f"<already-covered:{rep['survivor']}>"


def _file_investigate(aspiration_id, entries):
    """File the re-gate audit Investigate via the daemon. Returns goal_id, an
    <already-covered:g-...> marker (an open audit already names every member) or
    an <add-goal-failed:...> marker (never raises — the caller surfaces it).

    On a goal_duplication_blocked refusal, retries ONCE with a justified,
    audited X-Mind-Override-Duplication (the same structural-rationale
    retry as the sibling self-contained filer,
    reason-less-blocked-check._file_investigate, g-115-3067): _file_investigate
    is reached ONLY when the per-member dedup found UNCOVERED ids, so any
    dup-gate match is against COMPLETED prior recurring audits — each fresh
    straggler legitimately needs its own audit once the prior one closed.
    """
    record = _build_investigate(entries)
    try:
        result = _rt.aspirations_add_goal(
            aspiration_id, record, source=ESCALATION_SOURCE)
    except _rt.RtError as e:
        body = (e.body or str(e)).strip()
        if "goal_duplication_blocked" not in body:
            return f"<add-goal-failed:{body or 'no detail'}>"
        covered = _covered_by_open_audit(body)
        if covered:
            return covered
        try:
            result = _rt.aspirations_add_goal(
                aspiration_id, record, source=ESCALATION_SOURCE,
                overrides={"Duplication": (
                    "defer-drift sweep: per-member dedup confirmed the "
                    "filed ids are UNCOVERED by every open audit; dup-gate "
                    "match is COMPLETED prior recurring audits (structural "
                    "FP).")})
        except _rt.RtError as e2:
            return f"<add-goal-failed:{(e2.body or str(e2)).strip() or 'no detail'}>"
    if isinstance(result, dict):
        return result.get("goal_id") or result.get("id") or "<unknown-id>"
    return "<unknown-id>"


def _audit_members(audit):
    """The goal ids an audit is about: title ids plus listing-line ids."""
    own = (audit or {}).get("id")
    title = ((audit or {}).get("title") or "").lower()
    ids = set(_TITLE_ID_RE.findall(title))
    ids.update(_MEMBER_LINE_RE.findall((audit or {}).get("description") or ""))
    ids.discard(own)
    return ids


def _keep_reason(audit, flagged_now, recent_drift):
    """None when this open audit is moot, else why it stays open. Pure."""
    if (audit.get("status") or "") not in RETIRABLE_STATUSES:
        return "status"
    if audit.get("claimed_by_sid") or audit.get("claimed_by"):
        return "claimed"
    if (audit.get("defer_reason") or audit.get("deferred_until")
            or audit.get("blocked_by")):
        return "held"
    members = _audit_members(audit)
    if not members:
        return "names-no-member"
    if members & flagged_now:
        return "member-flagged-now"
    if members & recent_drift:
        return "member-drifted-in-window"
    return None


def _ledger_window(path, now, hours):
    """(drifted ids, run count, covers) over the last `hours` of the ledger.

    covers is True only when the ledger holds at least two runs inside the
    window AND at least one older record, so the window is really observed.
    Runs made with a --min-hours-past filter saw a narrower set and are skipped.
    """
    ids, runs, older = set(), 0, False
    if path is None:
        return ids, runs, False
    cutoff = now - dt.timedelta(hours=hours)
    try:
        # The ledger is shared: pull it first, so this box does not judge the
        # window on a stale copy (a no-op on a local backend).
        get_backend().refresh(path)
        fh = open(path, encoding="utf-8")
    except Exception as e:  # noqa: BLE001 — an unread ledger certifies nothing
        print(f"[defer-drift-check] WARN: ledger read failed: {e}",
              file=sys.stderr)
        return ids, runs, False
    with fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict) or rec.get("min_hours_past"):
                continue
            ts = _parse_iso(rec.get("ts"))
            if ts is None:
                continue
            if ts < cutoff:
                older = True
                continue
            runs += 1
            ids.update(d.get("goal_id") for d in rec.get("drifted") or []
                       if isinstance(d, dict))
    return ids, runs, older and runs >= 2


def _reread_goal_authoritative(source, goal_id):
    """(goal, provenance) from the store of record (shared reader)."""
    return reread_goal_authoritative(
        source, goal_id,
        read_aspirations=_read_aspirations,
        is_owncloud=_is_owncloud_backend,
        label="defer-drift-check",
    )


def _retire_note(members, now, hours, runs, prior):
    note = (f"{RETIRE_PREFIX} at {now.isoformat(timespec='seconds')}: every "
            f"goal this audit lists ({', '.join(members)}) read neither drifted "
            f"nor lapsed-on-schedule in this run, and none was drifted in the "
            f"{runs} lane runs the metrics ledger holds for the last "
            f"{hours:g} h. If one drifts again and no open audit names it, a "
            f"later run files it afresh.")
    prior = (prior or "").strip()
    if prior:
        note += f"\n\nPRESERVED prior outcome_note:\n{prior}"
    return note


def _retire_audit(audit, flagged_now, recent_drift, now, hours, runs):
    """Close one moot audit. Returns (members, None) or (None, refusal)."""
    goal_id = audit.get("id")
    source = audit.get("_source") or "world"
    fresh, provenance = _reread_goal_authoritative(source, goal_id)
    refusal = stale_candidate_reason(
        fresh, provenance, open_statuses=RETIRABLE_STATUSES)
    if refusal is None:
        refusal = _keep_reason(fresh, flagged_now, recent_drift)
    if refusal:
        return None, refusal
    members = sorted(_audit_members(fresh))
    note = _retire_note(members, now, hours, runs, fresh.get("outcome_note"))
    # One locked write for both: the note rides the status value (the daemon's
    # companion form), so the audit is never left closed without its evidence.
    try:
        resp = _rt.aspirations_update_goal(
            goal_id, "status", {"value": "skipped", "outcome_note": note},
            source=source)
    except _rt.RtError as e:
        return None, f"write failed: {(e.body or str(e)).strip()[:300]}"
    stored = (resp or {}).get("goal") or {}
    if (stored.get("status") != "skipped"
            or not (stored.get("outcome_note") or "").startswith(RETIRE_PREFIX)):
        return None, "write not confirmed: the stored goal lacks status or note"
    return members, None


def main():
    ap = argparse.ArgumentParser(
        description=("Flag goals whose deferred_until is PAST while a "
                     "structured-defer marker persists (deferred_readiness "
                     "pollution). Detective by default; --apply files ONE "
                     "per-member-deduplicated re-gate Investigate. Sibling: "
                     "precondition-defer-recheck.py (detection), "
                     "reason-less-blocked-check.py (apply family)."),
    )
    ap.add_argument("--apply", action="store_true",
                    help=("File a re-gate Investigate naming the drifted "
                          "goals NO open audit already names (per-member "
                          "dedup, g-115-11720). Default: dry-run (report "
                          "only — the uncovered ids are in the JSON either "
                          "way)."))
    ap.add_argument("--investigate-aspiration", default=ESCALATION_ASP,
                    help=("Aspiration ID the audit Investigate is filed "
                          "under. Default %(default)s (framework hygiene), "
                          "resolved per deployment. Must exist in the "
                          "resolved queue."))
    ap.add_argument("--output", choices=["json", "human"], default="json")
    ap.add_argument("--min-hours-past", type=float, default=0.0,
                    help=("Only flag goals whose deferred_until is at least "
                          "this many hours in the past (default 0 — any past "
                          "gate). Raise to suppress just-elapsed gates that a "
                          "later sweep would legitimately re-evaluate."))
    ap.add_argument("--on-schedule-window-days", type=float, default=1.0,
                    help=("Max |prose maturity date - deferred_until| in days "
                          "for an expired defer to count as an on-schedule "
                          "expiry (g-115-1541 FP) rather than drift (default "
                          "1). Calibrated from the incident: on-schedule delta "
                          "~0d vs genuine drift ~46d."))
    ap.add_argument("--metrics-log", default=None,
                    help=("Path to the drift metrics JSONL. Omit for the "
                          "default (world/defer-drift-metrics.jsonl); pass an "
                          "empty string to disable logging."))
    ap.add_argument("--retire-limit", type=int, default=DEFAULT_RETIRE_LIMIT,
                    help=("Max moot audit goals --apply closes per run, "
                          "oldest first (default %(default)s; 0 disables)."))
    ap.add_argument("--retire-quiet-hours", type=float,
                    default=DEFAULT_RETIRE_QUIET_HOURS,
                    help=("A listed goal must be absent from every ledger run "
                          "of this many hours before its audit is moot "
                          "(default %(default)s)."))
    ap.add_argument("--retire-budget-seconds", type=float,
                    default=DEFAULT_RETIRE_BUDGET_SECONDS,
                    help=("Start no further retirement once this much time "
                          "has gone into retiring (default %(default)s)."))
    args = ap.parse_args()
    metrics_path = _resolve_metrics_log(args.metrics_log)

    now = dt.datetime.now()
    all_goals = _read_goals("world") + _read_goals("agent")

    scanned = 0
    drifted = []
    on_schedule = []

    for g in all_goals:
        scanned += 1
        entry = _classify_drift(g, now, args.min_hours_past,
                                args.on_schedule_window_days)
        if entry is None:
            continue
        if entry.get("classification") == "on_schedule_expiry":
            on_schedule.append(entry)
        else:
            drifted.append(entry)

    # Sort most-overdue first — the staler the gate, the longer the pollution
    # has been distorting selection.
    drifted.sort(key=lambda d: d["hours_past"], reverse=True)
    on_schedule.sort(key=lambda d: d["hours_past"], reverse=True)

    # : the dedup is PER MEMBER. An open class-keyed audit covers a
    # drifted id only if it NAMES it (audit_open_coverage) — the old
    # any-open-audit suppression was the 55-day latch (). The SAME
    # active read that found the drift is the audit surface (guard-487).
    drifted_ids = [d["goal_id"] for d in drifted if d.get("goal_id")]
    uncovered = sorted(
        set(uncovered_ids(all_goals, AUDIT_ORIGIN_SIGNAL, drifted_ids)))
    open_audit_goal_ids = sorted(
        a.get("id") for a in open_audits(all_goals, AUDIT_ORIGIN_SIGNAL)
        if a.get("id"))

    result = {
        "scanned": scanned,
        "drift_count": len(drifted),
        "drifted": drifted,
        # On-schedule expiries are NOT drift (): a defer that expired
        # on its own prose maturity date. Surfaced distinctly so the precheck
        # files no drift Investigate for them; deferred_readiness surfaces them
        # for selection / clearing on the normal path.
        "on_schedule_expiry_count": len(on_schedule),
        "on_schedule_expiry": on_schedule,
        #  apply path (computed for dry-run too — it IS the report):
        "uncovered_ids": uncovered,
        "open_audit_goal_ids": open_audit_goal_ids,
        "open_audit_exists": bool(open_audit_goal_ids),
        "investigate_filed": None,
        "investigate_covered_by": None,
        "actions_taken": "apply" if args.apply else "dry-run",
        "now": now.isoformat(timespec="seconds"),
    }

    # Moot-audit retirement. Judged on the dry run too (it is the report);
    # written only under --apply.
    retire_skipped, moot, kept = None, [], collections.Counter()
    flagged_now = {d["goal_id"] for d in drifted + on_schedule if d.get("goal_id")}
    recent_drift, ledger_runs = set(), 0
    if args.retire_limit <= 0:
        retire_skipped = "disabled (--retire-limit 0)"
    elif args.min_hours_past > 0:
        retire_skipped = "--min-hours-past narrows the flagged set"
    else:
        recent_drift, ledger_runs, covers = _ledger_window(
            metrics_path, now, args.retire_quiet_hours)
        if not covers:
            retire_skipped = (
                f"the ledger does not cover the {args.retire_quiet_hours:g} h "
                f"window ({ledger_runs} run(s) inside it)")
    if retire_skipped is None:
        for a in sorted(open_audits(all_goals, AUDIT_ORIGIN_SIGNAL),
                        key=lambda g: (g.get("created_at") or "",
                                       g.get("id") or "")):
            reason = _keep_reason(a, flagged_now, recent_drift)
            if reason:
                kept[reason] += 1
            else:
                moot.append(a)
    result["audits_moot"] = [a.get("id") for a in moot]
    result["audits_retired"] = []
    result["audit_retire_refused"] = []
    result["audits_kept"] = dict(kept)
    result["retire_skipped"] = retire_skipped
    if args.apply:
        started = time.monotonic()
        for a in moot:
            # Refusals do not spend the limit (a stuck oldest audit must not
            # starve the rest), but --retire-limit of them end the run.
            if (max(len(result["audits_retired"]),
                    len(result["audit_retire_refused"])) >= args.retire_limit
                    or time.monotonic() - started >= args.retire_budget_seconds):
                break
            members, refusal = _retire_audit(
                a, flagged_now, recent_drift, now,
                args.retire_quiet_hours, ledger_runs)
            if refusal:
                result["audit_retire_refused"].append(
                    {"goal_id": a.get("id"), "reason": refusal})
            else:
                result["audits_retired"].append(
                    {"goal_id": a.get("id"), "members": members})

    if args.apply and uncovered:
        entries = [d for d in drifted if d.get("goal_id") in set(uncovered)]
        filed = _file_investigate(args.investigate_aspiration, entries)
        if str(filed).startswith("<add-goal-failed"):
            # Surface the failure loudly; the sweep re-detects next run
            # (guard-487 fail-open: a missed filing re-detects, so it is safe
            # to leave unfiled — never file a possible duplicate on
            # uncertainty).
            print(f"[defer-drift-check] Investigate filing failed: {filed}",
                  file=sys.stderr)
            result["investigate_filed"] = None
            result["investigate_error"] = filed
        elif str(filed).startswith("<already-covered:"):
            result["investigate_covered_by"] = str(filed)[len("<already-covered:"):-1]
        else:
            result["investigate_filed"] = filed

    # Accumulate the observation BEFORE emitting, so a broken stdout consumer
    # cannot cost the ledger a datapoint. Naive-UTC stamp per the fleet clock
    # convention (TZ=UTC enforced in .claude/settings.json) — guard-2613.
    _append_metric(metrics_path, {
        "ts": now.isoformat(timespec="seconds"),
        "agent": os.environ.get("MIND_AGENT") or None,
        "host": socket.gethostname(),
        "scanned": scanned,
        "drift_count": len(drifted),
        "on_schedule_expiry_count": len(on_schedule),
        "min_hours_past": args.min_hours_past,
        "on_schedule_window_days": args.on_schedule_window_days,
        "audits_retired": [r["goal_id"] for r in result["audits_retired"]],
        "drifted": [
            {
                "goal_id": d["goal_id"],
                "source": d["source"],
                "defer_prefix": d["defer_prefix"],
                "hours_past": d["hours_past"],
                "precondition_status": d["precondition_status"],
            }
            for d in drifted
        ],
    })

    if args.output == "human":
        print(f"scanned={scanned} drift_count={len(drifted)} "
              f"on_schedule_expiry={len(on_schedule)}")
        print(f"  moot_audits={len(moot)} retired={len(result['audits_retired'])}"
              f" refused={len(result['audit_retire_refused'])}"
              f" kept={dict(kept)} skipped={retire_skipped or '-'}")
        for r in result["audits_retired"]:
            print(f"  [retired] {r['goal_id']} members={','.join(r['members'])}")
        for r in result["audit_retire_refused"]:
            print(f"  [retire-refused] {r['goal_id']}: {r['reason']}")
        if drifted:
            print(f"  uncovered={len(uncovered)} "
                  f"(no open audit names these) | open_audits="
                  f"{','.join(open_audit_goal_ids) or 'none'} | "
                  f"investigate_filed={result['investigate_filed'] or '-'} "
                  f"covered_by={result['investigate_covered_by'] or '-'} "
                  f"({result['actions_taken']})")
        for d in drifted:
            print(f"  [drift] {d['goal_id']} ({d['source']}): deferred_until="
                  f"{d['deferred_until']} {d['hours_past']}h past | "
                  f"{d['defer_prefix']} | pc={d['precondition_status']} | "
                  f"{d['title']}")
        for d in on_schedule:
            print(f"  [on-schedule] {d['goal_id']} ({d['source']}): "
                  f"deferred_until={d['deferred_until']} "
                  f"prose={d.get('prose_date', '?')} | {d['title']}")
    else:
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
