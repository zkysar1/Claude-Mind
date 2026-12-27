#!/usr/bin/env python3
"""Cargo-cult detector: auto-extend recurring-goal intervals, else file Idea.

Invoked from recurring-close.sh when a recurring goal's `consecutive_routine`
counter reaches cargo_cult_threshold (default 3, core/config/aspirations.yaml
§ recurring.cargo_cult_threshold). Two modes:

Per-goal (default): py cargo-cult-detector.py <goal-id> [--source world|agent]
    1. Locate the goal in <source>/aspirations.jsonl.
    2. If artifact-producing (keyword match: report/sweep/refresh/...), skip
       filing and reset the counter — routine output is expected, not signal.
    3. Auto-extend: interval_hours * cargo_cult.multiplier (default 1.5),
       capped at cap_ratio * original_interval_hours (default 3.0). Write the
       new interval via aspirations.py update-goal; reset consecutive_routine.
    4. Past the cap: fall through to the Idea path so a human decides whether
       the goal itself should be retired.
    5. Idea path dedupes against "Idea: Extend interval for <goal-id>".

Batch (--audit-all): sweep every recurring goal across world + agent queues,
score by consecutive_routine + signal_ratio, and file ONE ranked Idea titled
BATCH_AUDIT_TITLE on asp-001. The only dedup is _recent_audit_all_batch here;
recurring-close.sh invokes this mode without a check of its own (g-115-12694).

Exits 0 on success (extended / filed / dedup hit / dry-run), 1 on failure.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import yaml  # read cargo_cult config block from aspirations.yaml

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
import _paths  # noqa: E402
import _rt  # canonical Python -> daemon client (post-cutover; see _rt.py)
from _owner_qualified_signal import qualified_signal  # noqa: E402  (guard-2107, )

from _gate_log import log as _gate_log

# The batch-Idea's target aspiration is RESOLVED per deployment, never
# hardcoded. This is a FRAMEWORK file that travels the promotion chain, so a
# deployment-specific literal either breaks downstream or is clobbered by the
# next sync (). See cmd_audit_all for why the local existence scan this
# replaced was not equivalent ().
try:
    from _escalation_target import (  # noqa: E402
        resolve as _resolve_asp, source_flag as _asp_source)
    ESCALATION_ASP, _ASP_VIA = _resolve_asp(
        _paths.CORE_ROOT, _paths.WORLD_DIR, _paths.AGENT_DIR)
    ESCALATION_SOURCE = _asp_source(
        ESCALATION_ASP, _paths.WORLD_DIR, _paths.AGENT_DIR)
except Exception:
    ESCALATION_ASP, _ASP_VIA, ESCALATION_SOURCE = (
        "asp-001", "fallback:import-failed", "world")

DEFAULT_PRIORITY = "MEDIUM"
DEFAULT_CATEGORY = "framework-maintenance"

# Single source of truth for the batch-Idea title. Used both by the
# emission path (cmd_audit_all) and the dedup scan (_recent_audit_all_batch).
# recurring-close.sh kept a sibling literal for its own dedup until
#  removed that check (bravo-355 SSOT finding).
BATCH_AUDIT_TITLE = "Batch: Calibrate recurring intervals"
#: a batch goal in one of these statuses is closed; any other status (pending,
#: in-progress, blocked, candidate) is open and suppresses at any age
BATCH_CLOSED_STATUSES = ("completed", "skipped", "expired", "superseded", "decomposed")
#: a stamp further in the future than this is not read as fresh (guard-7500)
CLOCK_SKEW_TOLERANCE_HOURS = 1.0


class SourceUnavailable(Exception):
    """source_path('agent') called without MIND_AGENT bound.

    Replaces a prior `raise SystemExit(...)`. SystemExit was catchable by the
    `cmd_audit_all` try/except but also swallowed any unrelated sys.exit(1)
    from downstream code — exactly the fail-open-hides-bugs anti-pattern.
    Keep this exception narrow: raise ONLY for the MIND_AGENT-unbound case.
    """

# Artifact-producing goal signatures ( fix): recurring goals whose
# purpose is to generate a durable artifact (report, sweep, refresh, inventory
# snapshot) — NOT to detect pattern changes. A "routine" outcome on these
# goals means "artifact generated normally," NOT "no actionable signal."
# Cargo-cult semantics conflate the two and file false-positive extend-interval
# Ideas. Suppress filing for these goals; still reset consecutive_routine so
# the detector does not re-fire every cycle.
# Distinct from  (filing override) — this is the CLASSIFICATION gap
# upstream of that fix. Added 2026-04-21 via  (bravo session 55).
ARTIFACT_PRODUCING_KEYWORDS = (
    "report",
    "sweep",
    "refresh",
    "snapshot",
    "inventory",
    "flush",
    "archive",
    #  (classifier-staleness review , 2026-07-08): the 5 below
    # are recurring goal shapes that produce a durable artifact EVERY fire yet
    # missed all 7 original keywords — a ~15-25% FN that wrongly flagged
    # legitimate artifact-producers as cargo-cult (a routine close on them is
    # normal, not going-through-motions). Each verb is UNAMBIGUOUS — it never
    # conflates produce-with-detect — so it is safe in the keyword list.
    "reflect",   # "Reflect and journal" -> journal + reasoning-bank entries
    "replay",    # "Hippocampal replay" -> reconsolidation / rb records
    "drain",     # "Drained temp" -> temp-store cleanup artifacts
    "evict",     # "evict-aged-terminal" -> aspirations state mutation
    "reap",      # "session-telemetry-reap" -> telemetry records
    #  (classifier-accuracy scan , 2026-07-15): the hypothesis
    # NOUN reliably signals a durable pipeline-record producer. Empirical blast-
    # radius scan of every recurring goal across all queues found 9 net-new
    # True-flips — 8 clear producers ("Review and resolve hypotheses" x5 agents,
    # "Learn from resolved hypotheses", "Generate hypotheses from recent work")
    # + 1 audit-trail producer ( Tree contradiction audit, which emits
    # an inspection trail every fire); 0 harmful FP. Matches the NOUN, not the
    # ambiguous "resolve"/"review" verbs. Prior sibling fix:  (the 5
    # verbs above). Low FP: a recurring goal naming hypotheses reliably touches
    # the pipeline store; a rare pure-monitor exception opts out via the flag.
    "hypothes",  # "Generate/Review/Resolve hypotheses" -> pipeline records
    # "analyze"/"analysis" intentionally NOT here — they conflate
    # artifact-producing ("analyze + emit report") with detection ("analyze
    # health"). Genuinely artifact-producing analyze-titled goals must opt in
    # via the explicit `artifact_producing: true` flag (see L91-93). The SAME
    # exclusion (conflates produce-vs-check) applies to the VERBS "resolve"/
    # "detect"/"monitor": recurring goals under those verbs that genuinely
    # produce artifacts should set the explicit flag rather than widen this list
    # with an ambiguous verb. ("hypothesis" was formerly excluded here too, but
    #  promoted it to a keyword above — as a NOUN it reliably signals a
    # pipeline producer, unlike those verbs; see the dated note.)
)


def is_artifact_producing(goal: dict, title_only: bool = False) -> tuple[bool, str | None]:
    """Return (True, matched_keyword) if goal title/description signals artifact generation.

    Heuristic — errs toward suppression. If the flag `artifact_producing`
    is explicitly set on the goal, honor it. Otherwise keyword-match the
    title (primary) and description (secondary) against ARTIFACT_PRODUCING_KEYWORDS.
    The explicit flag takes precedence; this lets future goals opt-out of
    heuristic suppression when the keyword match would be wrong.

    title_only=True is cmd_audit_all's form (g-115-13513). A long description
    contains these words by chance (guard-3233): measured 2026-10-28, 60 of the
    143 goals the audit skipped matched only in the description, and 11 of those
    60 produce an artifact every fire. Those 11 carry the explicit flag. The
    per-goal path keeps the description match, because there a miss means an
    unreviewed interval auto-extend; in the batch it means one advisory row.
    """
    explicit = goal.get("artifact_producing")
    if explicit is True:
        return True, "artifact_producing:true"
    if explicit is False:
        return False, None
    haystack = (goal.get("title", "") if title_only
                else f"{goal.get('title','')} {goal.get('description','')}").lower()
    for kw in ARTIFACT_PRODUCING_KEYWORDS:
        if kw in haystack:
            return True, kw
    return False, None


def source_path(source: str, agent_override: str | None = None) -> Path:
    # `source` is constrained to {"world", "agent"} by argparse — no else branch needed.
    if source == "world":
        return _paths.WORLD_DIR / "aspirations.jsonl"
    agent = agent_override or os.environ.get("MIND_AGENT", "")
    if not agent:
        raise SourceUnavailable("cargo-cult-detector: --source agent requires MIND_AGENT")
    return _paths.agent_dir(agent) / "aspirations.jsonl"


def discover_agents() -> list:
    """Glob agent directories from PROJECT_ROOT/*/local-paths.conf.

    Mirrors experience-reconcile.discover_agents and recovery-gate.sh
    pattern. Used by --audit-all so agent-side rows can be scanned across
    every agent's queue (not just MIND_AGENT's). Sorted for stable output.

    g-115-569: pre-fix the audit only saw MIND_AGENT's agent-queue, so
    a calibrator running zeta would miss alpha-owned routine goals
    entirely. With cross-agent scan + owning-agent tag in each row,
    calibrators can route to the actual owner via --source agent +
    MIND_AGENT=<owner>.
    """
    return sorted(
        p.parent.name
        for p in _paths.enumerate_agent_confs()
        if p.is_file()
    )


def find_goal(src: Path, goal_id: str) -> tuple[dict, dict] | None:
    """Return (asp, goal) for the goal-id, or None if not found."""
    with src.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            asp = json.loads(line)
            for g in asp.get("goals", []):
                if g.get("id") == goal_id:
                    return asp, g
    return None


def already_filed(asp: dict, dedup_title: str) -> str | None:
    """Return the goal_id if an unresolved Idea with this title already exists."""
    for g in asp.get("goals", []):
        if g.get("title") != dedup_title:
            continue
        # Skip if already terminal (completed/skipped/expired) — stale Ideas
        # don't block new ones; only pending/in-progress/blocked still gate.
        if g.get("status") in ("completed", "skipped", "expired"):
            continue
        return g.get("id")
    return None


def prior_decision_block(asp: dict, dedup_title: str,
                         excerpt_chars: int = 600) -> str:
    """Return a PRIOR DECISION preamble citing the last COMPLETED same-title
    goal that recorded an outcome, or "" when there is none.

    Sibling of already_filed(), NOT a change to it. already_filed deliberately
    skips terminal goals so a rebuilt deep streak is never gated by a stale
    closed Idea — that skip is correct and its title match doubles as the dedup
    key, so neither may move. But the same skip is why a re-filed Idea reaches
    its executor with no memory that the identical question already has a
    measured answer: the description is generated fresh from the template and
    names no predecessor. This scan supplies the memory without touching the
    gate.

    Measured (g-335-1036, g-115-6411): the same question has been re-filed and
    re-answered with the same verdict at least four times across three agents —
    each executor starting from a blank page while the answer sat in a sibling
    goal's outcome_note.
    """
    best_when, best = "", None
    for g in asp.get("goals", []):
        if g.get("title") != dedup_title or g.get("status") != "completed":
            continue
        if not (g.get("outcome_note") or "").strip():
            continue
        # ORDERING consumer of completed_at (, 2026-08-30). This is a
        # MAX-SELECTION, not a window: a completed_at rewritten by the backfill
        # (_normalize_terminal_goals_in in mind_api/src/endpoints/aspirations_write.py and
        # _normalize_terminal_goal in core/scripts/aspirations.py stamp a completed goal
        # missing it, with datetime.now() unless the latter finds a completed_date)
        # makes a STALE goal win this comparison, and the caller
        # then quotes it as "PRIOR DECISION -- this exact question already has a
        # recorded answer". guard-2613 prescribes filtering on completed_by; that
        # remedy is for WINDOW consumers and does NOT help here -- constraining WHO
        # closed a goal cannot repair a comparator reading a rewritten timestamp.
        # An ordering fix needs a stable order field or an explicit tiebreak.
        # Do not "fix" this by adding a completed_by check. See guard-2613.
        when = g.get("completed_at") or g.get("completed_date") or ""
        if best is None or when >= best_when:
            best_when, best = when, g
    if best is None:
        return ""

    note = " ".join((best.get("outcome_note") or "").split())
    if len(note) > excerpt_chars:
        note = note[:excerpt_chars].rstrip() + " [...]"
    return (
        f"PRIOR DECISION — this exact question already has a recorded answer. "
        f"Goal {best.get('id')} carries the identical title and closed "
        f"{best_when or 'at an unrecorded time'} with:\n\n"
        f"  \"{note}\"\n\n"
        f"Read that verdict FIRST and start from it. Re-derive it only if the "
        f"evidence below has changed since; if you reach the same conclusion, "
        f"record that briefly and close — do not re-litigate from scratch "
        f"(guard-3965). This Idea was re-filed because the deep streak "
        f"rebuilt, which is a genuinely new escalation, NOT because the prior "
        f"decision was found wanting.\n\n"
    )


def build_idea(goal_id: str, title: str, interval_hours: int, consecutive: int,
               now: datetime, source: str = "world") -> dict:
    description = (
        f"Auto-filed by cargo-cult-detector after recurring goal {goal_id} "
        f"({title}) returned routine outcome {consecutive} times in a row.\n\n"
        f"Current interval_hours: {interval_hours}h\n"
        f"Consecutive routine count: {consecutive}\n\n"
        f"Proposal: evaluate whether to\n"
        f"  (a) extend interval_hours so the goal fires less often,\n"
        f"  (b) change the skill/args because the current one finds nothing actionable,\n"
        f"  (c) retire the goal as cargo-cult — it's not producing learning signal.\n\n"
        f"This Idea was filed because the loop is spending tokens running a "
        f"recurring cycle that consistently returns no actionable work."
    )
    return {
        "title": f"Idea: Extend interval for {goal_id}",
        "status": "pending",
        "priority": DEFAULT_PRIORITY,
        "skill": None,
        "participants": ["agent"],
        "category": DEFAULT_CATEGORY,
        "description": description,
        "verification": {
            "outcomes": [
                "Interval evaluated — extended, skill changed, or goal retired",
            ],
            "checks": [],
        },
        "blocked_by": [],
        # origin-signal-gate: cargo-cult detection cites the source goal
        # (the one that returned too many routine outcomes in a row).
        # guard-2107 / : `idea:` is the BROADEST of this family — no
        # discriminating middle segment at all — so a bare agent-queue
        # `g-001-NN` here is ambiguous to any cross-queue reader
        # (`aspirations-query.sh --goal-field origin_signal` spans world + the
        # bound agent). This detector's OWN dedup is title-based, so qualifying
        # changes no dedup behaviour here; it removes the ambiguity for external
        # readers. The calibrator invokes this path as
        # `MIND_AGENT=<owning_agent> --source agent`, so the env owner is the
        # goal's real owner, not merely whoever is running.
        "origin_signal": qualified_signal("idea:", goal_id, source),
        "tags": ["cargo-cult", "auto-filed", f"source-goal:{goal_id}"],
        "created_at": now.replace(microsecond=0).isoformat(),
    }


def file_idea(asp_id: str, source: str, idea: dict) -> str | None:
    """File a goal via the daemon; returns the new goal id (or None on failure).

    Auto-injects --override-duplication: the detector's prose necessarily
    overlaps the source goal's own recent routine-close summaries, so
    goal-duplication-gate rejects every filing unless the override fires.
    The override justification is the finding itself — pattern repetition
    IS what the detector surfaces. See g-248-24 for the 4-instance pattern.
    """
    override = "cargo-cult-alert: pattern repetition IS the finding"
    # An agent-queue filing must name its executor. With no routing the daemon's
    # capability router stamps a different agent by content, and the agent-queue
    # routing gate refuses that row as unclaimable by construction (measured on
    # a contract-mode close, ). The env agent is the goal's real
    # owner (see build_idea): same fix as recurring-starvation-check's Unblock.
    if source == "agent" and "intended_agent" not in idea:
        idea = {**idea, "intended_agent":
                os.environ.get("MIND_AGENT", "").strip() or "either"}
    try:
        record = _rt.aspirations_add_goal(
            asp_id, idea, source=source,
            overrides={"Duplication": override})
    except _rt.RtError as e:
        sys.stderr.write(
            f"cargo-cult-detector: add-goal failed: "
            f"{(e.body or str(e)).strip()[:400]}\n")
        return None
    # Daemon response shape: top-level has "goal_id"; legacy CLI returned the
    # goal dict with "id". Read "goal_id" first, fall back to "id" — same
    # defensive shape as blocker-recheck.py (rb-1041 / ).
    return record.get("goal_id") or record.get("id")


def _load_detector_config() -> dict:
    """Read cargo_cult block from core/config/aspirations.yaml.

    Returns {multiplier, cap_ratio} with defaults (1.5, 3.0) if the block or
    file is missing. The detector never needs to refuse to run — it either
    auto-extends within cap, or escalates to the Idea path when the cap hits.
    """
    defaults = {"multiplier": 1.5, "cap_ratio": 3.0}
    cfg_path = _paths.CONFIG_DIR / "aspirations.yaml"
    if not cfg_path.exists():
        return defaults
    try:
        with cfg_path.open("r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError) as e:
        sys.stderr.write(f"cargo-cult-detector: config read failed ({e}); using defaults\n")
        return defaults
    block = cfg.get("cargo_cult") or {}
    return {**defaults, **block}


def _load_contract_config() -> dict:
    """Read contract block from recurring section of aspirations.yaml.

    Origin: LifingPolls plan item 4 (2026-05-08). Symmetric to
    _load_detector_config but reads from `recurring:` block (where the
    contract knobs live alongside cargo_cult_threshold).
    """
    defaults = {
        "deep_streak_contract_threshold": 3,
        "deep_streak_contract_divisor": 1.5,
        "contract_floor_ratio": 0.33,
        "contract_suppress_window": 5,
        "contract_suppress_min_samples": 3,
    }
    cfg_path = _paths.CONFIG_DIR / "aspirations.yaml"
    if not cfg_path.exists():
        return defaults
    try:
        with cfg_path.open("r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError):
        return defaults
    block = cfg.get("recurring") or {}
    return {
        "deep_streak_contract_threshold": int(block.get(
            "deep_streak_contract_threshold",
            defaults["deep_streak_contract_threshold"])),
        "deep_streak_contract_divisor": float(block.get(
            "deep_streak_contract_divisor",
            defaults["deep_streak_contract_divisor"])),
        "contract_floor_ratio": float(block.get(
            "contract_floor_ratio",
            defaults["contract_floor_ratio"])),
        "contract_suppress_window": int(block.get(
            "contract_suppress_window",
            defaults["contract_suppress_window"])),
        "contract_suppress_min_samples": int(block.get(
            "contract_suppress_min_samples",
            defaults["contract_suppress_min_samples"])),
    }


def _load_streak_mult() -> float:
    """Load recurring.streak_mult from core/config/aspirations.yaml.

    Same shared knob as streak-break-reflector.py::_load_streak_mult and
    aspirations_write.py complete_by (g-115-929 consolidation): the
    multiplier that DEFINES a streak-break also defines "actual cadence far
    exceeds interval" for the contract-suppression predicate below. Fail-open:
    any read/parse error falls back to 2.0 (the historical literal).
    """
    cfg_path = _paths.CONFIG_DIR / "aspirations.yaml"
    try:
        with cfg_path.open("r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        v = (cfg.get("recurring") or {}).get("streak_mult")
        if v is None:
            return 2.0
        return float(v)
    except Exception:
        return 2.0


def _recent_actual_cadence(goal_id: str, window: int, min_samples: int,
                           log_path: Path | None = None
                           ) -> tuple[float | None, str, int]:
    """Median of the last `window` actual_elapsed_hours for goal_id from
    <agent>/session/streak-breaks.jsonl (written by aspirations_write
    complete_by on every late fire).

    Returns (median, status, samples):
      status "ok"           — median computed over `samples` entries
      status "insufficient" — fewer than min_samples entries (median None).
                              Absence of break records is a MEANINGFUL
                              negative: the goal fires on time, so
                              contraction is legitimate. NOT an error.
      status "no-agent"     — MIND_AGENT unbound (median None; same as
                              insufficient for the caller)
      status "unreadable"   — the file exists but could not be READ at all
                              (median None). guard-487: a suppression gate
                              whose input cannot be parsed fails CLOSED —
                              the caller must treat this as suppress, not
                              as "no lateness evidence".

    Per-line corruption in the append-only JSONL is skipped with a loud
    stderr WARN (standard JSONL posture) — only whole-file read failure
    escalates to "unreadable". The log_path param is a test-only override;
    production always derives from _paths.AGENT_DIR.
    """
    import statistics

    if log_path is None:
        if _paths.AGENT_DIR is None:
            return None, "no-agent", 0
        log_path = _paths.AGENT_DIR / "session" / "streak-breaks.jsonl"
    if not log_path.exists():
        return None, "insufficient", 0
    values: list[float] = []
    try:
        with open(log_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    sys.stderr.write(
                        "cargo-cult-detector: WARN skipping corrupt "
                        "streak-breaks.jsonl line\n")
                    continue
                if rec.get("goal_id") != goal_id:
                    continue
                v = rec.get("actual_elapsed_hours")
                if isinstance(v, (int, float)) and v > 0:
                    values.append(float(v))
    except OSError as e:
        sys.stderr.write(
            f"cargo-cult-detector: WARN streak-breaks.jsonl unreadable "
            f"({e}) — treating contract-suppression input as unknown "
            f"(guard-487 fail-CLOSED)\n")
        return None, "unreadable", 0
    recent = values[-window:]
    if len(recent) < min_samples:
        return None, "insufficient", len(recent)
    return statistics.median(recent), "ok", len(recent)


# Floor-hit Idea title (pre-existing escalation) — the rebase-UP dedup must
# also honor a pending one of these so the two escalation shapes never stack
# on the same goal.
FLOOR_HIT_TITLE_FMT = "Idea: Rebase original interval for {goal_id}"
# The per-target title this detector filed before . It is no longer
# filed; a pending one still gates its target (see _file_rebase_up_idea).
REBASE_UP_TITLE_FMT = "Idea: Rebase interval UP for {goal_id} (selection-gated)"
# The ONE rolling batch every contraction-suppressed target is listed in
# (). Same "Batch:" family as BATCH_AUDIT_TITLE.
BATCH_REBASE_UP_TITLE = "Batch: Rebase interval UP candidates (selection-gated)"
# guard-7369: an own-shard median of actual/expected elapsed hours inside this
# half-open band is the drain lane's admission multiple (age >= 6x the declared
# interval), not an independent cadence. The median covers the newest
# ADMISSION_WINDOW records BY TIMESTAMP and needs ADMISSION_MIN_SAMPLES of them.
ADMISSION_BAND = (5.5, 6.6)
ADMISSION_WINDOW = 5
ADMISSION_MIN_SAMPLES = 3
ADMISSION_BAND_TEXT = f"[{ADMISSION_BAND[0]:g}, {ADMISSION_BAND[1]:g})x"

# Block 0 of a new batch: the procedure for the reader. goal-field-append.py
# never evicts block 0 when it rotates an oversize description.
REBASE_BATCH_STATEMENT = (
    "Auto-filed by cargo-cult-detector contract-suppression. Each target "
    "listed below is a recurring goal whose deep streak reached the contract "
    "threshold while its ACTUAL firing cadence, measured on one agent's own "
    "streak-breaks shard, far exceeds its interval_hours: the selection-gated "
    "shape (rb-1558/rb-2475), where the selector decides when the goal fires, "
    "so contracting the interval cannot raise the rate. The detector skipped "
    "the contraction and listed the goal here.\n\n"
    "ONE rolling batch (g-353-69). It replaces the per-target 'Idea: Rebase "
    "interval UP for <id> (selection-gated)' filings, whose proposal (rebase "
    "UP toward the actual cadence) contradicts rules 1 and 2 below. A target "
    "is appended to this goal once while it is pending; a claimed or closed "
    "batch takes no more, and the next target files a fresh one.\n\n"
    "DECIDE EVERY TARGET IN ONE PASS from the facts on its entry. They were "
    "computed on the shard of the agent the entry names; no other box can "
    "read that shard, so do not re-derive them from yours.\n"
    "  1. Default: NO REBASE. For a selection-gated goal the stable setting is "
    "an interval below the entry's suppressor bound, usually the declared one. "
    "Rebasing to the measured cadence sets overdue_ratio to zero, which nulls "
    "the urgency term, and excludes the goal from the candidate list until the "
    "new interval elapses (guard-4845, guard-3426). A target at or above the "
    "bound switches the suppressor off, so the next deep streak contracts the "
    "interval again (guard-4845 clause 4).\n"
    f"  2. Admission band: when the entry's ratio median sits inside "
    f"{ADMISSION_BAND_TEXT}, the measured cadence is the drain lane's "
    "admission multiple and moves with the declared interval, so a rebase "
    "multiplies the real cadence instead of converging on it. Do not rebase; "
    "the lever is lane policy or the goal's score, never its interval "
    "(guard-7369).\n"
    "  3. Rebase only when a target below the bound still fixes something. "
    "Re-read the trigger live first (consecutive_deep and lastAchievedAt are "
    "volatile). Judge 'already rebased once' by comparing the clamp point to "
    "the observed cadence, not original_interval_hours to interval_hours: a "
    "rebase can consume the anchor, so an equal pair proves nothing "
    "(guard-4845 clause 3 and its amendments). Per guard-1015, any "
    "interval_hours write outside cargo-cult-detector's "
    "update_interval_hours() MUST persist original_interval_hours in the same "
    "write when absent.\n"
    "  4. Close the batch with one line per target: NO REBASE, REBASED to <h>, "
    "or OTHER, each with its evidence. The decision rules are in tree node "
    "recurring-cadence-mechanics-decision-rules-through-2026-08."
)


def _newest_ratio_median(goal_id: str, log_path: Path | None = None
                         ) -> tuple[float | None, int]:
    """Median of actual_elapsed_hours / expected_interval_hours over the newest
    ADMISSION_WINDOW streak-break records of goal_id BY TIMESTAMP, read from the
    running agent's own <agent>/session/streak-breaks.jsonl (guard-7369), as
    (median, records used).

    Not _recent_actual_cadence, on purpose: that one windows in file order on the
    raw hours and decides the suppression. This one orders by timestamp and
    divides each record by its OWN expected interval, so an interval changed
    inside the window is not read against its successor; it only labels an entry.
    median None = fewer than ADMISSION_MIN_SAMPLES usable records, or the shard
    could not be read (the entry says so; corrupt lines were already reported by
    _recent_actual_cadence). log_path is a test-only override.
    """
    import statistics

    if log_path is None:
        if _paths.AGENT_DIR is None:
            return None, 0
        log_path = _paths.AGENT_DIR / "session" / "streak-breaks.jsonl"
    rows: list[tuple[str, float]] = []
    try:
        with open(log_path, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict) or rec.get("goal_id") != goal_id:
                    continue
                actual = rec.get("actual_elapsed_hours")
                expected = rec.get("expected_interval_hours")
                if (isinstance(actual, (int, float)) and actual > 0
                        and isinstance(expected, (int, float)) and expected > 0):
                    rows.append((str(rec.get("timestamp") or ""), actual / expected))
    except OSError:
        return None, 0
    newest = [r for _, r in sorted(rows, key=lambda t: t[0])[-ADMISSION_WINDOW:]]
    if len(newest) < ADMISSION_MIN_SAMPLES:
        return None, len(newest)
    return statistics.median(newest), len(newest)


def _pending_rebase_batch(source: str) -> tuple[str, str] | None:
    """(asp_id, goal_id) of the PENDING rolling rebase batch in source's queue, or None.

    Pending only: a Body that claimed the batch decides on the entries it already
    read, so a target appended to it could close unread. That target files a fresh
    batch instead (g-353-69). A read failure is no match (fail-open, like
    _recent_audit_all_batch): the worst case is one extra batch.
    """
    try:
        lines = source_path(source).read_text(encoding="utf-8").splitlines()
    except (SourceUnavailable, OSError):
        return None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            asp = json.loads(line)
        except json.JSONDecodeError:
            continue
        for g in asp.get("goals", []):
            if g.get("title") == BATCH_REBASE_UP_TITLE and g.get("status") == "pending":
                return asp.get("id"), g.get("id")
    return None


def _append_to_rebase_batch(batch_id: str, source: str, marker: str,
                            text: str) -> bool | None:
    """Append one target's entry to the batch goal's description.

    True = written, False = this marker is already on the batch (the target is
    listed), None = the append failed. goal-field-append.py owns the
    read-modify-write: a compare against a concurrent append, the marker as the
    idempotency key, and a description rotation that never evicts block 0.
    """
    cmd = [
        sys.executable, str(HERE / "goal-field-append.py"),
        "--source", source, batch_id, "description", marker, text,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        sys.stderr.write(
            f"cargo-cult-detector: batch append failed (rc={r.returncode}): "
            f"{(r.stderr or r.stdout).strip()[:400]}\n"
        )
        return None
    try:
        return bool(json.loads(r.stdout).get("changed", True))
    except (ValueError, AttributeError):
        return True


def _file_rebase_up_idea(asp: dict, asp_id: str, source: str, goal_id: str,
                         title: str, interval_hours: float,
                         actual_median: float, basis: str,
                         consecutive_deep: int, streak_mult: float,
                         dry_run: bool,
                         original_interval_hours: float | None = None) -> int:
    """List ONE contraction-suppressed goal (regime-c selection-gated) in the
    rolling rebase batch: append it to the pending batch, or file a new one.

    Before g-353-69 this filed one Idea per target. The owner closed those as work
    the fleet no longer needs (2026-12-04), each close re-armed the filer for the
    next deep streak, and the Idea's proposal (rebase UP toward the actual
    cadence) contradicted guard-4845 clause 4 and guard-7369. The entry now
    carries the own-shard facts those two rules make the reader compute, measured
    here because only this box can read the shard.

    Still dedups against a pending per-target rebase-UP Idea (filed before the
    batch existed) and the floor-hit Idea, so the escalation shapes never stack
    on one goal.
    """
    dedup_title = REBASE_UP_TITLE_FMT.format(goal_id=goal_id)
    floor_title = FLOOR_HIT_TITLE_FMT.format(goal_id=goal_id)
    existing = already_filed(asp, dedup_title) or already_filed(asp, floor_title)
    if existing:
        print(
            f"[cargo-cult-contract] dedup hit — rebase Idea {existing} already "
            f"pending for {goal_id} on {asp_id}; skipping"
        )
        return 0

    # The batch lives where --audit-all files its batch: the deployment's
    # escalation home, or this target's own aspiration when none resolves.
    home_asp, home_source = ESCALATION_ASP, ESCALATION_SOURCE
    if _ASP_VIA == "fallback:none-exist":
        home_asp, home_source = asp_id, source

    # An agent-queue id repeats across agents (guard-2107), so the entry's key and
    # its idempotency marker carry the owner, as the origin_signal does.
    key = qualified_signal("", goal_id, source)
    marker = f"rebase-up-{key}"
    ratio_median, ratio_n = _newest_ratio_median(goal_id)
    now = datetime.now().replace(microsecond=0)
    agent = os.environ.get("MIND_AGENT", "").strip() or "running agent"
    original = ("unset" if original_interval_hours is None
                else f"{float(original_interval_hours):g}h")
    lo, hi = ADMISSION_BAND
    if ratio_median is None:
        band = (f"not computed ({ratio_n} usable record(s) on the shard, "
                f"{ADMISSION_MIN_SAMPLES} needed)")
    elif lo <= ratio_median < hi:
        band = (f"{ratio_median:.2f}x over the newest {ratio_n} by timestamp, "
                f"INSIDE {ADMISSION_BAND_TEXT}: the drain lane's admission "
                f"multiple, so do not rebase (guard-7369)")
    else:
        band = (f"{ratio_median:.2f}x over the newest {ratio_n} by timestamp, "
                f"outside {ADMISSION_BAND_TEXT}: guard-7369 does not bar a rebase")
    entry = (
        f"TARGET {key}: {title}\n"
        f"  queue {source}, aspiration {asp_id}; measured {now.isoformat()} on "
        f"the {agent} shard\n"
        f"  declared interval_hours {float(interval_hours):g}h, "
        f"original_interval_hours {original}; consecutive_deep "
        f"{consecutive_deep} at trigger\n"
        f"  actual cadence: median {actual_median:.2f}h, {basis} = "
        f"{actual_median / float(interval_hours):.1f}x declared\n"
        f"  suppressor bound {actual_median / streak_mult:.2f}h (that median / "
        f"streak_mult {streak_mult:g}): contraction stays suppressed only while "
        f"interval_hours is below it (guard-4845 clause 4)\n"
        f"  admission band: {band}"
    )

    batch = _pending_rebase_batch(home_source)
    if dry_run:
        where = (f"append to pending batch {batch[1]}" if batch
                 else f"file a new batch on {home_asp}")
        print(f"[cargo-cult-contract] DRY-RUN — would {where}:")
        print(entry)
        return 0

    if batch:
        batch_asp, batch_id = batch
        written = _append_to_rebase_batch(batch_id, home_source, marker, entry)
        if written is None:
            return 1
        if not written:
            print(
                f"[cargo-cult-contract] dedup hit — {goal_id} already listed in "
                f"pending batch {batch_id}; skipping"
            )
            return 0
        print(
            f"[cargo-cult-contract] appended {goal_id} to pending batch "
            f"{batch_id} on {batch_asp} (actual median {actual_median:.2f}h vs "
            f"interval {interval_hours}h)"
        )
        return 0

    idea = {
        "title": BATCH_REBASE_UP_TITLE,
        "status": "pending",
        "priority": DEFAULT_PRIORITY,
        "skill": None,
        "participants": ["agent"],
        "category": DEFAULT_CATEGORY,
        # The last line is the sentinel goal-field-append.py writes after an
        # appended block. It makes a later append of this marker a no-op, so the
        # target listed here is never listed twice (pinned by a contract test).
        "description": f"{REBASE_BATCH_STATEMENT}\n\n{entry}\n[appended:{marker}]",
        "verification": {
            "outcomes": [
                "Every listed target has a recorded decision (no rebase, "
                "rebased to a stated interval, or other) with its evidence",
            ],
            "checks": [], "preconditions": [],
        },
        "blocked_by": [],
        # guard-2107: no goal id in the signal, the batch spans goals and queues.
        "origin_signal": "idea:cargo-cult-rebase-up-batch",
        "tags": ["cargo-cult", "auto-filed", "regime-c", "batch"],
        "created_at": now.isoformat(),
    }
    new_id = file_idea(home_asp, home_source, idea)
    if not new_id:
        return 1
    print(
        f"[cargo-cult-contract] filed {new_id} on {home_asp}: "
        f"'{BATCH_REBASE_UP_TITLE}' listing {goal_id} (actual median "
        f"{actual_median:.2f}h vs interval {interval_hours}h)"
    )
    return 0


def _pin_declines_tuning(goal: dict, goal_id: str, interval_hours,
                         log_prefix: str) -> bool:
    """True (and logs a decline line) when the goal's interval is HUMAN-PINNED,
    so an automated tuner must not change it (g-115-6612).

    The single predicate BOTH auto-contract and auto-extend consult right before
    writing interval_hours. auto-contract lowered a 6h user-directed interval to
    4h TWICE (g-326-85, verbatim directive g-115-5767 AMENDMENT 4) because
    nothing distinguished a loop-tuned cadence from a human-pinned one, and the
    fleet had no detector for it. `interval_pinned_by` carries the directive id;
    its mere presence pins the interval. The heuristic itself is sound and stays
    enabled — this only carves out the pinned goals.

    A pinned goal declines CLEANLY here (log + skip), never via a False return
    from update_interval_hours: both call sites read that False as a write
    FAILURE (contract logs a failure and returns 1; extend files a spurious
    'extend interval' Idea), so the pin must be checked BEFORE the write, not
    inside it. The log line is REQUIRED by the goal so a pinned goal that keeps
    tripping the threshold stays visible rather than silently declining."""
    pin = goal.get("interval_pinned_by")
    if not pin:
        return False
    print(
        f"{log_prefix} DECLINED (pinned): {goal_id} interval_hours is pinned by "
        f"{pin} — tuner will not change it from {interval_hours}h "
        f"(human-pinned cadence, g-115-6612)"
    )
    return True


def update_interval_hours(goal_id: str, source: str,
                          new_interval: float, original_interval: float,
                          had_original: bool) -> bool:
    """Set interval_hours=new_interval on the goal, and original_interval_hours=original
    if the goal didn't already carry one.

    CRITICAL ORDERING — do not reorder: original_interval_hours is the provenance
    anchor for cap_ratio. If interval_hours were written first and the original
    write then failed, the next auto-extension would read orig_stored=None and
    treat the already-extended value as "original" — ratcheting the cap upward
    each retry. Writing original first means a failure leaves the goal in its
    pre-extension state, safely recoverable on the next trip.
    """
    if not had_original:
        cmd_original = [
            sys.executable, str(HERE / "aspirations.py"),
            "--source", source, "update-goal",
            goal_id, "original_interval_hours", str(original_interval),
        ]
        r1 = subprocess.run(cmd_original, capture_output=True, text=True, encoding="utf-8")
        if r1.returncode != 0:
            sys.stderr.write(
                f"cargo-cult-detector: original_interval_hours write failed: {r1.stderr}"
            )
            return False
    cmd_interval = [
        sys.executable, str(HERE / "aspirations.py"),
        "--source", source, "update-goal",
        goal_id, "interval_hours", str(new_interval),
    ]
    r2 = subprocess.run(cmd_interval, capture_output=True, text=True, encoding="utf-8")
    if r2.returncode != 0:
        sys.stderr.write(f"cargo-cult-detector: interval_hours update failed: {r2.stderr}")
        return False
    return True


def reset_consecutive_deep(goal_id: str, source: str) -> bool:
    """Reset consecutive_deep to 0 after a contract fires.

    Origin: LifingPolls plan item 4 (2026-05-08). Symmetric to
    reset_consecutive_routine — same write semantics, different field.
    """
    cmd = [
        sys.executable, str(HERE / "aspirations.py"),
        "--source", source, "update-goal",
        goal_id, "consecutive_deep", "0",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        sys.stderr.write(
            f"cargo-cult-detector: failed to reset consecutive_deep: {result.stderr}"
        )
        return False
    return True


def reset_consecutive_routine(goal_id: str, source: str) -> bool:
    """Reset consecutive_routine to 0 so the detector won't re-fire next cycle.

    Invokes aspirations.py update-goal directly via sys.executable — bypasses
    `bash` to avoid Windows shell-resolution picking the wrong bash binary
    (observed: subprocess.run(['bash', ...]) launched a non-Git-Bash shell
    that rejected `set -o pipefail` in the wrapper script).
    """
    cmd = [
        sys.executable, str(HERE / "aspirations.py"),
        "--source", source, "update-goal",
        goal_id, "consecutive_routine", "0",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        sys.stderr.write(
            f"cargo-cult-detector: failed to reset consecutive_routine: {result.stderr}"
        )
        return False
    return True


def _iter_recurring_goals(source: str, agent_override: str | None = None):
    """Yield (asp, goal) tuples for every recurring goal in the given source.

    Matches find_goal() iteration but returns ALL recurring entries instead of
    stopping at the first match. Used by --audit-all for batch calibration.
    `agent_override` lets the caller scan a specific agent's queue when
    source="agent" (g-115-569 — cross-agent audit-all).
    """
    src = source_path(source, agent_override=agent_override)
    if not src.exists():
        return
    with src.open("r", encoding="utf-8") as f:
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
                if g.get("status") in ("completed", "skipped", "expired"):
                    # Completed recurring goals DO exist in the live store
                    # (they reset to pending via aspirations-recover-recurring),
                    # but the audit only cares about active-class goals. Skip
                    # terminal to avoid double-counting stale history.
                    continue
                yield asp, g


def _score_recurring(goal: dict) -> dict:
    """Compute a cargo-cult-lite score for a recurring goal.

    Signal-per-fire ratio is approximated by:
      signal_ratio ≈ 1 - min(consecutive_routine, achievedCount) / achievedCount
    i.e. "fraction of recent fires that produced deep outcomes."

    Score formula (higher = more suspect):
      score = consecutive_routine_weight * (consecutive_routine / threshold)
            + routine_ratio_weight      * (1 - signal_ratio)
            + streak_weight             * (current_streak of routines)

    Where the current_streak approximation falls back to consecutive_routine
    when a dedicated streak counter is absent on the goal.
    """
    ach = int(goal.get("achievedCount") or 0)
    cons = int(goal.get("consecutive_routine") or 0)
    interval_h = float(goal.get("interval_hours") or 0.0)
    if ach <= 0:
        signal_ratio = 1.0     # no data → assume productive (avoid false bumps)
    else:
        signal_ratio = max(0.0, 1.0 - min(cons, ach) / ach)

    # : lifetime substantive-hit rate — the SECOND, independent signal
    # the consecutive_routine streak misses. substantive_runs is the tracked
    # denominator (counted from field-introduction by recurring-close.sh, NOT
    # achievedCount, so legacy run history never poisons the rate); substantive_hits
    # is the genuine-deep numerator. No tracked data → rate 1.0 (assume productive,
    # mirroring signal_ratio's no-data default; cmd_audit_all's chronic gate also
    # requires substantive_runs >= chronic_min_runs, so a 0-run goal never flags).
    sub_hits = int(goal.get("substantive_hits") or 0)
    sub_runs = int(goal.get("substantive_runs") or 0)
    if sub_runs <= 0:
        lifetime_hit_rate = 1.0
    else:
        lifetime_hit_rate = max(0.0, min(1.0, sub_hits / sub_runs))

    # Weights chosen so consecutive_routine dominates when it's near threshold,
    # but low signal_ratio amplifies the suspicion. Interval enters via rank
    # tie-breaking only (shorter interval = bumped higher, all else equal).
    # The chronic-low boost (a function of lifetime_hit_rate) is applied by the
    # caller (cmd_audit_all) where the chronic thresholds are read — keeping this
    # scorer config-free and the chronic policy single-sourced.
    score = cons * 2.0 + (1.0 - signal_ratio) * 1.5
    return {
        "goal_id": goal.get("id"),
        "title": goal.get("title", "")[:80],
        "interval_hours": interval_h,
        "achievedCount": ach,
        "consecutive_routine": cons,
        "signal_ratio": round(signal_ratio, 3),
        "substantive_hits": sub_hits,
        "substantive_runs": sub_runs,
        "lifetime_hit_rate": round(lifetime_hit_rate, 3),
        "last_substantive_at": goal.get("last_substantive_at"),
        "score": round(score, 2),
    }


def _goal_is_not_overdue(goal: dict, now: datetime | None = None) -> bool | None:
    """True when the goal fired WITHIN its declared interval (not overdue).

    g-115-4156 (sub-fix 1, filed from g-335-604): the batch's interval ARROW
    prescribes "fire less often" for goals that are meeting their cadence —
    the remedy does not follow from the evidence the detector gathered. The
    discriminator is elapsed-since-last-fire vs interval_hours: a goal at
    0.4x-0.6x of its interval is not late, so extending it would only make a
    goal meeting its cadence run less often (and advance the guard-1015 3x
    ratchet) while the low signal — the actual finding — stays untouched.

    Fail-open by design (guard-5202 clause (e): a live predicate must not be
    widened on thin evidence): returns None when the answer cannot be
    computed — lastAchievedAt absent, interval_hours absent/invalid, or the
    timestamp unparseable. Callers treat None as "undetermined" and fall back
    to the pre-g-115-4156 behaviour. A goal with NO fire history (lastAchievedAt
    absent) is NOT judged overdue either: nothing has been measured.

    `now` is injectable for tests; production passes None (wall clock).
    """
    interval_h = goal.get("interval_hours")
    try:
        interval_h = float(interval_h)
    except (TypeError, ValueError):
        return None
    if interval_h <= 0:
        return None
    last = goal.get("lastAchievedAt")
    if not last:
        return None
    try:
        last_dt = datetime.fromisoformat(str(last))
    except (ValueError, TypeError):
        return None
    # lastAchievedAt is stamped naive UTC by the sanctioned writer
    # (recurring-close -> aspirations-complete-by, guard-2968); compare against
    # a naive now. A tz-aware value (hand-edited or imported record) is not
    # comparable without a policy decision — treat it as undetermined.
    if last_dt.tzinfo is not None:
        return None
    if now is None:
        now = datetime.now()
    elapsed_h = (now - last_dt).total_seconds() / 3600.0
    return elapsed_h < interval_h


def _propose_new_interval(goal: dict, cfg: dict) -> float | None:
    """Suggest a new interval_hours for a suspect recurring goal.

    Reads cargo_cult.multiplier and cargo_cult.cap_ratio from cfg so the
    batch-audit recommendation matches what the per-goal auto-extend path
    would have written. Single source of truth — DO NOT hardcode numbers
    here. Returns None if we lack the data to propose.
    """
    # : review-ritual recurring goals (fresh-eyes / felt-sense / l1-skew /
    # curriculum cadences, strategic-scan) fire at a DELIBERATE cadence — a routine
    # "nothing to report" close IS their value, not a signal to stretch the interval.
    # An explicit calibration_exempt flag opts a goal out of auto-extension entirely,
    # so a review ritual is never batch-extended into irrelevance.
    #
    # PLACEMENT (, per bravo's guard-1714 analysis in the goal's
    # progress_note): the not-overdue return BELOW must stay AFTER this
    # calibration_exempt early-return and the interval-validity check.
    # calibration_exempt is a deliberate DECISION clause, not a mere property —
    # an earlier guard that voided it would silently re-expose the review
    # rituals  opted out. The overdue check sits between (2) and (3)
    # on purpose: it voids only the proposal computation, which is the intent.
    if goal.get("calibration_exempt"):
        return None
    interval_h = goal.get("interval_hours")
    if interval_h is None or interval_h <= 0:
        return None
    #  (sub-fix 1): the ARROW is the remedy, and a remedy for a goal
    # that is not overdue is the defect — 5 of 8 rows in 's batch
    # sat at 0.41x-0.66x of their interval yet each carried a `36h -> 54h`
    # prescription. Returning None here drops the arrow. The batch keeps the
    # ROW (cmd_audit_all re-asks the same helper and renders
    # "not overdue (narrower)" in place of the arrow) so the low-signal
    # finding is still reviewable; remedies (b) change skill/args and (c)
    # retire remain on the table. The per-goal auto-extend path (main())
    # does not consult this helper and is unchanged. Fail-open: None from the
    # helper (no fire history, unparseable) keeps today's behaviour.
    if _goal_is_not_overdue(goal) is True:
        return None
    multiplier = float(cfg.get("multiplier", 1.5))
    cap_ratio = float(cfg.get("cap_ratio", 3.0))
    # original_interval_hours is now persisted at the aspirations.py update-goal
    # chokepoint on EVERY interval_hours write — per-goal, BATCH-CALIBRATE, and
    # MANUAL apply paths alike ( anchor-write fix). So the `or interval_h`
    # fallback below is now only a legacy-goal safety net (goals last extended before
    # the chokepoint fix), NOT the unbounded-ratchet hole it used to be: fresh
    # extensions always read a real anchor, so cap = cap_ratio x TRUE original and
    # can no longer ratchet upward on each batch apply.
    original = float(goal.get("original_interval_hours") or interval_h)
    proposed = min(float(interval_h) * multiplier, original * cap_ratio)
    if proposed <= interval_h:
        return None
    # : once a goal approaches its cap (original x cap_ratio), the
    # min() above TRUNCATES the multiplier step to a residue rather than
    # suppressing it, so the goal keeps emitting a proposal that cannot change
    # behaviour. Measured 2026-08-26 across all 134 recurring goals that would
    # emit today:  1093 -> 1093.5h (+0.046%) and 
    # 1230 -> 1230.186h (+0.015%). Both consume a batch-review slot and ask an
    # agent for a judgement whose two outcomes are indistinguishable.
    #
    # THE THRESHOLD VALUE IS NOT LOAD-BEARING AND MUST NOT BE TUNED AS IF IT
    # WERE. The delta distribution is bimodal with an EMPTY BAND: those two
    # rows sit at 0.015% and 0.046%, and the next-smallest legitimate step is
    # 28.57% (partial cap-binds cluster at 28.57/33.33%, clean steps at 50%).
    # Every threshold from 0.5% through 10% suppresses exactly the same 2 of
    # 134. 1% is chosen as the CONSERVATIVE end of that band -- suppression is
    # the destructive direction (a dropped row is never reviewed), so a future
    # partial cap-bind landing at 3-5% should survive rather than vanish.
    # Re-measure the band before changing this; do not reason from the number.
    min_ratio = float(cfg.get("min_materiality_ratio", 0.01))
    if (proposed - float(interval_h)) / float(interval_h) < min_ratio:
        return None
    return proposed


def _recent_audit_all_batch(hours: float) -> tuple[str, str, str, str] | None:
    """The batch goal that stops --audit-all filing another, or None.

    Returns (goal_id, why, source, asp_id), where source is "world" or "agent",
    asp_id is the aspiration holding the batch (for an agent-queue batch), and
    why is one of:
      "open (<status>)"   — the batch is OPEN (pending/candidate/in-progress).
      "created <stamp>"   — CLOSED but created within the window.
      "closed <stamp>"    — CLOSED but completed within the window.
    An OPEN batch is the one cmd_audit_all REFRESHES in place (g-353-69); the
    created/closed clauses suppress a fresh filing (a new batch must not propose
    against what the last one decided at its close).

    The one dedup for the batch (g-115-12694). Scan world + agent queues for a
    goal titled BATCH_AUDIT_TITLE that is OPEN at any age, or was CREATED
    within the last `hours` whatever its status (g-248-74: bravo session 58
    saw three batches in 4 iterations), or was CLOSED within them.

    The open clause: the check used to test creation age alone, so a batch left
    open past the window stopped suppressing and the next routine streak filed a
    second one on top (four in 25 days, 2026-09-21..10-16; g-115-11202 sat open
    a month while others merged into it). The closed clause: a new batch must
    not propose against what the last one decided at its close (g-115-11202
    closed 2026-10-28T09:28 having set g-115-8602 3 -> 12 h; g-115-13488 was
    filed 2 h 15 min later). completed_at is backfill time on a minority of
    goals (guard-2613), which can only lengthen a suppression.
    """
    if hours <= 0:
        return None
    now = datetime.now()
    cutoff = now - timedelta(hours=hours)
    latest = now + timedelta(hours=CLOCK_SKEW_TOLERANCE_HOURS)

    def _within(stamp) -> bool:
        try:
            return cutoff <= datetime.fromisoformat(str(stamp)) <= latest
        except (ValueError, TypeError):
            return False

    # : scan world + EVERY agent queue (not just the current agent). The
    # batch goal files to world () by default, so the world scan already dedups
    # cross-agent for the common path; enumerating all agent queues via discover_agents()
    # closes the rare fallback where  is absent and the batch lands in one agent's
    # queue — mirrors cmd_audit_all's scan_passes so dedup coverage == emission coverage.
    scan_targets: list[tuple[str, str | None]] = [("world", None)]
    for ag in discover_agents():
        scan_targets.append(("agent", ag))
    for source, agent_override in scan_targets:
        try:
            p = source_path(source, agent_override=agent_override)
        except SourceUnavailable:
            # MIND_AGENT not bound (cmd-line/tests) — agent queue unreachable.
            continue
        if not p.exists():
            continue
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    asp = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for g in asp.get("goals", []):
                    if g.get("title") != BATCH_AUDIT_TITLE:
                        continue
                    status = g.get("status")
                    # : carry the owning queue (source) and aspiration
                    # (asp_id) so cmd_audit_all can REFRESH an open batch in its
                    # own queue. The open clause returns the batch location; the
                    # created/closed clauses are suppress-only, so their source
                    # is informational (cmd_audit_all does not refresh them).
                    if status not in BATCH_CLOSED_STATUSES:
                        return (g.get("id"), f"open ({status})",
                                source, asp.get("id"))
                    if _within(g.get("created_at")):
                        return (g.get("id"), f"created {g.get('created_at')}",
                                source, asp.get("id"))
                    if _within(g.get("completed_at")):
                        return (g.get("id"), f"closed {g.get('completed_at')}",
                                source, asp.get("id"))
        except OSError:
            # Read failure on one source should not crash the detector;
            # let the other source decide. Fail-open: treat as no-match.
            continue
    return None


def cmd_audit_all(args, cfg) -> int:
    """Sweep every recurring goal across both sources and emit ONE batch Idea.

    ADVISORY ONLY — this function builds a description table; it does NOT
    write interval_hours. Interval writes happen through the per-goal path
    (main()'s auto-extend branch) so there is exactly one write site.
    Do not add update_interval_hours calls here without reconciling with
    the per-goal path's cap accounting.

    Dedup: _recent_audit_all_batch(audit_all_batch_dedup_hours) is the only
    check (g-115-12694). It suppresses while a batch is open at any age, or
    was created (g-248-74) or closed within the window. recurring-close.sh
    calls this mode with no check of its own and resets the goal's streak on
    exit 0, so a suppressed run and a filed batch end the same way there.
    """
    # cfg is the cargo_cult sub-dict (see _load_detector_config), not the
    # parent aspirations.yaml — read keys directly without re-indexing.
    self_dedup_hours = float(cfg.get("audit_all_batch_dedup_hours", 0))
    #  chronic-low thresholds (single-sourced here so _score_recurring
    # stays config-free).
    chronic_threshold = float(cfg.get("chronic_hit_rate_threshold", 0.15))
    chronic_min_runs = int(cfg.get("chronic_min_runs", 8))
    chronic_weight = float(cfg.get("chronic_score_weight", 2.0))
    #  (bravo 2026-08-30 append): min-samples floor for the EVIDENCE
    # term of _score_recurring, read once here (chronic-threshold pattern) so
    # the scorer stays config-free. Single-sourced from the module's own
    # contract knob — contract_suppress_min_samples already gates
    # _recent_actual_cadence; reusing it is what the append requires (do not
    # invent a second threshold).
    score_min_samples = int(
        _load_contract_config()["contract_suppress_min_samples"])
    hit = _recent_audit_all_batch(self_dedup_hours) if self_dedup_hours > 0 else None
    # A dry run files nothing, so the dedup does not stop it. An open batch
    # suppresses at any age, and an agent executing that batch re-runs the dry
    # run for current rows (the bravo  note), so returning here would
    # blind it for the batch's whole life. The dry-run branch reports the hit.
    #
    # : an OPEN batch no longer keeps its stale table forever. When the
    # dedup finds a batch that is OPEN (why starts with "open ("), this path
    # REFRESHES it in place (append the current ranking as a new description
    # block) instead of filing a duplicate. A batch that was merely CREATED or
    # CLOSED inside the window (why "created "/"closed ") still suppresses — a
    # new batch must not propose against what the last one decided at its close.
    # The refresh happens after the ranking is built (see the refresh call below),
    # so the candidates/top computation runs once for both the fresh-file and the
    # refresh paths; only the "file a new batch" emission is gated on a closed hit.
    refresh_batch: tuple[str, str, str] | None = None
    if hit:
        batch_id, why, batch_source, batch_asp = hit
        if why.startswith("open (") and not args.dry_run:
            # Open batch: refresh in place after the ranking is built.
            refresh_batch = (batch_id, batch_source, batch_asp)
        elif not args.dry_run:
            print(
                f"[cargo-cult audit-all] self-dedup HIT — batch {batch_id} is {why} "
                f"(window {self_dedup_hours:g}h); skipping emission"
            )
            # gate_id MUST match core/config/gates.yaml id.
            _gate_log(
                "cargo-cult-detector",
                "block",
                trigger_matched="audit_all_self_dedup",
                extra={
                    "would_block": True,
                    "decision_path": "audit-all-self-dedup",
                    "self_dedup_hours": self_dedup_hours,
                    "batch_goal_id": batch_id,
                    "suppressed_because": why,
                },
            )
            return 0

    now = datetime.now()
    candidates = []
    # World pass: single queue, no owning-agent (the world queue is shared).
    # Agent pass: iterate every agent dir ( — pre-fix the audit only
    # saw MIND_AGENT's queue, so a calibrator running on one agent missed
    # the routine-goal data in the other agents' queues).
    scan_passes: list[tuple[str, str | None]] = [("world", None)]
    for ag in discover_agents():
        scan_passes.append(("agent", ag))

    for source, agent_override in scan_passes:
        try:
            items = list(_iter_recurring_goals(source, agent_override=agent_override))
        except SourceUnavailable:
            # agent source requires either MIND_AGENT or an explicit override;
            # skip silently if missing. Narrow catch — any OTHER exception
            # (sys.exit from downstream, I/O errors, etc.) MUST propagate so
            # fail-open doesn't hide bugs.
            items = []
        for asp, goal in items:
            # Respect the artifact-producing suppression from the per-goal path,
            # matched on the title only and applied after the chronic gate
            # below ().
            is_artifact, artifact_kw = is_artifact_producing(goal, title_only=True)
            scored = _score_recurring(goal)
            #  (bravo 2026-08-30 append): min-samples floor on the
            # EVIDENCE term, applied here the same way the chronic policy is
            # applied here — _score_recurring stays config-free (the chronic
            # thresholds are read by this caller, not the scorer). The knob is
            # the module's OWN existing discipline, single-sourced:
            # contract_suppress_min_samples already gates _recent_actual_cadence;
            # reusing it (not inventing a second threshold) is what bravo's
            # append requires. Below the floor the (1 - signal_ratio) term is
            # WITHHELD (the conservative direction): a row with ONE routine
            # close no longer scores identically to a row with twenty.
            # Measured : n=1 ranked FIRST (score 3.5) ahead of an n=6
            # row (2.25) — the slate presented its least-observed row as the
            # strongest candidate. After the floor the n=1 row scores on its
            # cons_routine term alone and achievedCount is in the table so the
            # reader sees the denominator. (Both  rows were overdue, so
            # sub-fix 1's not-overdue gate does NOT cover this defect — they are
            # independent, per the append.)
            if scored["achievedCount"] < score_min_samples:
                scored["score"] = round(scored["consecutive_routine"] * 2.0, 2)
            # : chronic-low lifetime-rate flag + rank boost. A goal with
            # enough TRACKED closes but a low lifetime substantive rate is suspect
            # even when its consecutive_routine streak is short — the streak-based
            # score alone ranks it near zero and the >=1 filter below would drop
            # it. Flag it and boost its score so it surfaces in the batch.
            chronic = (scored["substantive_runs"] >= chronic_min_runs
                       and scored["lifetime_hit_rate"] < chronic_threshold)
            scored["chronic"] = chronic
            # : a producer stays out of the batch unless it is
            # chronic-low; then it is listed, tagged, because its routine
            # closes may be normal output rather than nothing found.
            if is_artifact:
                if not chronic:
                    continue
                scored["artifact_kw"] = artifact_kw
            if chronic:
                scored["score"] = round(
                    scored["score"] + chronic_weight * (1.0 - scored["lifetime_hit_rate"]),
                    2,
                )
            proposed = _propose_new_interval(goal, cfg)
            if proposed is None:
                #  (sub-fix 1): _propose_new_interval now also returns
                # None for a goal that is NOT overdue (the arrow is the remedy,
                # and a goal meeting its cadence has no remedy to be handed).
                # The pre-fix loop dropped EVERY proposed=None row, so the goal's
                # one-function sketch alone would have DELETED 's five
                # low-signal rows — the finding itself. Re-ask the same helper
                # (single source of truth) and keep such rows with the arrow
                # suppressed; remedies (b) change skill/args and (c) retire
                # remain on the table. A None for any OTHER reason
                # (calibration_exempt, invalid interval, cap residue below the
                #  materiality floor) still drops the row, as before.
                #
                # The exempt guard is LOAD-BEARING (guard-1714 / ):
                # _goal_is_not_overdue does NOT consult calibration_exempt, so an
                # exempt goal that also happens to be not-overdue would answer
                # True here and be KEPT — re-exposing the review rituals
                #  deliberately opted out of the batch (pre-fix they
                # early-returned None and were dropped). Exempt means out of the
                # batch entirely, overdue or not, so the keep-row branch must
                # exclude them explicitly.
                if (not goal.get("calibration_exempt")
                        and _goal_is_not_overdue(goal) is True):
                    scored["not_overdue"] = True
                else:
                    continue
            else:
                # _propose_new_interval returns non-None only when the helper
                # answered False or None (overdue / undetermined), so a row with
                # an arrow is never a not-overdue row.
                scored["proposed_interval_hours"] = proposed
                scored["not_overdue"] = False
            scored["source"] = source
            scored["asp_id"] = asp.get("id")
            # owning_agent is None for world rows (shared queue) and the
            # agent name for agent-side rows. Calibrators read this to
            # route via --source agent + MIND_AGENT=<owning_agent>.
            scored["owning_agent"] = agent_override
            candidates.append(scored)

    # Rank by score desc, take top slice. Empty → no-op.
    candidates.sort(key=lambda c: c["score"], reverse=True)
    # : include chronic-low goals even when consecutive_routine == 0 —
    # the lifetime-rate signal is the whole point of the extension (a goal that
    # never strings 3 routines together but is chronically low-signal would
    # otherwise never be surfaced by the streak-only filter).
    top = [c for c in candidates
           if c["consecutive_routine"] >= 1 or c.get("chronic")][:15]
    if not top:
        print("[cargo-cult audit-all] no suspect recurring goals with consecutive_routine >= 1")
        _gate_log(
            "cargo-cult-detector",
            "noop",
            extra={
                "would_block": False,
                "decision_path": "audit-all-no-candidates",
                "candidates_total": len(candidates),
            },
        )
        return 0

    # Build the batch table as a markdown-rendered description.
    lines = [
        "Auto-filed by cargo-cult-detector --audit-all. Batch review of "
        "recurring-goal intervals across world + agent queues.\n",
        "",
        "| Goal | Scope | Interval → Proposed | achievedCount | cons_routine | signal_ratio | lifetime_rate | Score |",
        "|------|-------|---------------------|---------------|--------------|--------------|---------------|-------|",
    ]
    for c in top:
        # Tag agent-side rows with owning agent so calibrators know which
        # agent's queue holds the data (). World rows stay
        # unchanged: shared queue, no owning agent.
        # Scope column ( / guard-762): make the apply policy explicit
        # so the claiming agent does not have to infer ownership from the label.
        # world queue -> "shared" (any claimer may direct-apply); agent queue ->
        # "owned:<agent>" (the owner direct-applies; another claimer must
        # surface-to-owner via the board, never unilaterally rewrite a partner's
        # recurring cadence).
        if c.get("owning_agent"):
            src_label = f"agent: {c['owning_agent']}"
            scope_label = f"owned:{c['owning_agent']}"
        else:
            src_label = c["source"]
            scope_label = "shared"
        # : surface the lifetime rate; tag chronic rows so the reviewer
        # sees WHY a low-cons_routine goal was pulled into the batch.
        lifetime_cell = f"{c['lifetime_hit_rate']}"
        if c.get("chronic"):
            lifetime_cell += f" [chronic {c['substantive_hits']}/{c['substantive_runs']}]"
        if c.get("artifact_kw"):
            lifetime_cell += f" [artifact: {c['artifact_kw']}]"
        #  (sub-fix 1): a not-overdue row has NO proposed_interval_hours
        # key (the arrow was suppressed) — render the marker instead of an arrow.
        # The row is KEPT: the low-signal finding is the detector's job; only the
        # remedy (a) that cannot apply to a goal meeting its cadence is dropped.
        if c.get("not_overdue"):
            interval_cell = f"{c['interval_hours']:g}h — (not overdue, no arrow)"
        else:
            interval_cell = (f"{c['interval_hours']:g}h → "
                             f"{c['proposed_interval_hours']:g}h")
        # The dry-run listing prints this same cell (: it read
        # proposed_interval_hours directly and raised KeyError on this row).
        c["interval_cell"] = interval_cell
        lines.append(
            f"| {c['goal_id']} ({src_label}) — {c['title']} "
            f"| {scope_label} "
            f"| {interval_cell} "
            f"| {c['achievedCount']} "
            f"| {c['consecutive_routine']} "
            f"| {c['signal_ratio']} "
            f"| {lifetime_cell} "
            f"| {c['score']} |"
        )
    lines += [
        "",
        "Scope legend (g-115-1448 / guard-762): **shared** rows (world queue) "
        "and **owned:<you>** rows are DIRECT-APPLY. An **owned:<other-agent>** "
        "row is that agent's recurring cadence (part of their operating rhythm, "
        "not a shared-resource parameter) -- SURFACE it to the owner via the "
        "coordination/findings board; do NOT unilaterally rewrite another "
        "agent's recurring interval.",
        "",
        "For each row: consider (a) extending interval to proposed, (b) "
        "changing skill/args if the goal is finding nothing actionable, or "
        "(c) retiring if it produces no learning signal.",
        "",
        "A **— (not overdue, no arrow)** marker (g-115-4156) means the row's "
        "last close landed INSIDE its declared interval: the goal is meeting "
        "its cadence, so remedy (a) cannot apply and no interval proposal is "
        "emitted. The row itself is still the low-signal finding — apply (b) "
        "change skill/args or (c) retire as warranted.",
        "",
        "A **[chronic hits/runs]** tag (g-317-02) marks a goal flagged on its "
        "LIFETIME substantive rate (genuine-deep closes / tracked closes), not a "
        "consecutive-routine streak. Chronic rows are the strongest retirement/"
        "recalibration candidates: little real signal over many runs, yet they "
        "never tripped the consecutive-routine trigger.",
        "",
        "An **[artifact: keyword]** tag (g-115-13513) marks a goal whose title "
        "classes it as artifact-producing. It is listed only because it is "
        "chronic-low. A routine close on it may be normal output, so weigh (b) "
        "and (c) before (a).",
        "",
        "This batch replaces the per-goal Idea filing to collapse "
        "symptom-chasing into one calibration pass. See "
        "world/conventions/goal-schemas.md (recurring) and "
        "core/config/aspirations.yaml § cargo_cult.",
    ]
    description = "\n".join(lines)

    # : REFRESH an OPEN batch in place. The dedup found a batch that is
    # still open, so instead of filing a duplicate (the old suppress-only path
    # left the batch's table stale for its whole life) append the CURRENT ranking
    # as a new description block. goal-field-append.py owns the read-modify-write
    # (marker idempotency, description rotation that never evicts block 0), so a
    # re-run with an unchanged ranking is a no-op and the block-0 procedure text
    # of the original filing survives. The refresh is content-addressed: the
    # marker is a digest of the ranking, so an identical ranking never appends a
    # second copy, while a changed ranking appends exactly one new block.
    if refresh_batch:
        batch_id, batch_source, batch_asp = refresh_batch
        # A marker that changes only when the ranking changes (not the clock):
        # digest of the candidate rows that make up the table.
        ranking_digest = hashlib.sha256(
            "\n".join(
                f"{c['goal_id']}|{c['interval_cell']}|{c['score']}|"
                f"{c['achievedCount']}|{c['consecutive_routine']}|{c['signal_ratio']}"
                for c in top
            ).encode("utf-8")
        ).hexdigest()[:16]
        marker = f"audit-all-refresh-{ranking_digest}"
        refresh_block = (
            f"[refreshed {now.replace(microsecond=0).isoformat()}] "
            f"Current ranking of {len(top)} candidate recurring goals "
            f"(replaces the table above for calibration):\n\n{description}"
        )
        written = _append_to_rebase_batch(
            batch_id, batch_source, marker, refresh_block)
        if written is None:
            _gate_log(
                "cargo-cult-detector",
                "noop",
                extra={
                    "would_block": False,
                    "decision_path": "audit-all-refresh-failed",
                    "batch_goal_id": batch_id,
                    "candidates_count": len(top),
                },
            )
            return 1
        if not written:
            # Marker already present: this exact ranking is already on the batch.
            print(
                f"[cargo-cult audit-all] batch {batch_id} is open ({batch_source}); "
                f"current ranking already listed — no refresh needed"
            )
            _gate_log(
                "cargo-cult-detector",
                "noop",
                extra={
                    "would_block": False,
                    "decision_path": "audit-all-refresh-noop",
                    "batch_goal_id": batch_id,
                    "candidates_count": len(top),
                },
            )
            return 0
        print(
            f"[cargo-cult audit-all] refreshed open batch {batch_id} "
            f"({batch_source}) in place with current ranking of {len(top)} "
            f"candidates"
        )
        _gate_log(
            "cargo-cult-detector",
            "pass",
            extra={
                "would_block": False,
                "decision_path": "audit-all-batch-refreshed",
                "batch_goal_id": batch_id,
                "batch_asp_id": batch_asp,
                "candidates_count": len(top),
            },
        )
        return 0

    dedup_title = BATCH_AUDIT_TITLE
    idea = {
        "title": dedup_title,
        "status": "pending",
        "priority": DEFAULT_PRIORITY,
        "skill": None,
        "participants": ["agent"],
        "category": DEFAULT_CATEGORY,
        "description": description,
        "verification": {
            "outcomes": [
                f"All {len(top)} candidate recurring goals reviewed; "
                f"interval/skill/retirement decisions applied per row"
            ],
            "checks": [],
        },
        "blocked_by": [],
        "origin_signal": "idea:cargo-cult-audit-all",
        "tags": ["cargo-cult", "batch-audit", "auto-filed"],
        "created_at": now.replace(microsecond=0).isoformat(),
    }

    # File on the deployment's resolved framework-maintenance home. When nothing
    # resolves, fall back to the highest-cons_routine goal's parent — at least
    # the batch lands somewhere readable.
    #
    # THE MISS PATH IS SPLIT ON PURPOSE (guard-4781). The scan this replaced
    # asked one question — "is this id anywhere in the WORLD store?" — and fed
    # two different answers into one branch. That conflated a wrong-queue hit
    # with a genuine absence. MEASURED here 2026-09-07:  is in the world
    # ARCHIVE and live in the AGENT queue, so the world-only test MISSED a live
    # record and silently fell through to top[0]; and per _escalation_target's
    # _DEAD_STATUSES note the upstream world carries a RETIRED  in its
    # live store, where the same test would TARGET a dead record. Either way
    # `target_source` stayed pinned to "world". resolve() answers the id question
    # across both queues WITH a liveness filter, and reports HOW it answered;
    # only `fallback:none-exist` means nothing resolved, which is the one case
    # the top[0] fallback was written for ().
    target_asp, target_source = ESCALATION_ASP, ESCALATION_SOURCE
    if _ASP_VIA == "fallback:none-exist":
        target_asp = top[0]["asp_id"]
        target_source = top[0]["source"]

    if args.dry_run:
        if hit:
            print(f"[cargo-cult audit-all] DRY-RUN — would NOT file: batch {hit[0]} "
                  f"is {hit[1]} (window {self_dedup_hours:g}h); current ranking:")
        else:
            print("[cargo-cult audit-all] DRY-RUN — would file:")
            print(f"  target: {target_asp} ({target_source})")
            print(f"  title:  {dedup_title}")
        print(f"  candidates ranked: {len(top)}")
        for c in top[:5]:
            print(f"    - {c['goal_id']}: {c['interval_cell']} (score {c['score']})")
        _gate_log(
            "cargo-cult-detector",
            "noop",
            extra={
                "would_block": False,
                "decision_path": "audit-all-dry-run",
                "candidates_count": len(top),
                "dry_run": True,
            },
        )
        return 0

    new_id = file_idea(target_asp, target_source, idea)
    if not new_id:
        _gate_log(
            "cargo-cult-detector",
            "noop",
            extra={
                "would_block": False,
                "decision_path": "audit-all-file-failed",
                "candidates_count": len(top),
            },
        )
        return 1

    print(f"[cargo-cult audit-all] filed {new_id} on {target_asp} "
          f"({target_source}) with {len(top)} candidates")
    _gate_log(
        "cargo-cult-detector",
        "pass",
        extra={
            "would_block": False,
            "decision_path": "audit-all-batch-filed",
            "filed_idea_id": new_id,
            "asp_id": target_asp,
            "candidates_count": len(top),
        },
    )
    return 0


def cmd_contract_per_goal(args, cfg: dict, contract_cfg: dict) -> int:
    """Auto-contract a recurring goal whose consecutive_deep ≥ threshold.

    Mirror of the auto-extend per-goal path:
      1. Read consecutive_deep on the goal.
      2. If interval_hours / divisor ≥ floor_ratio × original: contract +
         reset counter.
      3. Else: file an Idea proposing a deeper config-level rebase
         (parallel to the auto-extend cap-hit branch).

    Origin: LifingPolls plan item 4 (2026-05-08).
    """
    try:
        src = source_path(args.source)
    except SourceUnavailable as e:
        print(str(e), file=sys.stderr)
        return 1
    if not src.exists():
        sys.stderr.write(f"cargo-cult-detector: source file not found: {src}\n")
        return 1

    found = find_goal(src, args.goal_id)
    if found is None:
        sys.stderr.write(f"cargo-cult-detector: goal {args.goal_id} not found in {src}\n")
        return 1
    asp, goal = found
    if not goal.get("recurring"):
        sys.stderr.write(f"cargo-cult-detector: {args.goal_id} is not recurring\n")
        return 1

    # calibration_exempt applies to BOTH adaptive-cadence directions ().
    # This function's own docstring calls itself a "Mirror of the auto-extend
    # per-goal path", and it was not one: _propose_new_interval returns None on
    # this flag, so an exempt goal could not be auto-EXTENDED but could still be
    # auto-CONTRACTED, one divisor step at a time, down to floor_ratio x original.
    # The flag's stated rationale (, at its extend-path site) is that a
    # review-ritual goal "fires at a DELIBERATE cadence" — which argues against
    # moving that cadence in EITHER direction, and the name says `calibration`,
    # not `extension`. A half-wired opt-out is worse than none: it reads as a
    # full exemption at the call site while one direction still moves.
    #
    # Measured on  (role-owned fleet-manager check-in, intended_agent
    # bravo): original 12.0h already contracted to 8.0h, and a dry-run of this
    # path proposed 8.0h -> 5.33h next. The tightening inflates the lateness
    # RATIO for the same absolute gap (48.57h read 6.07x at 8h vs 4.05x at 12h),
    # manufacturing streak-break noise without changing real fire frequency —
    # rb-434: shortening the interval to fit is cargo-cult, not efficiency.
    #
    # Note the sibling suppression gate below cannot cover this class: it reads
    # the RUNNING agent's own session/streak-breaks.jsonl, so for a goal whose
    # closes are spread across agents the lateness evidence is partitioned
    # per-box and no box reaches contract_suppress_min_samples. Measured: 0
    # entries for  in alpha's file (81 lines, 24139 B — populated, just
    # not with this goal), which that gate reads as "fires on time".
    if goal.get("calibration_exempt"):
        print(f"[cargo-cult-contract] EXEMPT: {args.goal_id} is "
              f"calibration_exempt — deliberate cadence, not auto-contracted "
              f"(symmetric with the auto-extend path)")
        return 0

    interval_hours = goal.get("interval_hours")
    consecutive_deep = int(goal.get("consecutive_deep", 0))
    asp_id = asp.get("id")
    title = goal.get("title", args.goal_id)

    if interval_hours is None or interval_hours <= 0:
        sys.stderr.write(f"cargo-cult-detector: {args.goal_id} has no valid "
                         f"interval_hours; cannot contract\n")
        return 1

    # PIN CHECK (): decline BEFORE any side effect (no streak reset,
    # no Idea) when the interval is human-pinned. Symmetric with the auto-extend
    # pin check in main().
    if _pin_declines_tuning(goal, args.goal_id, interval_hours,
                            "[cargo-cult-contract]"):
        return 0

    divisor = float(contract_cfg["deep_streak_contract_divisor"])
    floor_ratio = float(contract_cfg["contract_floor_ratio"])
    orig_stored = goal.get("original_interval_hours")
    original = (float(orig_stored) if orig_stored is not None
                else float(interval_hours))
    proposed = round(float(interval_hours) / divisor, 2)
    floor = original * floor_ratio
    above_floor = proposed >= floor

    # PER-GOAL FLOOR (): `interval_min_hours` is a hard lower bound set
    # by whoever knows what the cadence is coupled to (an engine window, a
    # trailing-span budget). A contraction that would cross it declines cleanly,
    # before any side effect, like the pin above. Absent/empty = no floor.
    min_hours = goal.get("interval_min_hours")
    if min_hours not in (None, "") and proposed < float(min_hours):
        print(f"[cargo-cult-contract] DECLINED (floor): {args.goal_id} would "
              f"contract {interval_hours}h -> {proposed}h, below its "
              f"interval_min_hours {float(min_hours)}h (g-115-8368)")
        return 0

    # Cadence-aware contract suppression (, regime-c detector fix).
    # For selection-gated goals on a busy loop, the ACTUAL firing cadence is
    # set by selector competition, not the timer — contracting interval_hours
    # cannot raise the firing rate (inert) and only manufactures streak-break
    # noise + floor-hit "rebase original" treadmills (: 25/25 fires
    # "broke"; 15+ rebase Ideas fleet-wide). Before contracting, compare the
    # recent actual cadence against streak_mult x interval; when actual far
    # exceeds interval, SKIP contraction and list the goal in the ONE rolling
    # rebase-UP batch instead (). Runs BEFORE the floor branch on
    # purpose: a floor-pinned selection-gated goal must get the rebase-UP
    # framing, not the floor-hit "rebase original DOWN / retire" framing.
    streak_mult = _load_streak_mult()
    actual_median, cadence_status, cadence_samples = _recent_actual_cadence(
        args.goal_id,
        window=int(contract_cfg["contract_suppress_window"]),
        min_samples=int(contract_cfg["contract_suppress_min_samples"]),
    )
    if cadence_status == "unreadable":
        # guard-487: suppression-gate input unparseable -> fail CLOSED
        # (treat as suppressed). Do NOT reset consecutive_deep — a transient
        # IO error retries on the next close via the persistent counter.
        print(
            f"[cargo-cult-contract] SUPPRESSED (input unreadable): "
            f"streak-breaks.jsonl could not be read — treating as suppressed "
            f"per guard-487; will retry next close"
        )
        return 0
    # FLEET READING (; the blindness rb-12822 records): the file
    # read above holds only THIS agent's late fires, so for a goal whose closes
    # are spread across agents it reads "insufficient" (or "no-agent") and the
    # contraction went through on no evidence. Measured 2026-11-29: 
    # contracted to 21.33h against a realized 122.7h gap,  to 8.3h
    # against 29.2h. Every closer writes the goal record, so its lifetime
    # average gap is the fleet's realized cadence (guard-4732:
    # (lastAchievedAt - created_at) / achievedCount). It is read only when the
    # file gave no median, under the same sample floor; a missing or
    # unparseable field keeps the old behaviour.
    cadence_basis = (f"median over the last {cadence_samples} recorded "
                     f"streak-breaks")
    if actual_median is None:
        try:
            closes = int(goal.get("achievedCount") or 0)
            span_hours = (
                datetime.fromisoformat(str(goal["lastAchievedAt"]))
                - datetime.fromisoformat(str(goal["created_at"]))
            ).total_seconds() / 3600.0
        except (KeyError, TypeError, ValueError):
            closes, span_hours = 0, 0.0
        if (closes >= int(contract_cfg["contract_suppress_min_samples"])
                and span_hours > 0):
            actual_median = span_hours / closes
            cadence_basis = (f"lifetime average over {closes} closes on the "
                             f"goal record")
    if actual_median is not None and actual_median > streak_mult * float(interval_hours):
        print(
            f"[cargo-cult-contract] SUPPRESSED: actual cadence "
            f"{actual_median:.2f}h >> interval {interval_hours}h "
            f"(> {streak_mult:g}x streak_mult, {cadence_basis}) — "
            f"contraction inert, regime-c selection-gated"
        )
        if args.dry_run:
            print(
                f"[cargo-cult-contract] DRY-RUN — would list {args.goal_id} "
                f"in the rebase-UP batch and reset consecutive_deep"
            )
            return 0
        rc = _file_rebase_up_idea(
            asp, asp_id, args.source, args.goal_id, title,
            float(interval_hours), actual_median, cadence_basis,
            consecutive_deep, streak_mult, args.dry_run,
            original_interval_hours=orig_stored,
        )
        # Reset regardless of filing outcome mirrors the floor-hit dedup
        # path: leaving the counter >= threshold would re-trigger this
        # (deduped) path on every subsequent deep close — the exact
        # treadmill this predicate removes.
        if not reset_consecutive_deep(args.goal_id, args.source):
            sys.stderr.write(
                f"cargo-cult-detector: suppression fired but "
                f"consecutive_deep reset failed for {args.goal_id}\n"
            )
        return rc

    if above_floor:
        if args.dry_run:
            print(
                f"[cargo-cult-contract] DRY-RUN — auto-contract "
                f"{args.goal_id}: {interval_hours}h -> {proposed}h "
                f"(original={original}h, floor={floor:.2f}h "
                f"= {floor_ratio:g}x)"
            )
            return 0
        # COUNTER FIRST, THEN THE INTERVAL — guard-382, and do not reorder.
        # The reverse order (interval first, reset gated on its return value)
        # corrupted  on 2026-08-21: the interval write LANDED (6h ->
        # 4.0h, the stored float matches str(round(6.0/1.5, 2)) exactly) and
        # still reported failure, so the gated reset never ran and
        # consecutive_deep stuck at 4 >= threshold 3. A stale counter at/above
        # threshold re-fires this contract on every subsequent deep close, which
        # would have walked a 6h cadence down to 2.67h and then through the
        # 1.98h floor on evidence that was already spent. guard-3117: a field
        # written by phase N proves phase N ran, never that the job finished.
        #
        # Counter-first fails conservatively in BOTH partial-failure cases:
        # reset fails    -> abort before touching the interval; nothing moves.
        # interval fails -> counter 0 + interval unchanged, still consistent;
        #                   the streak rebuilds and retries the contraction.
        if not reset_consecutive_deep(args.goal_id, args.source):
            sys.stderr.write(
                "cargo-cult-detector: consecutive_deep reset failed; skipping "
                "contraction to keep counter and interval consistent\n"
            )
            return 1
        if update_interval_hours(
            args.goal_id, args.source, proposed, original,
            had_original=(orig_stored is not None),
        ):
            print(
                f"[cargo-cult-contract] auto-contracted {args.goal_id}: "
                f"interval_hours {interval_hours}h -> {proposed}h "
                f"(original={original}h, floor={floor:.2f}h, "
                f"consecutive_deep was {consecutive_deep})"
            )
            return 0
        # A failed interval write is NOT a floor event. Falling through to the
        # Idea path below would file a "the floor stopped it" narrative naming a
        # proposed value that is ABOVE the floor — the false report that sent
        #  chasing a floor that was never reached. Retry via the
        # rebuilt streak instead.
        sys.stderr.write(
            f"cargo-cult-detector: auto-contract interval write failed for "
            f"{args.goal_id} (proposed {proposed}h is ABOVE the {floor:.2f}h "
            f"floor — this is a write failure, not a floor hit); counter reset, "
            f"streak will rebuild and retry\n"
        )
        return 1
    else:
        print(
            f"[cargo-cult-contract] floor HIT for {args.goal_id}: "
            f"proposed {proposed}h < {floor:.2f}h "
            f"({floor_ratio:g}x original {original}h) — escalating "
            f"to Idea path for human review"
        )

    # Floor hit (or contract write failed) — file an Idea proposing rebase.
    dedup_title = f"Idea: Rebase original interval for {args.goal_id}"
    existing = already_filed(asp, dedup_title)
    if existing:
        print(
            f"[cargo-cult-contract] dedup hit — Idea {existing} already "
            f"pending for {args.goal_id} on {asp_id}; skipping"
        )
        if not args.dry_run:
            reset_consecutive_deep(args.goal_id, args.source)
        return 0

    # The goal's OWN substantive rate, when the sensor tracks it. consecutive_deep
    # is a STREAK, not a rate — reporting only the streak invited readers to infer
    # "issues found on every fire", which is false whenever the streak is shorter
    # than the run history (: streak 3 against 22/32 = 68.8% substantive).
    # guard-3060 / guard-2406 both turn on this distinction, so the Idea has to
    # carry the rate or its reader cannot apply them.
    _hits = goal.get("substantive_hits")
    _runs = goal.get("substantive_runs")
    if isinstance(_hits, int) and isinstance(_runs, int) and _runs > 0:
        rate_line = (
            f"Its own substantive rate across tracked runs is {_hits}/{_runs} "
            f"({100.0 * _hits / _runs:.1f}%) — NOT every fire. Judge the deep "
            f"label on this goal's own reading, never on the iteration's total "
            f"learning (guard-3060, guard-2406).\n\n"
        )
    else:
        rate_line = (
            "This goal does not track substantive_hits/substantive_runs, so its "
            "own hit RATE is unknown here — a streak is not a rate. Establish the "
            "rate before treating the deep signal as continuous (guard-3060).\n\n"
        )

    idea = {
        "title": dedup_title,
        "description": (
            f"{prior_decision_block(asp, dedup_title)}"
            f"Recurring goal {args.goal_id} ({title}) closed deep "
            f"{consecutive_deep} times consecutively, which reached the "
            f"contract threshold. Auto-contract then DECLINED to act: its "
            f"interval is {interval_hours}h and the next contraction would be "
            f"{proposed}h, which is below the floor of {floor:.2f}h "
            f"({floor_ratio:g}x original {original}h). The interval has NOT "
            f"reached the floor — the floor is what stopped it, and it is "
            f"doing its job unless the evidence below says otherwise.\n\n"
            f"{rate_line}"
            f"Either:\n"
            f"  1. Rebase original_interval_hours to a smaller value if the "
            f"natural cadence is genuinely tighter than the original\n"
            f"  2. Investigate WHY the deep streak keeps rebuilding "
            f"(real signal vs. false positive in the routine/deep classifier)\n"
            f"  3. Retire this goal if the persistent deep signal indicates "
            f"the work it represents is no longer useful"
        ),
        "priority": "MEDIUM",
        "category": "framework-maintenance",
        "participants": ["agent"],
        "verification": {
            "outcomes": [
                "Decision recorded: rebase / investigate / retire"
            ],
            "checks": [], "preconditions": [],
        },
        "origin_signal": f"investigate:contract-floor:{args.goal_id}",
    }

    if args.dry_run:
        print(f"[cargo-cult-contract] DRY-RUN — would file on {asp_id}:")
        print(json.dumps(idea, indent=2))
        return 0

    new_id = file_idea(asp_id, args.source, idea)
    if not new_id:
        return 1
    if not reset_consecutive_deep(args.goal_id, args.source):
        sys.stderr.write(
            f"cargo-cult-detector: filed {new_id} but consecutive_deep "
            f"reset failed\n"
        )
    print(
        f"[cargo-cult-contract] filed {new_id} on {asp_id}: '{dedup_title}' "
        f"(consecutive_deep was {consecutive_deep})"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("goal_id", nargs="?", default=None,
                    help="Recurring goal-id to file an extend-interval Idea for "
                         "(omit when using --audit-all)")
    # WORLD_AGENT_ONLY: cross-agent routes via MIND_AGENT env override ()
    ap.add_argument("--source", choices=["world", "agent"], default="world")
    ap.add_argument("--dry-run", action="store_true",
                    help="Show what would be filed; do not write")
    ap.add_argument("--audit-all", action="store_true",
                    help="Batch mode: sweep every recurring goal across world "
                         "+ agent queues and emit ONE ranked Idea instead of "
                         "N per-goal Ideas. Triggered from aspirations-precheck "
                         "Phase 0.5 when any single goal hits threshold.")
    ap.add_argument("--contract-mode", action="store_true",
                    help="Inverse of auto-extend: contract interval_hours when "
                         "consecutive_deep >= threshold. Mirrors the per-goal "
                         "extend path with a floor at contract_floor_ratio × "
                         "original. LifingPolls plan item 4.")
    args = ap.parse_args()

    cfg = _load_detector_config()
    contract_cfg = _load_contract_config()

    # Contract mode short-circuits BOTH auto-extend and audit-all paths —
    # different counter, different math, separate code path.
    if args.contract_mode:
        if not args.goal_id:
            ap.error("goal_id is required for --contract-mode")
        return cmd_contract_per_goal(args, cfg, contract_cfg)

    # Batch mode short-circuits the per-goal path. --source and goal_id are
    # ignored (the audit reads both sources directly and doesn't need an ID).
    if args.audit_all:
        return cmd_audit_all(args, cfg)

    if not args.goal_id:
        ap.error("goal_id is required (or use --audit-all for batch mode)")

    try:
        src = source_path(args.source)
    except SourceUnavailable as e:
        # Preserves pre-rb-442 behavior (exit 1 with the same message) while
        # keeping the exception type narrow for cmd_audit_all's silent-skip path.
        print(str(e), file=sys.stderr)
        return 1
    if not src.exists():
        sys.stderr.write(f"cargo-cult-detector: source file not found: {src}\n")
        return 1

    found = find_goal(src, args.goal_id)
    if found is None:
        sys.stderr.write(f"cargo-cult-detector: goal {args.goal_id} not found in {src}\n")
        return 1
    asp, goal = found
    if not goal.get("recurring"):
        sys.stderr.write(f"cargo-cult-detector: {args.goal_id} is not recurring\n")
        return 1

    title = goal.get("title", args.goal_id)
    interval_hours = goal.get("interval_hours")
    consecutive = int(goal.get("consecutive_routine", 0))
    asp_id = asp.get("id")
    if not asp_id:
        sys.stderr.write(f"cargo-cult-detector: parent aspiration missing id\n")
        return 1

    # : artifact-producing goals produce durable output every fire; a
    # "routine" outcome on them is normal (report generated), not a cargo-cult
    # signal. Skip filing; still reset counter so detector doesn't re-fire.
    is_artifact, kw = is_artifact_producing(goal)
    if is_artifact:
        print(
            f"[cargo-cult] SKIP — {args.goal_id} is artifact-producing "
            f"(matched '{kw}'); routine outcome is expected, not cargo-cult signal"
        )
        if not args.dry_run:
            reset_consecutive_routine(args.goal_id, args.source)
        # gate_id MUST match core/config/gates.yaml id.
        _gate_log(
            "cargo-cult-detector",
            "block",
            trigger_matched=kw,
            payload=f"{args.goal_id}::{title}",
            extra={
                "would_block": True,
                "goal_id": args.goal_id,
                "consecutive_routine": consecutive,
                "matched_keyword": kw,
                "decision_path": "artifact-producing-skip",
                "dry_run": args.dry_run,
            },
        )
        return 0

    # Auto-extend branch: when the detector fires on a non-artifact-producing
    # recurring goal with a valid interval, multiply by cargo_cult.multiplier
    # and write the new value. Cap at cap_ratio × original_interval_hours;
    # past the cap, fall through to the Idea path so a human decides whether
    # the goal itself should be retired.
    if interval_hours is not None:
        # PIN CHECK (): decline cleanly (no Idea) when the interval is
        # human-pinned. Symmetric with the auto-contract pin check.
        if _pin_declines_tuning(goal, args.goal_id, interval_hours,
                                "[cargo-cult]"):
            return 0
        multiplier = float(cfg.get("multiplier", 1.5))
        cap_ratio = float(cfg.get("cap_ratio", 3.0))
        orig_stored = goal.get("original_interval_hours")
        original = float(orig_stored) if orig_stored is not None else float(interval_hours)
        proposed = round(float(interval_hours) * multiplier, 2)
        within_cap = proposed <= original * cap_ratio
        if within_cap:
            if args.dry_run:
                print(
                    f"[cargo-cult] DRY-RUN — auto-extend {args.goal_id}: "
                    f"{interval_hours}h -> {proposed}h "
                    f"(original={original}h, cap={cap_ratio}x)"
                )
                # gate_id MUST match core/config/gates.yaml id.
                _gate_log(
                    "cargo-cult-detector",
                    "noop",
                    payload=f"{args.goal_id}::{title}",
                    extra={
                        "would_block": False,
                        "goal_id": args.goal_id,
                        "consecutive_routine": consecutive,
                        "decision_path": "auto-extend-dry-run",
                        "interval_hours": interval_hours,
                        "proposed": proposed,
                        "original": original,
                        "cap_ratio": cap_ratio,
                        "dry_run": True,
                    },
                )
                return 0
            if update_interval_hours(
                args.goal_id, args.source, proposed, original,
                had_original=(orig_stored is not None),
            ):
                reset_consecutive_routine(args.goal_id, args.source)
                print(
                    f"[cargo-cult] auto-extended {args.goal_id}: "
                    f"interval_hours {interval_hours}h -> {proposed}h "
                    f"(original={original}h, cap={cap_ratio}x, "
                    f"consecutive_routine was {consecutive})"
                )
                # gate_id MUST match core/config/gates.yaml id.
                _gate_log(
                    "cargo-cult-detector",
                    "pass",
                    payload=f"{args.goal_id}::{title}",
                    extra={
                        "would_block": False,
                        "goal_id": args.goal_id,
                        "consecutive_routine": consecutive,
                        "decision_path": "auto-extend-success",
                        "interval_hours_old": interval_hours,
                        "interval_hours_new": proposed,
                        "original": original,
                        "cap_ratio": cap_ratio,
                        "dry_run": False,
                    },
                )
                return 0
            # update_interval_hours failed — fall through to Idea path so the
            # signal still reaches the agent.
            sys.stderr.write(
                "cargo-cult-detector: auto-extend failed; falling back to Idea path\n"
            )
        else:
            print(
                f"[cargo-cult] auto-extend CAP HIT for {args.goal_id}: "
                f"proposed {proposed}h > {cap_ratio}x original {original}h — "
                f"escalating to Idea path for human review"
            )
            # fall through to Idea path

    dedup_title = f"Idea: Extend interval for {args.goal_id}"
    existing = already_filed(asp, dedup_title)
    if existing:
        print(
            f"[cargo-cult] dedup hit — Idea {existing} already pending for {args.goal_id} "
            f"on {asp_id}; skipping"
        )
        # Still reset the counter — the user has been notified, no need to re-fire.
        if not args.dry_run:
            reset_consecutive_routine(args.goal_id, args.source)
        # gate_id MUST match core/config/gates.yaml id.
        _gate_log(
            "cargo-cult-detector",
            "noop",
            payload=f"{args.goal_id}::{title}",
            extra={
                "would_block": False,
                "goal_id": args.goal_id,
                "consecutive_routine": consecutive,
                "decision_path": "dedup-hit",
                "existing_idea_id": existing,
                "asp_id": asp_id,
                "dry_run": args.dry_run,
            },
        )
        return 0

    idea = build_idea(args.goal_id, title, interval_hours, consecutive,
                      datetime.now(), source=args.source)

    if args.dry_run:
        print(f"[cargo-cult] DRY-RUN — would file on {asp_id}:")
        print(json.dumps(idea, indent=2))
        return 0

    new_id = file_idea(asp_id, args.source, idea)
    if not new_id:
        return 1

    if not reset_consecutive_routine(args.goal_id, args.source):
        # Idea was filed but counter reset failed — surface, but exit 0 since
        # the primary action succeeded. Counter will tick to threshold+1 next
        # cycle and dedup will catch it.
        sys.stderr.write(
            f"cargo-cult-detector: filed {new_id} but consecutive_routine reset failed\n"
        )

    print(
        f"[cargo-cult] filed {new_id} on {asp_id}: "
        f"'{dedup_title}' (consecutive_routine was {consecutive})"
    )
    # gate_id MUST match core/config/gates.yaml id.
    _gate_log(
        "cargo-cult-detector",
        "pass",
        payload=f"{args.goal_id}::{title}",
        extra={
            "would_block": False,
            "goal_id": args.goal_id,
            "consecutive_routine": consecutive,
            "decision_path": "idea-filed",
            "filed_idea_id": new_id,
            "asp_id": asp_id,
        },
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
