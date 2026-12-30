#!/usr/bin/env python3
"""Defer Recheck — re-examine aged goal defers against live state.

For each goal with defer_reason != null older than --max-age-hours, re-probe
the defer condition. Currently handles:

  (a) "blocked_on_dependency: g-XXX must ..." — check if g-XXX is completed.
      If yes, clear defer_reason (dependency resolved). Resolution spans the
      LIVE queues AND aspirations-archive.jsonl (g-115-3916): a dep that
      completed inside a since-archived aspiration is absent from every live
      read, and resolving live-only reported it identically to an id that
      never existed — freezing g-005-17 for 37 days. See _read_archived_goals.
      It also spans the eviction census (g-306-851): a completed goal evicted
      from its aspiration survives only as an id there.
  (b) "Gated on g-X + g-Y" multi-goal clause — extract ALL g-ids inside the
      gating clause and require all completed before clearing. Excludes
      parenthetical g-ids outside the clause (rb-667 anti-overcapture).
  (c) "precondition_unmet: <jsonpath><op><value>" — JSON-path numeric
      comparator. Currently resolves `summary.*` paths against
      processor-run.sh summary; clears when condition met. Mechanism is
      structurally correct: re-runs each sweep against current state, so
      a defer that doesn't clear today auto-clears the moment external
      state advances to satisfy the condition. (g-115-342, iter-114)
  (d) "precondition_unmet: [roblox_]studio_session_required" — a session
      requirement is satisfied on a runner whose local-paths.conf declares the
      studio-session capability: the sweep stamps the goal's requires_capability
      (so only such runners select it), then clears the defer. Every other
      runner leaves it in place and says why; a keystroke/player-input marker
      keeps it user-only everywhere. (g-115-8703)

A `human_blocked:` or `member_paused:` defer is reported and never cleared,
whatever goals its text names: only a person can say that it is over.

Eligibility (added g-001-193, 2026-04-27; narrowed g-115-14202): goals whose
`deferred_until` is in the FUTURE are SKIPPED regardless of defer_reason
narrative. Rationale: a future deferred_until is the AUTHORITATIVE structured
time gate consumed by goal-selector.py. While it holds, defer_reason is parallel
narrative, not an independent constraint that defer-recheck must clear. Coverage
analysis of 16 over-aged unrecognized defers (g-001-193 investigation,
2026-04-27) showed ALL had deferred_until set; the right fix is structural-field
respect, not regex extension to cover narrative time-gate phrasings
("Wait N weeks", "T+Nd", "elapsed since DATE", etc.). The skip ends with the date
(`_deferred_until.has_future_deferred_until`, the predicate goal-selector.py also
uses): once it has passed the selector no longer treats it as a gate, the defer
text alone holds the goal until the 120 h fail-open, and this sweep evaluates the
goal like any other (g-374-720, g-318-113).

Future extensions (not yet implemented):

  (b) abstention expiry (both-agents-abstained, 72h TTL) — today handled by
      goal-selector.py at selection time, but a sweep here would surface
      cleared abstentions for observability.
  (c) infra-failure probes — re-run the canonical companion script for the
      skill named in defer_reason; clear on success.

Called by aspirations-precheck Phase 0.5b.3 (Stale-Defer Sweep). Dry-run by
default; --apply actually clears defer_reason via aspirations-update-goal.sh.

Exit: always 0 (reporting tool). Returns JSON:
  {
    "scanned": N,
    "eligible": N,         # defer_reason set AND age >= max_age_hours
    "cleared": N,          # dependency-type defers cleared (apply only)
    "would_clear": [...],  # dry-run list of goal_ids whose defer would clear
    "details": [...],      # per-goal reasoning
  }

Reference: g-115-154 (2026-04-21 session 55). Incident: g-115-71 defer cited
g-115-87 dependency which had been completed 3 days earlier; manual clear
unblocked the goal. Mirrors bravo's g-115-27 blocker-recheck (Layer C) for
participants:[user] blockers.
"""

from __future__ import annotations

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

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from _dt import parse_naive_iso  # noqa: E402  (shared tzinfo-stripping naive-ISO parse, )
from _deferred_until import has_future_deferred_until  # noqa: E402  ( SSOT shared with goal-selector.py and precondition-defer-recheck.py)
import _rt  # canonical Python -> daemon client (post-cutover; see _rt.py)
from _goal_census import census_evicted_ids  # noqa: E402  (ids of evicted goals, )

# Canonical path + fileop primitives. _paths.WORLD_DIR is the single source
# of truth for WORLD_PATH resolution (env var > local-paths.conf > default);
# do NOT reintroduce an inline conf parser here — it will silently diverge
# when _paths.py gains new resolution rules.
from _paths import WORLD_DIR
from _fileops import locked_append_jsonl
from _runner_capabilities import goal_required_capabilities, load_runner_capabilities


# --- Metrics logging (rb-468 / guard-389 — defer-false-positive rate) -------
# Appends one record per actual clear plus one per-run summary. Consumers
# derive "fraction of defers that clear on re-probe" from these events
# (goal  does the decision analysis on or after 2026-05-07).

def _resolve_metrics_log(cli_path):
    """Resolve the metrics log path.

    cli_path == ""     → disabled (explicit user request)
    cli_path is None   → <WORLD_DIR>/defer-recheck-metrics.jsonl
    cli_path otherwise → honor the explicit path
    """
    if cli_path == "":
        return None
    if cli_path is not None:
        return Path(cli_path)
    return Path(WORLD_DIR) / "defer-recheck-metrics.jsonl"


def _append_metric(path, record):
    """Append one record to the metrics JSONL. Fail-open by design.

    Metric-write failure must not abort the clearance run — the clear is
    the load-bearing work, the metric is instrumentation. Failures print
    to stderr so they stay visible instead of vanishing silently.
    """
    if path is None:
        return
    try:
        locked_append_jsonl(str(path), record)
    except Exception as e:
        print(f"[defer-recheck] WARN: metrics append failed: {e}",
              file=sys.stderr)

# Two patterns for dependency detection:
#   STRUCTURED: "blocked_on_dependency: g-NNN-NN" or "dependency: g-NNN-NN"
#   PROXIMITY:  "g-NNN-NN <blocking-verb>" or "<awaiting-verb> g-NNN-NN"
# The proximity pattern catches free-form LLM phrasings like " blocked"
# or "until  executes" that predate the structured convention.
# Both patterns collect ALL goal-ids mentioned — the caller checks whether
# ALL of them are completed before clearing (safer than first-match).
# THE `(?:-[a-z])?` SUFFIX IS LOAD-BEARING (guard-2414, ). Every id
# captured here is fed to `by_id.get(...)` — see _extract_dep_ids' callers at
# L270 and L295 — so a truncated capture does not fail loudly, it looks up a
# DIFFERENT record and decides on that. Without the suffix, `-c`
# captures as ``, which is not a goal at all: by_id returns None, the
# "all deps completed" test can never pass, and the defer is frozen FOREVER.
# STATE PLAINLY WHAT THIS FIX DID AND DID NOT DO ( audit,
# 2026-08-10): it is a LATENT-defect hardening, NOT a live-bug fix. Diffed
# old-vs-new extraction across all 35 live defer_reasons: the capture set
# changed on ZERO of them. 4 non-terminal goals DO name a suffixed dependency
# in their defer text ( -> -a,  -> -a,
#  and  -> -c), and in 2 of those the dependency is
# already completed — but they are frozen because their prose matches NO
# dependency pattern at all ("no recognized dependency pattern"), which the
# suffix has nothing to do with. Do not read those two facts as cause and
# effect; the first draft of this comment did, and the diff falsified it.
# The justification for widening is the SSOT alone: GOAL_ID_RE in
# aspirations.py admits `(-[a-z])?`, an extractor feeding by_id.get() must
# match the SSOT, and the failure mode when it does not is silent — a
# truncated id resolves to None and reads as a DELETED dependency
# ("dep  not found in queues"), i.e. a data problem rather than a
# regex one. That is why this class survives once it does go live.
DEP_STRUCTURED = re.compile(r"(?:blocked_on_dependency|dependency|depends on):\s*(g-\d+-\d+(?:-[a-z])?)", re.IGNORECASE)
DEP_PROXIMITY = re.compile(
    r"(?:(?:blocked on|awaiting|prerequisite|until)\s+(?:asp-\d+\s+)?(g-\d+-\d+(?:-[a-z])?))"
    r"|(?:(g-\d+-\d+(?:-[a-z])?)\s+(?:blocked|executes|completes|deploys|lands|resolves|fires))",
    re.IGNORECASE,
)

# Multi-goal gated-on clause (, iter-114). Catches "Gated on g-X
# <descriptor> + g-Y <descriptor>" form where the "+" or "and" connector
# joins two or more dependency goal-ids inside a single gating clause.
# Captures the clause text up to the first period or semicolon; the caller
# then extracts ALL g-ids within that clause. This handles 's
# "Gated on  measurement results +   capacity unlock"
# narrative — DEP_PROXIMITY would only catch one g-id with a "gated on"
# alternation, missing the second after the "+" connector.
DEP_GATED_CLAUSE = re.compile(
    r"gated\s+on\s+([^.;]+?)(?:[.;]|$)",
    re.IGNORECASE,
)
_GID_RE = re.compile(r"g-\d+-\d+(?:-[a-z])?", re.IGNORECASE)  # suffix load-bearing — see DEP_STRUCTURED note

# The two prefixes that never auto-clear (gates/defer_classifier.py). The goals such a text names say when
# the person can act, not that they did. The digest that asks the person also finds a goal by human_blocked:.
# test_defer_recheck_person_gated.py keeps this equal to goal-selector.py's _NEVER_EXPIRING_DEFER_PREFIXES.
PERSON_GATED_PREFIXES = ("human_blocked:", "member_paused:")

# Three additional precondition_unmet pattern handlers (, iter-110).
# Catch chronic narrative defers that the dep regexes above can't match:
#   ELAPSED:  "precondition_unmet: NNh_elapsed_since_g-XXX-YY_<event>" — clears
#             when cited goal completed AND elapsed >= NN hours.
#   TIMEGATE: "precondition_unmet: time-gate not_before=YYYY-MM-DD[Thh:mm:ss]" —
#             RECOGNIZED-ONLY (not auto-cleared). Per , narrative
#             time-gates should migrate to the structured `deferred_until`
#             field consumed by goal-selector. Reporting a recognized
#             pattern surfaces the migration recommendation; auto-clearing
#             would short-circuit the structural fix.
#   STUDIO:   "precondition_unmet: [roblox_]studio_session_required" — a session
#             requirement SATISFIED on a runner providing the studio-session
#             capability and RECOGNIZED-ONLY everywhere else (user-action gate;
#             aggregates count for batched-notification routing). The capability
#             is a per-box declaration, never probed
#             (_runner_capabilities.NEVER_AUTO_PROVIDED), so only a box whose
#             local-paths.conf asserts it clears these ().
#             "domain_session_required" has no capability behind it and stays
#             recognized-only. A defer naming a keystroke/player-input marker
#             stays user-only on every box (gates.capability markers).
PRECON_ELAPSED_RE = re.compile(
    r"precondition_unmet:\s*(\d+(?:\.\d+)?)h_elapsed_since_(g-\d+-\d+)(?:_\w+)?",
    re.IGNORECASE,
)
PRECON_TIMEGATE_RE = re.compile(
    r"precondition_unmet:\s*time[-_]gate\s+not_before=(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?)",
    re.IGNORECASE,
)
PRECON_STUDIO_RE = re.compile(
    r"precondition_unmet:\s*((?:roblox_)?studio_session_required|domain_session_required)",
    re.IGNORECASE,
)
# The runner capability that satisfies a studio session requirement. Declaration-
# only, never probed: see _runner_capabilities.NEVER_AUTO_PROVIDED.
STUDIO_SESSION_CAPABILITY = "studio-session"

# : Studio source freshness pattern. Recognizes defers whose
# precondition is "Studio has sync'd Lua post-<dep-commit>" — typically with
# an _AND_ clause naming a Studio-side test-scenario event. The dep portion
# is agent-checkable via `roblox-studio.sh deploy-state` (compares plugin's
# POSTed PLUGIN_VERSION against DOMAIN_REPO HEAD short-sha). The _AND_
# portion is genuinely Studio-action gated and never auto-clears here.
#
# Auto-clear semantics:
#   - dep present AND completed AND probe shows deploy_is_current=true AND
#     no _AND_ clause → CLEAR (whole defer satisfied)
#   - dep present AND completed AND probe.deploy_is_current=true AND
#     _AND_ clause present → SKIP with "source verified; remaining: <clause>"
#     (surfaces the actual remaining blocker per .claude/rules/verify-before-
#     assuming.md and outcome 4 of )
#   - dep missing / incomplete / probe stale / probe inconclusive → SKIP
#     with explanatory reason naming the failing leg
PRECON_STUDIO_SOURCE_RE = re.compile(
    r"precondition_unmet:\s*studio_source_at_post_(g[-_]\d+[-_]\d+)_commit"
    r"(?:_AND_(\w+))?",
    re.IGNORECASE,
)

# Pattern (d) — precondition_unmet: <jsonpath><op><value> [in <source-hint>]
# JSON-path numeric comparator (, iter-114). Resolves the dotted
# jsonpath against a configured data source and clears when the actual value
# satisfies the operator+value condition. First wired source: processor-run
# summary (`processor-run.sh summary` returns run_summary.json on stdout).
# Trigger: dotted path beginning with `summary.` (e.g., `summary.treesRefined`).
# Future sources to consider: pipeline-meta, aspirations-query auto-filer
# count, etc. — extend `_resolve_jsonpath_source` rather than the regex.
# OUT OF SCOPE for this handler:
#   - Free-form prose narratives (, ) — pure narrative is
#     not regex-extensible; converting to a structured precondition_unmet
#     phrasing is the right fix, not regex stretching here.
#   - Phase-completion gates ("Phase N <name> gate") — separate semantic;
#     would need its own handler that maps phase names to processor-run
#     phase status. Left for future Idea filing if 100h+ defer accumulates.
#   - Count-based "Nth_<event>" — separate semantic; would need a counter
#     source (auto-filer count via aspirations-query). Left for future Idea.
PRECON_JSONPATH_RE = re.compile(
    r"precondition_unmet:\s*([a-z_][\w]*(?:\.[a-z_][\w]*)+)\s*(>=|<=|==|!=|>|<)\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)


def _extract_dep_ids(text: str) -> list[str]:
    """Return all goal-ids cited as dependencies in defer_reason text."""
    ids: list[str] = []
    for m in DEP_STRUCTURED.finditer(text):
        ids.append(m.group(1))
    for m in DEP_PROXIMITY.finditer(text):
        gid = m.group(1) or m.group(2)
        if gid:
            ids.append(gid)
    # Multi-goal "gated on X + Y" clause: capture clause text and extract all
    # g-ids inside (handles connectors like "+", "and", "&"). The clause
    # boundary is period/semicolon/end-of-text — parenthetical g-ids outside
    # the clause (e.g., "( sibling pattern)") are correctly excluded.
    for cm in DEP_GATED_CLAUSE.finditer(text):
        for gm in _GID_RE.finditer(cm.group(1)):
            ids.append(gm.group(0))
    # De-dupe, preserve order
    seen: set[str] = set()
    out: list[str] = []
    for g in ids:
        if g not in seen:
            seen.add(g)
            out.append(g)
    return out


def _classify_time_gated_dep(g: dict, by_id: dict) -> dict | None:
    """Recognize-only (): deferred_until goal whose defer_reason
    names dependency goal-ids that have ALL completed.

    deferred_until stays authoritative (g-001-193) — this NEVER clears.
    But when the cited deps complete EARLY (before the gate date), the goal
    is an early-completion candidate the LLM should review: estimate-only
    gates ("resolve after g-X completes", date = outer-bound guess) can be
    acted on now; observation windows (resolves_no_earlier_than semantics,
    where elapsed TIME is the point) must stand. Auto-clearing cannot
    distinguish the two — a surfaced classification can (canonical case:
    g-115-2052 sat gated to 07-16 while its census dep g-115-2051 completed
    07-13 and fully resolved the underlying hypothesis; only manual
    grooming caught it). Mirrors the precon_timegate recognize-only
    precedent.
    """
    reason = g.get("defer_reason") or ""
    if not reason:
        return None
    dep_ids = _extract_dep_ids(reason)
    if not dep_ids:
        return None
    statuses = {did: (by_id.get(did) or {}).get("status") for did in dep_ids}
    if not all(s == "completed" for s in statuses.values()):
        return None
    return {"goal_id": g.get("id"), "action": "skipped",
            "pattern": "deps_complete_time_gated",
            "dep_ids": dep_ids,
            "reason": (f"all cited deps completed ({', '.join(dep_ids)}) but "
                       f"deferred_until={g.get('deferred_until')} holds the goal — "
                       f"early-completion candidate: review whether the time gate is "
                       f"still load-bearing (estimate-only gates can resolve now; "
                       f"observation windows must stand). Never auto-cleared.")}


def _try_precon_elapsed(reason: str, by_id: dict) -> dict | None:
    """Pattern (a) — precondition_unmet: NNh_elapsed_since_g-XXX-YY_<event>.

    Clears when cited dep goal is completed AND `now - completed_date` >=
    target hours. Catches deploy/ship soak-window defers (e.g., g-115-192
    waiting 24h after g-115-191's favicon deploy).
    """
    m = PRECON_ELAPSED_RE.search(reason)
    if not m:
        return None
    target_hours = float(m.group(1))
    dep_id = m.group(2)
    dep = by_id.get(dep_id)
    if not dep:
        return {"action": "skipped",
                "reason": f"precon_elapsed: dep {dep_id} not found in queues"}
    if dep.get("status") != "completed":
        return {"action": "skipped",
                "reason": f"precon_elapsed: dep {dep_id} status={dep.get('status')}"}
    completed_ts = dep.get("completed_at") or dep.get("completed_date")
    if not completed_ts:
        # An evicted dep has no timestamp, only a minimum age ().
        min_age = dep.get("_evicted_min_age_hours")
        if min_age is not None:
            if target_hours <= min_age:
                return {"action": "clear",
                        "reason": f"precon_elapsed: dep {dep_id} completed and evicted, "
                                  f"so at least {min_age:.0f}h old >= target={target_hours}h",
                        "dep_ids": [dep_id]}
            return {"action": "skipped",
                    "reason": f"precon_elapsed: dep {dep_id} completed and evicted (no "
                              f"completion time, at least {min_age:.0f}h old); cannot "
                              f"show target={target_hours}h"}
        return {"action": "skipped",
                "reason": f"precon_elapsed: dep {dep_id} completed but no completed_at/completed_date"}
    elapsed = _age_hours(completed_ts)
    if elapsed is None or elapsed < target_hours:
        elapsed_str = f"{elapsed:.1f}h" if elapsed is not None else "unparseable"
        return {"action": "skipped",
                "reason": f"precon_elapsed: dep {dep_id} elapsed={elapsed_str} < target={target_hours}h"}
    return {"action": "clear",
            "reason": f"precon_elapsed: dep {dep_id} elapsed={elapsed:.1f}h >= target={target_hours}h",
            "dep_ids": [dep_id]}


def _try_precon_timegate(reason: str) -> dict | None:
    """Pattern (b) — precondition_unmet: time-gate not_before=DATE.

    Per g-001-193 finding: narrative time-gates should migrate to the
    structured `deferred_until` field consumed by goal-selector. This
    handler RECOGNIZES the pattern but does NOT auto-clear — auto-clearing
    would short-circuit the structural fix and re-encode the same regex-
    extension drift the prior investigation explicitly rejected.
    Reports a migration recommendation as the skip reason.
    """
    m = PRECON_TIMEGATE_RE.search(reason)
    if not m:
        return None
    target = m.group(1)
    return {"action": "skipped",
            "reason": (f"precon_timegate: not_before={target} — narrative time-gate "
                       f"recognized; recommend migration to deferred_until structured "
                       f"field (g-001-193 finding)")}


def _has_keystroke_marker(reason: str) -> bool:
    """True when the defer text names a keystroke / player-input gate.

    Asks gates.capability's own classifier, the single source of the keystroke
    split, so retiring that split (g-115-12250) moves this handler by the same
    edit instead of leaving a second marker list behind. A classifier that cannot
    run reads as True: clearing a user-only gate wrongly is the unsafe direction,
    a missed clear is the status quo (cf. _read_archived_goals).
    """
    try:
        from gates.capability import _classify_session_requirement
        return _classify_session_requirement("", reason) == "user_keystroke_required"
    except Exception as e:
        print(f"[defer-recheck] WARN: keystroke classifier unavailable ({e}); "
              f"treating the studio defer as keystroke-gated", file=sys.stderr)
        return True


def _try_precon_studio(reason: str, runner_caps=None) -> dict | None:
    """Pattern (c) — precondition_unmet: [roblox_]studio_session_required.

    A session requirement is a property of the RUNNER: satisfied on the box that
    holds the live session, a user-action gate everywhere else (g-115-8703).
    `runner_caps` is the capability set the runner provides
    (_runner_capabilities.load_runner_capabilities); None reads as lacking.

      * runner provides studio-session and the defer names no keystroke marker ->
        clear, and ask the caller to stamp requires_capability so only runners
        providing it select the goal afterwards;
      * runner provides it but the defer names a keystroke/player-input gate ->
        skipped, user-only (g-115-12250 owns retiring that half);
      * runner lacks it, or the token is domain_session_required (no capability
        behind it) -> skipped. Recognized-only so the sweep classifies these
        distinctly from "no recognized dependency pattern" and the caller can
        aggregate count for batched-notification routing when 3+ accumulate (per
        studio-verify-queue protocol).
    """
    m = PRECON_STUDIO_RE.search(reason)
    if not m:
        return None
    token = m.group(1).lower()
    if token == "domain_session_required":
        return {"action": "skipped",
                "reason": ("precon_studio: domain_session_required — user-action "
                           "gate, queue for batched smoke test (no auto-clear)")}
    have = ",".join(sorted(runner_caps or ())) or "none"
    if STUDIO_SESSION_CAPABILITY not in (runner_caps or ()):
        return {"action": "skipped",
                "reason": (f"precon_studio: {token} — user-action gate on this runner: it "
                           f"does not provide {STUDIO_SESSION_CAPABILITY} (runner has: {have}); "
                           f"queue for batched smoke test, or a box declaring "
                           f"RUNNER_CAPABILITIES_PROVIDES={STUDIO_SESSION_CAPABILITY} clears it "
                           f"(no auto-clear here)")}
    if _has_keystroke_marker(reason):
        return {"action": "skipped",
                "reason": (f"precon_studio: {token} — runner provides "
                           f"{STUDIO_SESSION_CAPABILITY} but the defer names a keystroke/"
                           f"player-input gate (or the classifier could not run): user-only, "
                           f"no auto-clear")}
    return {"action": "clear",
            "reason": (f"precon_studio: {token} — runner provides "
                       f"{STUDIO_SESSION_CAPABILITY} (runner has: {have}); session "
                       f"requirement satisfied on this box"),
            "stamp_capability": STUDIO_SESSION_CAPABILITY}


def _try_precon_studio_source(reason: str, by_id: dict) -> dict | None:
    """Pattern (e) — precondition_unmet: studio_source_at_post_<dep>_commit[_AND_<event>].

    Recognizes Studio source freshness defers (g-274-18, g-274-23 family).
    Dep portion is agent-checkable via roblox-studio.sh deploy-state which
    compares plugin's POSTed PLUGIN_VERSION against DOMAIN_REPO HEAD
    short-sha (g-275-08 / rb-711 infrastructure). _AND_ clause names a
    Studio-action gate that this handler cannot resolve — surface it as
    the remaining blocker per outcome 4 of g-001-271.

    Auto-clear ONLY when both (a) dep is completed AND (b) probe shows
    deploy_is_current=true AND (c) no _AND_ clause is present.
    """
    m = PRECON_STUDIO_SOURCE_RE.search(reason)
    if not m:
        return None
    # Goal-id captured from regex may have underscores (defer text uses
    # `g_274_22` form because hyphens would terminate the regex word class).
    # Normalize to the canonical hyphen form for queue lookup.
    dep_id_raw = m.group(1)
    dep_id = dep_id_raw.replace("_", "-")
    and_clause = m.group(2)  # None when no _AND_ part

    dep = by_id.get(dep_id)
    if not dep:
        return {"action": "skipped",
                "reason": f"precon_studio_source: dep {dep_id} not found in queues"}
    if dep.get("status") != "completed":
        return {"action": "skipped",
                "reason": f"precon_studio_source: dep {dep_id} status={dep.get('status')!r}"}

    # Probe Studio plugin freshness inline via urllib + git log. roblox-studio.sh
    # deploy-state is the canonical wrapper (), but subprocess.run from
    # Python on Windows cannot reliably invoke bash scripts under OneDrive paths
    # — Git Bash subprocess fails to materialize OneDrive Files-On-Demand
    # entries that succeed for direct Python file I/O (verified rc=127 reproduce
    # 2026-05-07). We replicate the script's logic in-process: GET /api/plugin-
    # version + `git log -1 --format=%h` against DOMAIN_REPO. Same probe shape,
    # same match policy (: layered label / exact / ancestry).
    # If `roblox-studio.sh deploy-state` evolves the policy, mirror the change
    # here. MIRRORED 2026-08-28 (): deploy-state renamed its verdict
    # keys to plugin-scoped names (plugin_deploy_is_current / plugin_file_verified
    # / plugin_content_hash_verified) because the old bare names read as claims
    # about the deployed GameScripts and two readers misread them. NO CODE CHANGE
    # IS NEEDED HERE — this function never parses deploy-state's JSON, it probes
    # /api/plugin-version directly — but the SCOPE the rename makes explicit
    # applies to this probe verbatim: it proves the bridge PLUGIN is fresh and
    # says NOTHING about the ~145 ServerScriptService.AyoaiServerScripts
    # instances. That matters here specifically because this is the path that
    # AUTO-CLEARS a roblox_studio_source defer (guard-5050). (Reference: rb-373 deploy-vs-HEAD pattern;  plugin-version
    # POST infrastructure;  ancestry-policy refinement.)
    import urllib.request
    import urllib.error
    bridge_base = os.environ.get("BRIDGE_BASE", "http://127.0.0.1:28080")
    try:
        req = urllib.request.Request(bridge_base + "/api/plugin-version")
        with urllib.request.urlopen(req, timeout=5) as resp:
            probe_body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as e:
        return {"action": "skipped",
                "reason": f"precon_studio_source: bridge unreachable at {bridge_base} ({e.reason}) — start-bridge first"}
    except Exception as e:
        return {"action": "skipped",
                "reason": f"precon_studio_source: bridge probe failed: {e}"}

    roblox_repo_env = os.environ.get("DOMAIN_REPO", "").strip()
    if not roblox_repo_env:
        return {"action": "skipped",
                "reason": "precon_studio_source: DOMAIN_REPO env var not set — required for studio-source check"}
    roblox_repo = Path(roblox_repo_env)
    if not (roblox_repo / ".git").exists():
        return {"action": "skipped",
                "reason": f"precon_studio_source: DOMAIN_REPO not found at {roblox_repo} (set DOMAIN_REPO env)"}
    rc, head_out, head_err = _run(["git", "-C", str(roblox_repo), "log", "-1", "--format=%h"])
    if rc != 0 or not head_out.strip():
        return {"action": "skipped",
                "reason": f"precon_studio_source: git log failed in {roblox_repo}: rc={rc} err={(head_err or '')[:80]!r}"}
    head_sha = head_out.strip()

    reported_version = probe_body.get("version")
    if not reported_version:
        # Bridge reachable but plugin has not POSTed yet (Studio offline / disabled).
        details_reason = probe_body.get("reason", "plugin has not reported")
        return {"action": "skipped",
                "reason": (f"precon_studio_source: dep {dep_id} complete BUT probe inconclusive "
                           f"(no_plugin_version: {details_reason}, head_sha={head_sha!r})")}

    # Match policy mirrors roblox-studio.sh deploy-state (): layered
    # check — goal-id label fast-path, then exact short/long sha startswith,
    # then `git merge-base --is-ancestor` for the bump-then-commit steady
    # state where reported is HEAD's parent. Without ancestry, the bump cycle
    # would always read "stale" because bumping PLUGIN_VERSION advances HEAD
    # by 1 and the plugin reports its own bump-time HEAD (now HEAD's parent).
    ancestry_rc = None
    if reported_version.startswith("g-"):
        # Plugin version is a goal-id label, not a sha. Per  design
        # this is an info state, not a stale signal — but it ALSO means we
        # can't auto-clear the studio_source defer because we have no SHA
        # to compare. Treat as inconclusive.
        deploy_current = None
        probe_status = "label_not_sha"
    elif (reported_version.startswith(head_sha)
          or head_sha.startswith(reported_version)
          or reported_version == head_sha):
        deploy_current = True
        probe_status = "current"
    else:
        # Ancestry probe. exit 0 = ancestor (current modulo bump-cycle lag),
        # exit 1 = not an ancestor (truly stale or unrelated branch),
        # exit 128 = unresolvable ref (sha doesn't exist in repo).
        rc_anc, _stdout_anc, _stderr_anc = _run(
            ["git", "-C", str(roblox_repo), "merge-base", "--is-ancestor",
             reported_version, "HEAD"]
        )
        ancestry_rc = rc_anc
        if rc_anc == 0:
            deploy_current = True
            probe_status = "ancestor_current"
        elif rc_anc == 1:
            deploy_current = False
            probe_status = "stale"
        else:
            deploy_current = None
            probe_status = "unknown_ref"

    if deploy_current is True:
        # Source verified. Check AND clause.
        if and_clause:
            return {"action": "skipped",
                    "reason": (f"precon_studio_source: source verified "
                               f"(probe.status={probe_status}, plugin={reported_version!r}, "
                               f"dep {dep_id} complete); remaining blocker: "
                               f"{and_clause} (Studio-side action gate)"),
                    "dep_ids": [dep_id]}
        return {"action": "clear",
                "reason": (f"precon_studio_source: dep {dep_id} complete AND plugin "
                           f"current (reported={reported_version!r} matches head={head_sha!r})"),
                "dep_ids": [dep_id]}
    if deploy_current is None:
        # Inconclusive — label-not-sha or unknown_ref. Bridge-unreachable and
        # no-plugin-version paths return earlier (lines ~354/376). probe_body is
        # the bridge response; details may carry server-side reason text. (Bug
        # fix: previously referenced an undefined `probe` here — would NameError
        # if the label_not_sha branch fired.)
        details_reason = (probe_body.get("details") or {}).get("reason", "")
        return {"action": "skipped",
                "reason": (f"precon_studio_source: dep {dep_id} complete BUT probe inconclusive "
                           f"(status={probe_status!r}, ancestry_rc={ancestry_rc!r}, "
                           f"reason={details_reason!r})")}
    return {"action": "skipped",
            "reason": (f"precon_studio_source: dep {dep_id} complete BUT plugin stale "
                       f"(reported={reported_version!r} != head={head_sha!r})")}


# ----- JSON-path source resolution + comparator helpers () ---------
# Sentinel used by _walk_jsonpath to distinguish "missing key" from a real
# falsy value (None, 0, ""). Module-level so identity comparisons stay cheap.
_MISSING = object()


def _resolve_jsonpath_source(jsonpath: str) -> tuple[dict | None, str | None]:
    """Resolve a precondition jsonpath to a (data, source_name_or_err) tuple.

    Currently wires one source: `summary.*` paths resolve against
    `world/scripts/processor-run.sh summary` (returns run_summary.json on
    stdout; default JSON mode). Returns (None, error_string) when the
    source is unavailable or the prefix has no registered source — caller
    surfaces error_string in the skip diagnostic so future readers can
    distinguish real not-yet-met conditions from infrastructure failures.

    Adding a new source: register the prefix here (`pipeline_meta.*`,
    `auto_filer_count.*`, etc.) and shell out to the canonical companion
    script. Per probe-with-canonical-code-path: do NOT inline equivalent
    discovery commands — call the script the live system uses.
    """
    if jsonpath.lower().startswith("summary."):
        # SSOT: PROCESSOR_DIR is defined in world/scripts/processor-run.sh:28.
        # We read run_summary.json directly because shelling to bash from
        # Python on Windows is unreliable (PATH-resolved `bash` may be WSL
        # bash, which exits 127 on Win-style paths). The script's `summary`
        # subcommand (line 599) is `cat run_summary.json` — same semantics
        # without the cross-shell hazard. If PROCESSOR_DIR ever moves,
        # set PROCESSOR_DIR in the environment AND update processor-run.sh:28.
        processor_dir_env = os.environ.get("PROCESSOR_DIR", "").strip()
        if not processor_dir_env:
            return (None,
                    "PROCESSOR_DIR env var not set — required for summary.* deferral source")
        runs_dir = Path(processor_dir_env) / "output" / "runs"
        if not runs_dir.exists():
            return (None, f"processor runs dir not found at {runs_dir}")
        run_dirs = [p for p in runs_dir.iterdir() if p.is_dir()]
        if not run_dirs:
            return (None, "no processor run directories found")
        latest = max(run_dirs, key=lambda p: p.stat().st_mtime)
        summary_file = latest / "run_summary.json"
        if not summary_file.exists():
            return (None, f"latest run {latest.name} has no run_summary.json (run may have crashed)")
        try:
            return (json.loads(summary_file.read_text()),
                    f"processor-run.summary({latest.name})")
        except Exception as e:
            return (None, f"failed to parse {summary_file.name}: {e}")
    return (None, f"no source registered for jsonpath prefix '{jsonpath.split('.')[0]}'")


def _walk_jsonpath(data, path: str):
    """Walk a dotted path through a dict; return value or sentinel _MISSING."""
    cur = data
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def _compare_numeric(actual, op: str, expected: float) -> bool:
    """Numeric compare per operator. Returns False on type mismatch."""
    try:
        a = float(actual)
    except (TypeError, ValueError):
        return False
    if op == ">":  return a > expected
    if op == "<":  return a < expected
    if op == ">=": return a >= expected
    if op == "<=": return a <= expected
    if op == "==": return a == expected
    if op == "!=": return a != expected
    return False


def _try_precon_jsonpath(reason: str) -> dict | None:
    """Pattern (d) — precondition_unmet: <jsonpath><op><value>.

    Resolves jsonpath against a configured data source (currently processor-
    run summary). Clears when actual value satisfies operator+value
    condition. Skips with explanatory diagnostic when source is unavailable,
    path is missing, or condition not met. Mechanism is structurally correct:
    a defer that does not clear today (state hasn't advanced) clears on the
    next sweep where state does advance, without further code changes.
    """
    m = PRECON_JSONPATH_RE.search(reason)
    if not m:
        return None
    path, op, val_str = m.group(1), m.group(2), m.group(3)
    try:
        expected = float(val_str)
    except ValueError:
        return {"action": "skipped",
                "reason": f"precon_jsonpath: invalid numeric value {val_str!r}"}
    data, src_or_err = _resolve_jsonpath_source(path)
    if data is None:
        return {"action": "skipped",
                "reason": f"precon_jsonpath: source unavailable ({src_or_err})"}
    actual = _walk_jsonpath(data, path)
    if actual is _MISSING:
        return {"action": "skipped",
                "reason": f"precon_jsonpath: path '{path}' missing in {src_or_err}"}
    if _compare_numeric(actual, op, expected):
        return {"action": "clear",
                "reason": f"precon_jsonpath: {path}={actual} {op} {expected} (source={src_or_err})"}
    return {"action": "skipped",
            "reason": f"precon_jsonpath: {path}={actual} does not satisfy {op}{expected} (source={src_or_err})"}


def _try_new_patterns(reason: str, by_id: dict, runner_caps=None) -> dict | None:
    """Try all five narrative-pattern handlers in priority order.

    g-115-340 added precon_elapsed/precon_timegate/precon_studio.
    g-115-342 added precon_jsonpath as the last fallback.
    g-001-271 added precon_studio_source — Studio plugin freshness via
    roblox-studio.sh deploy-state (g-275-08 / rb-711 infrastructure).
    Order matters: precon_studio_source is checked BEFORE precon_studio
    because the more-specific pattern (`studio_source_at_post_*`) shares
    the `studio` keyword with the broader user-action gate; running the
    specific check first prevents a false skip via the broader handler.
    precon_elapsed is the cheapest auto-clear path (no external probe);
    the others are state-dependent (timegate is recognize-only;
    studio clears only on a runner providing studio-session, g-115-8703 —
    `runner_caps` is that runner's capability set; studio_source calls a
    probe; jsonpath reads a file). Returns a dict with keys
    {action, reason, [dep_ids,] pattern} when any handler matches;
    None when none match (caller falls back to the "no recognized
    dependency pattern" skip).
    """
    r = _try_precon_elapsed(reason, by_id)
    if r is not None:
        r["pattern"] = "precon_elapsed"
        return r
    r = _try_precon_studio_source(reason, by_id)
    if r is not None:
        r["pattern"] = "precon_studio_source"
        return r
    r = _try_precon_timegate(reason)
    if r is not None:
        r["pattern"] = "precon_timegate"
        return r
    r = _try_precon_studio(reason, runner_caps)
    if r is not None:
        r["pattern"] = "precon_studio"
        return r
    r = _try_precon_jsonpath(reason)
    if r is not None:
        r["pattern"] = "precon_jsonpath"
        return r
    return None


# --- : free-form defers that state a landing fact -----------------
# A defer whose text says a commit LANDED, or waits for a pull request, is never
# re-tested by the handlers above. This read-only lane prints the ones whose cited
# commit or pull request contradicts the text. It never clears: clearing stays a
# Body decision (probe-before-defer.md rule 4).
_LANDED_WORDS = re.compile(r"\b(landed|already in main|is in main|on main|committed as|shipped)\b", re.I)
_AWAIT_WORDS = re.compile(r"\b(not merged|unmerged|awaits?|awaiting|waits?|waiting|until|turn|open)\b", re.I)
_SHA_TOKEN = re.compile(r"(?<![\w./-])([0-9a-f]{7,40})(?![\w-])")
_PR_TOKEN = re.compile(r"(?:(?P<owner>[A-Za-z0-9._-]+)/)?(?P<repo>[A-Za-z][A-Za-z0-9._]*(?:-[A-Za-z0-9._]+)+)\s+(?:PR|pull request)\s*#?(?P<n>\d+)\b", re.I)
_PR_OWNER_CACHE: dict = {}
LANDED_TARGET_REF = "origin/main"


def _sha_landed(sha: str, target: str = LANDED_TARGET_REF):
    """True: sha is an ancestor of target, or a patch-equivalent commit is on it
    (a squash or a carry lands the same change under a new sha). False: neither.
    None: the sha is unknown here, so nothing can be said."""
    rc, _o, _e = _run(["git", "rev-parse", "--verify", "--quiet", sha + "^{commit}"])
    if rc != 0:
        return None
    rc, _o, _e = _run(["git", "merge-base", "--is-ancestor", sha, target])
    if rc == 0:
        return True
    if rc != 1:
        return None
    rc, out, _e = _run(["git", "cherry", target, sha, sha + "^"])
    if rc == 0 and out.strip() and all(ln.startswith("-") for ln in out.splitlines() if ln.strip()):
        return True
    return False


def _pr_owner():
    if "o" not in _PR_OWNER_CACHE:
        owner = os.environ.get("DEFER_RECHECK_PR_OWNER", "").strip()
        if not owner:
            rc, out, _e = _run(["gh", "api", "user", "--jq", ".login"])
            owner = out.strip() if rc == 0 else ""
        _PR_OWNER_CACHE["o"] = owner
    return _PR_OWNER_CACHE["o"]


def _pr_merged(repo_path: str, number: int):
    """True or False from the code host's merged flag; None when it could not be read."""
    rc, out, _e = _run(["gh", "api", "repos/%s/pulls/%d" % (repo_path, number), "--jq", ".merged"])
    if rc != 0:
        return None
    return {"true": True, "false": False}.get(out.strip())


def _landed_claim_mismatch(reason: str) -> list:
    """Report-only. Each item names the cited commit or pull request and what was read.
    kinds: sha_not_landed (text says landed, the sha is on neither path to the target),
    pr_already_merged (text waits for or doubts a merge, the host reads merged)."""
    found = []
    if _LANDED_WORDS.search(reason):
        for m in _SHA_TOKEN.finditer(reason):
            sha = m.group(1)
            if not (re.search(r"[a-f]", sha) and re.search(r"\d", sha)):
                continue
            if _sha_landed(sha) is False:
                found.append({"kind": "sha_not_landed", "cited": sha[:12], "target": LANDED_TARGET_REF})
    if _AWAIT_WORDS.search(reason):
        for m in _PR_TOKEN.finditer(reason):
            owner = m.group("owner") or _pr_owner()
            if not owner:
                continue
            path = "%s/%s" % (owner, m.group("repo"))
            if _pr_merged(path, int(m.group("n"))) is True:
                found.append({"kind": "pr_already_merged", "cited": "%s PR %s" % (m.group("repo"), m.group("n"))})
    return found


def _run(argv, input_text=None):
    try:
        result = subprocess.run(argv, input=input_text, capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
    except OSError as e:
        # A program this box does not have (gh in a home) is a probe that could not
        # be read, for this one goal; the sweep goes on ().
        return 127, "", str(e)
    return result.returncode, result.stdout, result.stderr


# () _py deleted with its last caller, _clear_defer, which now routes
# through _rt.aspirations_update_goal. `_run` above STAYS — it is still used for
# read-only `git log` / merge-base probes, which are not daemon-migrated
# operations and are the legitimate use of a subprocess here. What must not come
# back is a sys.executable hop into a migrated core/scripts CLI.


def _read_goals(source, asps_out=None):
    """Return list of goals from world or agent queue.

    `asps_out`, when given, collects each aspiration so main() can read its
    eviction census.

    Uses the daemon via _rt (aspirations.py read CLI was deleted in the
    2026-05-14 cutover; _rt is the canonical Python -> daemon client).
    Decode path is g-115-766-tolerant via `_rt.tolerant_decode_aggregate`
    (extracted from this site + 3 siblings via g-115-949). Replaces the
    prior silent-collapse `except json.JSONDecodeError: return []` that
    would hide corruption behind a "no goals to recheck" no-op.

    RtError is FATAL (sys.exit(1)) per guard-383: the caller
    merges this function's world+agent reads into a single aggregate
    (`_read_goals("world") + _read_goals("agent")`), and a silent [] from
    one source would poison the merged set with a complete-looking lie —
    cleared defers based on a half-view. Mirrors the canonical pattern in
    parent-supersession-sweep.py / blocker-recheck.py / the rest
    of the g-115-797 catalogue. The defer-recheck.sh wrapper swallows
    non-zero exit so a transient daemon outage just leaves the defers
    untouched for the next sweep — no regression on daemon-up.
    """
    try:
        out = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        # guard-383: source error is FATAL for the N>=2-source aggregator
        # pattern (line 702 merges "world" + "agent"). A silent [] would
        # poison the merged aggregate with a complete-looking lie.
        print(f"[defer-recheck] {source} read failed: {e.body or e}",
              file=sys.stderr)
        sys.exit(1)
    data = _rt.tolerant_decode_aggregate(f"[defer-recheck] {source}", out)
    if data is None:
        return []
    goals = []
    for asp in (data.get("aspirations") if isinstance(data, dict) else data) or []:
        if asps_out is not None:
            asps_out.append(asp)
        for g in asp.get("goals", []) or []:
            g["_source"] = source
            g["_aspiration_id"] = asp.get("id")
            goals.append(g)
    return goals


def _read_archived_goals(source, asps_out=None):
    """Return goals nested inside ARCHIVED aspirations for one source.

    `asps_out` collects the aspirations, as in `_read_goals`.

    The live read (`_read_goals`) sees only aspirations-*.jsonl. When an
    aspiration COMPLETES it moves to aspirations-archive.jsonl and every one
    of its goals vanishes from that view — so a dependency that completed and
    was then archived resolves to nothing, and the sweep reports it exactly
    the way it reports an id that never existed. That collapse is the
    g-115-3916 defect: g-005-17 sat frozen 37 DAYS citing g-316-08, which had
    completed 2026-06-22 inside the since-archived asp-316, while this sweep
    ran every iteration and reported nothing wrong.

    The incentive is inverted, which is why it survived so long: archiving a
    completed aspiration is CORRECT housekeeping, and performing it is what
    makes every defer citing one of its goals permanently unclearable. The
    defer's own promise ("auto-clears when X completes") is then what stops a
    human re-checking it. Same family as guard-1802 — a predicate blind to
    part of the population it covers, where a clean run and an empty run are
    indistinguishable.

    FAIL-SOFT, deliberately asymmetric to `_read_goals`. That function exits(1)
    on RtError per guard-383, because a silent [] there would poison the
    aggregate and clear defers on a half-view — a WRONG-CLEAR. Here the failure
    mode is the opposite: losing the archive degrades to exactly the pre-fix
    behavior (an archived dep stays unresolved, the defer stays put), a
    MISSED-CLEAR. Wrong-clear is unsafe and must be fatal; missed-clear is the
    status quo ante and must not take the sweep down with it. The degradation
    is reported, never silent — see `archive_read_failed` in the JSON output.
    """
    try:
        out = _rt.aspirations_read(source=source, archive=True)
    except _rt.RtError as e:
        print(f"[defer-recheck] {source} archive read failed (degrading to "
              f"live-only for this source): {e.body or e}", file=sys.stderr)
        return None
    data = _rt.tolerant_decode_aggregate(f"[defer-recheck] {source} archive", out)
    if data is None:
        # EMPTY BODY IS A VALID STATE, NOT A FAILURE — tolerant_decode_aggregate
        # documents None as "genuinely empty" and every sibling maps it to [].
        # Returning None here instead would mark a source whose archive is simply
        # empty (a fresh world, a source with nothing archived yet) as
        # archive_read_failed, and SILENTLY — the RtError branch above prints a
        # diagnostic, this path prints nothing. That would flip archive_degraded
        # to true on every not-found detail, i.e. the sweep would disown its own
        # correct verdicts. Caught by fresh-eyes review of this file ();
        # only the RtError branch above is a real read failure.
        return []
    # ?archive=1 returns a BARE list of aspirations, not the {"aspirations": [...]}
    # envelope the active reads use. Handle both so a future endpoint change
    # cannot silently empty this index.
    asps = data.get("aspirations") if isinstance(data, dict) else data
    goals = []
    for asp in asps or []:
        if asps_out is not None:
            asps_out.append(asp)
        for g in asp.get("goals", []) or []:
            g["_source"] = source
            g["_aspiration_id"] = asp.get("id")
            g["_archived"] = True
            goals.append(g)
    return goals


def _eviction_floor_hours():
    """Hours a completed goal is at least old once evicted ().

    aspirations-evict-completed.py refuses to evict anything younger than
    aspirations_eviction.age_days. 0.0 (infer nothing) when the config cannot
    be read, and that is said on stderr.
    """
    try:
        from _yaml_load import safe_load as _safe_load
        cfg = CORE_ROOT / "config" / "aspirations.yaml"
        data = _safe_load(cfg.read_text(encoding="utf-8"))
        return float(data["aspirations_eviction"]["age_days"]) * 24
    except Exception as e:  # noqa: BLE001 - any unreadable config infers nothing
        print(f"[defer-recheck] eviction age unreadable, inferring none: {e}",
              file=sys.stderr)
        return 0.0


def _age_hours(ts):
    if not ts:
        return None
    try:
        t = parse_naive_iso(ts)
        return (dt.datetime.now() - t).total_seconds() / 3600
    except Exception:
        return None


def _clear_defer(source, goal_id):
    """Clear defer_reason via the typed daemon client.

    Returns (ok, detail) — detail is None on success, else the daemon's own
    error body. Callers MUST surface detail, never reduce it to a boolean
    (rb-10397).

    THE DELETED "INVARIANT" (g-115-9621). This docstring used to assert: "The
    shell wrapper aspirations-update-goal.sh just sources _paths.sh + execs
    aspirations.py, so calling aspirations.py directly loses nothing
    functional." That was true before the 2026-05-14 daemon cutover and has
    been FALSE since: the wrapper is daemon-aware and its real body is
    `rt_call POST /v1/aspirations/update-goal`, so calling aspirations.py
    direct loses the entire daemon path. It survived four months because it
    reads as a reasoned invariant rather than a dated claim (rb-8970: an
    in-file comment asserting its own context is not evidence).

    The half of it that is STILL TRUE — do not shell out to the .sh wrapper
    from Python — is now enforced by guard-1322 / guard-555 and satisfied by
    this typed client, which reaches the daemon over urllib with no bash in
    the path at all. Measured 2026-09-11: the old CLI call failed on one box
    ('NoneType' object has no attribute 'get', every eligible goal
    clear_failed) while succeeding on another box — same own-cloud backend. Box-
    dependent silence is the failure mode this replaces."""
    try:
        _rt.aspirations_update_goal(goal_id, "defer_reason", None,
                                    source=source)
    except _rt.RtError as e:
        return False, str(e.body or e)
    return True, None


def _stamp_capability(goal, token):
    """Add `token` to the goal's requires_capability, keeping what it already has,
    so only a runner providing it selects the goal once its defer is cleared
    (g-115-8703).

    Without the stamp, clearing a session-requirement defer from the box that
    holds the session would expose the goal to every runner: a box lacking the
    session would pick it up, defer it again, and the next sweep on the session
    box would clear it again. Returns (ok, detail) like _clear_defer. The caller
    skips a goal that already carries the token, and stamps BEFORE clearing, so a
    failed stamp leaves the defer in place instead of the goal exposed to runners
    that cannot execute it.
    """
    have = sorted(goal_required_capabilities(goal))
    try:
        _rt.aspirations_update_goal(goal["id"], "requires_capability",
                                    have + [token], source=goal["_source"])
    except _rt.RtError as e:
        return False, "requires_capability stamp failed: " + str(e.body or e)
    return True, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-age-hours", type=float, default=2.0,
                    help="Minimum defer age before recheck (default 2h)")
    ap.add_argument("--apply", action="store_true",
                    help="Actually clear defer_reason (default: dry-run)")
    ap.add_argument("--output", choices=["json", "human"], default="json")
    ap.add_argument("--metrics-log", default=None,
                    help=("Path to JSONL metrics log for defer-false-positive "
                          "rate measurement (rb-468). Default: "
                          "<WORLD_PATH>/defer-recheck-metrics.jsonl. "
                          "Pass empty string to disable."))
    args = ap.parse_args()
    metrics_path = _resolve_metrics_log(args.metrics_log)
    # What THIS runner provides: a session requirement clears only where the
    # capability is declared (). Same assembler as goal-selector.
    runner_caps = load_runner_capabilities()

    # Build goal index for dependency lookup (both sources).
    asps_seen = []  # every aspiration read, for its eviction census
    all_goals = _read_goals("world", asps_seen) + _read_goals("agent", asps_seen)
    by_id = {g.get("id"): g for g in all_goals}

    # ARCHIVE INDEX (). Dependency resolution must span BOTH stores:
    # a dep completed inside a since-archived aspiration is absent from every
    # live read above. Folded into the SAME `by_id` so all four existing lookup
    # sites (_classify_time_gated_dep, _try_precon_elapsed,
    # _try_precon_studio_source, and the main dep loop) resolve it without
    # threading a second index through four signatures.
    #
    # LIVE WINS on collision, and that direction is load-bearing: an id present
    # in both stores means the live record is the current one (a re-opened goal,
    # or a mid-archive race), so the archive copy is a stale snapshot that must
    # never shadow it. The `not in by_id` guard below is what enforces that —
    # do not "simplify" it to an unconditional assignment.
    #
    # `dep_origin` stays SEPARATE rather than merging the two into one
    # undifferentiated set, per guard-1555: "found, completed, and its whole
    # initiative closed" is a STRONGER fact than "found, completed" in the live
    # queue, and an id in NEITHER store is an anomaly to report — not a silent
    # skip. Collapsing those three into one message is what hid this for 37 days.
    dep_origin = {gid: "live" for gid in by_id}
    archive_read_failed = []
    for _src in ("world", "agent"):
        _arch = _read_archived_goals(_src, asps_seen)
        if _arch is None:
            archive_read_failed.append(_src)
            continue
        for _g in _arch:
            _gid = _g.get("id")
            if _gid and _gid not in by_id:
                by_id[_gid] = _g
                dep_origin[_gid] = "archive"

    # EVICTION CENSUS (). A completed goal leaves its aspiration's
    # goals[] after aspirations_eviction.age_days and survives only as an id in
    # archived_census, so neither read above returns it. Folded in LAST, so a
    # live or archived record always wins. The census has no timestamps.
    min_age_hours = _eviction_floor_hours()
    for _asp in asps_seen:
        for _status, _ids in census_evicted_ids(_asp).items():
            for _gid in _ids:
                if _gid not in by_id:
                    by_id[_gid] = {"id": _gid, "status": _status,
                                   "_evicted_min_age_hours": min_age_hours}
                    dep_origin[_gid] = "evicted"

    scanned = 0
    eligible = 0
    cleared = 0
    would_clear = []
    details = []
    time_gated_early = []  # : deps-complete-but-time-gated goal ids
    landed_mismatch = []   # : free-form defers whose cited commit or PR contradicts the text

    for g in all_goals:
        scanned += 1
        if not g.get("defer_reason"):
            continue
        # Skip goals that are not pending/in-progress — a completed or blocked
        # goal has defer_reason as historical residue, not a live constraint.
        # Clearing cosmetic-only text has no selection impact.
        # +candidate — §11b/ (world/conventions/goal-intake-management.md):
        # without this a candidate's defer is never re-probed, so a goal promoted
        # later arrives carrying a stale defer and probe-before-defer.md rule 4
        # silently stops applying to the tier.
        if g.get("status") not in ("pending", "in-progress", "candidate"):
            continue
        # Skip goals whose structured deferred_until is still in the FUTURE — that
        # field is the authoritative time gate consumed by goal-selector.py.
        # defer-recheck's narrative-clearing role is the regex-fallback path for
        # goals without a structured gate; while one IS present, defer_reason is
        # parallel narrative and clearing it would not change selection behavior.
        # A PAST or unparseable date is no gate: the selector hands such a goal to
        # its defer_reason arm, so the defer text alone holds it and this sweep
        # must evaluate it (). See  and the docstring above.
        # : before skipping, surface (recognize-only, never clear)
        # the early-completion case — all cited deps completed but the time
        # gate still holds. See _classify_time_gated_dep.
        if has_future_deferred_until(g):
            tg = _classify_time_gated_dep(g, by_id)
            if tg is not None:
                time_gated_early.append(tg["goal_id"])
                details.append(tg)
            continue
        age_h = _age_hours(g.get("defer_reason_set_at") or g.get("started") or g.get("created_at"))
        if age_h is None or age_h < args.max_age_hours:
            continue
        eligible += 1

        reason = g.get("defer_reason") or ""
        dep_ids = _extract_dep_ids(reason)
        if reason.lower().startswith(PERSON_GATED_PREFIXES):
            details.append({"goal_id": g["id"], "age_hours": round(age_h, 1),
                            "dep_ids": dep_ids, "action": "skipped",
                            "pattern": "person_gated",
                            "reason": "a person lifts this defer, not a finished goal"})
            continue
        if not dep_ids:
            # Try the three  precondition_unmet pattern handlers
            # before falling back to "no recognized dependency pattern".
            new_match = _try_new_patterns(reason, by_id, runner_caps)
            if new_match is not None:
                if new_match["action"] == "clear":
                    entry = {"goal_id": g["id"], "source": g["_source"],
                             "age_hours": round(age_h, 1),
                             "dep_ids": new_match.get("dep_ids", []),
                             "action": "would_clear",
                             "pattern": new_match["pattern"]}
                    stamp = new_match.get("stamp_capability")
                    if stamp and stamp in goal_required_capabilities(g):
                        stamp = None  # already tagged: nothing to write
                    if stamp:
                        entry["stamp_capability"] = stamp
                    would_clear.append(g["id"])
                    if args.apply:
                        # Stamp BEFORE clearing: a failed stamp leaves the defer in
                        # place, while a cleared-but-unstamped goal is exposed to
                        # runners that cannot execute it.
                        ok, clear_error = (_stamp_capability(g, stamp) if stamp
                                           else (True, None))
                        if ok:
                            ok, clear_error = _clear_defer(g["_source"], g["id"])
                        entry["action"] = "cleared" if ok else "clear_failed"
                        if not ok:
                            # Surface the daemon body, not just a count (rb-10397).
                            entry["clear_error"] = clear_error
                            print("defer-recheck: clear FAILED for %s: %s"
                                  % (g["id"], clear_error), file=sys.stderr)
                        if ok:
                            cleared += 1
                            _append_metric(metrics_path, {
                                "type": "defer_cleared",
                                "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
                                "goal_id": g["id"],
                                "source": g["_source"],
                                "aspiration_id": g.get("_aspiration_id"),
                                "age_hours_at_clear": round(age_h, 2),
                                "dep_ids": new_match.get("dep_ids", []),
                                "clear_reason": new_match["pattern"],
                                "agent": os.environ.get("MIND_AGENT", "") or None,
                            })
                    details.append(entry)
                else:
                    details.append({"goal_id": g["id"], "age_hours": round(age_h, 1),
                                    "action": new_match["action"],
                                    "reason": new_match["reason"],
                                    "pattern": new_match["pattern"]})
                continue
            entry = {"goal_id": g["id"], "age_hours": round(age_h, 1),
                     "action": "skipped", "reason": "no recognized dependency pattern"}
            mismatch = _landed_claim_mismatch(reason)
            if mismatch:
                entry["landed_claim_mismatch"] = mismatch
                landed_mismatch.append(g["id"])
            details.append(entry)
            continue

        # All cited deps must be completed before we clear — partial
        # completion leaves real reason to wait.
        dep_statuses = []
        missing = []
        for did in dep_ids:
            dep = by_id.get(did)
            if not dep:
                missing.append(did)
            else:
                dep_statuses.append({"id": did, "status": dep.get("status")})

        if missing:
            # DISTINCT from "found, completed" — see the dep_origin comment in
            # main(). Reaching here means the id was searched in the live queues,
            # the archive and the eviction census and is in none, which is an anomaly
            # (a typo'd or hallucinated dep id, or a hard-deleted goal), not the
            # routine "its aspiration got archived" case that used to land here
            # and freeze the goal silently. The message says which stores were
            # searched so a future reader cannot re-derive the old ambiguity.
            _degraded = (" [archive read DEGRADED for: %s — an archived dep "
                         "could be misreported as missing]"
                         % ",".join(archive_read_failed)) if archive_read_failed else ""
            details.append({"goal_id": g["id"], "age_hours": round(age_h, 1),
                            "dep_ids": dep_ids, "action": "skipped",
                            "anomaly": True,
                            "searched": ["live", "archive", "census"],
                            "archive_degraded": bool(archive_read_failed),
                            "reason": f"dep(s) not found in live queues, archive or eviction "
                                      f"census: {missing}{_degraded}"})
            continue

        incomplete = [d for d in dep_statuses if d["status"] != "completed"]
        if incomplete:
            details.append({"goal_id": g["id"], "age_hours": round(age_h, 1),
                            "dep_ids": dep_ids, "dep_statuses": dep_statuses,
                            "action": "skipped",
                            "reason": f"{len(incomplete)}/{len(dep_statuses)} deps not completed"})
            continue

        # All cited deps completed — clearable.
        # dep_origins makes an ARCHIVE-sourced clear visible in the record.
        # Without it this clear is indistinguishable from a live-queue one, and
        # the whole point of  is that the archive path was invisible.
        entry = {"goal_id": g["id"], "source": g["_source"], "age_hours": round(age_h, 1),
                 "dep_ids": dep_ids,
                 "dep_origins": {d: dep_origin.get(d, "live") for d in dep_ids},
                 "action": "would_clear"}
        would_clear.append(g["id"])

        if args.apply:
            ok, clear_error = _clear_defer(g["_source"], g["id"])
            entry["action"] = "cleared" if ok else "clear_failed"
            if not ok:
                # Surface the daemon body, not just a count (rb-10397).
                entry["clear_error"] = clear_error
                print("defer-recheck: clear FAILED for %s: %s"
                      % (g["id"], clear_error), file=sys.stderr)
            if ok:
                cleared += 1
                # LOAD-BEARING: log ONLY after the clear succeeds. Reordering
                # this to log first would produce phantom metrics on failed
                # clears and corrupt the defer-false-positive rate (rb-468).
                _append_metric(metrics_path, {
                    "type": "defer_cleared",
                    "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
                    "goal_id": g["id"],
                    "source": g["_source"],
                    "aspiration_id": g.get("_aspiration_id"),
                    "age_hours_at_clear": round(age_h, 2),
                    "dep_ids": dep_ids,
                    "clear_reason": "deps_completed",
                    "agent": os.environ.get("MIND_AGENT", "") or None,
                })
        details.append(entry)

    # Per-run summary event for the metrics log. Emitted regardless of
    # whether anything cleared, so consumers can compute a true rate with
    # a real denominator: (cleared events) / (eligible_per_run events).
    # Dry-runs log too, marked apply=false — useful to see how often the
    # sweep surfaces clearable defers that would be cleared by --apply.
    _append_metric(metrics_path, {
        "type": "run_summary",
        "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
        "scanned": scanned,
        "eligible": eligible,
        "would_clear_count": len(would_clear),
        "cleared": cleared,
        "apply": args.apply,
        "max_age_hours": args.max_age_hours,
        "agent": os.environ.get("MIND_AGENT", "") or None,
    })

    result = {
        "scanned": scanned,
        "eligible": eligible,
        "cleared": cleared,
        "would_clear": would_clear,
        "time_gated_early_candidates": time_gated_early,
        "landed_claim_mismatches": landed_mismatch,
        "details": details,
        "apply": args.apply,
        # Surface the archive index so a degraded run is never mistaken for a
        # clean one. `archive_indexed` counting 0 with no failure recorded is a
        # real signal too — it means the archive is genuinely empty, not that
        # the lookup silently reverted to live-only ().
        "archive_indexed": sum(1 for v in dep_origin.values() if v == "archive"),
        "census_indexed": sum(1 for v in dep_origin.values() if v == "evicted"),
        "archive_read_failed": archive_read_failed,
        "metrics_log": str(metrics_path) if metrics_path else None,
        # The vantage this run swept from: a session-requirement defer left in
        # place on a box without studio-session is that box's gap, not a stuck goal
        # ().
        "runner_capabilities": sorted(runner_caps),
    }

    if args.output == "human":
        print(f"scanned={scanned} eligible={eligible} would_clear={len(would_clear)} cleared={cleared}")
        for d in details:
            print(f"  {d['goal_id']}: {d['action']} ({d.get('reason','')})")
    else:
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
