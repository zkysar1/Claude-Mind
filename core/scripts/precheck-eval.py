#!/usr/bin/env python3
"""Precheck evaluator — Tier 1a hot-path extraction.

Replaces aspirations-precheck/SKILL.md Phases 0.5.0a → 0.5d with deterministic
Python. The LLM orchestrator calls `precheck-eval.sh run-all`, reads the JSON
summary line, and acts only on the `flags[]` (each flag names a SKILL.md step
that still needs LLM judgment — e.g. routing a zombie to complete-review).

Plan: ~/.claude/plans/i-had-one-agent-luminous-reddy.md (Tier 1a #1).

Subcommands (individually testable):
  run-all           — every subcommand below, merged into one report
  zombies           — Phase 0.5.0a zombie-aspiration scan
  pipeline-depth    — Phase 0.5.1  executable-goal low-water-mark
  hypothesis-health — Phase 0.5.2  hypothesis pipeline flow
  accuracy          — Phase 0.5.3  accuracy critical-threshold gate
  consolidation     — Phase 0.5.4  portfolio health + wm-set
  cycles            — Phase 0.5c   unproductive-cycle detection
  user-goals        — Phase 0.5d   user-goal reclassification sweep

Output contract (all subcommands):
  JSON to stdout with at least `{"subcommand","summary","flags":[],...}`.
  Exit 0 = clean. Exit 1 = flags raised (LLM should act). Exit 2 = input error.
  Side effects (aspirations-add-goal.sh, wm-set.sh) only when --apply is
  passed. Without --apply the script reports what it WOULD do — safe to call
  from tests or dry-run probes.

Config:
  Thresholds live in core/config/aspirations.yaml. Fail LOUD on a missing
  key — never hardcode a fallback (plan constraint #4). `run-all` loads the
  YAML once and passes the relevant sub-dict to each subcommand.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone  # noqa: F401 — timedelta used by hypothesis-health
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from _paths import AGENT_DIR, PROJECT_ROOT, CORE_ROOT, META_DIR, WORLD_DIR  # type: ignore
from _fileops import log_script_decision  # type: ignore
from _gate_log import log as _gate_log  # type: ignore
from _prefix_registry import PRIMITIVE_PREFIXES  # type: ignore
from _goal_fields import NON_FAILURE_SKIP_KINDS  # type: ignore  ()
from _dependency_graph import norm_blocked_by  # type: ignore  (guard-5479 SSOT)
from _goal_census import effective_counts  # type: ignore  (B9-deep census-augmented counts)
from gates.residual_work import ACTIVE_STATUSES  # type: ignore  (the closing side's own definition of a live goal, )
from _drain_title import (  # type: ignore  ( owner-scope drain SSOT)
    _DRAIN_GOAL_TITLE_PREFIX, _DRAIN_GOAL_TITLE_INFIX, is_drain_action_title)
from _deliberate_user_routing import (  # type: ignore  ( deliberate-routing SSOT)
    is_deliberate_user_goal)
import temp_decisions  # type: ignore  (the temp/ review census, 2026-10-05)
import intake_pressure  # type: ignore  (spec §3a pressure, per-worker park path, )

try:
    from _yaml_load import safe_load as _safe_load  # type: ignore
except ImportError:
    print("ERROR: PyYAML not installed", file=sys.stderr)
    sys.exit(2)


TERMINAL_STATUSES = {"completed", "skipped", "expired", "decomposed", "superseded"}


def _now():
    return datetime.now()


def _parse_iso(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00").replace("+00:00", ""))
    except (ValueError, TypeError):
        return None
    # The Z / +00:00 strips above cover only the UTC spellings. A NON-UTC offset
    # ("...-05:00") survives as an AWARE datetime, and all five call sites compare
    # the result against a naive _now() — which raises TypeError and aborts the
    # whole subcommand rather than skipping one record. Fleet stamps are naive UTC
    # by fiat (CLAUDE.md § Naming Rules), so normalising here completes the intent
    # those strips already express. Convert, never discard: dropping a -05:00
    # tzinfo would read 00:00-05:00 as 00:00 UTC, five hours early.
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _load_config():
    """Load core/config/aspirations.yaml. Fail loud on missing file/keys."""
    path = Path(PROJECT_ROOT) / "core" / "config" / "aspirations.yaml"
    if not path.exists():
        raise FileNotFoundError(f"aspirations.yaml not found at {path}")
    with open(path, "r", encoding="utf-8") as f:
        return _safe_load(f)


def _load_cognitive_horizons():
    """Load meta/cognitive-horizons.yaml (SSOT, BRD Gap 19 / ).

    Fail loud on missing file (guard-424 + precheck-eval constraint #4 — no
    hardcoded fallback; the yaml is the single source for horizon windows so
    callers consume it rather than re-hardcoding literals, rb-335).
    """
    if META_DIR is None:
        raise RuntimeError("META_DIR unresolved — cannot load cognitive-horizons.yaml")
    path = Path(META_DIR) / "cognitive-horizons.yaml"
    if not path.exists():
        raise FileNotFoundError(f"cognitive-horizons.yaml not found at {path}")
    with open(path, "r", encoding="utf-8") as f:
        return _safe_load(f)


def _load_compact():
    """Load <agent>/session/aspirations-compact.json. Returns None if missing."""
    if AGENT_DIR is None:
        return None
    path = AGENT_DIR / "session" / "aspirations-compact.json"
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _compact_staleness(compact_path=None):
    """ — is the compact OLDER than the stores it summarizes?

    Every one of the 8 detectors takes `compact` as a parameter and none
    re-reads live state, so a stale compact makes them return a WRONG ANSWER
    rather than an error. The refresh (`load-aspirations-compact.sh`) lives in
    a SEPARATE, LLM-invoked precheck step — so detector correctness rides on
    the LLM having remembered a different line first. LLM-gated steps drift;
    this makes the drift VISIBLE instead of silent.

    Paired with `_refresh_compact()`: main() refreshes when this reports stale,
    then re-runs this probe on the result. So this serves two roles — the
    TRIGGER for the auto-refresh, and the VERIFICATION that the refresh
    actually worked. A staleness flag surviving the refresh means the rebuild
    failed, which is a genuinely loud condition rather than routine drift.

    The staleness DEFINITION is not invented here — it is the same test
    load-aspirations-compact.sh already uses to decide whether to regenerate
    (`[ "$WORLD_JSONL" -nt "$COMPACT" ]` / `[ "$AGENT_JSONL" -nt "$COMPACT" ]`,
    i.e. newest-source-mtime > compact-mtime). Mirroring the refresher's own
    predicate keeps ONE definition of "stale" (communication-clarity rule 5):
    whenever this reports stale, the canonical refresher would regenerate, so
    the reported condition is always clearable by the documented action.

    Returns a dict always; never raises (a staleness probe must not be able to
    break the detectors it is reporting on).
    """
    info = {"checked": False, "stale": False}
    try:
        path = Path(compact_path) if compact_path else (
            (AGENT_DIR / "session" / "aspirations-compact.json")
            if AGENT_DIR is not None else None)
        if path is None or not path.exists():
            return info
        c_mtime = path.stat().st_mtime
        # Both queues are literally named `aspirations.jsonl`, so a basename
        # cannot tell them apart — carry an explicit kind so the report can say
        # WHICH queue moved without string-matching a path.
        sources = []
        if WORLD_DIR:
            sources.append(("world", Path(WORLD_DIR) / "aspirations.jsonl"))
        if AGENT_DIR is not None:
            sources.append(("agent", AGENT_DIR / "aspirations.jsonl"))
        newest, newest_src, newest_kind = 0.0, None, None
        for kind, s in sources:
            try:
                if s.exists() and s.stat().st_mtime > newest:
                    newest, newest_src, newest_kind = s.stat().st_mtime, str(s), kind
            except OSError:
                continue
        if newest_src is None:
            return info
        info["checked"] = True
        info["compact_mtime"] = time.strftime("%Y-%m-%dT%H:%M:%S",
                                              time.localtime(c_mtime))
        info["age_minutes"] = round((time.time() - c_mtime) / 60.0, 1)
        if newest > c_mtime:
            info["stale"] = True
            info["newer_source"] = newest_src
            info["newer_source_kind"] = newest_kind
            info["source_ahead_minutes"] = round((newest - c_mtime) / 60.0, 1)
    except Exception as e:  # noqa: BLE001 — never break the detectors
        # An errored probe does not know the answer. Say so rather than letting
        # the default `stale: False` read as a verified-fresh verdict — an
        # unverified negative is exactly what this whole fix exists to remove.
        info["checked"] = False
        info["error"] = f"{type(e).__name__}: {e}"
    return info


def _refresh_compact(timeout=90):
    """ — rebuild the compact via its canonical builder. Fail-OPEN.

    Delegates to load-aspirations-compact.sh, the ONE thing that knows how to
    build a compact, rather than rebuilding inline — an inline rebuild would
    fork a second copy of the build logic that drifts from the real one
    (communication-clarity rule 5). The builder is itself a no-op when the
    compact is already fresh, but the caller still gates on staleness so the
    common fresh path costs zero subprocesses.

    Never raises. On timeout, spawn failure, or a non-zero builder exit, the
    caller proceeds with whatever compact is on disk AND the post-refresh
    staleness probe flags it loudly — so a failed refresh degrades to
    visible-stale, never to a stall or a silent wrong answer.
    """
    try:
        _out, err, rc = _run_script(["load-aspirations-compact.sh"], timeout=timeout)
        info = {"attempted": True, "rc": rc}
        if rc != 0:
            info["stderr"] = (err or "").strip()[-300:]
        return info
    except Exception as e:  # noqa: BLE001 — subprocess timeout / spawn failure
        return {"attempted": True, "rc": None, "error": f"{type(e).__name__}: {e}"}


def _active_aspirations(compact):
    """Filter compact data to status==active aspirations."""
    if not compact:
        return []
    # compact can be a list of aspirations directly or {"aspirations": [...]}
    items = compact if isinstance(compact, list) else compact.get("aspirations", [])
    return [a for a in items if a.get("status") == "active"]


def _run_script(args, input_text=None, timeout=30):
    """Run a core/scripts/*.sh and return (stdout, stderr, returncode).

    Used for side-effecting scripts (aspirations-add-goal.sh, wm-set.sh,
    pipeline-read.sh). Never shells out a pipe — stdin is passed explicitly
    so values containing quotes / backslashes stay intact on Windows bash.

    timeout default 30s is fine for fast helpers; pass higher for scripts
    that must scan the full knowledge tree (aspiration-trajectory.sh
    rglobs ~900+ .md files for goal-attribution; cold OneDrive cache can
    exceed 30s).
    """
    # POSIX-slash the script path. Git Bash / MSYS on Windows mangles
    # backslashes in argv (e.g. `C:\Zak\...` → `C:Zak...`), resulting in
    # "No such file or directory" for every helper .sh call. as_posix()
    # is cross-platform — native bash also accepts forward slashes.
    cmd = [(Path(CORE_ROOT) / "scripts" / args[0]).as_posix()] + list(args[1:])
    # On Windows we need bash to execute the .sh wrapper.
    from _runtime_bash import BASH as bash  # rb-1472: bin-first, honors MIND_SHELL, clean-PATH-safe
    full = [bash, *cmd]
    proc = subprocess.run(
        full,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return proc.stdout, proc.stderr, proc.returncode


# ─────────────────────────────────────────────────────────────────────────
# Phase 0.5.0a — Zombie aspiration scan
# ─────────────────────────────────────────────────────────────────────────

def cmd_zombies(args, config, compact):
    """Detect zombie aspirations: blocked-stale tails AND all-terminal never-closed.

    Three kinds (discriminated by entry["kind"]): `blocked_stale` — high
    completion with only blocked-and-stale goals remaining;
    `blocked_stale_no_motivation` — the same profile on an aspiration whose
    `motivation` yields no usable tokens (g-115-4164); `all_terminal` — every
    non-recurring goal terminal but the aspiration never closed (g-115-2584).
    Mirrors aspirations-precheck/SKILL.md Phase 0.5.0a.

    Routes nothing itself — emits `zombies[]` plus the flag(s) naming the
    handler each class can actually be discharged by:
      `needs_complete_review`         -> /aspirations-complete-review Phase 7.4
      `needs_retire_or_normal_close`  -> retire, or close by the normal path
    A run raises both when the scan matches a mix. The split exists because
    Phase 7.4's closure script validates the supplied rationale against the
    aspiration's `motivation`; without one it cannot discharge the flag at all,
    so a single flag made that class re-fire forever. The orchestrator invokes
    the handler named by the flag, per entry.

    An aspiration flagged `triage_inbox: true` is exempt from every kind: it is
    a queue that never completes by design (g-353-183).
    """
    intent = config.get("intent_satisfaction") or {}
    zombie_ratio = intent.get("zombie_completion_ratio")
    min_blocked_hours = intent.get("phase_7_4_min_blocked_hours")
    if zombie_ratio is None or min_blocked_hours is None:
        raise KeyError(
            "aspirations.yaml missing intent_satisfaction.{zombie_completion_ratio,"
            "phase_7_4_min_blocked_hours}"
        )

    # Import the HANDLER's own refusal predicate rather than mirroring it
    # (). aspirations._validate_intent_satisfaction refuses when
    # _motivation_tokens(asp["motivation"]) is EMPTY — which a bare
    # `if not asp.get("motivation")` does NOT reproduce: a motivation of only
    # short words ("a b cd") is present-but-unusable and would still be routed
    # to a handler that cannot discharge it. Mirroring the predicate here would
    # re-introduce exactly the detector/handler divergence this fix exists to
    # close, so this is a deliberate SSOT import (lazy — ~60ms, paid only by
    # the zombie scan, not by the other seven subcommands).
    from aspirations import _motivation_tokens

    active = _active_aspirations(compact)
    now = _now()
    zombies = []

    for asp in active:
        # The Triage Inbox is a queue, not a deliverable: it never completes by
        # design, and groom.py resolves it as the live aspiration whose flag is
        # literally True, so an agent routed to close it would defer every
        # move-on-touch re-home (). Key on the flag, never the id, and
        # on groom's own predicate (`is True`), or the two disagree on which
        # aspiration is the inbox.
        if asp.get("triage_inbox") is True:
            continue
        goals = asp.get("goals", [])
        has_recurring = any(g.get("recurring") for g in goals)
        non_recurring = [g for g in goals if not g.get("recurring")]
        if not non_recurring:
            continue
        unfinished = [g for g in non_recurring if g.get("status") not in TERMINAL_STATUSES]
        if not unfinished:
            # All-terminal class (): every non-recurring goal is
            # terminal yet the aspiration is still active. The in-loop closer
            # (complete-review at the completing goal's iteration close) is a
            # moment-in-time trigger — sweep-completions, cross-box closes, and
            # autocompact at the closing moment all miss it, and nothing
            # re-visited (census 2026-07-18: 10 such aspirations, oldest ~2mo).
            # complete-review discriminates the sub-shapes itself: no recurring
            # → fully-complete close; recurring riders → functionally-complete
            # stamp. A present stamp is the sanctioned documented-hold — skip.
            #
            # The `has_recurring and` conjunct was REMOVED (): it gave
            # the documented-hold escape to the recurring shape ONLY, so a
            # fully-complete aspiration with no recurring riders had no exit at
            # all. When its close was independently blocked (the unsatisfiable
            # evidence arithmetic fixed in aspirations.py in the same goal), the
            # flag became PERMANENT rather than suppressible — measured on ZDS
            # , which fired on 3+ consecutive passes with no way to stand
            # it down. 's identical flag WAS killable precisely because it
            # had recurring riders. Honoring the stamp for both shapes means any
            # future unsatisfiable-gate bug degrades to a suppressible flag
            # instead of one that trains the reader to ignore the signal class.
            if asp.get("functionally_complete_at"):
                continue
            nonrec_total, nonrec_completed = effective_counts(asp, include_recurring=False)
            zombies.append({
                "aspiration_id": asp.get("id"),
                "title": asp.get("title"),
                "source": asp.get("source", "agent"),
                "kind": "all_terminal",
                "completion_ratio": round(nonrec_completed / nonrec_total, 3) if nonrec_total else 0.0,
                "blocked_goal_ids": [],
                "has_recurring": has_recurring,
            })
            continue
        if has_recurring:
            continue
        # Census-augmented (B9-deep): archived completed/abandoned goals still
        # count toward the zombie completion ratio, so eviction can't make a
        # near-done aspiration drop below the zombie threshold and escape review.
        nonrec_total, nonrec_completed = effective_counts(asp, include_recurring=False)
        completion_ratio = nonrec_completed / nonrec_total if nonrec_total else 0.0
        if completion_ratio < zombie_ratio:
            continue
        # All unfinished must be blocked AND past the stale threshold
        if any(g.get("status") != "blocked" for g in unfinished):
            continue
        all_stale = True
        for g in unfinished:
            bs = _parse_iso(g.get("blocked_since"))
            if bs is None:
                all_stale = False
                break
            age_hours = (now - bs).total_seconds() / 3600
            if age_hours < min_blocked_hours:
                all_stale = False
                break
        if not all_stale:
            continue
        # RE-ROUTE, do not skip ( / rb-792). The blocked_stale kind
        # routes to complete-review Phase 7.4 -> aspirations-complete-intent.sh,
        # which validates that the rationale quotes a token from the
        # aspiration's `motivation`. An aspiration with no usable motivation
        # therefore CANNOT be discharged by that handler, so the flag re-fires
        # forever and trains the reader to ignore the whole signal class
        # (measured: 3+ consecutive passes on ZDS ).
        #
        # Two fixes were measured and REJECTED before this one — do not
        # re-propose either. (1) Skipping motivation-less aspirations in the
        # DETECTOR: half the ZDS portfolio lacks the field (7 of 14 active there;
        # measured 4 of 31 active here 2026-07-31), so skipping would trade a
        # visible annoyance for an invisible detection gap.
        #
        # That 13%/87% split is also what makes `has_motivation` a real
        # discriminator rather than a flag that is true for everything and
        # therefore separates nothing (guard-1654 — tabulate the boolean against
        # the live population BEFORE branching on it, especially in a path that
        # files goals on a recurring schedule).
        # (2) Backfilling the motivation: self-defeating, because that field IS
        # the reference text the closure gate validates the rationale against —
        # when a gate checks A against B you cannot supply B on the gate's
        # behalf. Detection coverage is preserved here; only the ROUTE changes,
        # to the destination that _validate_intent_satisfaction's own comment
        # (aspirations.py) already names ("retire or complete normally").
        has_motivation = bool(_motivation_tokens(asp.get("motivation") or ""))
        zombies.append({
            "aspiration_id": asp.get("id"),
            "title": asp.get("title"),
            "source": asp.get("source", "agent"),
            "kind": "blocked_stale" if has_motivation else "blocked_stale_no_motivation",
            "completion_ratio": round(completion_ratio, 3),
            "blocked_goal_ids": [g.get("id") for g in unfinished],
        })

    # Two DISTINCT flags so each lands on a handler that can actually discharge
    # it (). Emitting one flag for both classes is what made the
    # motivation-less case permanent: complete-review is the right destination
    # for a motivation-bearing zombie and a structural dead end for one without.
    # A run can raise both when the scan matches a mix.
    dischargeable = [z for z in zombies if z["kind"] != "blocked_stale_no_motivation"]
    no_motivation = [z for z in zombies if z["kind"] == "blocked_stale_no_motivation"]
    flags = []
    if dischargeable:
        flags.append("needs_complete_review")
    if no_motivation:
        flags.append("needs_retire_or_normal_close")
    summary = (
        f"zombies: {len(zombies)} aspiration(s) matching intent-satisfaction profile"
        if zombies else "zombies: clean"
    )
    return {
        "subcommand": "zombies",
        "summary": summary,
        "flags": flags,
        "zombies": zombies,
        "thresholds": {
            "zombie_completion_ratio": zombie_ratio,
            "phase_7_4_min_blocked_hours": min_blocked_hours,
        },
    }


# ─────────────────────────────────────────────────────────────────────────
# Phase 0.5.1 — Pipeline depth (executable goal count)
# ─────────────────────────────────────────────────────────────────────────

def _ready(g, completed_ids, now):
    """Not deferred into the future, and every blocked_by id is completed."""
    du = _parse_iso(g.get("deferred_until"))
    if du is not None and du > now:
        return False
    # blocked_by is POLYMORPHIC (bare str on some goals) — iterating a
    # string yields per-character phantom ids (guard-5479). Route through
    # the SSOT normalizer rather than re-deriving the isinstance guard.
    blocked_by = norm_blocked_by(g.get("blocked_by"))
    return not blocked_by or all(b in completed_ids for b in blocked_by)


def _candidate_tier_on(config):
    """The §8 candidate_tier block when it is switched ON, else None.

    goal-intake-management.md §8: a missing block or key reads as OFF. A
    block that is not a mapping, or an `enabled` that is not literally True,
    reads as OFF too — the starvation fail-safe must never arm by accident.
    """
    ct = config.get("candidate_tier")
    if isinstance(ct, dict) and ct.get("enabled") is True:
        return ct
    return None


def cmd_pipeline_depth(args, config, compact):
    """Count executable goals; flag if below low-water-mark.

    Executable = pending AND (deferred_until null or past) AND all blocked_by
    IDs are in the completed set. The orchestrator acts on `thin_pipeline`
    by invoking /create-aspiration from-self.

    With candidate_tier ON the §4 starvation fail-safe decides instead
    (_pipeline_depth_tiered, B3 g-353-66); with it OFF this output is unchanged.
    """
    lwm = config.get("pipeline_low_water_mark")
    if lwm is None:
        raise KeyError("aspirations.yaml missing pipeline_low_water_mark")

    active = _active_aspirations(compact)
    now = _now()

    completed_ids = set()
    for asp in active:
        for g in asp.get("goals", []):
            if g.get("status") == "completed":
                completed_ids.add(g.get("id"))

    ct = _candidate_tier_on(config)
    if ct is not None:
        return _pipeline_depth_tiered(args, ct, active, completed_ids, now, lwm)

    executable = 0
    for asp in active:
        for g in asp.get("goals", []):
            # +candidate — §11b/ (world/conventions/goal-intake-management.md):
            # the pipeline-depth health metric under-reports without this.
            if g.get("status") not in ("pending", "candidate"):
                continue
            if _ready(g, completed_ids, now):
                executable += 1

    flags = ["thin_pipeline"] if executable < lwm else []
    summary = (
        f"pipeline-depth: thin ({executable} executable < {lwm})"
        if flags else f"pipeline-depth: healthy ({executable} executable)"
    )
    return {
        "subcommand": "pipeline-depth",
        "summary": summary,
        "flags": flags,
        "executable_count": executable,
        "threshold": lwm,
    }


STARVATION_PROMOTED_BY = "starvation-failsafe"

#: worker_execute.CENSUS_MAX_AGE_S: the supply-gap park gate's own freshness bound.
#: A census older than this is not this Body's walk any more ().
WORKER_CENSUS_MAX_AGE_S = 1800

#: The ledger trigger field names the per-worker park-time firing (,
#: contract constraint 1). It rides the promote's progress_note companion, NOT
#: ledger_evidence: CALLER_EVIDENCE_KEYS is a closed list (promoted_by, cites),
#: and the §5 row already records the companion as evidence.progress_note
#: (candidate_transition.append_ledger), so metric (e) and groom.py's cap can
#: split park-time firings from fleet-wide ones with no whitelist widening.
WORKER_TRIGGER_PREFIX = "STARVATION worker-census"

#: The fleet-wide §4 firing's companion line, the sibling of the per-worker one.
FLEET_TRIGGER_PREFIX = "STARVATION fleet-wide"

#: The candidate-intake lane's companion line (, carried by content in
#: ). The lane rides the starvation stamp, so this prefix is what tells
#: its promotes apart on the §5 row, in promote_check and in goal-flow-report.
INTAKE_TRIGGER_PREFIX = "INTAKE candidate-intake"

#: The reason line of a HIGH candidate's fail-safe promote: a HIGH goal names no
#: NECESSITY class (groom.py's promote verdict and promote_check agree).
HIGH_REASON = "PRIORITY HIGH"

#: How many waiting goals a blocker reason cites: enough to check, short enough to read.
BLOCKER_CITE_MAX = 5

#: The park post a parked worker Body recorded beside its select census
#: (body-manifest.py PARK_POST_FILENAME; test_precheck_worker_census pins the two
#: equal). When no candidate names a need, the park-time call cites it to pull ONE
#: candidate: NECESSITY supply (, owner 2026-12-18).
PARK_POST_FILENAME = "park-post.json"

#: The supply pull's order after the shelf: the higher priority first.
_PRIORITY_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}


def _worker_census_scope(path, agent, now):
    """(scope, None) from a worker Body's select-census.json, else (None, why).

    The census is the claim path's own record of what this Body's walk kept
    (worker_execute.write_select_census). Its kept rows, eligible + undetermined,
    are the population that decides a park; the fleet-wide count in
    _pipeline_depth_tiered never falls under lwm while hundreds of goals are
    pending but reducer-only, role-released or claimed (g-378-18628).
    """
    if not agent:
        return None, "--worker-census needs --agent"
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, f"census unreadable: {type(e).__name__}: {e}"
    if not isinstance(doc, dict):
        return None, "census is not a JSON object"
    ts = _parse_iso(doc.get("ts"))
    kept = [doc.get("eligible"), doc.get("undetermined")]
    if ts is None or any(isinstance(k, bool) or not isinstance(k, int) for k in kept):
        return None, "census lacks ts or integer eligible/undetermined"
    # The census ts is stamped naive UTC (write_select_census); _parse_iso
    # normalises an offset spelling to naive UTC, so compare against a naive UTC
    # now, never the local-clock _now() (a UTC-offset box would misjudge age).
    age = (datetime.now(timezone.utc).replace(tzinfo=None) - ts).total_seconds()
    if age < 0 or age > WORKER_CENSUS_MAX_AGE_S:
        return None, f"census {int(age)} s old (max {WORKER_CENSUS_MAX_AGE_S})"
    return {"agent": agent, "kept": sum(kept), "age_s": int(age)}, None


def _worker_takeable(g, agent):
    """A candidate this agent's worker Bodies could take once pending (stored fields).

    intended_agent unset, "either", or this agent; executable_by_role not reducer.
    A candidate stamped executable_by_role=reducer, or routed to another agent,
    is never promoted by a worker's park (g-353-13743 constraint 3).
    """
    if str(g.get("intended_agent") or "").strip() not in ("", "either", agent):
        return False
    return str(g.get("executable_by_role") or "").strip().lower() != "reducer"


def _worker_pressure_pressured(now):
    """True while the fleet's intake pressure reads PRESSURED (spec §3a).

    The per-worker park trigger is NOT fleet starvation and does not inherit the
    fleet-wide fail-safe's I1 exemption (g-353-13743 constraint 4): while
    pressured, it promotes nothing non-HIGH. Fail open to False (pressure reads
    normal) when the reading cannot be taken, matching intake_pressure's own I1.
    """
    try:
        pcfg = intake_pressure.load_config(PROJECT_ROOT)
        if not pcfg.get("enabled"):
            return False
        st = intake_pressure.current_state(WORLD_DIR, pcfg, now)
        return st.get("state") == intake_pressure.PRESSURED
    except Exception:  # noqa: BLE001 - a consumer must never fail on this (I1)
        return False


def _live_candidates():
    """Every candidate-status goal, read LIVE through §2's grooming read path.

    Returns (records, None) or (None, error). The compact carries no
    created_at, so it cannot say which candidate is oldest; this read can.
    """
    try:
        out, err, rc = _run_script(
            ["aspirations-query.sh", "--goal-status", "candidate", "--full"],
            timeout=60)
    except Exception as e:  # noqa: BLE001 — fail-open, reported to the caller
        return None, f"candidate read raised {type(e).__name__}: {e}"
    if rc != 0:
        return None, f"candidate read rc={rc}: {(err or '').strip()[-300:]}"
    try:
        records, _end = json.JSONDecoder().raw_decode(out.strip() or "[]")
    except json.JSONDecodeError as e:
        return None, f"candidate read unparseable ({len(out)} bytes): {e}"
    if not isinstance(records, list):
        return None, f"candidate read returned {type(records).__name__}, not a list"
    return [r for r in records if isinstance(r, dict)], None


def _candidate_key(g):
    """(source, goal id): asp and goal ids repeat across the world and agent queues."""
    return (g.get("source") or "world", str(g.get("goal_id") or g.get("id")))


def _promote_reasons(candidates):
    """({(source, goal id): reason line}, error) for the candidates the §4
    fail-safe may promote (g-353-13767).

    The owner's rule (2026-12-18): a pull from the candidate tier into the
    committed work carries its reason category and its citations. The fail-safe
    has no LLM (I4), so it names only the reasons code can measure, in the
    groomer's own vocabulary:

      PRIORITY HIGH                     a HIGH goal names no class
      NECESSITY blocker cites <goals>   open goals wait on it
      NECESSITY closing cites <asp>     its aspiration is in its closing tail

    The last two are groom.hold_reasons (the bite's holding lane), read per
    source as the bite reads it, so the fail-safe and the groomer cannot
    disagree on what holds other work. A candidate with none of these stays a
    candidate: whether it is a defect, a detection gap or the owner's is the
    groomer's verdict, and supply is named only on a parked worker's own call
    (_supply_pull). `error` names a read that failed; the reasons already found
    stand, so a failure promotes fewer goals, never more.
    """
    reasons = {}
    for g in candidates:
        if str(g.get("priority") or "").upper() == "HIGH":
            reasons[_candidate_key(g)] = HIGH_REASON
    wanted = {_candidate_key(g) for g in candidates} - set(reasons)
    sources = sorted({source for source, _gid in wanted})
    if not sources:
        return reasons, None
    try:
        import groom  # noqa: PLC0415 - only a starving firing reads the holding lane
        knobs = groom.closing_tail_knobs(groom.load_config()[0])
        for source in sources:
            asps = groom.read_aspirations(source)
            held, _tails = groom.hold_reasons(asps, knobs)
            asp_of = {str(goal.get("id")): asp.get("id") for asp in asps
                      for goal in asp.get("goals") or [] if isinstance(goal, dict)}
            for gid, why in held.items():
                key = (source, gid)
                if key not in wanted:
                    continue
                waits = [w for w in why.get("waited_on_by") or ()
                         if groom.CITE_RE.match(str(w))][:BLOCKER_CITE_MAX]
                asp_id = str(asp_of.get(gid) or "")
                if waits:
                    reasons[key] = "NECESSITY blocker cites " + ",".join(waits)
                elif why.get("closing_tail") and groom.CITE_RE.match(asp_id):
                    reasons[key] = f"NECESSITY closing cites {asp_id}"
    except Exception as e:  # noqa: BLE001 - fewer promotes, never more; reported
        return reasons, f"necessity read raised {type(e).__name__}: {e}"
    return reasons, None


def _promote_candidate(goal_id, source, note):
    """candidate -> pending through the status-update path, which owns the
    §2 transition table and appends the §5 ledger row. Returns (rc, error).

    The row is stamped promoted_by=starvation-failsafe through the status
    write's ledger channel (g-353-166), so groom.py's promote cap can exclude
    these rows from a grooming budget.

    `note` rides the promote's progress_note companion, and the §5 row records
    it as evidence.progress_note (candidate_transition.append_ledger). It opens
    with the lane's prefix (FLEET_, WORKER_ or INTAKE_TRIGGER_PREFIX) and, on a
    §4 firing, carries the reason line _promote_reasons named. promote_check
    refuses a non-HIGH starvation promote whose note has neither a NECESSITY
    line nor the intake prefix (g-353-13767). It is NOT a ledger_evidence key:
    CALLER_EVIDENCE_KEYS is a closed list (promoted_by, cites).
    """
    # The companion is a DICT body key the CLI reads from the value argument
    # (aspirations.py cmd_update_goal: {"value", "ledger_evidence",
    # "progress_note"}); the wrapper passes a positional value through.
    body = {"value": "pending",
            "ledger_evidence": {"promoted_by": STARVATION_PROMOTED_BY},
            "progress_note": note}
    argv = ["aspirations-update-goal.sh", "--source", source, goal_id,
            "status", json.dumps(body)]
    try:
        _out, err, rc = _run_script(argv, timeout=60)
    except Exception as e:  # noqa: BLE001 — one failed write must not stop the batch
        return -1, f"{type(e).__name__}: {e}"
    return rc, (err or "").strip()[-300:]


def _shelved_goal_ids():
    """(goal ids the groomer shelved to tier 3, error or None). A supply pull takes
    a shelved candidate last (owner 2026-12-09: tier 3 is offered only when nothing
    unread or kept is left; groom.ledger_shelved). A failed read changes the order,
    never the bound, so it fails open to no shelf and is reported."""
    try:
        import groom  # noqa: PLC0415 - only a supply pull reads the ledger
        rows, _malformed = groom.read_promote_ledger()
        return set(groom.ledger_shelved(rows)), None
    except Exception as e:  # noqa: BLE001 - reported to the caller
        return set(), f"{type(e).__name__}: {e}"


def _park_post_cite(census_path, agent, now_utc):
    """(record, None) when this Body may cite its own park post for a supply pull,
    else (None, why). g-353-13772.

    The park writes PARK_POST_FILENAME beside the census it parked on, when it
    posted (body-manifest.py). A post licenses ONE pull: `pulled` names the goal it
    took. It must be this agent's board message from the groomer's supply window
    (groom.SUPPLY_PARK_MAX_AGE_HOURS), read from the id itself.
    """
    path = Path(census_path).parent / PARK_POST_FILENAME
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, "no park post recorded beside the census"
    except (OSError, ValueError) as e:
        return None, f"park post record unreadable: {type(e).__name__}"
    post = doc.get("msg_id") if isinstance(doc, dict) else None
    if not isinstance(post, str):
        return None, "park post record names no msg_id"
    pulled = doc.get("pulled")
    if pulled:
        took = pulled.get("goal_id") if isinstance(pulled, dict) else pulled
        return None, f"park post {post} already pulled {took}"
    import groom  # noqa: PLC0415 - the groomer's own supply window and id shape
    m = groom._MSG_AT_RE.match(post)
    if not m or m.group(3) != agent:
        return None, f"park post {post} is not a board message by {agent}"
    try:
        at = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return None, f"park post {post} carries no readable time"
    age_h = (now_utc - at).total_seconds() / 3600
    if not 0 <= age_h <= groom.SUPPLY_PARK_MAX_AGE_HOURS:
        return None, (f"park post {post} is {age_h:.1f} h old (a supply pull cites one "
                      f"from the last {groom.SUPPLY_PARK_MAX_AGE_HOURS} h)")
    return doc, None


def _supply_pull(candidates, census_path, agent):
    """(goal, info, record) for the ONE candidate a parked worker pulls when none
    names a need, citing its own park post; (None, info, None) when it pulls none.

    Owner 2026-12-18 (g-353-13772): a parked worker may pull a candidate if it cites
    its own "I'm parked" post as the reason. `candidates` are the ready ones this
    agent's workers can take, ordered unshelved first, then priority, then oldest.
    Each must pass groom.check_necessity for supply, the groomer's own test, so the
    two cannot disagree on what a supply promote is. `info` names the post (`cites`)
    and the reason line, or the `why` of no pull, and any shelf-read error.
    """
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    doc, why = _park_post_cite(census_path, agent, now_utc)
    if doc is None:
        return None, {"why": why}, None
    post = doc["msg_id"]
    info = {"cites": post}
    shelved, shelf_error = _shelved_goal_ids()
    if shelf_error:
        info["shelf_error"] = shelf_error
    import groom  # noqa: PLC0415
    ordered = sorted(candidates, key=lambda g: (
        _candidate_key(g)[1] in shelved,
        _PRIORITY_RANK.get(str(g.get("priority") or "").upper(), len(_PRIORITY_RANK)),
        str(g.get("created_at") or ""), _candidate_key(g)[1]))
    for g in ordered:
        try:
            groom.check_necessity(dict(g, id=_candidate_key(g)[1]), "supply", post, (),
                                  now=now_utc)
        except groom.GroomError:
            continue
        info.update({"goal_id": _candidate_key(g)[1],
                     "reason": f"NECESSITY supply cites {post}"})
        return g, info, doc
    info["why"] = f"no takeable candidate passes the supply test for {post}"
    return None, info, None


def _mark_park_post_pulled(census_path, doc, goal_id, source):
    """Spend the park post on its one pull BEFORE the write, so a crash or a failed
    write leaves one promote fewer, never one more. Returns an error, or None."""
    path = Path(census_path).parent / PARK_POST_FILENAME
    at = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(dict(doc, pulled={"goal_id": goal_id, "source": source,
                                                     "at": at})) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        return f"{type(e).__name__}: {e}"
    return None


def _pipeline_depth_tiered(args, ct, active, completed_ids, now, lwm):
    """§4 starvation fail-safe (goal-intake-management.md; B3, ).

    Deterministic, no LLM (I4). `executable` counts PENDING goals only: a
    candidate is not selector work, so counting it — as the flag-OFF path has
    since g-353-82 — would hide the exact starvation this branch must catch.
    `groomable` is FLEET-WIDE and uncooldowned (the g-353-62 review's remedy
    for §4): every candidate in an active aspiration, no affinity partition,
    no groom_touched_at cooldown.

      executable >= lwm                -> healthy, nothing promoted
      executable <  lwm, groomable > 0 -> promote the oldest promotable
          candidates that name a need (_promote_reasons: HIGH, waited on by an
          open goal, or the closing tail of a nearly done aspiration),
          min(auto_promote_batch, lwm - executable) of them, and flag
          starvation_promoted (metric (e): sustained firing = bug). A
          candidate whose own deferral or dependency leaves it unexecutable is
          not promoted — promoting it cannot end the starvation.
          None names a need -> nothing promoted, the same reading as no ready
          candidate (still starvation_promoted, never thin_pipeline): the idle
          ladder's grooming bite judges them and a worker parks and posts
          (g-353-13767). On a worker's own call (a fresh census, not pressured)
          it pulls ONE of them instead, citing that Body's own park post:
          NECESSITY supply, one pull per post (g-353-13772, _supply_pull).
      executable <  lwm, groomable == 0 -> thin_pipeline (legacy generation)

    I1 (fail open toward life): when the live read fails, or every promotion
    write fails, the result falls back to thin_pipeline with failsafe_error.
    """
    batch = ct.get("auto_promote_batch")
    if isinstance(batch, bool) or not isinstance(batch, int) or batch < 1:
        raise KeyError("candidate_tier.auto_promote_batch (a positive int)")

    executable = 0
    groomable = 0
    for asp in active:
        for g in asp.get("goals", []):
            status = g.get("status")
            if status == "candidate":
                groomable += 1
            elif status == "pending" and _ready(g, completed_ids, now):
                executable += 1

    # Per-worker park-time trigger (): a fresh select census replaces
    # the fleet-wide executable count with the rows THIS Body's walk kept, and the
    # promote is scoped to candidates this agent's workers can take. A stale,
    # unreadable or malformed census falls back to the fleet-wide count (today's
    # behaviour) and reports worker_census_error.
    scope = None
    census_error = None
    if getattr(args, "worker_census", None):
        scope, why = _worker_census_scope(args.worker_census,
                                          getattr(args, "agent", None), now)
        if scope is None:
            census_error = why
        else:
            executable = scope["kept"]

    result = {
        "subcommand": "pipeline-depth",
        "candidate_tier": "on",
        "flags": [],
        "executable_count": executable,
        "groomable_count": groomable,
        "threshold": lwm,
    }
    if scope is not None:
        result.update({"executable_source": "worker-census",
                       "worker_agent": scope["agent"], "census_age_s": scope["age_s"]})
    elif getattr(args, "worker_census", None):
        result["worker_census_error"] = census_error
    if executable >= lwm:
        result["summary"] = (f"pipeline-depth: healthy ({executable} executable, "
                             f"{groomable} groomable candidate(s))")
        return result

    live, err = _live_candidates()
    if live is None:
        result["flags"] = ["thin_pipeline"]
        result["failsafe_error"] = err
        result["summary"] = (f"pipeline-depth: thin ({executable} executable < {lwm}); "
                             f"starvation fail-safe could not read candidates — "
                             f"falling back to generation (I1)")
        return result
    # Same scope as the executable count: candidates of ACTIVE aspirations.
    # (source, id) because asp ids repeat across the world and agent queues.
    active_keys = {(a.get("source") or "world", a.get("id")) for a in active}
    live = [g for g in live
            if ((g.get("source") or "world"), g.get("asp_id")) in active_keys]
    # Per-worker scope (): only candidates this agent's worker Bodies
    # could take. A reducer-stamped candidate, or one routed to another agent, is
    # never promoted by a worker's park.
    if scope is not None:
        live = [g for g in live if _worker_takeable(g, scope["agent"])]
    result["groomable_count"] = groomable = len(live)  # the live read decides
    if groomable == 0:
        result["flags"] = ["thin_pipeline"]
        result["summary"] = (f"pipeline-depth: thin ({executable} executable < {lwm}, "
                             f"0 groomable candidates)")
        return result

    k = min(batch, lwm - executable)
    promotable = sorted(
        (g for g in live if _ready(g, completed_ids, now)),
        key=lambda g: (str(g.get("created_at") or ""),
                       str(g.get("goal_id") or g.get("id") or "")))
    # §3a ( constraint 4): the per-worker park trigger is NOT fleet
    # starvation and does not inherit the fleet-wide fail-safe's I1 exemption.
    # While intake pressure reads pressured, promote nothing non-HIGH (HIGH is
    # never parked, owner 2026-10-28). The fleet-wide path never reads pressure.
    pressured = _worker_pressure_pressured(now) if scope is not None else False
    if pressured:
        promotable = [g for g in promotable
                      if str(g.get("priority") or "").upper() == "HIGH"]
        if not promotable:
            result["flags"] = ["thin_pipeline"]
            result["intake_pressure"] = "pressured"
            result["summary"] = (f"pipeline-depth: starving ({executable} executable < {lwm}, "
                                 f"{groomable} groomable) but intake is pressured and no HIGH "
                                 f"candidate is takeable — nothing promoted (§3a)")
            return result
    #  (owner 2026-12-18): a pull into the committed work names its
    # reason category and citations. Only a candidate the fail-safe can name a
    # need for is promoted; the rest stay for the groomer.
    reasons, reason_error = _promote_reasons(promotable)
    if reason_error:
        result["necessity_error"] = reason_error
    ready = promotable
    reasoned = [g for g in promotable if _candidate_key(g) in reasons]
    unreasoned = len(promotable) - len(reasoned)
    result["unreasoned_count"] = unreasoned
    promotable = reasoned
    held = (f"; {unreasoned} ready candidate(s) name no need the fail-safe can measure "
            f"(HIGH, waited on, closing tail), so the groomer judges them" if unreasoned else "")
    picks = [(str(g.get("goal_id") or g.get("id")), g.get("source") or "world")
             for g in promotable[:k]]
    #  (owner 2026-12-18): a parked worker with no reasoned candidate
    # pulls ONE, citing its own park post (NECESSITY supply). Only on a worker's
    # own call, never under §3a pressure, never on the fleet-wide path.
    supply_doc = None
    if scope is not None and not pressured and not picks and ready:
        pick, info, supply_doc = _supply_pull(
            [g for g in ready if _candidate_key(g) not in reasons],
            args.worker_census, scope["agent"])
        result["supply_pull"] = info
        if pick is None:
            held += f"; no supply pull: {info['why']}"
        else:
            key = _candidate_key(pick)
            reasons[key] = info["reason"]
            picks = [(key[1], key[0])]
            held = (f"; no ready candidate names a need the fail-safe can measure, so this "
                    f"parked worker pulls {key[1]} citing its park post {info['cites']}")
    result.update({"promotable_count": len(promotable), "promote_limit": k,
                   "promoted_by": STARVATION_PROMOTED_BY})
    if scope is not None:
        result["worker_trigger"] = f"worker-census, agent: {scope['agent']}"
    result["promote_reasons"] = {gid: reasons[(src, gid)] for gid, src in picks}

    if not getattr(args, "apply", False):
        result["flags"] = ["starvation_promoted"]
        result["would_promote"] = [gid for gid, _src in picks]
        result["summary"] = (f"pipeline-depth: starving ({executable} executable < {lwm}, "
                             f"{groomable} groomable) — would promote {len(picks)} "
                             f"(dry run; pass --apply){held}")
        return result

    if supply_doc is not None:
        mark_error = _mark_park_post_pulled(args.worker_census, supply_doc, *picks[0])
        if mark_error:
            result["supply_pull"]["mark_error"] = mark_error
            picks, result["promote_reasons"] = [], {}
            held = f"; the park post could not be spent ({mark_error}), so nothing is pulled"

    promoted, failed = [], []
    trigger = result.get("worker_trigger")
    lead = (f"{WORKER_TRIGGER_PREFIX}: {trigger}" if trigger
            else f"{FLEET_TRIGGER_PREFIX}: {executable} executable < {lwm}")
    for gid, src in picks:
        rc, perr = _promote_candidate(gid, src, f"{lead}\n{reasons[(src, gid)]}")
        if rc == 0:
            promoted.append(gid)
        else:
            failed.append({"goal_id": gid, "source": src, "rc": rc, "error": perr})
    result["promoted"] = promoted
    if failed:
        result["promote_failed"] = failed
    decision = {
        "subcommand": "pipeline-depth",
        "promoted_by": STARVATION_PROMOTED_BY,
        "executable": executable, "threshold": lwm, "groomable": groomable,
        "promote_limit": k, "promoted": promoted,
        "failed": [f["goal_id"] for f in failed],
        "reasons": result["promote_reasons"],
        "unreasoned": result["unreasoned_count"],
    }
    if scope is not None:
        decision["trigger"] = trigger
    if "supply_pull" in result:
        decision["supply"] = result["supply_pull"]
    log_script_decision("precheck-eval", decision)
    if picks and not promoted:
        result["flags"] = ["thin_pipeline"]
        result["failsafe_error"] = f"all {len(picks)} promotion write(s) failed"
        result["summary"] = (f"pipeline-depth: thin ({executable} executable < {lwm}); "
                             f"every starvation promote failed — falling back to "
                             f"generation (I1)")
        return result
    result["flags"] = ["starvation_promoted"]
    result["summary"] = (f"pipeline-depth: starving ({executable} executable < {lwm}, "
                         f"{groomable} groomable) — promoted {len(promoted)} of "
                         f"{len(picks)} (limit {k}){held}")
    return result


def _grooming_declined():
    """True only when configuration declines the grooming-skill load ().

    The candidate-intake lane is the deterministic intake an embedded Mind
    needs BECAUSE its grooming skill phase is declined by configuration
    (ITERATION_OPEN_PRECHECK_SKILL=skip, iteration-open.py's own policy read —
    same name, same spelling, `.strip().lower() == "skip"`). In a world that
    DOES groom, groom.py is the mover and this lane must stay out of its
    budget entirely (owner 2026-11-13: "make it harder to move things from
    candidates into goals"). A missing or other value reads as NOT declined:
    the lane is the conservative direction, so an unreadable policy keeps it
    off rather than promoting into a grooming world.
    """
    return (os.environ.get("ITERATION_OPEN_PRECHECK_SKILL") or "").strip().lower() == "skip"


def cmd_candidate_intake(args, config, compact):
    """Deterministic candidate intake above the low-water-mark (,
    gated by g-353-13754; the gate carried onto main by g-353-13767).

    The §4 starvation fail-safe only promotes while `executable < lwm`; an
    agent (or an embedded Mind) holding at least lwm executable goals reads
    `healthy` and its candidate tier never moves. Their mover is `groom.py` —
    but an embedded Mind declines the grooming skill phase with
    ITERATION_OPEN_PRECHECK_SKILL=skip, so nothing else calls it. This lane is
    the deterministic intake that path leaves: promote the OLDEST READY
    candidates to pending, bounded by `auto_promote_batch`, no LLM verdict (I4).

    THE GATE (g-353-13754): the lane runs ONLY where the grooming path is
    absent — `_grooming_declined()` (the skip policy above) must be true, and
    `candidate_tier` must be ON. In a world that grooms it reports candidates
    and promotes NOTHING (owner 2026-11-13). Ungated, it promoted 5 of the
    oldest candidates on every iteration of every agent: 301 promotes with no
    reason in the 24 h to 2026-12-18 (g-353-13767). Even where it runs, §3a
    intake pressure binds it: while pressured it promotes nothing non-HIGH (the
    same rule as the per-worker park trigger, g-353-13743 constraint 4 — this
    lane has no starvation test and so inherits no I1 exemption). Every promote
    carries the INTAKE_TRIGGER_PREFIX line, so groom.py's cap, promote_check and
    goal-flow-report can split intake-lane firings from §4's.

    It is NOT a second starvation signal: the promote rides the SAME
    `starvation-failsafe` promoter and the SAME `_promote_candidate` status-write
    path as §4, so the §5 ledger row is stamped `promoted_by=starvation-failsafe`
    (the only sanctioned deterministic promoter — `promote_check` refuses any other)
    and `groom.py`'s cap excludes it (UNCAPPED_PROMOTERS). Metric (e) still reads
    the §4 `starvation_promoted` flag alone; this lane raises its OWN flag,
    `candidate_intake_promoted`, which no mandated-action roster pins.

    Fail-open toward life (I1), matching §4: an unreadable candidate read, a bad
    batch, or a failed write is reported, never raised; a partial success promotes
    what it can and lists the rest.
    """
    ct = _candidate_tier_on(config)
    if ct is None:
        return {
            "subcommand": "candidate-intake",
            "candidate_tier": "off",
            "flags": [],
            "summary": "candidate-intake: candidate_tier OFF — no intake (kill switch)",
        }

    if not _grooming_declined():
        # A grooming world: groom.py owns candidate movement; this lane stays out.
        return {
            "subcommand": "candidate-intake",
            "candidate_tier": "on",
            "grooming": "present",
            "flags": [],
            "would_promote": [],
            "summary": ("candidate-intake: grooming path present "
                        "(ITERATION_OPEN_PRECHECK_SKILL unset) — no intake in a "
                        "grooming world (g-353-13754)"),
        }

    batch = ct.get("auto_promote_batch")
    if isinstance(batch, bool) or not isinstance(batch, int) or batch < 1:
        raise KeyError("candidate_tier.auto_promote_batch (a positive int)")

    now = _now()
    active = _active_aspirations(compact)
    completed_ids = set()
    for asp in active:
        for g in asp.get("goals", []):
            if g.get("status") == "completed":
                completed_ids.add(g.get("id"))

    result = {
        "subcommand": "candidate-intake",
        "candidate_tier": "on",
        "grooming": "declined",
        "flags": [],
        "batch": batch,
    }

    live, err = _live_candidates()
    if live is None:
        result["failsafe_error"] = err
        result["summary"] = f"candidate-intake: could not read candidates — {err} (I1)"
        return result

    # Only candidates of ACTIVE aspirations (same scope as §4: (source, id), since
    # asp ids repeat across the world and agent queues).
    active_keys = {(a.get("source") or "world", a.get("id")) for a in active}
    live = [g for g in live
            if ((g.get("source") or "world"), g.get("asp_id")) in active_keys]
    result["candidate_count"] = len(live)

    promotable = sorted(
        (g for g in live if _ready(g, completed_ids, now)),
        key=lambda g: (str(g.get("created_at") or ""),
                       str(g.get("goal_id") or g.get("id") or "")))
    result["promotable_count"] = len(promotable)

    # §3a (): no starvation test, so no I1 exemption — while intake
    # pressure reads pressured, promote nothing non-HIGH (HIGH is never parked,
    # owner 2026-10-28). Same rule as the per-worker park trigger.
    pressured = _worker_pressure_pressured(now)
    if pressured:
        promotable = [g for g in promotable
                      if str(g.get("priority") or "").upper() == "HIGH"]
        result["intake_pressure"] = "pressured"

    picks = [(str(g.get("goal_id") or g.get("id")), g.get("source") or "world")
             for g in promotable[:batch]]
    result["promote_limit"] = len(picks)

    if not picks:
        if pressured:
            result["summary"] = (f"candidate-intake: pressured, nothing non-HIGH to "
                                 f"promote ({len(live)} candidate(s)) — nothing promoted (§3a)")
        else:
            result["summary"] = (f"candidate-intake: no promotable candidate "
                                 f"({len(live)} candidate(s), {result['promotable_count']} ready)")
        return result

    if not getattr(args, "apply", False):
        result["flags"] = ["candidate_intake_promoted"]
        result["would_promote"] = [gid for gid, _src in picks]
        result["summary"] = (f"candidate-intake: would promote {len(picks)} of "
                             f"{len(promotable)} ready candidate(s) (dry run; pass --apply)")
        return result

    promoted, failed = [], []
    note = f"{INTAKE_TRIGGER_PREFIX}: grooming declined, batch {batch}"
    for gid, src in picks:
        rc, perr = _promote_candidate(gid, src, note)
        if rc == 0:
            promoted.append(gid)
        else:
            failed.append({"goal_id": gid, "source": src, "rc": rc, "error": perr})
    result["promoted"] = promoted
    if failed:
        result["promote_failed"] = failed
    decision = {
        "subcommand": "candidate-intake",
        "promoted_by": STARVATION_PROMOTED_BY,
        "trigger": INTAKE_TRIGGER_PREFIX,
        "candidates": len(live), "promotable": len(promotable),
        "promote_limit": len(picks), "promoted": promoted,
        "failed": [f["goal_id"] for f in failed],
    }
    log_script_decision("precheck-eval", decision)
    if picks and not promoted:
        result["failsafe_error"] = f"all {len(picks)} promotion write(s) failed"
        result["summary"] = (f"candidate-intake: every intake promote failed "
                             f"({len(picks)} attempted) (I1)")
        return result
    result["flags"] = ["candidate_intake_promoted"]
    result["summary"] = (f"candidate-intake: promoted {len(promoted)} of {len(picks)} "
                         f"(limit {batch}; {result['promotable_count']} ready)")
    return result


# ─────────────────────────────────────────────────────────────────────────
# Phase 0.5.2 — Hypothesis pipeline health
# ─────────────────────────────────────────────────────────────────────────

def _pipeline_query(arg):
    """Call pipeline-read.sh and parse JSON output. Returns None on failure."""
    stdout, _stderr, rc = _run_script(["pipeline-read.sh"] + arg.split())
    if rc != 0 or not stdout.strip():
        return None
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        return None


def _days_since(ts_str):
    ts = _parse_iso(ts_str)
    if ts is None:
        return 99999
    return (_now() - ts).total_seconds() / 86400.0


def cmd_hypothesis_health(args, config, compact):
    """Flow check: fresh_discovered (<=7d) + resolvable_active > low-water-mark."""
    lwm = config.get("hypothesis_pipeline_low_water_mark")
    if lwm is None:
        raise KeyError("aspirations.yaml missing hypothesis_pipeline_low_water_mark")

    counts = _pipeline_query("--counts") or {}
    discovered = _pipeline_query("--stage discovered") or []
    active = _pipeline_query("--stage active") or []

    # Cognitive-horizon windows — single source: meta/cognitive-horizons.yaml
    # (BRD Gap 19 / ; rb-335 reader-consumes). Fail loud, no fallback.
    ch = _load_cognitive_horizons()
    fresh_days = ch["pipeline_windows"]["fresh_discovered_window_days"]
    short_win = ch["horizons"]["short"]["re_probe_window_hours"]
    long_win = ch["horizons"]["long"]["re_probe_window_hours"]

    fresh_discovered = [h for h in discovered if _days_since(h.get("formed_date")) <= fresh_days]

    now = _now()
    resolvable_active = []
    time_gated_active = []
    for h in active:
        horizon = h.get("horizon", "")
        formed = _parse_iso(h.get("formed_date"))
        # A future `resolves_no_earlier_than` floor OUTRANKS the horizon window —
        # the record states it cannot be resolved yet, whatever its horizon says.
        # Without this, a long-horizon record whose re-probe window elapsed counts
        # as resolvable while its own floor is months out, inflating `flowing`
        # against the low-water-mark (measured 2026-08-12: 140 of 311; ).
        # The field arrives BOTH date-only and datetime; `_parse_iso` handles both
        # and returns None on absent/garbage (the guard-420 None-guard), and a
        # date-only floor opens at 00:00 of that day (guard-2458) — same semantics
        # as goal-selector's `_parse_rne_dt`, the other consumer of this field.
        rne = _parse_iso(h.get("resolves_no_earlier_than"))
        if rne is not None and rne > now:
            time_gated_active.append(h)
        elif horizon in ("session", "micro"):
            resolvable_active.append(h)
        elif horizon == "short" and formed and formed + timedelta(hours=short_win) <= now:
            resolvable_active.append(h)
        elif horizon == "long" and formed and formed + timedelta(hours=long_win) <= now:
            resolvable_active.append(h)
        else:
            time_gated_active.append(h)

    flowing = len(fresh_discovered) + len(resolvable_active)
    flags = ["stalled_pipeline"] if flowing < lwm else []
    # `time_gated_active` is the COMPLEMENT of `resolvable_active` — the loop
    # above puts every active hypothesis in exactly one of the two — so it is the
    # denominator that makes `flowing` interpretable (guard-2298: print the
    # unfiltered population beside the filtered count). Without it a
    # `stalled_pipeline` flag cannot distinguish two states needing OPPOSITE
    # remedies: a genuinely EMPTY pipeline (generate more) from a FULL one whose
    # records all sit behind future `resolves_no_earlier_than` floors (generating
    # more is exactly wrong — it is already full and waiting). It was computed
    # every iteration and read by nothing but its own tests until .
    summary = (
        f"hypothesis-health: stalled ({flowing} flowing < {lwm}; "
        f"{len(time_gated_active)} active but time-gated)"
        if flags else f"hypothesis-health: healthy ({flowing} flowing; "
                     f"{len(fresh_discovered)} fresh, {len(resolvable_active)} resolvable, "
                     f"{len(time_gated_active)} time-gated)"
    )
    return {
        "subcommand": "hypothesis-health",
        "summary": summary,
        "flags": flags,
        "flowing_count": flowing,
        "fresh_discovered": len(fresh_discovered),
        "resolvable_active": len(resolvable_active),
        "time_gated_active": len(time_gated_active),
        "threshold": lwm,
        "counts": counts,
    }


# ─────────────────────────────────────────────────────────────────────────
# Phase 0.5.3 — Accuracy health gate
# ─────────────────────────────────────────────────────────────────────────

def cmd_accuracy(args, config, compact):
    """Flag when accuracy < critical_threshold with adequate sample.

    Type-segmented (g-001-96 / rb-268): when the daemon-computed meta carries
    `by_type`, the accuracy_low flag is based on the CALIBRATION-RELEVANT subset
    — all commitment types, i.e. everything EXCEPT `exploration` (designed-
    uncertain probes whose low hit-rate must not drag the gate; canonical
    incident g-001-84: aggregate 37.5% fired while high-conviction was 100% and
    every miss was an exploration/calibration designed-uncertain probe). When
    `by_type` is absent/empty (legacy pipeline meta), the flag falls back to the
    aggregate accuracy_pct (flag_basis="aggregate"). `by_confidence_band`
    (g-001-122 / rb-323) is passed through for surfacing WHERE overconfidence
    concentrates, independent of the flag basis.
    """
    crit = config.get("accuracy_critical_threshold")
    min_sample = config.get("accuracy_min_sample")
    if crit is None or min_sample is None:
        raise KeyError("aspirations.yaml missing accuracy_critical_threshold / accuracy_min_sample")

    data = _pipeline_query("--accuracy") or {}
    total = data.get("total_resolved", 0)
    pct = data.get("accuracy_pct", 0)
    by_strategy = data.get("by_strategy") or {}
    by_type = data.get("by_type") or {}
    by_confidence_band = data.get("by_confidence_band") or {}

    # Calibration-relevant basis: when by_type is present, the gate flags on the
    # commitment types only (exclude `exploration`). Otherwise fall back to the
    # aggregate (legacy meta lacking by_type).
    if by_type:
        cr_confirmed = sum(s.get("confirmed", 0) for t, s in by_type.items()
                           if t != "exploration" and isinstance(s, dict))
        cr_total = sum(s.get("total", 0) for t, s in by_type.items()
                       if t != "exploration" and isinstance(s, dict))
        cr_pct = round(cr_confirmed / cr_total * 100, 1) if cr_total > 0 else 0.0
        flag_basis = "calibration-relevant"
        flag_total, flag_pct = cr_total, cr_pct
    else:
        cr_total, cr_pct = 0, 0.0
        flag_basis = "aggregate"
        flag_total, flag_pct = total, pct

    flags = []
    worst = []
    if flag_total >= min_sample and flag_pct < (crit * 100):
        flags.append("accuracy_low")
        # "unlabeled" is the sentinel bin for records carrying no `strategy`
        # (), not an approach anyone chose — it is ~99% of the corpus,
        # so it clears the n>=3 floor by default and would crowd a genuinely
        # failing strategy out of the top-3 below. Excluded by name: naming the
        # absence of a label as the "worst strategy" is a category error.
        worst = [name for name, stats in by_strategy.items()
                 if name != "unlabeled"
                 and (stats or {}).get("pct", 100) < 40
                 and (stats or {}).get("total", 0) >= 3]

    summary = (
        f"accuracy: critical ({flag_pct}% < {crit*100}%, n={flag_total}, basis={flag_basis})"
        if flags else f"accuracy: healthy ({pct}% over {total} resolved, basis={flag_basis})"
    )
    return {
        "subcommand": "accuracy",
        "summary": summary,
        "flags": flags,
        "accuracy_pct": pct,
        "total_resolved": total,
        "confirmed": data.get("confirmed", 0),
        "worst_strategies": worst[:3],
        "threshold_pct": round(crit * 100, 1),
        "min_sample": min_sample,
        "flag_basis": flag_basis,
        "calibration_relevant_total": cr_total,
        "calibration_relevant_pct": cr_pct,
        "by_confidence_band": by_confidence_band,
    }


# ─────────────────────────────────────────────────────────────────────────
# Phase 0.5.4 — Consolidation health gate
# ─────────────────────────────────────────────────────────────────────────

def _consolidation_health():
    """consolidation-health.py, the home of the gate rule and its thresholds."""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location(
        "_consolidation_health", Path(__file__).resolve().parent / "consolidation-health.py")
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def cmd_consolidation(args, config, compact):
    """Portfolio-level completion-ratio rollup. Flags low avg or stalled asps.
    `shallow_portfolio` is the gap-analysis consolidation gate and near-complete is
    consolidation_health.near_complete_threshold, both read through
    consolidation-health.py so the three gate sites share one rule."""
    active = _active_aspirations(compact)
    if not active:
        return {
            "subcommand": "consolidation",
            "summary": "consolidation: no active aspirations",
            "flags": [],
            "active_count": 0,
        }

    ch = _consolidation_health()
    near_t = ch._load_thresholds()[0]
    ratios = []
    stalled_detail = []
    near_complete = 0
    # "tracked" here EXCLUDES skipped/expired/decomposed but counts superseded —
    # a denominator distinct from the scorer's ABANDONED set, so it needs the
    # per-status census to fold evicted goals back in (B9-deep).
    _TRACKED_EXCL = frozenset({"skipped", "expired", "decomposed"})
    for asp in active:
        tracked_n, completed_n = effective_counts(
            asp, exclude_statuses=_TRACKED_EXCL, include_recurring=True)
        if not tracked_n:
            continue
        ratio = completed_n / tracked_n
        ratios.append(ratio)
        sessions_active = asp.get("sessions_active", 0)
        if ratio < 0.15 and sessions_active > 2:
            stalled_detail.append({
                "asp_id": asp.get("id"),
                "title": asp.get("title"),
                "completion": f"{completed_n}/{tracked_n}",
                "sessions_active": sessions_active,
            })
        if ratio >= near_t:
            near_complete += 1

    avg = sum(ratios) / len(ratios) if ratios else 0.0

    flags = []
    if ch.gate_refuses(len(active), avg, ch._load_gates()["gap-analysis"]):
        flags.append("shallow_portfolio")
    if stalled_detail:
        flags.append("stalled_aspirations")

    summary_bits = [f"avg={round(avg, 2)}", f"near_complete={near_complete}", f"stalled={len(stalled_detail)}"]
    summary = (
        f"consolidation: warn ({', '.join(summary_bits)})"
        if flags else f"consolidation: healthy ({', '.join(summary_bits)})"
    )
    return {
        "subcommand": "consolidation",
        "summary": summary,
        "flags": flags,
        "avg_completion": round(avg, 3),
        "near_complete": near_complete,
        "stalled_count": len(stalled_detail),
        "stalled": stalled_detail,
        "active_count": len(active),
    }


# ─────────────────────────────────────────────────────────────────────────
# Phase 0.5c — Unproductive cycle detection
# ─────────────────────────────────────────────────────────────────────────

def _has_recent_reports(asp_id, recent_goals, age_days, source=None):
    """Whether any agents/<agent>/temp/*.md was filed within
    `age_days` for this aspiration or any of its `recent_goals`. Filename
    substring match against aspiration id OR goal id. Walks every agent's
    temp/ dir under PROJECT_ROOT/agents/ (N-agent safe — not
    hardcoded to alpha/bravo; Phase 2.5.D layout). Briefings moved reports/
    -> temp/ in the file-model normalization; reports/ was abolished 2026-06-02.

    Also counts an experience record named for one of `recent_goals`
    (agents/<agent>/experience/exp-<goal-id>[-slug].md) -- the per-goal
    learning artifact the temp-only scan never saw. Goal ids are per-queue
    (guard-6492): unless `source == "world"` only the bound agent's
    experience/ is scanned; a world goal can be executed by any agent, so
    every agent's is.

    Origin: g-115-188. The cycle detector's zero_learning_velocity branch
    flagged actively-shipping aspirations that produced reports/commits but
    sparse rb/guard/tree encoding (n=2 evidence: g-242-07 + g-248-51 closure
    reports). Reports are substantive learning artifacts; counting them
    suppresses the false positive.
    """
    if age_days <= 0:
        return False
    cutoff = _now() - timedelta(days=age_days)
    recent_ids = {g.get("id", "").lower() for g in recent_goals if g.get("id")}
    asp_lc = (asp_id or "").lower()
    if not asp_lc and not recent_ids:
        return False
    # Phase 2.5.D: agent dirs live under PROJECT_ROOT/agents/. Walk that
    # parent — falling back to a no-op iteration if the parent is missing
    # (fresh repo, test fixture without agents/ seeded).
    agents_parent = Path(PROJECT_ROOT) / "agents"
    if not agents_parent.is_dir():
        return False
    own_agent = AGENT_DIR.name if AGENT_DIR is not None else None
    for entry in agents_parent.iterdir():
        if not entry.is_dir():
            continue
        # Briefings activity: scan temp/ (the briefing home — file-model
        # normalization moved briefings reports/ -> temp/; reports/ was
        # abolished 2026-06-02, git history is its archive).
        for sub in ("temp",):
            scan_dir = entry / sub
            if not scan_dir.is_dir():
                continue
            for rpt in scan_dir.glob("*.md"):
                try:
                    mtime = datetime.fromtimestamp(rpt.stat().st_mtime)
                except OSError:
                    continue
                if mtime < cutoff:
                    continue
                name_lc = rpt.name.lower()
                if asp_lc and asp_lc in name_lc:
                    return True
                if any(gid and gid in name_lc for gid in recent_ids):
                    return True
        # Experience records. The name boundary is `exp-<id>` then end or '-',
        # so g-1-5 never claims exp-g-1-58-* (rb-3603: a counted subset misses
        # the classes whose output is another artifact).
        exp_dir = entry / "experience"
        if recent_ids and (source == "world" or entry.name == own_agent) and exp_dir.is_dir():
            for rec in exp_dir.glob("exp-*.md"):
                stem = rec.stem.lower()
                if not any(stem == "exp-" + gid or stem.startswith("exp-" + gid + "-")
                           for gid in recent_ids):
                    continue
                try:
                    if datetime.fromtimestamp(rec.stat().st_mtime) >= cutoff:
                        return True
                except OSError:
                    continue
    return False


# : a skipped goal that a PROBE or SWEEP filed as a condition report is a
# disposition, not a failed attempt. The probe retires it as skipped once the condition
# clears (its own note says no investigation was performed), or a Body skips a sweep's
# re-filed false flag as moot. A Body that claimed one to judge it stamped started, which
# survives a release, so the never-attempted rule keeps the skip, and origin_signal, the
# field that names the producer, is stripped by the compact projection. title survives and
# each producer owns one fixed template, so the title carries the class: the same proxy as
# Unblock:/Residual:. One row per producer, with the window that earned it; add a row only
# when a flagged window held a member. test_condition_report_titles_name_their_producers
# pins each row to its producer's source.
_CONDITION_REPORT_TITLES = re.compile("|".join((
    # agent-watchdog GitDriftProbe.  2026-11-27T11:47:  + .
    r"Investigate: git/capacity drift on ",
    # agent-watchdog Body-hold probe.  2026-11-24 window (recheck on ). Its title
    # became one goal per holder Body in 34b89b6c10 (, 2026-12-07); a box still on the
    # older template files the first shape, so the row keeps both.
    r"Investigate: Body \S+ (?:has held \S+ for \d+ h|holds \d+ goal\(s\) past the \S+ h cap) with a live carrier",
    # completed-not-committed-sweep tier 2.  2026-11-27T10:55:  + .
    # Since 2026-12-11 (goal-title standard) its title is "Investigate: <flagged goal's title>"
    # + STRANDED_TITLE_TAIL, or STRANDED_TITLE_BARE; goals filed before then carry the first
    # shape, so the row keeps both.
    r"Investigate: g-[\w-]+ closed completed but its commit is stranded on an unmerged branch",
    r"Investigate: (?:.+ — stranded, PR unmerged|stranded commit, unmerged PR)$",
)))


def _close_key(goal):
    """cmd_cycles window order: close time, oldest first. A goal with no
    completed_at sorts before every dated one, and sorted() is stable, so
    undated goals keep store order among themselves (a compact built before the
    daemon carried the key is undated throughout and orders as it did). The
    field is the status writer's clock, event time except on backfilled rows
    (guard-2613); goals stamped in the same second keep store order."""
    stamp = goal.get("completed_at")
    return stamp if isinstance(stamp, str) else ""


def cmd_cycles(args, config, compact):
    """Detect repeated_failure or zero_learning_velocity cycles per aspiration."""
    cycle_cfg = config.get("cycle_detection") or {}
    lookback = cycle_cfg.get("lookback_window", 3)
    report_age_days = cycle_cfg.get("report_signal_age_days", 7)

    active = _active_aspirations(compact)
    cycles = []

    for asp in active:
        goals = asp.get("goals", [])
        resolved = [g for g in goals if g.get("status") in ("completed", "skipped")]
        #  (session 61,  false-positive): skipped auto-Unblock
        # goals filed by defer-gate's capability-gate keyword false-positives
        # (e.g.,  "Unblock: run for " matched 'processor';
        #  "Unblock: prefix for " matched 'prefix' against an
        # unrelated config-tune row) should not pollute repeated_failure
        # detection. The agent's correct rejection of misrouted auto-Unblocks
        # is not a failure pattern — it's defensive routing working as
        # designed. Genuine repeated failures of non-primitive work still
        # surface (Apply/Maintain/Investigate skips fall through unchanged).
        #
        #  (2026-05-27) REMOVED the  synthetic-tag branch
        # (`or "synthetic" in g.get("tags")`). It was DEAD in production: the
        # live compact projection (_COMPACT_GOAL_KEEP in
        # mind_api/src/endpoints/aspirations.py — the SSOT; the orphaned CLI
        # COMPACT_GOAL_KEEP copy was retired ) strips `tags`, so cmd_cycles
        # always saw g.get("tags") == None here and the branch never matched on
        # real compact data. The  "confirmed via simulation" used
        # hand-injected tags that bypassed the projection (false-confidence,
        # testSymmetry/ class). No production harm resulted from the
        # dead branch, because repeated_failure is ADVISORY and skip-by-design
        # FPs self-resolve via lookback-window churn (: "pushed migrated
        # trio out of lookback window; cycles clean"; rb-1320: "treat the cycle
        # flag as advisory noise"). Resurrecting the exclusion would require
        # carrying `tags` through the hot-path compact for every goal
        # (regenerated each iteration, consumed by 5+ systems) to protect a
        # near-extinct class (3 historical skipped wire-tests /600/602,
        # 0 active). Subtraction beats that permanent tax. The Unblock: branch
        # below STAYS — `title` survives the projection, so it is genuinely live.
        # Migration skip-by-design FPs () are a separate live concern;
        # if they recur, address with a dedicated mechanism, not tag-resurrection.
        # : also exclude NEVER-ATTEMPTED skips. A failure requires an
        # attempt — 96.5% of live skipped goals (109/113) carry no attempt marker
        # (they are WITHDRAWN: duplicate/superseded/obsolete/misrouted, skipped
        # straight from pending by a dedup sweep, never claimed). Only a skip that
        # WAS attempted (carries `started`, stamped at goal-CLAIM time by
        # aspirations_write.py) is genuine failure evidence. Without this a dedup
        # sweep in ANY active aspiration trips a phantom repeated_failure (it did
        # on ). `started` survives the compact projection (it is in
        # _COMPACT_GOAL_KEEP), so cmd_cycles sees it here. A naive filter on
        # `started` ALONE was reverted under  because `started` had no
        # writer then — genuine failures also lacked it; making it truthful at
        # claim time () is the prerequisite that makes this exclusion
        # safe. test_never_attempted_skips_no_cycle + the (now `started`-carrying)
        # genuine tests pin both directions.
        # : `Residual:` carriers (residual-work gate ) are
        # skipped as MOOT after a worker claims them to judge, so they carry
        # `started` and pass the rule above. Same title-prefix proxy as
        # `Unblock:`: `title` survives the projection, `origin_signal` does not.
        # : a probe's or sweep's condition-report skips, same reasoning,
        # keyed on the producer's title template (_CONDITION_REPORT_TITLES).
        resolved = [
            g for g in resolved
            if not (
                g.get("status") == "skipped"
                and (
                    (g.get("title") or "").strip().startswith(("Unblock:", "Residual:"))
                    or _CONDITION_REPORT_TITLES.match((g.get("title") or "").strip())
                    or not g.get("started")
                )
            )
        ]
        #  (2026-07-16, zeta): exclude recurring goals from the window.
        # Recurring cadence goals (e.g. "Reflect and journal", "Review and resolve
        # hypotheses") re-resolve perpetually by design, share one category within
        # their aspiration, are NOT primitive-prefixed (so the all_primitives
        # suppression below never catches them), and their routine closes produce
        # rb/tree encodings only sometimes — so a recurring-heavy stretch
        # systematically false-positives as zero_learning_velocity (fired 07-15 on
        # a g-001-* routine-close run while the session's overall deep ratio was
        # 69%). Recurring-goal pathology (staleness, cargo-cult closes) has its own
        # dedicated detector (cargo-cult-detector.py via recurring-close.sh) — this
        # cycle detector owns non-recurring learning-intent goals. `recurring` is
        # in _COMPACT_GOAL_KEEP (verified live, not a  dead-branch field);
        # the completion_ratio block below already relies on it the same way.
        resolved = [g for g in resolved if not g.get("recurring")]
        #  (2026-07-14, zeta) — WHY THERE IS NO never-attempted FILTER HERE,
        # and what a future agent must build FIRST before adding one.
        #
        # This detector treats `skipped` as failure evidence. It is not: a skip can
        # be WITHDRAWN work (byte-identical duplicate, superseded, obsolete,
        # misrouted) which was never attempted at all. A failure requires an attempt.
        # Canonical incident: alpha overrode the (correct) duplication gate 3x with
        # one boilerplate justification, landing 3 byte-identical Pearl P3-4 goals
        # (/46/47); the dupes were correctly dedup-skipped 4 min later,
        # never claimed. Those 3 skips filled this lookback window and tripped
        # repeated_failure on  — the team's PRIMARY strategic aspiration —
        # auto-filing a phantom Investigate that pulled an agent off strategic work.
        #
        # CORRECTION (-t, same day): the paragraph that stood here was
        # WRONG on its central claim, and the error is instructive enough to keep.
        # It asserted that `started` "has NO WRITER on the goal path — nothing sets
        # it when a goal is claimed or executed," and inferred that from a grep that
        # came back empty. The grep was empty because it searched for a HARDCODED
        # writer. The real writer was the LLM: aspirations-loop-digest.md Phase 4
        # instructed "aspirations-update-goal.sh status in-progress; started today",
        # which reaches the field through the GENERIC setter and so matches no
        # field-specific grep. Measured across 1695 live goals: 527 (31.1%) carried
        # `started`, with 122 written that very month — not the "~4 legacy records"
        # the old comment claimed. (The 4-of-119 figure was true of SKIPPED goals
        # only, and generalizing it to the whole corpus is what produced the false
        # conclusion.) An empty confirming grep is not proof of absence.
        #
        # So `started` was never a field without a writer; it was a field with an
        # HONOR-SYSTEM writer that drifted to 31% — and honor-system writes are
        # exactly what this framework keeps having to move into bash (loop_state:
        # /05/06, , ).
        #
        # AS OF -t the daemon claim endpoint writes it:
        # aspirations_write.py claim() does `goal.setdefault("started", _claim_ts)`
        # beside claimed_by/claimed_at. It is now script-enforced at the one place a
        # goal is actually attempted, costs zero hot-path tax (`started` was already
        # in _COMPACT_GOAL_KEEP), and setdefault preserves first-attempt semantics
        # across release/re-claim and stale-claim take-back.
        #
        # THE never-attempted FILTER STILL CANNOT LAND HERE — but for a different
        # reason than the old comment gave. It is no longer "there is no marker";
        # it is COVERAGE: 1168 legacy goals pre-date the writer and carry no
        # `started`. A naive `exclude skips lacking started` would classify every
        # one of them as never-attempted and DELETE genuine repeated-failure
        # detection — precisely the trap that caught the  author, stopped
        # only by test_genuine_repeated_failure_still_detected + the 
        # synthetic-skip test (both of which model real goals as having no
        # `started`, which was correct for pre-fix data and is now the thing to
        # migrate). The filter therefore needs a CUTOVER: apply it only to goals
        # created after the claim-writer landed. That is its own goal; file it once
        # coverage has accumulated.
        #
        # (`claimed_by` remains the other candidate marker and remains projected
        # AWAY by _COMPACT_GOAL_KEEP — carrying it would cost the same hot-path tax
        # that correctly killed tag-resurrection above. `started` wins precisely
        # because it is already on the hot path.)
        #
        # This is also WHY the two exclusions that DO exist here (the Unblock:
        # title-prefix above, the removed synthetic-tag branch) are both hacks:
        # every author hit the same missing datum and reached for a proxy.
        # Until the cutover lands, repeated_failure stays ADVISORY (rb-1320) —
        # believe it only after checking whether the window's skips were ever
        # actually attempted.
        # : a closer can record why it skipped (goal.skip_kind, the
        # closed set _goal_fields.SKIP_KINDS). Any kind but 'failed' says the skip
        # was a disposition, such as an approved backlog triage or a premise that
        # no longer holds, so it is dropped here, before the slice, and the window
        # refills with older closes. No kind, 'failed' and any value outside the
        # set keep counting. skip_kind rides the compact keep-set; without that
        # this would be a dead branch ().
        resolved = [
            g for g in resolved
            if not (
                g.get("status") == "skipped"
                and isinstance(g.get("skip_kind"), str)
                and g["skip_kind"] in NON_FAILURE_SKIP_KINDS
            )
        ]
        if len(resolved) < lookback:
            continue
        recent = sorted(resolved, key=_close_key)[-lookback:]

        skipped = [g for g in recent if g.get("status") == "skipped"]
        cycle_reason = None
        if len(skipped) >= lookback - 1:
            cycle_reason = "repeated_failure"
        else:
            cats = {g.get("category") for g in recent}
            if len(cats) == 1:
                #  (session-58): suppress zero_learning_velocity when all
                # recent goals are Cognitive Primitives (Unblock/Maintain/Idea/
                # Investigate).  (session-59): added Apply: — same class
                # (planner→implementer handoff per aspirations-spark, or self-
                # applied tactical correction).  (session-60): added
                # Batch: — auto-filed by cargo-cult-detector.py for recurring-
                # interval recalibration; same tactical-correction shape as
                # Maintain. Primitives are tactical corrections and meta-
                # diagnostics — they produce tree_nodes/rb/guardrails artifacts
                # only sometimes (Investigate/Idea occasionally, Apply/Unblock/
                # Maintain/Batch rarely by design — they produce commits or
                # framework-state mutations). compute_learning_velocity() counts
                # only those 4 artifact categories, so primitive-heavy windows
                # systematically false-positive as zero-velocity. The signal
                # belongs on goals intended to produce learning, not on
                # corrective primitives.
                all_primitives = all(
                    (g.get("title") or "").strip().startswith(PRIMITIVE_PREFIXES)
                    for g in recent
                )
                if not all_primitives:
                    #  (rb-3820, diagnosed by ): all-product
                    # windows are velocity-blind by construction — their
                    # deliverables are sibling product-repo commits, which none
                    # of compute_learning_velocity's five counters can see
                    # (rb + guard + sig + tree + framework scripts/conventions
                    # per rb-803). A stretch of product Fix-closes therefore
                    # false-positives zero_learning_velocity until a
                    # batch-encoding goal lands framework-side artifacts
                    # (canonical:  flagged during Vinheim/Lodestar
                    # closes, velocity 0->1.0 only after  encoded).
                    # Suppress when EVERY window goal carries
                    # work_class == "product": strict all() mirrors
                    # all_primitives, keeps the detector fully live for mixed
                    # and framework windows, and legacy goals missing
                    # work_class fail the equality so their behavior is
                    # unchanged (safe-cutover semantics per -t).
                    # work_class is in _COMPACT_GOAL_KEEP (added ,
                    # both copies) — without that this check would be a dead
                    # branch ( class). Placed BEFORE the trajectory
                    # probe: also saves the 60s subprocess on product windows.
                    # Attribution option (a) — scanning sibling product repos
                    # by goal-id — was rejected as box-DEPENDENT: repo
                    # presence varies per box, so the flag would still fire on
                    # boxes lacking the repo (worse than suppression, which
                    # reads only the shared store and is box-consistent).
                    all_product = all(
                        g.get("work_class") == "product" for g in recent
                    )
                    if all_product:
                        continue

                    # Record-level opt-out, the contract aspiration-trajectory.py
                    # applies to its plateau flags: a queue whose normal operating
                    # point is ~0 learning velocity (an inbox or upkeep aspiration)
                    # carries plateau_exempt: true. Strict boolean -- a truthy string
                    # keeps detection ON. Only this velocity branch honours it;
                    # repeated_failure is not a velocity signal. Aspiration-level
                    # keys survive the compact projection (only goal keys are
                    # filtered), so unlike a goal tag this is not a dead branch.
                    if asp.get("plateau_exempt") is True:
                        continue

                    # : completion-ratio gate. A near-complete
                    # aspiration consolidating its final goals will
                    # naturally have all recent goals in the same
                    # category — that's the convergence shape of healthy
                    # consolidate-before-expand, not unproductive cycling.
                    # Suppress the velocity probe when completion_ratio >=
                    # completion_ratio_suppress (default 0.8).
                    non_recurring = [g for g in goals if not g.get("recurring")]
                    completed = [g for g in non_recurring if g.get("status") == "completed"]
                    completion_ratio = (
                        len(completed) / len(non_recurring) if non_recurring else 0.0
                    )
                    suppress_threshold = cycle_cfg.get("completion_ratio_suppress", 0.8)
                    if completion_ratio >= suppress_threshold:
                        continue

                    # Probe trajectory for velocity (fail-open: no trajectory → skip).
                    # 60s timeout — aspiration-trajectory.sh rglobs the full
                    # knowledge tree (~900+ .md files); 30s default tripped on
                    # cold OneDrive cache 2026-05-04 (precheck-eval cycles:error
                    # flag fired post-iter-17 compact resumption).
                    stdout, _e, rc = _run_script(
                        ["aspiration-trajectory.sh", asp.get("id", "")],
                        timeout=60,
                    )
                    if rc == 0:
                        try:
                            traj = json.loads(stdout)
                            if traj.get("current_velocity") == 0:
                                # : a window holding a credit-pending
                                # goal is UNSETTLED, not zero. A worker Body's
                                # rb/guard/tree writes land only when the reducer
                                # merges it, so the trajectory scores that goal 0
                                # by construction and lists it in
                                # credit_pending_goal_ids, while current_velocity
                                # is measured over the SETTLED goals -- which can
                                # all sit outside this window ( 2026-10-26:
                                # 4 of 5 completed goals pending, velocity read
                                # over 1 settled;  2026-11-03: all three
                                # window goals pending, the one settled goal
                                # older). Window-scoped, not aspiration-scoped: a
                                # pending goal OUTSIDE the lookback window does
                                # not exempt, and a settled window with zero
                                # artifacts still flags. Keyed on the goal id,
                                # which survives the compact projection
                                # (_COMPACT_GOAL_KEEP; rb-2346). A trajectory
                                # without the key reads as settled, so older
                                # output keeps its behavior.
                                pending_ids = traj.get("credit_pending_goal_ids") or []
                                window_unsettled = any(g.get("id") in pending_ids for g in recent)
                                # : trajectory.sh counts only rb/guard/
                                # tree-node encodings, not analytical reports.
                                # Suppress when <agent>/temp/*.md exist for
                                # this aspiration or its recent goals — those
                                # ARE substantive learning artifacts.
                                # (also counts an experience record named for a recent goal)
                                if not window_unsettled and not _has_recent_reports(
                                        asp.get("id"), recent, report_age_days,
                                        source=asp.get("source")):
                                    cycle_reason = "zero_learning_velocity"
                        except json.JSONDecodeError:
                            pass

        if cycle_reason:
            cycles.append({
                "aspiration_id": asp.get("id"),
                "title": asp.get("title"),
                "source": asp.get("source", "agent"),
                "reason": cycle_reason,
                "recent_goal_titles": [g.get("title", "")[:60] for g in recent],
                "category": recent[0].get("category"),
            })

    flags = ["cycles_detected"] if cycles else []
    summary = (
        f"cycles: {len(cycles)} detected"
        if cycles else "cycles: clean"
    )
    return {
        "subcommand": "cycles",
        "summary": summary,
        "flags": flags,
        "cycles": cycles,
        "lookback_window": lookback,
    }


# ─────────────────────────────────────────────────────────────────────────
# Phase 0.5d — User-goal reclassification sweep
# ─────────────────────────────────────────────────────────────────────────

# Keyword match for the user-goals sweep. Stays in sync with
# .claude/rules/capability-before-user.md.
# Matched as a substring against the lowercased goal title (see cmd_user_goals
# below): a [user]-only goal whose title contains any of these is flagged as
# agent-provisionable (the agent can self-service it — routing violation).
# Extended  (2026-07-08): the original 9-verb list was ~53% false-
# negative vs the 10% threshold (bravo  weekly classifier review) —
# common fleet close-verbs (sweep/resolve/review/reflect/encode/audit/...) were
# missed. "verify" -> "verif" so the stem also substring-matches
# verified/verification/verifying (the single most-common fleet close-verb,
# previously unmatched because "verify" is not a substring of "verified").
# NOTE: "form" was in the proposed set but is DELIBERATELY OMITTED — as a bare
# substring it matches platform/information/performance/format/transform/formal
# (high false-positive rate); safely adding it requires word-prefix (stem-token)
# matching instead of substring — deferred as a follow-up (the pending queue
# already carries matching-related work). The verbs kept below are all
# distinctive substrings (low FP); "fix" carries a minor prefix/suffix FP
# accepted as low-harm (this sweep only surfaces candidates).
AGENT_ACTION_KEYWORDS = [
    "deploy", "commit", "script", "test", "analyze",
    "run", "check", "verif", "monitor",
    "sweep", "fix", "resolve", "review", "reflect", "generate",
    "encode", "replay", "drain", "evict", "audit", "reconcil",
]


def cmd_user_goals(args, config, compact):
    """Scan active aspirations for [user]-only goals that the agent can handle."""
    active = _active_aspirations(compact)
    candidates = []
    deliberate_kept = []  # : owner-kept goals, REPORTED under their own key
    cap = 5

    for asp in active:
        if len(candidates) >= cap:
            break
        for g in asp.get("goals", []):
            if len(candidates) >= cap:
                break
            # +candidate — §11b/ (world/conventions/goal-intake-management.md):
            # the user-goals lane never surfaced a candidate without this.
            if g.get("status") not in ("pending", "candidate"):
                continue
            participants = g.get("participants") or []
            if participants != ["user"]:
                continue  # [agent,user] collaborative goals stay (eligibility filter — not a gate firing)
            # : origin_signal is PROVENANCE (who asked for the WORK), not
            # who the goal is assigned to (). A goal whose origin_signal is
            # user_directive/user-directed was routed BY the user on purpose (e.g. the
            # participants:[user] park signal,  ); the keyword lane
            # flagged such owner-kept goals every iteration fleet-wide while the
            # sibling audit (audit-user-to-agent.py) declined the same goals. SSOT
            # predicate in _deliberate_user_routing.py — one definition, both consumers.
            deliberate = is_deliberate_user_goal(g)
            title = (g.get("title") or "").lower()
            reason = None
            matched_kw = None
            if g.get("skill"):
                skill_path = Path(PROJECT_ROOT) / ".claude" / "skills" / g["skill"] / "SKILL.md"
                if skill_path.exists():
                    reason = f"skill '{g['skill']}' exists"
                    matched_kw = f"skill:{g['skill']}"
            if reason is None:
                for kw in AGENT_ACTION_KEYWORDS:
                    if kw in title:
                        reason = f"title contains agent-action keyword '{kw}'"
                        matched_kw = f"keyword:{kw}"
                        break
            # gate_id MUST match core/config/gates.yaml id.
            if deliberate:
                # Report, never a silent skip: a silent skip is indistinguishable
                # from a clean sweep (audit-user-to-agent.py's own rationale,
                # ). The gate log still records the lane pass.
                _gate_log(
                    "agent-action-keywords",
                    "pass",
                    caller=f"precheck-eval.py:cmd_user_goals goal={g.get('id')}",
                    trigger_matched=matched_kw,
                    payload=title[:200],
                    extra={"asp_id": asp.get("id"), "would_block": False,
                           "deliberate": True},
                )
                if reason:
                    deliberate_kept.append({
                        "goal_id": g.get("id"),
                        "title": g.get("title"),
                        "asp_id": asp.get("id"),
                        "source": asp.get("source", "agent"),
                        "kept_reason": (
                            f"origin_signal='{g.get('origin_signal')}' marks "
                            "user-directed routing; participant rewrite would "
                            "drop the owner's directive (g-115-6991; "
                            "g-115-349 class)"),
                        "would_have_flagged": reason,
                    })
                continue
            _gate_log(
                "agent-action-keywords",
                "block" if reason else "pass",
                caller=f"precheck-eval.py:cmd_user_goals goal={g.get('id')}",
                trigger_matched=matched_kw,
                payload=title[:200],
                extra={"asp_id": asp.get("id"), "would_block": bool(reason)},
            )
            if reason:
                candidates.append({
                    "goal_id": g.get("id"),
                    "title": g.get("title"),
                    "asp_id": asp.get("id"),
                    "source": asp.get("source", "agent"),
                    "reclassify_reason": reason,
                })

    flags = ["reclassifiable_user_goals"] if candidates else []
    if deliberate_kept:
        # Tagged report, never a silent skip — see the deliberate branch above.
        summary = (
            f"user-goals: {len(candidates)} candidate(s) for reclassification; "
            f"{len(deliberate_kept)} owner-kept (deliberate routing, left alone)"
        )
    else:
        summary = (
            f"user-goals: {len(candidates)} candidate(s) for reclassification"
            if candidates else "user-goals: clean"
        )
    return {
        "subcommand": "user-goals",
        "summary": summary,
        "flags": flags,
        "candidates": candidates,
        "deliberate_kept": deliberate_kept,
        "cap": cap,
    }


# ─────────────────────────────────────────────────────────────────────────
# Phase 0.5.x — temp/ accumulation pressure (file-model normalization Phase 5)
# ─────────────────────────────────────────────────────────────────────────

# Drain-action goal title template markers + positive-signature matcher now live
# in the shared SSOT module core/scripts/_drain_title.py (imported at top), so BOTH
# this file's suggested_goal template/dedup AND goal-selector.py's
# _is_owner_scoped_goal key off the same constants and cannot drift
# (;  / rb-3452 "assert the mechanism, not the case").


# Hard scan cap for the full-depth footprint below. NOT a tuning knob: it is a
# COST bound. temp-drain-purge.sh measured 153,453 files under ONE scratch
# dir (npmci-probe/, worker-box local-only) — and that dir is not a git repo, so
# the clone-prune alone does not bound it. A precheck advisory runs every
# iteration and must never become an unbounded walk.
_FOOTPRINT_FILE_CAP = 50000


def _temp_footprint(temp_dir, file_cap=_FOOTPRINT_FILE_CAP):
    """Full-depth files+bytes under temp/, clone subtrees EXCLUDED, scan capped.

    REPORTED ONLY — this NEVER feeds a threshold, and the separation is the
    whole design (g-115-7121). Read `## WHY THIS DOES NOT REPLACE
    pressure_count` in cmd_temp_pressure before wiring it into one.

    WHY BYTES AND NOT JUST FILES: the count and the mass answer different
    questions and neither describes the problem alone — measured twice.
    guard-3260 (foxtrot, 2026-08-09): purging 484MB of 837MB moved the .json
    count only 1025 -> 1007, because the COUNT is dominated by small payloads
    while the BYTES are dominated by a few huge ones. g-115-7121 (alpha,
    2026-09-05): 811 depth-1 files carrying 368,237,093 B — a count of 811 says
    nothing about a third of a gigabyte.

    CLONE EXCLUSION uses Lane 3's OWN predicate, `(<dir>/.git).exists()`
    (temp-drain-purge.sh, `-e` so it catches both .git dirs and .git files
    for worktrees/submodules). Deliberately the same test, not a similar one:
    Lane 3 PRESERVES such dirs (unpushed-work guard g-115-3648), so they persist
    indefinitely and a recursive count that included them would be dominated by
    a subtree no lane will ever remove — the exact hazard g-115-7121 constraint
    (1) names. Pruned subtrees are counted and NAMED in `clone_dirs` rather than
    silently skipped.

    Fail-open by contract: any error returns what was gathered plus `error`, and
    the caller must never branch on it. `truncated` is reported so a capped scan
    is never mistaken for a whole one (guard-1760: a checker must not report
    what it declined to look at as complete).
    """
    fp = {"files": 0, "bytes": 0, "depth1_files": 0, "depth1_bytes": 0,
          "deeper_files": 0, "deeper_bytes": 0, "clone_dirs_excluded": 0,
          "clone_dirs": [], "truncated": False, "error": None}
    if temp_dir is None or not temp_dir.is_dir():
        return fp
    root_str = str(temp_dir)
    try:
        for dirpath, dirnames, filenames in os.walk(root_str, topdown=True):
            for d in list(dirnames):
                try:
                    if (Path(dirpath) / d / ".git").exists():
                        dirnames.remove(d)
                        fp["clone_dirs_excluded"] += 1
                        if len(fp["clone_dirs"]) < 20:
                            fp["clone_dirs"].append(
                                os.path.relpath(os.path.join(dirpath, d), root_str))
                except OSError:
                    continue
            at_root = os.path.abspath(dirpath) == os.path.abspath(root_str)
            for name in filenames:
                if fp["files"] >= file_cap:
                    fp["truncated"] = True
                    return fp
                try:
                    sz = os.path.getsize(os.path.join(dirpath, name))
                except OSError:
                    continue  # vanished mid-walk — temp/ is live
                fp["files"] += 1
                fp["bytes"] += sz
                if at_root:
                    fp["depth1_files"] += 1
                    fp["depth1_bytes"] += sz
                else:
                    fp["deeper_files"] += 1
                    fp["deeper_bytes"] += sz
    except Exception as e:  # fail open — an advisory must not break the loop
        fp["error"] = f"{type(e).__name__}: {e}"
    return fp


def cmd_temp_pressure(args, config, compact):
    """Count the bound agent's temp/ items awaiting review and flag
    accumulation pressure, so temp/ never becomes the new slush directory.

    temp/ is a staging area (core/config/conventions/temp-store.md): items
    accumulate there until /drain-temp reviews each one, routes it to its
    durable home or decides it is junk, and records the decision. This check
    counts the items no review has decided (top-level files of any suffix and
    folders, not in flight, outside drained/) and emits:
      - temp_pressure_warn  at >= warn_threshold   (visible nudge, no goal)
      - temp_drain_needed   at >= drain_threshold  (orchestrator files the
                                                    HIGH /drain-temp goal in
                                                    `suggested_goal`)
      - temp_drain_pending  at >= drain_threshold when an open drain goal
                            already exists (deduped — no second goal filed)
    Advisory like the sibling checks: this function never files the goal; the
    aspirations-precheck SKILL acts on `temp_drain_needed` + `suggested_goal`.
    """
    tp = config.get("temp_pressure") or {}
    warn_threshold = tp.get("warn_threshold")
    drain_threshold = tp.get("drain_goal_threshold")
    if warn_threshold is None or drain_threshold is None:
        raise KeyError(
            "aspirations.yaml missing temp_pressure."
            "{warn_threshold,drain_goal_threshold}")
    # drain_goal_max_age_hours DEFAULTS rather than raising, a deliberate
    # divergence from the two keys above: those gate goal FILING (no safe
    # default exists), while this one only gates ESCALATION of an
    # already-filed goal — a lagging config on a promoted box must degrade to
    # the pre-escalation behavior, not brick the whole temp-pressure check
    # (guard-4654 promotion-coupling class).
    drain_goal_max_age_h = tp.get("drain_goal_max_age_hours") or 48

    # WHAT IS COUNTED (user directive, 2026-10-05): the review's own population.
    # /drain-temp reviews EVERY top-level item in temp/ (files of any suffix and
    # folders alike) and nothing is deleted until a review has decided it
    # (core/scripts/temp_decisions.py). So pressure is the number of items with
    # no decision in force that are no longer in flight, taken from the SAME
    # function the review's census applies: metric and remedy cover one
    # population, so a drain moves the count (guard-5329, rb-2598). Excluded as
    # the review excludes them: drained/, dotfiles (the purge's Lane 0 reports
    # them, no lane deletes them), git-tracked files, receipted archives, items
    # a review kept (until the keep expires) or decided to discard (the purge's
    # job), and items touched within the purge's age guard (in flight).
    #
    # This replaced three suffix classes (drainable .md/.json, purgeable
    # "ephemera", an unscheduled third class) whose union never matched what any
    # lane reviewed: the ephemera were deleted unseen and the third class was
    # reported but never scheduled (, , ). No suffix
    # list is left here to drift from a twin.
    temp_dir = (AGENT_DIR / "temp") if AGENT_DIR is not None else None
    census = (temp_decisions.pressure_counts(temp_dir)
              if temp_dir is not None and temp_dir.is_dir() else {})
    pressure_count = census.get("pending", 0)
    _classes = ", ".join(f"{n} {c}" for c, n in sorted((census.get("by_class") or {}).items()))

    # ── full-depth footprint () — REPORTED, NEVER THRESHOLDED ──
    #
    # ## WHY THIS DOES NOT REPLACE pressure_count
    #  asked for "one full-depth truth metric" to REPLACE the depth-1
    # count. Replacing it would be a REGRESSION and guard-5329 is the reason: a
    # metric that SCHEDULES a remedy must MOVE when the remedy runs, or metric
    # and remedy are measuring different populations and the goal re-files
    # forever. `pressure_count` is in exact agreement with the review it
    # triggers — /drain-temp decides top-level items (a folder is ONE item,
    # decided whole; dotfiles are outside it) — so a full-depth count would
    # schedule a drain against entries no review decides one by one, which is
    # the same defect three times over
    # (guard-5329 classifier mismatch, guard-3497 disjoint tool/metric
    # populations, guard-3674 scratch-.json domination). The footprint answers a
    # DIFFERENT question — how much mass is here — and no lane currently acts on
    # its answer, so thresholding it would manufacture an unactionable flag.
    # This is the treatment the census's side counts (in flight, kept,
    # dotfiles) get, under 's rule: "Visibility is the fix; changing
    # threshold semantics is not."
    #
    # ## WHAT IT IS FOR
    # The depth-1 count is a good proxy for the FILE population and a bad one
    # for MASS, and the split is box-dependent — so neither a reader nor a
    # future redesign can reason about temp/ without both numbers side by side.
    # Measured 2026-09-05 (alpha, uname -r 6.8.0-138-generic): local
    # temp/ held 1,022 files / 443,640,148 B with 811 files / 368,237,093 B at
    # depth 1 — i.e. 79.4% of files AND 83.0% of bytes are depth-1 here, so the
    # "most of the tree is invisible" premise does NOT hold on this box. On
    # bravo (2026-08-26) it did: ~1.1 GB sat at depth 2+ under drained/.
    # Both are true; that is exactly why the metric must report the split
    # instead of asserting one shape.
    #
    # ## THE LIMIT OF THIS NUMBER, STATED SO IT IS NOT OVER-READ
    # It measures the LOCAL tree. Under own-cloud the local tree is a
    # read-through cache (guard-980) and the BACKEND is what bills: measured the
    # same day, S3 `ayoai-mind/agents/alpha/temp/` held 14,653 objects /
    # 3,052,602,158 B against 1,022 / 443,640,148 locally — 14.4x the objects
    # and 6.9x the bytes, with 75.4% of S3 bytes at depth 2+ where only 17.0% of
    # local bytes are. The prefix is the UNION of every Body of this agent on
    # every box; the local tree is one box's slice. A network call per precheck
    # is the wrong cost model for a hot-path advisory, so the backend side is
    # deliberately NOT read here — it belongs with the housekeeping census
    # (Lane C already records per-agent files/bytes/depth1_files/subdirs).
    footprint = _temp_footprint(temp_dir)

    # Dedup: if a drain-temp ACTION goal is already open, do NOT re-suggest filing —
    # else every iteration above threshold would spawn a duplicate HIGH goal.
    # Only ACTION goals drain temp/; a goal whose title merely MENTIONS temp-drain must
    # NOT satisfy the dedup. The match below is a POSITIVE drain-action signature
    # () firing only on the real "Maintain: drain N accumulated temp/ working
    # docs" template this check files — so BOTH an Investigate:/Idea: analysis goal (the
    # original  case) AND a "Maintain:" goal merely ABOUT the drain ()
    # are excluded by CONSTRUCTION. Otherwise such a goal falsely counts as the open drain
    # goal, permanently suppressing the real drain goal from filing and letting temp/ grow
    # unbounded (the confirmed  root cause: 134 undrained files, 0 auto-filed).
    # Agent-scope the dedup (): the undrained-doc COUNT above targets
    # AGENT_DIR/temp (the BOUND agent's store), so this dedup must match. World-
    # queue drain goals appear in EVERY agent's compact, so without scoping, one
    # agent's open drain goal set existing != None for ALL agents -> suggested_goal
    # stays null (temp_drain_pending) fleet-wide and every OTHER agent's temp/ grew
    # unbounded. Skip a drain goal that is identifiably ANOTHER agent's; scope by
    # filed_by_agent (stamped at add time, ) / handoff_to. A drain goal
    # with no owner stamp still dedups fleet-wide (conservative — real auto-filed
    # drain goals always carry filed_by_agent; preserves the legacy contract).
    agent_name = AGENT_DIR.name if AGENT_DIR is not None else None
    existing = None
    existing_goal = None
    for asp in _active_aspirations(compact):
        for g in asp.get("goals", []):
            if g.get("status") in ("pending", "in-progress"):
                # Positive drain-action signature (/, shared
                # SSOT is_drain_action_title): match ONLY the real drain template
                # this check files (prefix + count + infix). A goal whose title
                # merely MENTIONS temp-drain — an Investigate:/Idea: analysis goal
                # () OR a "Maintain:" goal ABOUT the drain () —
                # never starts with the template prefix, so it is excluded by
                # CONSTRUCTION and can no longer falsely count as the open drain goal.
                if not is_drain_action_title(g.get("title")):
                    continue
                owner = g.get("filed_by_agent") or g.get("handoff_to")
                if owner is not None and owner != agent_name:
                    continue  # another agent's drain goal () — not ours
                existing = g.get("id")
                existing_goal = g
                break
        if existing:
            break

    flags = []
    suggested_goal = None
    escalation = None
    if pressure_count >= drain_threshold and existing is None:
        flags.append("temp_drain_needed")
        suggested_goal = {
            "title": (f"{_DRAIN_GOAL_TITLE_PREFIX}{pressure_count} {_DRAIN_GOAL_TITLE_INFIX}: "
                      "review each, route it to its home, record the decision"),
            "priority": "HIGH",
            "participants": ["agent"],
            "description": (
                f"agents/<agent>/temp/ holds {pressure_count} item(s) no review has "
                f"decided ({_classes}), each untouched for "
                f"{temp_decisions.DEFAULT_AGE_MIN}+ min (>= drain threshold "
                f"{drain_threshold}). Invoke /drain-temp: it reviews every item "
                "(scripts, logs and folders as well as docs), routes each to its "
                "durable home (knowledge tree, reasoning bank or guardrails, "
                "world/scripts or core/scripts, a receipted archive) or decides it "
                "is junk, and records every decision in temp/.temp-decisions.jsonl. "
                "The purge then deletes only reviewed discards. temp/ is a staging "
                "area, not an archive."),
        }
        # Route to the temp OWNER, not the content classifier (, rb-3876).
        # /drain-temp is bound-agent-scoped (drains agents/<BOUND-AGENT>/temp/), so this
        # goal is satisfiable ONLY by the agent whose store triggered it (agent_name).
        # Without an explicit intended_agent, capability_route's Tier-3 "knowledge tree"
        # ->bravo heuristic (matching the drain DESTINATION named in title/description,
        # NOT the owner) misroutes to bravo; the drain then no-ops on bravo's temp while
        # the owner's grows unbounded (observed: alpha temp 14->83). The daemon add-goal
        # Phase D honors an explicit intended_agent (skips the classifier). agent_name is
        # None only when AGENT_DIR is unresolved (no live agent) — omit then so the
        # pre-fix classifier path still applies (no regression).
        if agent_name:
            suggested_goal["intended_agent"] = agent_name
    elif pressure_count >= drain_threshold and existing is not None:
        # STALL ESCALATION ( + , closed together 2026-08-21).
        # Existence-based suppression checked that a drain goal EXISTS and
        # inferred it is REACHABLE — but the scorer ranks janitorial work last
        # by design (measured: the deduped-against goal at rank #120/151 for
        # weeks while pressure grew 18x, flag firing every iteration, consumed
        # by no one). Those defects are one: the silence is only harmful
        # BECAUSE the goal cannot run. AGE is the honest reachability proxy —
        # a drain goal older than drain_goal_max_age_hours with pressure still
        # over threshold is, by observation, never getting picked. The flag
        # flips to temp_drain_stalled and carries an escalation payload; the
        # precheck SKILL acts on it by invoking /drain-temp THIS iteration
        # (owner-scoped dedup above guarantees the goal is the bound agent's
        # own store, so direct execution is always legal), mirroring the
        # temp_drain_needed flow — never by filing a second goal.
        stall_age_h = None
        # `existing_goal` comes from the COMPACT — a bounded projection that
        # carries created_at on ZERO goals (measured 2026-08-22, alpha:
        # 0 of 2919; the summary file omits the goal entirely). So this read
        # was ALWAYS "", fromisoformat("") ALWAYS raised, and the escalation
        # below was UNREACHABLE on every agent and every box from the day it
        # shipped (b2fbfd899) — a stalled-drain detector that could not detect
        # a stalled drain. Live proof at discovery:  open 665.3h
        # against max_age 48h at pressure 4212, escalation null.
        # Same class the sibling claim-integrity lane documents for
        # `claimed_by` (see cmd_claim_integrity), and guard-3871 generally: an
        # intermediate rebuild drops a field with no error and no test failure.
        # Do NOT fix by adding created_at to the compact — that projection
        # already omits 1929 of 2127 goals to stay under its byte budget, so
        # widening it trades this bug for a worse one (rb-533 trade-off (a)).
        # Resolve the ONE record authoritatively instead (guard-1755). This
        # branch is rare (pressure over threshold AND an open drain goal), so
        # a single lookup is affordable; any failure falls through to the
        # original conservative no-escalation.
        _created = (existing_goal or {}).get("created_at") or ""
        if not _created and existing:
            try:
                _out, _err, _rc = _run_script(
                    ["aspirations-query.sh", "--goal-field", "id",
                     str(existing), "--full"], timeout=30)
                _rows = json.loads(_out) if _rc == 0 and _out.strip() else []
                # guard-2754: assert SHAPE before projecting a field out of it.
                if isinstance(_rows, list) and _rows and isinstance(_rows[0], dict):
                    _created = _rows[0].get("created_at") or ""
            except (subprocess.SubprocessError, ValueError, OSError):
                _created = ""   # lookup failed: conservative, no escalation
        _created_dt = _parse_iso(str(_created))
        if _created_dt is not None:
            stall_age_h = round(
                (_now() - _created_dt).total_seconds() / 3600.0, 1)
        if stall_age_h is not None and stall_age_h > drain_goal_max_age_h:
            flags.append("temp_drain_stalled")
            escalation = {
                "goal_id": existing,
                "age_hours": stall_age_h,
                "max_age_hours": drain_goal_max_age_h,
                "pressure": pressure_count,
                "goal_priority": (existing_goal or {}).get("priority"),
                "action": "invoke /drain-temp this iteration (see SKILL)",
            }
        else:
            flags.append("temp_drain_pending")
    elif pressure_count >= warn_threshold:
        flags.append("temp_pressure_warn")

    # : everything outside the count is NAMED in the summary, the line
    # the precheck prints every iteration and so the only part a reader reliably
    # sees. Never thresholded; listed so "clean" is never read as "empty".
    _side = [f"{census[k]} {label}" for k, label in (
        ("fresh", "in flight"), ("kept", "kept"), ("awaiting_purge", "awaiting purge"),
        ("receipted_dirs", "receipted archive(s)"), ("tracked_skipped", "git-tracked"),
        ("bad_names", "name(s) a review cannot record"), ("symlinks_skipped", "symlink(s)"),
        ("unmanaged_dotfiles", "unmanaged dotfile(s)")) if census.get(k)]
    # Sidecar pairs (finding + SEND-WITH/.DROPPED marker) are drainable by
    # being sent: counted separately, never thresholded (goal ).
    if census.get("send_queue_count"):
        _side.append(f"{census['send_queue_count']} send queue(s)")
    # Footprint clause built OUTSIDE the branch, because BOTH branches need it.
    # It lived inside the pressure branch for one revision and the Q1.5 checklist
    # caught what that costs: a tree with mass at depth 3 and ZERO depth-1 docs
    # printed a bare "temp-pressure: clean" while 5,000,000 B sat under drained/
    # — which is precisely the shape this metric was added to make visible
    # (bravo, ~1.1 GB under drained/), reappearing on the one surface a
    # reader actually reads. The JSON carried it the whole time; that is exactly
    # the invisibility  rejects. Labelled "advisory" inline so it can
    # never be misread as additional drain pressure — the counts are the
    # scheduling signal, this is mass.
    _fp = footprint or {}
    _fp_clause = ""
    if _fp.get("files"):
        _fp_clause = (
            f"; footprint(advisory, not thresholded): {_fp['files']} file(s)/"
            f"{_fp['bytes']} B full-depth, {_fp['depth1_files']}/"
            f"{_fp['depth1_bytes']} B at depth 1"
            + (f", {_fp['clone_dirs_excluded']} clone dir(s) excluded"
               if _fp.get("clone_dirs_excluded") else "")
            + (f", SCAN CAPPED at {_FOOTPRINT_FILE_CAP} — partial"
               if _fp.get("truncated") else "")
            + (f", walk error: {_fp['error']}" if _fp.get("error") else ""))

    if pressure_count or _side:
        summary = (
            f"temp-pressure: {pressure_count} item(s) awaiting review"
            + (f" [{_classes}]" if _classes else "")
            + (f"; not counted: {', '.join(_side)}" if _side else "")
            + f" (warn>={warn_threshold}, drain>={drain_threshold}"
            + (f"; open drain goal {existing}" if existing else "")
            + (f"; STALLED {escalation['age_hours']}h > "
               f"{drain_goal_max_age_h}h — escalate"
               if "temp_drain_stalled" in flags else "")
            + _fp_clause + ")"
        )
    else:
        # "clean" means NOTHING IS SCHEDULED, never that temp/ is empty — so the
        # mass still has to be said out loud here (see the clause comment above).
        summary = "temp-pressure: clean" + (
            f" ({_fp_clause.lstrip('; ')})" if _fp_clause else "")
    return {
        "subcommand": "temp-pressure",
        "summary": summary,
        "flags": flags,
        "pressure_count": pressure_count,
        # The census behind the count, as temp_decisions.pressure_counts returns
        # it: pending, by_class, fresh, kept, awaiting_purge, receipted_dirs,
        # tracked_skipped, bad_names, symlinks_skipped, unmanaged_dotfiles,
        # ledger_rows, ledger_bad_lines. Empty when temp/ does not exist.
        "census": census,
        # Full-depth mass, clone-pruned and scan-capped. Advisory only — see
        # "## WHY THIS DOES NOT REPLACE pressure_count" above before any future
        # change wires this into a threshold ( / guard-5329).
        "footprint": footprint,
        "existing_drain_goal": existing,
        "escalation": escalation if "temp_drain_stalled" in flags else None,
        "thresholds": {"warn_threshold": warn_threshold,
                       "drain_goal_threshold": drain_threshold,
                       "drain_goal_max_age_hours": drain_goal_max_age_h},
        "suggested_goal": suggested_goal,
    }


# ─────────────────────────────────────────────────────────────────────────
# run-all — aggregate all subcommands into one report
# ─────────────────────────────────────────────────────────────────────────

SUBCMDS = [
    ("zombies", cmd_zombies),
    ("pipeline-depth", cmd_pipeline_depth),
    ("candidate-intake", cmd_candidate_intake),
    ("hypothesis-health", cmd_hypothesis_health),
    ("accuracy", cmd_accuracy),
    ("consolidation", cmd_consolidation),
    ("cycles", cmd_cycles),
    ("user-goals", cmd_user_goals),
    ("temp-pressure", cmd_temp_pressure),
]


def cmd_run_all(args, config, compact):
    results = {}
    all_flags = []
    for name, fn in SUBCMDS:
        try:
            r = fn(args, config, compact)
            results[name] = r
            all_flags.extend(f"{name}:{f}" for f in r.get("flags", []))
        except Exception as e:  # fail-open per plan constraint #3
            results[name] = {
                "subcommand": name,
                "summary": f"{name}: ERROR {type(e).__name__}: {e}",
                "flags": ["error"],
                "error": str(e),
            }
            all_flags.append(f"{name}:error")

    summary = (
        f"run-all: {len(all_flags)} flag(s): {', '.join(all_flags)}"
        if all_flags else "run-all: clean"
    )

    # The deadline clock rides the TOP LINE, not a flag ().
    # run-all's consumer contract is flag-driven: aspirations-precheck Phase
    # 0.5.0 keys EVERY documented action on a flags[] entry, and nothing there
    # directs a reader to a subcommand's `summary`. So a no-flag check would
    # sit in `results` correctly computed and never read -- built-and-invisible,
    # which is the exact defect a visibility goal must not ship. A flag is the
    # wrong lever for it (guard-4794: a `deadline_near` would re-present
    # identically every iteration for the whole week before a deadline, with no
    # discharge path), so the nearest clock is appended where the reader already
    # looks. Silent when no active aspiration carries a `deadline`, so this adds
    # nothing to the common line.
    nearest = (results.get("deadline-proximity") or {}).get("clocked") or []
    if nearest:
        summary += (
            f" | deadline: {nearest[0]['asp_id']} {nearest[0]['days_remaining']}d"
        )

    # The carriers ride the TOP LINE for the same reason the deadline clock does: the lane raises no flag,
    # so nothing directs a reader to its summary (). Silent when no live goal holds more than the
    # line and the lane read every queue; a lane that could NOT look says so here rather than going quiet.
    carrier_line = (results.get("deferred-outcomes") or {}).get("top_line")
    if carrier_line:
        summary += f" | {carrier_line}"

    return {
        "subcommand": "run-all",
        "summary": summary,
        "flags": all_flags,
        "results": results,
    }


# ─────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────

def _ambiguous_names(amb):
    """`<goal-id> [<tag>]` for up to 6 ambiguous peer-thread rows ().

    The tag is the title's first bracketed token (the name the thread was filed under);
    a title without one falls back to the row's peer_agent, then to "?"."""
    parts = []
    for r in amb[:6]:
        title = r.get("title") or ""
        start = title.find("[")
        end = title.find("]", start + 1) if start >= 0 else -1
        tag = title[start + 1:end].strip() if end > start + 1 else ""
        parts.append("%s [%s]" % (r.get("goal_id"), tag or r.get("peer_agent") or "?"))
    return ", ".join(parts)


def cmd_peer_thread_relay(args, config, compact):
    """Surface peer-deployment thread replies that never reached the peer.

    THE CALL SITE for peer-thread-relay-sweep (g-115-5890). It exists because
    reclaim-routed-work.md is blunt about the alternative: "a sweep with no call
    site is indistinguishable from a sweep that always returns clean." The
    detector without this hook only ran when a human invoked it, which is how
    the originating incident stayed invisible for days.

    `compact` is accepted for signature parity and deliberately unused: the
    predicate needs `origin_signal`, which the compact does not carry (verified
    2026-08-12 — compact goal keys have `title` but no `origin_signal`). So the
    sweep does its own live read, like _pipeline_query does.

    Flags:
      peer_thread_unrelayed  — directives are stranded; relay them.
      peer_thread_ambiguous  — the name is both local and a peer's; needs the
                               qualified `<agent>@<env-id>` form, never a guess.
      peer_thread_sweep_error — the sweep could not run. NOT a clean result.
      peer_thread_ack_close_failed — a peer-acked relay goal could not be
                               closed; it will resurface in digests until it is.
    """
    ptr = (config.get("peer_thread_relay") or {})
    window = str(ptr.get("board_window") or "2160h")
    # --close-acked (2026-08-17): retire relay goals the peer has acknowledged by
    # id on the local board. This is the ONE mutation this subcommand carries,
    # and it is not box-dependent (the board is world-shared), so 's
    # "never auto-relay from whichever box runs it" does not reach it. Without
    # it, peer-acked relay goals sat non-terminal for 5 days and were mailed to
    # the user as open asks of him. Config `close_acked: false` opts out.
    argv = ["peer-thread-relay-sweep.sh", "--json", "--board-window", window]
    if ptr.get("close_acked", True):
        argv.append("--close-acked")
    try:
        out, err, rc = _run_script(argv, timeout=int(ptr.get("timeout_seconds") or 120))
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return {"subcommand": "peer-thread-relay", "flags": ["peer_thread_sweep_error"],
                "summary": "peer-thread-relay sweep did not run (%s) — NOT a clean result" % e}
    try:
        data = json.loads(out)
    except (ValueError, TypeError):
        # rc>1 is the wrapper's "I broke" code; rc 0/1 with unparseable stdout is
        # equally a non-result. Either way, never report clean.
        return {"subcommand": "peer-thread-relay", "flags": ["peer_thread_sweep_error"],
                "summary": "peer-thread-relay sweep output unreadable (rc=%s) — NOT a clean "
                           "result: %s" % (rc, (err or out or "")[:160])}

    und = data.get("undelivered") or []
    amb = data.get("ambiguous") or []
    flags = []
    if und:
        flags.append("peer_thread_unrelayed")
    if amb:
        flags.append("peer_thread_ambiguous")
    if und:
        oldest = max((r.get("age_days") or 0) for r in und)
        # The routing tag is `requires_action_by:`, NOT `forward-to:` ().
        # This string used to prescribe forward-to, which board.py's cmd_post warns
        # "routes to NOBODY" because `forward-to:<agent>@<peer-env>` parses to agent
        # `forward-to:<agent>` and matches nothing. Following the instruction exactly
        # therefore produced a relay that CLEARED this flag (_peer_thread_relay
        # accepts forward-to, and even a bare `relay` tag) while notifying no one.
        # Measured 2026-08-15 over a 5382-message 720h coordination scan: 14 relay
        # posts carried a goal id and no requires_action_by against 9 that routed —
        # 61% undeliverable, across four agents over 8 days, with this sweep
        # reporting "clean" throughout.
        # AND the goal id must be a BARE tag ( sibling, measured
        # 2026-09-02 alpha). build_delivery_index matches GOAL_ID_RE at tag
        # START, so `target:<goal-id>` — the framework's dominant goal-id tag
        # idiom, prescribed for directive targeting in aspirations-select Phase
        # 2.07 and mirrored by insight triggers' `affects:<goal-id>` — is
        # INVISIBLE here. Same failure shape as the forward-to defect above: the
        # instruction was followed exactly and the relay still reached nobody,
        # except this time the sweep kept reporting the goal UNRELAYED rather
        # than falsely clean. Naming the shape costs six words; omitting it cost
        # a re-post on a HIGH user directive.
        summary = ("%d peer-thread directive(s) never relayed (oldest %.1fd): %s — "
                   "relay via peer-board-post.sh or a board post tagged relay + "
                   "requires_action_by:<agent>[@<env-id>] + the goal id AS A BARE "
                   "TAG (`g-115-8605`, NOT `target:g-115-8605` — a prefixed tag is "
                   "invisible to the delivery index) "
                   "(requires_action_by is the ONLY prefix that routes; "
                   "forward-to: routes to nobody)"
                   % (len(und), oldest, ", ".join(r["goal_id"] for r in und[:6])))
        if amb:
            summary += ("; %d ambiguous peer-thread name(s) — need <agent>@<env-id>: %s"
                        % (len(amb), _ambiguous_names(amb)))
    elif amb:
        summary = ("%d ambiguous peer-thread name(s) — need <agent>@<env-id>: %s"
                   % (len(amb), _ambiguous_names(amb)))
    else:
        summary = ("clean — all %d inbound peer-thread goal(s) have a relay post"
                   % data.get("scanned", 0))

    # THE DELIVERY-GAP SPLIT (). A FLAT "clean" is what hid the defect
    # above: the sweep accepts a relay tag that notifies nobody, so "have a relay
    # post" and "reached anybody" are different claims and only the first is
    # measured. Appended to EVERY branch, not just the clean one — an unrouted
    # relay is equally invisible on a run that also has strands.
    #
    # NO FLAG IS ADDED, DELIBERATELY. Flagging would re-flag 8 days of historical
    # bare-relay posts under a rule nobody agreed to change, and guard-3628 reads
    # a sweep that leaves a record untouched as possibly KEEPING it on purpose —
    # which here it is: the breadth is documented in _peer_thread_relay.sweep's
    # own docstring.  scope (c) asks for that call to be made
    # deliberately: report the split, do not tighten the predicate.
    unrouted = data.get("relayed_unrouted") or 0
    relayed_n = len(data.get("relayed") or [])
    if relayed_n:
        summary += ("; %d relayed, %d of which route to NOBODY (no "
                    "requires_action_by: tag naming a known agent)"
                    % (relayed_n, unrouted))
    # Peer-acked closes. Reported on every branch — a close is a MUTATION and
    # must never be silent. A failed close is a "look" condition (the artifact
    # will resurface in the next digest), so it earns its own flag.
    acked = data.get("peer_acked") or []
    ca = data.get("closed_acked") or {}
    closed_n = len(ca.get("closed") or [])
    failed = ca.get("failed") or []
    if acked:
        summary += ("; %d peer-acked relay goal(s): closed %d, failed %d"
                    % (len(acked), closed_n, len(failed)))
    if failed:
        flags.append("peer_thread_ack_close_failed")
        summary += " — FAILED closes: %s" % ", ".join(
            "%s(%s rc=%s)" % (f.get("goal_id"), f.get("step"), f.get("rc")) for f in failed[:4])
    return {
        "subcommand": "peer-thread-relay",
        "flags": flags,
        "summary": summary,
        "undelivered": und,
        "ambiguous": amb,
        "peer_acked": acked,
        "closed_acked": ca,
        "scanned": data.get("scanned", 0),
        # The falsifying control travels with the result: a status-keyed
        # predicate finds this many of the same population (0 on live data).
        "status_keyed_control": data.get("status_keyed_control"),
    }


def cmd_claim_integrity(args, config, compact):
    """Claim-pair damage census (). Delegates to
    claim-integrity-check.py — one implementation, two call sites.

    IGNORES `compact` DELIBERATELY, and that is the whole correctness argument.
    Every sibling check here reads the compact, but the compact is a 16-key
    projection that carries `claimed_by` on ZERO of its goals (measured
    2026-08-22: 194 goals, none with a claim field, against 2,239 non-terminal
    in the live stores). A compact-backed version of this check would report
    `clean` permanently, on every box — the guard-2467 false-zero, wearing the
    shape of health. So this reads the raw JSONL, where key-PRESENCE survives;
    a projection can only ever destroy the present-vs-absent distinction the
    check is built on.

    Cheap enough for the per-iteration lane: 0.11-0.18s over an 18.4MB store.
    """
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location(
        "claim_integrity_check",
        Path(__file__).resolve().parent / "claim-integrity-check.py")
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)

    res = mod.main_result() if hasattr(mod, "main_result") else None
    if res is None:  # fail-open: never block the precheck on this lane
        return {"subcommand": "claim-integrity", "flags": [],
                "summary": "claim-integrity: unavailable"}

    verdict = res["verdict"]
    kp = res["key_presence"]
    # BLIND is flagged as loudly as damage: a source that lost the field is a
    # worse finding than a damaged record, because it silences every future run.
    flags = []
    if verdict == "BLIND":
        flags = ["claim_integrity_blind"]
    elif verdict == "damaged":
        flags = ["claim_pair_damaged"]

    # CLAIM-CLOCK SKEW () -- APPENDED, never assigned, so it composes
    # with the verdict flags above instead of racing them: a store can be both
    # BLIND and skewed, and an `elif` here would have hidden whichever came
    # second. Carried as its own flag rather than a new `verdict` value for the
    # same reason the producer kept the verdict vocabulary closed -- a verdict
    # this function does not recognise yields NO flag at all, which is the
    # always-reports-clear failure the detector was added to remove. Measured
    # 2026-09-13: the census reported verdict=clean with present_value=9 and
    # findings=0 while 3 of those 9 live claims were skewed, and a release on
    # one of them reverted twice.
    if res.get("claim_clock_violation_count"):
        flags.append("claim_clock_skew")

    summary = (
        f"claim-integrity: {verdict} — {res['findings_total']} damaged "
        f"({res['reconcile_damage_count']} with partial field survival) of "
        f"{res['scanned_non_terminal']} non-terminal "
        f"[key_presence absent={kp['absent']} null={kp['present_null']} "
        f"value={kp['present_value']}]"
        f" | claim-clock skew {res.get('claim_clock_violation_count', 0)}"
        f" of {kp['present_value']} live claim(s)"
    )
    return {
        "subcommand": "claim-integrity",
        "summary": summary,
        "flags": flags,
        "verdict": verdict,
        "key_presence": kp,
        "findings_total": res["findings_total"],
        "reconcile_damage_count": res["reconcile_damage_count"],
        "per_agent": res["per_agent"],
        "findings": res["findings"][:5],
        # : FORWARD THE ROWS, not just their count. The summary string
        # above carries claim_clock_violation_count, and a bare number cannot be
        # acted on -- a reader sees "verdict clean, 0 damaged | claim-clock skew 3"
        # and correctly reads it as a rounding detail, because nothing names WHICH
        # claims are skewed. Measured 2026-09-14: bravo disposed this flag four
        # times in one session on exactly that basis, while three live claims were
        # invisible to coordination_merge._merge_goal the whole time.
        # claim-integrity-check.py main_result already exports the list; it was dropped
        # here, one layer above the producer. Capped at 5 to match `findings`.
        "claim_clock_violations": res.get("claim_clock_violations", [])[:5],
    }


# Registered here, after the definition above, because SUBCMDS is declared
# earlier in the file. This line is what gives the sweep its CALL SITE:
# cmd_run_all iterates SUBCMDS, NOT DISPATCH, so a DISPATCH-only entry would
# give this check a CLI name while it never fired in the precheck — the exact
# "a sweep with no call site is indistinguishable from one that always returns
# clean" defect  exists to fix, reintroduced one layer up. Caught by
# reading cmd_run_all instead of assuming the two registries were the same one.
SUBCMDS.append(("peer-thread-relay", cmd_peer_thread_relay))
SUBCMDS.append(("claim-integrity", cmd_claim_integrity))


# ─────────────────────────────────────────────────────────────────────────
# Deadline proximity () — iteration-header surface, never a gate
# ─────────────────────────────────────────────────────────────────────────

# Mirrors goal-selector.py's `deadline_urgency` ramp, which ALREADY scores
# these goals (+3 <=1d, +2 <=3d, +1 <=7d, then the long-horizon +0.5 <=30d /
# +0.25 <=90d, with aspiration inheritance). This surface EXPLAINS a ranking
# the scorer is already applying — it does not introduce a second notion of
# "near", which would put header and ranking in visible disagreement. If the
# scorer's tiers move, move this with them or delete it.
_DEADLINE_WARN_DAYS = 7


def _days_until(date_str):
    """Whole days until an ISO-8601 (YYYY-MM-DD) date; negative once past.

    Returns None for BOTH absent and unparseable, deliberately: the caller
    separates them, because they warrant opposite reports. Absent is silence
    (nothing was promised); unparseable is a deadline that exists in the
    record and is invisible to every consumer — the g-115-8906 date-gate
    defect class one surface over, so it gets a flag rather than a shrug
    (guard-3024: the fallback errs toward keeping the signal ON).
    """
    if not date_str:
        return None
    try:
        return (date.fromisoformat(str(date_str)) - date.today()).days
    except (ValueError, TypeError):
        return None


def cmd_deadline_proximity(args, config, compact):
    """Days-to-deadline for each active aspiration carrying a `deadline`.

    Report-only, no mutation, fail-open — the same contract as the partner /
    boredom / stash one-liners it sits beside in the iteration header.

    COVERAGE IS REPORTED UNCONDITIONALLY, and that is the load-bearing half
    (guard-963 partial-coverage corollary). Measured 2026-09-06: exactly 1 of
    25 active aspirations carries a machine-readable `deadline`, so a bare
    "asp-326 43d" line would read as complete deadline coverage while the
    24 uncovered aspirations — including the ARC-clocked verticals, whose
    2026-11-02 date lives only in PROSE — are silently absent from both this
    surface and the scorer's `deadline_urgency` term, which computes 0 for
    every one of them. Printing "1 of 25" keeps "checked one" distinguishable
    from "checked all", which is the difference the reader needs.
    """
    active = _active_aspirations(compact)
    clocked, malformed = [], []

    for asp in active:
        raw = asp.get("deadline")
        if not raw:
            continue
        remaining = _days_until(raw)
        if remaining is None:
            malformed.append({"asp_id": asp.get("id"), "deadline": str(raw)})
            continue
        clocked.append({
            "asp_id": asp.get("id"),
            "title": (asp.get("title") or "")[:40],
            "deadline": str(raw),
            "days_remaining": remaining,
        })

    clocked.sort(key=lambda e: e["days_remaining"])  # nearest first

    # NO FLAGS, DELIBERATELY — this lane is pure visibility (the goal's own
    # instruction: "prefer visibility first"), and a flag here would be the
    # guard-4794 shape: a `deadline_near` would re-present IDENTICALLY on
    # every iteration for the whole week before a deadline, with no discharge
    # path, training the reader to skim the flag list. `near` and `malformed`
    # ride in the PAYLOAD instead, so a future consumer can act on them
    # without re-deriving — and so adding the flag stays a deliberate choice
    # rather than something this surface imposed on run-all's flag list.
    flags = []
    near = [e for e in clocked if e["days_remaining"] <= _DEADLINE_WARN_DAYS]

    covered = len(clocked) + len(malformed)
    head = ", ".join(
        f"{e['asp_id']} {e['days_remaining']}d ({e['deadline']})" for e in clocked[:3]
    ) or "none"
    summary = (
        f"deadline-proximity: {head} | coverage {covered} of {len(active)} "
        f"active aspiration(s) carry a `deadline`"
    )
    if malformed:
        summary += (
            " | UNPARSEABLE: "
            + ", ".join(f"{m['asp_id']}={m['deadline']!r}" for m in malformed)
        )

    return {
        "subcommand": "deadline-proximity",
        "summary": summary,
        "flags": flags,
        "clocked": clocked,
        "near": near,
        "malformed": malformed,
        "coverage": {
            "clocked": covered,
            "active": len(active),
            "uncovered": len(active) - covered,
        },
    }


# BOTH registries, per the warning above: SUBCMDS is what gives this its CALL
# SITE (run-all, Phase 0.5.0 — before Phase 1 SELECT, which is the property
# that matters), DISPATCH is what makes it independently invocable. Every
# other check is in both; a SUBCMDS-only entry would have no CLI name and a
# DISPATCH-only entry would never fire.
#
# WHY NOT THE 0-pre.0 HEADER CLUSTER, which  literally asked for
# ("beside the existing partner/boredom/stash one-liners"): those are
# LLM-invoked Bash one-liners written as SKILL.md prose, and
# .claude/skills/aspirations-precheck/SKILL.md is hot-path-budgeted AND the
# LARGEST file in that corpus (132,324 B of 3,933,232 B at b4e6912f11).
# core/githooks/commit-msg refuses a commit that grows a budgeted file, so
# the literal placement costs a measured harm the framework actively
# prevents. run-all already runs in the same precheck, ahead of selection,
# and its summaries already surface — so the goal's INTENT (the clock is
# visible before the pick) is met at zero prose cost. The verb is refused on
# purpose; recorded here so a later reader does not "fix" the placement.
SUBCMDS.append(("deadline-proximity", cmd_deadline_proximity))

# ─────────────────────────────────────────────────────────────────────────
# Deferred-outcome carriers () — iteration-header surface, never a gate
# ─────────────────────────────────────────────────────────────────────────

# A carrier is a goal other goals pushed an unmeasured outcome into. It owes every entry before it can
# close (goal-schemas.md, "Deferred Outcomes"), so one holding MORE than this meets all of that
# verification at once, and nothing the selector shows says so. The line is the goal's own.
_DEFERRED_OUTCOMES_OVERLOAD_ABOVE = 3


def _scan_carrier_store(path, source, carriers, tally):
    """Collect the carriers of one aspirations.jsonl an aspiration at a time (the world queue is ~40 MB).

    COUNTS what it cannot read (guard-3714): one unparseable line hides every goal in that aspiration, so
    a zero over a store it partly skipped must not read as a clean zero.
    """
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                asp = json.loads(line)
            except json.JSONDecodeError:
                asp = None
            if not isinstance(asp, dict):
                tally["parse_skipped"] += 1
                continue
            for g in asp.get("goals") or []:
                if not isinstance(g, dict):
                    continue
                tally["goals_scanned"] += 1
                entries = g.get("deferred_outcomes")
                if entries is None:
                    continue
                if not isinstance(entries, list):
                    tally["non_list"] += 1  # the completion gate names it (evaluate); not counted as entries here
                    continue
                if entries:
                    tally["holding_entries"] += 1
                if len(entries) > _DEFERRED_OUTCOMES_OVERLOAD_ABOVE and g.get("status") in ACTIVE_STATUSES:
                    carriers.append({
                        "goal_id": g.get("id"),
                        "asp_id": asp.get("id"),
                        "source": source,
                        "status": g.get("status"),
                        "entry_count": len(entries),
                    })


def cmd_deferred_outcomes(args, config, compact):
    """Every live goal holding more than _DEFERRED_OUTCOMES_OVERLOAD_ABOVE deferred_outcomes entries, each
    with its entry count (g-115-15631). Report-only, fail-open, and NO FLAGS: the deadline-proximity
    contract, for the same reason (guard-4794). A flag would re-present identically every iteration for as
    long as the carrier lives, and the carrier's own close already refuses while an entry is unanswered. The
    listing rides run-all's TOP LINE instead (see cmd_run_all), which is where a reader already looks.

    IGNORES the compact DELIBERATELY. The compact is a goal projection that carries none of this field
    (measured 2026-11-24: 3,286 goals, 27 goal keys, deferred_outcomes not among them), so a lane built on
    it would report "none" on every box forever: the guard-2467 false-zero wearing the shape of health. It
    reads the two queues this box schedules from, raw and read-only: the world queue and this agent's own.
    LIVE is ACTIVE_STATUSES, the closing side's own definition of a goal that can still answer an entry,
    imported rather than restated.
    """
    carriers, read, absent, unreadable = [], [], [], []
    tally = {"goals_scanned": 0, "holding_entries": 0, "non_list": 0, "parse_skipped": 0}
    stores = []
    if WORLD_DIR:
        stores.append(("world", Path(WORLD_DIR) / "aspirations.jsonl"))
    if AGENT_DIR is not None:
        stores.append(("agent", Path(AGENT_DIR) / "aspirations.jsonl"))
    for source, path in stores:
        if not path.exists():
            absent.append(source)
            continue
        try:
            _scan_carrier_store(path, source, carriers, tally)
            read.append(source)
        except OSError as e:
            unreadable.append(f"{source} {type(e).__name__}")
    carriers.sort(key=lambda c: (-c["entry_count"], str(c["goal_id"])))

    gaps = []
    if unreadable:
        gaps.append("unreadable: " + ", ".join(unreadable))
    if tally["parse_skipped"]:
        gaps.append(f"{tally['parse_skipped']} unparseable line(s) skipped, each hiding its whole aspiration")
    gap_text = "; ".join(gaps)
    above = _DEFERRED_OUTCOMES_OVERLOAD_ABOVE
    listing = ", ".join(f"{c['goal_id']}={c['entry_count']}" for c in carriers)
    scanned = (f"scanned {tally['goals_scanned']} goal(s) in {len(read)} queue(s), "
               f"{tally['holding_entries']} hold any entries")

    # A zero over a lane that could not look is UNREACHABLE, never "none" (guard-4093).
    if not read:
        detail = "; ".join(gaps + ([f"absent: {', '.join(absent)}"] if absent else []))
        summary = "deferred-outcomes: UNREACHABLE, no queue could be read" + (f" ({detail})" if detail else "")
        top_line = "deferred-outcome carriers: UNREACHABLE"
    elif carriers:
        summary = f"deferred-outcomes: {len(carriers)} live goal(s) hold more than {above} entries: {listing} | {scanned}"
        top_line = f"deferred-outcome carriers: {listing}"
    else:
        summary = f"deferred-outcomes: none over {above} | {scanned}"
        top_line = None
    if read and gaps:
        summary += f" | PARTIAL READ: {gap_text}"
        top_line = (top_line or "deferred-outcome carriers: none found") + f" (PARTIAL READ: {gap_text})"

    return {
        "subcommand": "deferred-outcomes",
        "summary": summary,
        "flags": [],
        "top_line": top_line,
        "carriers": carriers,
        "threshold_entries": above,
        "provenance": "local-mirror",
        "coverage": {"queues_read": read, "queues_absent": absent, "queues_unreadable": unreadable, **tally},
    }


SUBCMDS.append(("deferred-outcomes", cmd_deferred_outcomes))

DISPATCH = {
    "deadline-proximity": cmd_deadline_proximity,
    "deferred-outcomes": cmd_deferred_outcomes,
    "run-all": cmd_run_all,
    "peer-thread-relay": cmd_peer_thread_relay,
    "claim-integrity": cmd_claim_integrity,
    "zombies": cmd_zombies,
    "pipeline-depth": cmd_pipeline_depth,
    "candidate-intake": cmd_candidate_intake,
    "hypothesis-health": cmd_hypothesis_health,
    "accuracy": cmd_accuracy,
    "consolidation": cmd_consolidation,
    "cycles": cmd_cycles,
    "user-goals": cmd_user_goals,
    "temp-pressure": cmd_temp_pressure,
}


def main():
    parser = argparse.ArgumentParser(description="Precheck evaluator (Tier 1a)")
    parser.add_argument("subcommand", choices=list(DISPATCH.keys()))
    parser.add_argument("--apply", action="store_true",
                        help="Enable side effects (create goals, wm writes). "
                             "Default is dry-run — emits flags the LLM should act on.")
    parser.add_argument("--compact-path", type=str, default=None,
                        help="Override path to aspirations-compact.json (for tests).")
    parser.add_argument("--worker-census", default=None,
                        help="pipeline-depth only: a worker Body's select-census.json; its kept "
                             "rows (eligible + undetermined) replace the fleet-wide executable "
                             "count and the promote is scoped to candidates that agent's workers "
                             "can take (g-353-13743, g-378-18628).")
    parser.add_argument("--agent", default=None,
                        help="pipeline-depth --worker-census: the parking Body's agent.")
    args = parser.parse_args()

    try:
        config = _load_config()
    except Exception as e:
        print(json.dumps({
            "subcommand": args.subcommand,
            "summary": f"ERROR loading config: {e}",
            "flags": ["error"],
        }))
        sys.exit(2)

    refresh_info = None
    if args.compact_path:
        # Caller supplied its own snapshot and owns its freshness — never
        # rebuild the agent's compact behind a caller that asked for a
        # specific file.
        with open(args.compact_path, "r", encoding="utf-8") as f:
            compact = json.load(f)
    else:
        #  — own our own input. The refresh used to live ONLY in a
        # separate, LLM-invoked precheck step, so every detector's correctness
        # rode on the LLM having remembered a different line first. It drifted
        # twice in one day, each time producing a confident WRONG answer rather
        # than an error. Refreshing here removes the cross-step dependency
        # instead of documenting it again: per rb-428 / , the durable
        # pattern is to move the obligation into the script, never into another
        # instruction telling the LLM to remember.
        #
        # Gated on staleness so the common fresh case costs zero subprocesses.
        # `not checked` covers the missing-compact case, which used to make
        # this whole script a no-op on a fresh agent.
        pre = _compact_staleness()
        if pre.get("stale") or not pre.get("checked"):
            refresh_info = _refresh_compact()
        compact = _load_compact()
        if compact is None:
            print(json.dumps({
                "subcommand": args.subcommand,
                "summary": "no aspirations-compact.json (run load-aspirations-compact.sh first)",
                "flags": [],
                "compact_refresh": refresh_info,
            }))
            sys.exit(0)

    try:
        result = DISPATCH[args.subcommand](args, config, compact)
    except KeyError as e:
        print(json.dumps({
            "subcommand": args.subcommand,
            "summary": f"ERROR missing config key: {e}",
            "flags": ["error"],
        }))
        sys.exit(2)

    #  — staleness is reported at the SINGLE output chokepoint, so
    # all 9 subcommands are covered without touching any of the 8 detectors
    # (they take `compact` as a parameter and none re-reads live state, so the
    # defect is uniform across them and the fix should be too).
    freshness = _compact_staleness(args.compact_path)
    result["compact_freshness"] = freshness
    if refresh_info is not None:
        result["compact_refresh"] = refresh_info
    if freshness.get("stale"):
        # Reaching here means the auto-refresh above did NOT resolve the
        # staleness (it errored, timed out, or the builder exited non-zero) —
        # or a --compact-path caller supplied a stale snapshot. Either way this
        # is no longer routine drift, it is a rebuild that failed, so fail LOUD.
        #
        # A stale run's verdict is not wrong-SHAPED, it is confidently-wrong-
        # VALUED — the summary reads exactly like a healthy one. Marking the
        # summary itself (not just a nested field) is what removes the silence,
        # because the summary is what a consumer reads first.
        # Headline the STALENESS MAGNITUDE (how far behind the source), not the
        # snapshot's wall-clock age — a 2m-old compact written 1.9m behind its
        # source is barely stale, while a 101m-old one 95m behind is the
        # originating incident. Both numbers ship; the actionable one leads.
        # Attribute the surviving staleness correctly. "rebuild failed" and
        # "rebuild worked but the shared world queue was written again in the
        # interval" are DIFFERENT problems pointing at different fixes, and in a
        # multi-agent fleet the second is routine — any partner filing a goal
        # writes that queue. Reporting the race as a builder failure sends the
        # reader to debug a builder that is working fine.
        # `refresh_info is None` has TWO causes and they are opposite findings.
        # It used to render only the first, which on the production path is the
        # one that essentially never happens: --compact-path is help-texted
        # "(for tests)", so a live run reaching here is ALWAYS the second cause.
        # Measured 2026-08-12 (bravo, uname -r 6.8.0-137-generic, live
        # 5-agent fleet): a run-all with no --compact-path reported "not
        # auto-rebuilt (explicit --compact-path)" while the world queue had
        # simply been written 1.6m into the detector pass by a partner. Cost ~4
        # tool calls chasing a flag nobody passed. That is the exact
        # misattribution the comment above forbids — it names the concurrent
        # write as routine and then the code sent the reader to a builder fault
        # by another name.
        if refresh_info is None and args.compact_path:
            rebuilt = "not auto-rebuilt (explicit --compact-path)"
        elif refresh_info is None:
            # Fresh at the pre-probe, so no rebuild was attempted OR needed;
            # the source moved during the run. Routine on a live fleet.
            rebuilt = ("was fresh at run start — source written DURING the run; "
                       "concurrent partner write, not a builder fault")
        elif refresh_info.get("rc") == 0:
            rebuilt = "rebuild SUCCEEDED — source written again since; likely a concurrent write, not a builder fault"
        else:
            rebuilt = f"auto-rebuild FAILED (rc={refresh_info.get('rc')})"
        # .get() with fallbacks, NOT bracket indexing: these three keys are set
        # together inside one branch of the probe, so any future edit that sets
        # `stale` without them would raise KeyError HERE — after all 8 detectors
        # already ran, discarding their entire output. The probe promises it
        # cannot break the detectors; that promise only holds if its consumer
        # honours it too (fresh-eyes finding F-001 on this file).
        ahead = freshness.get("source_ahead_minutes", "?")
        kind = freshness.get("newer_source_kind", "source")
        age = freshness.get("age_minutes", "?")
        result["summary"] = (
            f"[COMPACT STALE — {ahead}m behind the {kind} queue "
            f"(snapshot {age}m old; {rebuilt}); this verdict "
            f"is computed from that snapshot and may be wrong] "
            f"{result.get('summary', '')}"
        )
        result.setdefault("flags", []).append("compact_stale")

    log_script_decision("precheck-eval", {
        "subcommand": args.subcommand,
        "flags": result.get("flags", []),
        "summary": str(result.get("summary", ""))[:200],
    })
    print(json.dumps(result, ensure_ascii=False, default=str))
    sys.exit(1 if result.get("flags") else 0)


if __name__ == "__main__":
    main()
