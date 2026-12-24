#!/usr/bin/env python3
"""Precondition Defer Recheck — re-evaluate structured-precondition defers.

For each goal whose defer_reason starts with 'precondition_unmet:', re-run
predicate.evaluate_all against the goal's structured preconditions. When ALL
structured predicates pass, clear defer_reason + defer_reason_set_at.

Replaces the LLM-side loop in aspirations-precheck Phase 0.5b.3 (which called
predicate-eval.sh per-goal as a subprocess and would false-clear when zero
structured predicates existed — the CLI exit-code-0-on-empty "vacuous-truth"
bug). Following the bash-consolidation pattern (rb-428) used by sibling
rechecks: blocker-recheck.sh (Layer C), defer-recheck.sh (Layer C for free-
form defers), monitor-stale-check.sh (proc-ID staleness), pending-questions-
sweep.sh (sentinel lifecycle).

Pre-filter (mirrors goal-selector.py L967-981 — "SYMMETRY: must be the
logical complement of the struct_pc check"):

    struct_pcs = [p for p in (goal.verification.preconditions or [])
                  if isinstance(p, dict) and "type" in p]

When the pre-filtered list is EMPTY, the defer is free-form (string-only
preconditions or no preconditions at all — LLM judgment territory).
Action: SKIP. Do NOT clear. Clearing here was the vacuous-truth bug we are
explicitly avoiding.

When the pre-filtered list is non-empty, evaluate via predicate.evaluate_all
in-process (not a subprocess). In-process avoids the CLI-exit-code-0-on-empty
collision.

NOT_MACHINE_CHECKABLE (g-378-18123): passes by design, so its goal is never cleared.

UNCOVERED-GATE GUARD (g-115-10231). Passing every structured predicate is
necessary but NOT sufficient to clear. This sweep SELECTS on the defer TEXT
and TESTS `verification.preconditions`, and those are two different things:
when the structured preconditions were satisfied long ago and a LATER defer
cites a gate never added to that list, "all pass" answers a question nobody
asked and the clear destroys a live protection. So before clearing, every
goal-id token in the defer text must be mentioned somewhere in the structured
predicates; any that is not makes the goal a SKIP with
`action: "skipped"`, an explicit reason, and `uncovered_gate_refs`. A detail
row carrying BOTH `all_passed: true` and a non-empty `uncovered_gate_refs`
is precisely a defer the pre-fix sweep would have wrongly cleared, so the
sweep now measures its own former error rate on every run. Fails CLOSED: an
unrecognised reference means do not clear. Each such row also lists
`opened_nets`, the waits that may have passed on a safety net past its time;
a goal with none is in `uncovered_gate_would_clear` (g-378-18582). The sweep
still clears none of them.

TIME GATE (g-115-14202). A goal is skipped for its `deferred_until` only while
that date is in the FUTURE (`_deferred_until.has_future_deferred_until`, the
predicate goal-selector.py also uses). A past, absent or unparseable date is no
structural gate: the defer text is then all that holds the goal, so the goal goes
through the evaluation below like any other. A past date alone never clears a
goal — every structured predicate must still pass and the uncovered-gate guard
still applies.

BOX-LOCAL GATES (g-115-15919). A predicate declaring `box_local: true` (only a JSON
true does; preconditions.md) has a verdict that depends on WHICH box or agent
evaluates it, and this sweep's one write, clearing `defer_reason`, is fleet-wide. A
clear keyed on such a verdict is keyed on the evaluating box. The sweep runs in a
reducer phase, so a goal pinned by `host_is` to a box that runs only worker Bodies
failed its pin on the reducer's box at every pass, its defer was never cleared, and
the selector hid the goal on every box, the pinned one included, until the 120 h
fail-open (measured on g-374-1709: its structured wait was met and its place passed
unclaimed with the pinned box's Body free). So the clear decision rests on the
NON-box-local predicates alone, as recurring-precondition-sweep.py's shelve decision
does (g-115-11190). The box-local ones are set aside BEFORE evaluation and named on
the detail row as `box_local_set_aside`. Nothing is dropped: the selector evaluates
every structured precondition per box at selection, so once the defer is clear the
goal is offered only where its box-local gates pass. A goal whose structured
predicates are ALL box-local leaves this sweep nothing it may decide on, and is
skipped like a free-form defer (counted under `skipped_free_form`, with its own
reason): "the pin passes on this box" says nothing about the gate the defer text
names, and which box the reducer happens to run on must not decide whether a
fleet-wide write fires. The uncovered-gate guard below tests coverage against the
same decision set, so a gate named only by a set-aside predicate is uncovered and
that skip fails CLOSED.

EVALUATION IS CONCURRENT, APPLYING IS NOT (g-115-11949). The sweep runs in three
phases: gather the eligible goals, evaluate their predicates up to --workers
goals at a time, then decide and apply serially in queue order. Evaluating is
most of the cost (cold predicate caches, 20-core box: an 85.8 s dry run, 71.5 s of
it the 107 predicates, 58.4 s of those command probes) and one goal's predicates
never read another's, so the goals can overlap; the details rows, the counters and
the clears come out as the one-at-a-time loop produced them. The longest single
goal (36.7 s there) bounds what overlap can save. --workers 1 is that loop.

Dry-run by default; --apply clears via the typed daemon client
(_rt.aspirations_update_goal), which is the live write path.

The "sys.executable direct, never shell out" rationale this docstring used to
cite from defer-recheck.py _clear_defer WENT FALSE at the 2026-05-14 daemon
cutover and is deleted rather than reworded (g-115-9621). It read as a
deliberate reasoned invariant, which is exactly why nobody re-checked it for
four months: an in-file comment asserting its own context is not evidence
(rb-8970). Shelling out is still forbidden here (guard-1322 / guard-555) --
but the conclusion "so call aspirations.py directly" does not follow from it,
and that is the inference this deletion removes.

Exit: always 0 (reporting tool). JSON output:
  {
    "scanned": N,
    "eligible": N,            # defer_reason set + precondition_unmet: prefix + age >= threshold
    "evaluated": N,           # had structured preconditions to evaluate
    "skipped_free_form": N,   # had no structured preconditions (free-form defer),
                              # or only box_local ones ()
    "skipped_uncovered_gate": N,  # all predicates passed, but the defer text
                                  # named a gate none of them mentions
                                  # () — the pre-fix wrong-clear count
    "uncovered_gate_goals": [goal_ids],  # the goals behind that count, so the
                                  # medium battery can print them as a finding
                                  # instead of leaving the freeze silent
                                  # ()
    "uncovered_gate_would_clear": [goal_ids],  # those with no opened safety net:
                                  # only the extra reference holds them
                                  # ()
    "cleared": N,             # actually cleared (apply only)
    "would_clear": [goal_ids],# dry-run list
    "details": [...],         # per-goal reasoning
    "apply": bool,
    "metrics_log": path|null,
    "release_provider": {...},  # the world release provider's pass: status absent|ok|error,
                                # would_clear/cleared/would_note/noted/kept/failed/refused
  }

WORLD RELEASE PROVIDER (g-370-12256). After the structured path, the eligible defers it did not clear go to the optional world file
<world>/scripts/defer_release_provider.py (release_verdicts(goals, context)), which judges a defer whose premise the world's own
records end, in prose no stored predicate tests. The provider only judges; this script applies a verdict (clear, or note) under its
own guards: the verdict was judged on the defer text the goal still carries, the note lands once per marker through the field's
compare-and-swap, and a clear is written only after the note that keeps the defer text on the goal. Contract and the section that
implements it: "World release provider" below. Its context also carries the controlled pull-request reader below (pr_state) and
what this pass's evaluation found on each candidate (checks).

CLOSED PULL-REQUEST WAITS (g-353-13728). A stored `pr_merged` or `pr_ready` wait on a PR closed without merge can never pass, so
every live goal holding one, deferred or not, gets one Unblock and one note; nothing is cleared. A state is used only behind two
controls (a nonexistent PR unreadable, an open one reading OPEN); when no waited repository has an open PR, a state counts only in a
repository where a PR listed in that state was just read right. What cannot be read is unknown, never merged or closed. The JSON
also carries `closed_pr_waits` (the lane's findings) and `pr_controls` (`{"passed", "detail"}`, or null when nothing was read).

Reference: g-302-02 (this script). Sibling pattern: defer-recheck.py.
"""

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
# import subprocess  # removed with _run/_py ()
import sys
import time  # : wall_s on the run_summary row (lane wall, monotonic)
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_ROOT = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_ROOT.parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from _dt import parse_naive_iso  # noqa: E402  (shared tzinfo-stripping naive-ISO parse, )
from gates.net_backoff import SAFETY_AFTER_FLAG  # noqa: E402  (: the framework's net flag, SSOT)
from _deferred_until import has_future_deferred_until  # noqa: E402  ( SSOT shared with goal-selector.py and defer-recheck.py)
from gates import stored_waits as _wait_hygiene  # noqa: E402  (: UNMET_AT_STORE mark, SSOT)
import _rt  # canonical Python -> daemon client (post-cutover; see _rt.py)

# Canonical path + fileop primitives (same SSOT as defer-recheck.py).
from _paths import WORLD_DIR  # noqa: E402
from _fileops import locked_append_jsonl  # noqa: E402
from predicate import evaluate_all, listed_pr_numbers, probe_pr_state  # noqa: E402
from gates.goal_title import compose_title  # noqa: E402  (goal-title standard)
from _owner_qualified_signal import qualified_signal  # noqa: E402


# --- Uncovered-gate guard () ------------------------------------
#
# DELIBERATELY BROADER THAN defer-recheck._extract_dep_ids, AND NOT SHARED WITH
# IT. That extractor answers "which goal-ids is this defer DEPENDENT on?" and is
# tuned to EXCLUDE incidental mentions (a parenthetical "( sibling
# pattern)" is correctly dropped from a dependency list). Here the question is
# the opposite polarity — "is there anything in this defer text that the
# structured predicates might not cover?" — and it gates a DESTRUCTIVE write
# (clearing a defer destroys a protection; nothing restores it). guard-2486: do
# not reuse one predicate across a reversible read and a destructive
# invalidation. Inheriting the extractor's exclusions here would mean the ids it
# deliberately drops are exactly the ids that slip through to the clear path,
# which is the defect this guard exists to stop. So: match ANY goal-id token,
# accept over-matching, and pay for it only in extra SKIPS — never in extra
# clears.
#
# The suffix group is `[a-z]+`, not `[a-z]`: a single letter TRUNCATES an
# id like `-fixture` to `-f`, which both mangles the id shown
# to the operator in `uncovered_gate_refs` and makes the token disagree with
# the same id read off a predicate.
#
# TWO BOUNDARIES (). The pattern used to have neither, and each
# absence produced a measured false "foreign gate" that froze a defer whose
# predicates had all passed:
#   LEFT  `(?<![A-Za-z0-9])`. `msg-20260928-042559-alpha-117` ends its `msg-`
#         in `g-`, so the unbounded pattern read the fragment
#         `g-20260928-042559-alpha` out of a board message id. A snapshot of
#         the live defers (2026-10-04) had 8 of 112 carrying one.
#   RIGHT a suffix belongs to the id only where it ENDS the token: a
#         multi-letter suffix may not be followed by an alphanumeric or by
#         another `-<alnum>` segment, a single letter may not be followed by an
#         alphanumeric (`-g37566`). A suffix failing that is a SLUG word
#         (`-progress-alpha-cc10-0510`, `-sample-run`) and the token falls back
#         to the id it was built from. SLUGS ARE REDUCED, NOT DROPPED: dropping
#         one would hide a gate named only inside a branch or worktree name
#         (`wt--unit2-lib`) from the guard, and the module's rule is
#         that over-matching costs a skip, never a clear (guard-2486). Reduced,
#         the goal's OWN progress-note marker `[-progress-alpha-0101]`
#         becomes ``, which the own-id normalisation below equates with
#         the goal itself through the SAME tokenizer (rb-11386), while a
#         FOREIGN goal's marker stays visible as that goal.
# A single-letter suffix is always kept (`-d`, `-a`; the live
# queue has no multi-letter-suffix id, only fixture ids such as
# `-fixture`, which are still read whole when they end the token).
_DEFER_GID_RE = re.compile(
    r"(?<![A-Za-z0-9])g-\d+-\d+"
    r"(?:-(?:[a-z](?![A-Za-z0-9])|[a-z]{2,}(?![A-Za-z0-9]|-[A-Za-z0-9])))?",
    re.IGNORECASE,
)


def _gid_tokens(text):
    """The set of goal-id tokens in `text`, lowercased. One tokenizer, used on
    BOTH sides of every comparison in this module (rb-11386)."""
    return {m.group(0).lower() for m in _DEFER_GID_RE.finditer(text or "")}


def _uncovered_gate_refs(reason, struct_pcs, self_id):
    """Goal-ids named in the defer TEXT that no structured precondition mentions.

    Coverage is tested against the JSON serialisation of the structured
    predicates, so it catches the id wherever it lives on a predicate
    (`goal_id`, `after_ref`, `id`, a nested arg) without this function having
    to know the predicate schema — which would be a second place to keep in
    sync with predicate.py.

    BOTH SIDES ARE TOKENIZED, AND THE COVERED SIDE IS A SET, NOT A STRING
    (g-115-10365 — fresh-eyes finding on g-115-10231's own fix). A raw
    `id in json_blob` substring test has no trailing-digit boundary, so a defer
    naming a SHORT id reads as covered whenever the predicates happen to
    mention any LONGER id it prefixes — measured: defer names `g-115-1`,
    predicates carry only the unrelated `g-115-1364`, result `[]`, clear
    proceeds. That is guard-4516's boundary defect and guard-2362's
    container-type defect at once, and it fails OPEN in a DESTRUCTIVE write
    path — the exact polarity rb-11386 warns about, on the coverage side of
    the same comparison whose defer side rb-11386 came from. Membership in a
    token SET has the boundary built in.

    The goal's OWN id is never uncovered: a defer that names the goal it sits
    on is describing itself, not a gate.
    """
    try:
        covered_blob = json.dumps(struct_pcs, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001 — unserialisable predicate: assume nothing covered
        covered_blob = ""
    covered = _gid_tokens(covered_blob)
    # Normalise the OWN id through the SAME tokenizer used on the defer text.
    # Comparing a raw id string against an extracted token is an asymmetric
    # match and it fails open in the dangerous direction: any id the regex
    # matches only a PREFIX of (an unexpected suffix form) never equals the raw
    # string, so the goal's own id reads as a foreign gate. Caught by this
    # change's own test — one tokenizer on both sides is the invariant
    # (the filter-predicate-divergence class, rb-301).
    _own_m = _DEFER_GID_RE.search(self_id or "")
    own = (_own_m.group(0) if _own_m else (self_id or "")).lower()
    # NOTE: the fallback keeps an unparseable id comparable AS ITSELF rather
    # than collapsing to "" — an empty own-id matches no token and would
    # silently re-open the self-reference hole.
    out, seen = [], set()
    for m in _DEFER_GID_RE.finditer(reason or ""):
        gid = m.group(0)
        low = gid.lower()
        if low == own or low in seen:
            continue
        seen.add(low)
        if low not in covered:
            out.append(gid)
    return out


# --- Opened safety nets () ----------------------------------------
#
# A stored wait can also open on the clock: a --safety-after inside its probe, or a
# clock test OR-joined to it (`probe || [ date -ge X ]`). Past X it passes whatever
# happened, so that pass says nothing about the awaited event. An after_time wait and
# a clock command with no OR arm are the awaited condition itself and never count.
_CLOCK_READ_RE = re.compile(r"\$\(\s*date\b")
_OR_ARM_RE = re.compile(r"\|\||&&\s*exit\s+0\b")
# The spellings stored waits use: ISO (with or without Z), compact stamps, epoch seconds.
_CLOCK_TIME_RE = re.compile(
    r"(?<![\w-])(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?Z?|20\d{6}T\d{6}"
    r"|20\d{10}(?:\d{2})?|1[6-9]\d{8})(?![\w-])")


def _clock_time(text):
    """The naive time a clock literal names, or None when it does not parse."""
    if "-" in text:
        return parse_naive_iso(text)
    if "T" not in text and len(text) == 10:
        return dt.datetime.fromtimestamp(int(text))
    fmt = {15: "%Y%m%dT%H%M%S", 14: "%Y%m%d%H%M%S", 12: "%Y%m%d%H%M"}.get(len(text))
    try:
        return dt.datetime.strptime(text, fmt) if fmt else None
    except ValueError:
        return None


def _opened_net_ids(struct_pcs, now):
    """Ids of the waits whose pass may have come from an opened safety net rather than
    from the event they wait for. An OR arm with no readable time counts as opened."""
    opened = []
    for pc in struct_pcs:
        command = str(pc.get("command") or pc.get("cmd") or "")
        nets = [parse_naive_iso(m.group(1)) for m in SAFETY_AFTER_FLAG.finditer(command)]
        if _CLOCK_READ_RE.search(command) and _OR_ARM_RE.search(command):
            times = [t for t in map(_clock_time, _CLOCK_TIME_RE.findall(command)) if t]
            nets.append(max(times) if times else now)
        if any(t is not None and t <= now for t in nets):
            opened.append(str(pc.get("id") or "<no id>"))
    return opened


# --- Metrics logging (mirrors defer-recheck.py — rb-468 family) -------------

def _resolve_metrics_log(cli_path):
    """Resolve metrics log path. cli_path=='' → disabled; None → default."""
    if cli_path == "":
        return None
    if cli_path is not None:
        return Path(cli_path)
    return Path(WORLD_DIR) / "precondition-defer-recheck-metrics.jsonl"


def _append_metric(path, record):
    """Append one record to metrics JSONL. Fail-open: write failures stay
    visible on stderr but never abort the clearance run."""
    if path is None:
        return
    try:
        locked_append_jsonl(str(path), record)
    except Exception as e:
        print(f"[precondition-defer-recheck] WARN: metrics append failed: {e}",
              file=sys.stderr)


# --- () _run/_py deleted with the last caller. They existed only to
# invoke `aspirations.py update-goal` from _clear_defer, which now routes
# through _rt.aspirations_update_goal. Leaving an unused sys.executable
# subprocess helper here would be a loaded gun for the next reader who needs
# to call a migrated wrapper -- the shape is forbidden (guard-1322/guard-555),
# so it should not be sitting in the file looking sanctioned.


def _tolerant_decode(source, raw):
    """-tolerant decode for daemon aspirations_read body.

    Thin wrapper around `_rt.tolerant_decode_aggregate` (extracted via g-115-949).
    The shared primitive enforces the full contract: empty -> None, raw_decode
    recovery, guard-383 fatal on JSONDecodeError or non-dict-and-non-list.
    This function exists only to prepend the script-name prefix to the stderr
    diagnostic so existing log consumers don't need updates.

    See _rt.tolerant_decode_aggregate for the full guard-383 contract.
    """
    return _rt.tolerant_decode_aggregate(f"precondition-defer-recheck: {source}", raw)


def _read_goals(source):
    """Read all active goals from world or agent queue.

    Uses the daemon via _rt (aspirations.py read CLI was deleted in the
    2026-05-14 cutover; _rt is the canonical Python -> daemon client).
    Parse path is g-115-766-tolerant via _tolerant_decode — see that
    helper for the contract. Applied via g-115-797-A3 (bravo audit
    catalog row 14) — replaces the prior silent-collapse
    `except json.JSONDecodeError: return []` that would hide corruption
    behind a "no goals to recheck" no-op and freeze precondition_unmet
    defers indefinitely (preconditions never re-evaluated).

    RtError handling — guard-383 fatal symmetry (rb-987):
    `all_goals = _read_goals("world") + _read_goals("agent")` at line 179
    is the canonical N>=2-source aggregator pattern. Per guard-383, a
    per-source error must be FATAL (sys.exit(1)) — a silent `return []`
    would write a complete-looking lie into the merged aggregate (e.g.
    agent-only queue presented as the entire portfolio). The exemplar
    consolidation-health.py corrected this in commit 28a3b7a (after the
    initial g-115-796 spec-prescribed silent return); sibling A4
    (parent-supersession-sweep.py) followed the corrected pattern. A3
    matches A4 / consolidation-health.py — NOT A1 (defer-recheck.py),
    which still carries the pre-correction silent-return pattern and is
    itself a candidate for an audit-followup fix.
    The single fail-open boundary is the caller's shell wrapper
    `|| echo WARN` (rb-347), never inside this aggregator.
    """
    try:
        out = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        print(f"[precondition-defer-recheck] {source} read failed: {e.body or e}",
              file=sys.stderr)
        sys.exit(1)  # guard-383: source error fatal — single fail-open boundary is wrapper
    data = _tolerant_decode(source, out)
    if data is None:
        return []
    goals = []
    for asp in (data.get("aspirations") if isinstance(data, dict) else data) or []:
        for g in asp.get("goals", []) or []:
            g["_source"] = source
            g["_aspiration_id"] = asp.get("id")
            goals.append(g)
    return goals


def _age_hours(ts):
    if not ts:
        return None
    try:
        t = parse_naive_iso(ts)
        return (dt.datetime.now() - t).total_seconds() / 3600
    except Exception:
        return None


# Goals whose predicates are evaluated at once. Each evaluation is a subprocess or
# a file read, so the wait overlaps; 4 keeps a 4-core laptop shared with a dozen
# live worker Bodies from being handed a burst of probe processes it cannot run.
DEFAULT_WORKERS = 4

# The short floor for goals whose every structured wait was unmet at store time
# (). The writer stamps unmet_at_store on a wait that was a real gate when
# stored; when such a gate opens minutes later the sweep may look early instead of
# holding the satisfied wait up to --max-age-hours. Minutes, not hours: the goal's
# own defer clock still applies, and the short floor only decides how soon the sweep
# is ALLOWED to recheck, never that it must.
SHORT_FLOOR_HOURS = 10.0 / 60.0  # 10 minutes


def _recheck_candidate(g, max_age_hours):
    """(age_h, pcs_raw, struct_pcs) when the sweep rechecks goal `g`, else None.

    The eligibility filters, in the order the sweep has always applied them (same
    shape as defer-recheck.py), then the pre-filter: dict-structured predicates
    only (mirrors goal-selector.py L967-981). String preconditions are
    LLM-judgment-only; free-form narratives never reach this script's clear path."""
    reason = g.get("defer_reason") or ""
    if not reason.startswith("precondition_unmet:"):
        return None
    if g.get("status") not in ("pending", "in-progress"):
        return None
    if has_future_deferred_until(g):
        # A FUTURE structured time gate is the authoritative scheduler signal;
        # defer_reason is parallel narrative until the date arrives. A PAST or
        # unparseable date holds nothing, so the goal falls through to the
        # predicate evaluation ().
        return None
    age_h = _age_hours(g.get("defer_reason_set_at")
                       or g.get("started")
                       or g.get("created_at"))
    pcs_raw = (g.get("verification") or {}).get("preconditions") or []
    struct_pcs = [p for p in pcs_raw
                  if isinstance(p, dict) and "type" in p]
    # : the age floor is a MINIMUM for goals whose every structured wait was
    # UNMET at store time (the writer stamped unmet_at_store) — a real gate that may open
    # minutes after the release, so the sweep may look early instead of holding the
    # satisfied wait up to max_age_hours. Every other goal (unstamped, filed, or already
    # passing at store) keeps the full floor: for it the floor is the only protection, and
    # the history shows a blanket-shortened floor speeds up clear-bouncing (67 of 347
    # same-goal successive clears came under 3 h apart). An empty struct list keeps the
    # full floor too — a free-form defer never reaches the clear path anyway.
    # The short floor CAPS the floor, it never raises it: a caller who asked for a
    # floor below SHORT_FLOOR_HOURS (--max-age-hours 0) gets that floor for a marked
    # goal too, never a longer wait than an unmarked goal gets (fixed 2026-12-17).
    floor_h = max_age_hours
    if struct_pcs and all(_wait_hygiene.UNMET_AT_STORE in p for p in struct_pcs):
        floor_h = min(max_age_hours, SHORT_FLOOR_HOURS)
    if age_h is None or age_h < floor_h:
        return None
    return age_h, pcs_raw, struct_pcs


_ALL_BOX_LOCAL_REASON = ("every structured precondition is box_local — its verdict "
                         "depends on the evaluating box, so a fleet-wide clear cannot "
                         "rest on it; defer is free-form for this sweep (g-115-15919)")


def _split_box_local(struct_pcs):
    """(decidable, set_aside): `struct_pcs` split on the `box_local` marker.

    Only a JSON `true` marks a predicate box-local, the rule
    recurring-precondition-sweep.py applies (g-115-11190): "true", 1 or "yes" leave
    an ordinary predicate, because a marker read loosely would set aside a gate
    nobody declared box-dependent and the clear would then rest on one test fewer."""
    decidable = [p for p in struct_pcs if p.get("box_local") is not True]
    set_aside = [p for p in struct_pcs if p.get("box_local") is True]
    return decidable, set_aside


def _evaluate_goals(pc_lists, workers):
    """evaluate_all over each goal's structured predicates, results in INPUT order.

    In-process (NOT a subprocess — avoids the exit-code-on-empty vacuous-truth bug
    AND Windows bash subprocess unreliability). mode="all" returns one result per
    predicate; the caller wants the full picture for diagnostic reporting on
    partial-pass cases. An empty list evaluates to [] (the caller's free-form skip
    never reads it). The goals overlap up to `workers` at a time; each goal's list
    is evaluated whole and in order by one thread, and an exception from one
    reaches the caller (nothing is swallowed here).
    predicate.py is safe to overlap: its command and pr_merged caches already
    merge-and-swap for concurrent evaluators, and a grep on 2026-11-11 found in it
    no module-level cache, signal handler, environment write or chdir."""
    def _one(struct_pcs):
        if not struct_pcs:
            return []
        return evaluate_all(struct_pcs, mode="all", include_skippable=True)

    if workers <= 1 or len(pc_lists) <= 1:
        return [_one(pcs) for pcs in pc_lists]
    with ThreadPoolExecutor(max_workers=min(workers, len(pc_lists))) as pool:
        return list(pool.map(_one, pc_lists))


def _clear_defer(source, goal_id, expect_defer_reason=None):
    """Clear a goal's defer with ONE write: defer_reason -> null.

    Returns (ok, detail) — detail is None on success, else the daemon's own
    error body. Callers MUST surface detail rather than reducing this to a
    boolean (rb-10397: aggregating per-record failures into a count hides the
    body that says why).

    Routed through the typed daemon client, NOT `aspirations.py update-goal`
    (g-115-9621). Three separate reasons, each sufficient:
      - no-python-cli-fallback.md: the migrated CLI path is not a fallback to
        keep, and the daemon is the live write path.
      - The CLI is BOX-DEPENDENT. Measured 2026-09-11: on one box it printed
        `Error: 'NoneType' object has no attribute 'get'` and the sweep
        reported clear_failed for every eligible goal, while on another box
        (also STORAGE_BACKEND=own-cloud) the identical argv succeeded and the
        write landed. A path that works on one box and silently no-ops on
        another is worse than one that fails everywhere.
      - guard-1322 / guard-555 forbid the other tempting repair — shelling out
        to aspirations-update-goal.sh from Python. The PreToolUse MIND_AGENT
        injection fires only on Bash TOOL calls, so a Python-spawned subprocess
        resolves the WRONG AGENT: quieter than the bug being fixed.

    ONE call, not two (g-115-14859). The daemon's update-goal clears
    defer_reason_set_at (and drops a blocker_ref no live lease holds) in the SAME
    locked write that clears defer_reason, so a second call for
    defer_reason_set_at repeats a write already made. Pinned by
    mind_api/tests/test_runtime_update_goal_cascade.py
    (test_defer_reason_clear_drops_blocker_ref reads set_at back as None after a
    defer_reason-only clear). Each update-goal is a locked rewrite of the whole
    goals store, 17.5 s at the median per call on the slowest box measured, so the
    second call doubled the apply wall of every clear, and a failure of that
    redundant call reported clear_failed for a defer the first call had landed.
    defer-recheck.py's _clear_defer makes the same one call.

    expect_defer_reason (g-370-12256, independent read item c): the defer text the caller judged. When given, the write carries its sha256
    in the daemon-side field compare, so a defer re-written between the judgment and this write is refused (409, nothing written) instead
    of wiped. The reply's precondition echo must confirm the compare ran (guard-5505), else the clear is reported failed, as the note path
    does. The typed client takes no headers, so that branch calls rt_call, as _append_goal_note does."""
    try:
        if expect_defer_reason is None:
            _rt.aspirations_update_goal(goal_id, "defer_reason", None, source=source)
        else:
            expect = hashlib.sha256(expect_defer_reason.encode("utf-8")).hexdigest()
            raw = _rt.rt_call("POST", "/v1/aspirations/update-goal",
                              query={"id": goal_id, "field": "defer_reason", "source": source},
                              body=json.dumps(None), headers={_EXPECT_FIELD_SHA_HEADER: expect})
            try:
                echo = (json.loads(raw or "{}") or {}).get("precondition")
            except (ValueError, AttributeError):
                echo = None
            if not (isinstance(echo, dict) and echo.get("checked") is True and echo.get("sha256") == expect):
                # A daemon that predates the field precondition ignores the header and answers 200 (guard-5505), so the defer may be
                # cleared without the compare having run. The note that keeps its before-state is already on the goal: report the clear
                # as failed, loudly, rather than as the compare-guarded write it was meant to be (close review of ).
                return False, "the daemon did not confirm its compare on defer_reason, so the clear may have overwritten a peer's text"
    except _rt.RtError as e:
        return False, "defer_reason: %s" % (e.body or e)
    return True, None


# --- World release provider () -------------------------------------
#
# A defer can name a premise that the world's own records end, in prose no stored predicate tests: a wait on an announced freeze that
# a later post lifts. The framework knows no such vocabulary, and the structured path above skips a prose defer as free-form, so a
# lift reached no defer and the goals stayed deferred for hours. A WORLD file, <world>/scripts/defer_release_provider.py, may supply
# verdicts for the eligible defers the structured path did not clear:
#   release_verdicts(goals, context) -> [{goal_id, action: clear | note | keep, defer_reason, reason, marker, note, ...}]
# It only reads and judges. THIS file applies, under the guards that do not depend on the domain: the verdict must have been judged on
# the defer text the goal still carries; a note lands once per marker through the field's own compare-and-swap; and a clear is written
# only after the note that keeps its before-state is on the goal, because the clear destroys the defer text. An absent file is the
# designed no-op (the world store and this file travel by different carriers); a provider that fails to load or raises is reported
# in the result and the sweep's own work stands.

RELEASE_PROVIDER_FILE = "defer_release_provider.py"
RELEASE_ACTIONS = ("clear", "note", "keep")
NOTE_FIELD = "progress_note"
_EXPECT_FIELD_SHA_HEADER = "X-Mind-Expect-Field-Sha256"  # the daemon-side compare, as stranded-claim-sweep.py sends it
_SIBLINGS = {}


def _load_sibling(filename, module_name):
    """Import a sibling core script by path (a hyphenated filename is not a module name), once per process."""
    if module_name not in _SIBLINGS:
        spec = importlib.util.spec_from_file_location(module_name, str(SCRIPT_DIR / filename))
        if spec is None or spec.loader is None:
            raise RuntimeError("cannot load %s" % (SCRIPT_DIR / filename))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _SIBLINGS[module_name] = mod
    return _SIBLINGS[module_name]


def _load_release_provider():
    """(module, None) | (None, "absent") | (None, "error: <type>: <message>")."""
    path = Path(WORLD_DIR) / "scripts" / RELEASE_PROVIDER_FILE
    if not path.is_file():
        return None, "absent"
    try:
        spec = importlib.util.spec_from_file_location("defer_release_provider", str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        if not callable(getattr(mod, "release_verdicts", None)):
            return None, "error: %s defines no release_verdicts()" % RELEASE_PROVIDER_FILE
        return mod, None
    except Exception as e:  # a broken world file must not stop the sweep's own work
        return None, "error: %s: %s" % (type(e).__name__, str(e)[:200])


def _append_goal_note(source, goal, text, marker, dry_run=False):
    """Append text to the goal's NOTE_FIELD once per marker. -> (status, detail), status one of appended | would_append | already | failed.

    The block is the one goal-field-append.py composes (its compose() and sentinel line, so its idempotency test reads this block too),
    and the write carries the daemon-side compare on the field's sha256: a peer's append between this read and this write is refused
    (409, nothing written) instead of overwritten. It runs in-process through the typed client because shelling out is forbidden in
    this file (guard-1322, guard-555). A field at the rotation bound is left to goal-field-append.sh, which rotates."""
    try:
        gfa = _load_sibling("goal-field-append.py", "goal_field_append_ssot")
    except Exception as e:
        return "failed", "goal-field-append helpers unreadable: %s: %s" % (type(e).__name__, str(e)[:160])
    pre = goal.get(NOTE_FIELD) or ""
    if not isinstance(pre, str):
        return "failed", "%s is %s, not text" % (NOTE_FIELD, type(pre).__name__)
    if gfa.has_sentinel_line(pre, gfa.sentinel_for(marker)):
        return "already", None
    size = len(pre.encode("utf-8"))
    if size >= gfa.ROTATE_AT_BYTES:
        return "failed", ("%s is %d bytes, at or past the %d-byte rotation bound; append with goal-field-append.sh, which rotates"
                          % (NOTE_FIELD, size, gfa.ROTATE_AT_BYTES))
    if dry_run:
        return "would_append", None
    expect = hashlib.sha256(pre.encode("utf-8")).hexdigest()
    try:
        raw = _rt.rt_call("POST", "/v1/aspirations/update-goal",
                          query={"id": goal["id"], "field": NOTE_FIELD, "source": source},
                          body=json.dumps(gfa.compose(pre, text, marker)),
                          headers={_EXPECT_FIELD_SHA_HEADER: expect})
    except _rt.RtError as e:
        return "failed", "%s: %s" % (NOTE_FIELD, e.body or e)
    try:
        echo = (json.loads(raw or "{}") or {}).get("precondition")
    except (ValueError, AttributeError):
        echo = None
    if not (isinstance(echo, dict) and echo.get("checked") is True and echo.get("sha256") == expect):
        # A daemon that predates the field precondition ignores the header and answers 200 (guard-5505): the note may be on the goal
        # without the compare having run. The next pass reads it as present and goes on, so nothing is retried blind here.
        return "failed", ("the daemon did not confirm its compare on %s, so the append may have overwritten a peer's text" % NOTE_FIELD)
    return "appended", None


def _run_release_provider(candidates, all_goals, apply, metrics_path, extra_context=None):
    """Run the world provider over the eligible goals the structured path left and apply its verdicts. -> the release summary dict."""
    out = {"status": "absent", "error": None, "would_clear": [], "cleared": [], "would_note": [], "noted": [],
           "kept": [], "failed": [], "refused": [], "details": []}
    mod, why = _load_release_provider()
    if mod is None:
        if why != "absent":
            out.update(status="error", error=why)
        return out
    by_id = {g["id"]: g for g in candidates}
    statuses = {g.get("id"): g.get("status") for g in all_goals}
    try:
        verdicts = mod.release_verdicts([dict(g) for g in candidates],
                                        {"now": dt.datetime.now(), "statuses": statuses, "board_rows": None,
                                         **(extra_context or {})})
    except Exception as e:  # the provider is world code: its failure must not stop the sweep's own work
        out.update(status="error", error="%s: %s" % (type(e).__name__, str(e)[:300]))
        return out
    out["status"] = "ok"
    for v in verdicts if isinstance(verdicts, list) else []:
        gid = v.get("goal_id") if isinstance(v, dict) else None
        g, action = by_id.get(gid), (v.get("action") if isinstance(v, dict) else None)
        refusal = None
        if g is None or action not in RELEASE_ACTIONS:
            refusal = "the verdict names no candidate goal, or an action this sweep does not know"
        elif v.get("defer_reason") != g.get("defer_reason"):
            refusal = "the verdict was judged on a defer text the goal no longer carries"
        elif action != "keep" and not (isinstance(v.get("note"), str) and v["note"].strip()
                                       and isinstance(v.get("marker"), str) and v["marker"].strip()):
            refusal = "a clear or note verdict carries the note text and its marker"
        if refusal:
            out["refused"].append({"goal_id": gid, "why": refusal})
            continue
        row = {"goal_id": gid, "source": g["_source"], "action": "release_" + action, "reason": v.get("reason"),
               "holds": v.get("holds"), "lift_posts": v.get("lift_posts"), "other_premises": v.get("other_premises")}
        out["details"].append(row)
        if action == "keep":
            out["kept"].append(gid)
            continue
        try:
            status, detail = _append_goal_note(g["_source"], g, v["note"], v["marker"], dry_run=not apply)
        except Exception as e:  # the apply half (, item d): one malformed reply is one failed goal, never a stopped sweep
            status, detail = "failed", "%s: %s" % (type(e).__name__, str(e)[:200])
        if status == "failed":
            out["failed"].append(gid)
            row.update(action="release_%s_failed" % action, error=detail)
            print("precondition-defer-recheck: release %s NOT applied for %s: %s" % (action, gid, detail), file=sys.stderr)
            continue
        if action == "note":
            if status == "already":
                row["action"] = "release_note_present"
            elif apply:
                out["noted"].append(gid)
                row["action"] = "release_noted"
            else:
                out["would_note"].append(gid)
                row["action"] = "release_would_note"
            continue
        out["would_clear"].append(gid)
        if not apply:
            row["action"] = "release_would_clear"
            continue
        try:
            ok, clear_error = _clear_defer(g["_source"], gid, expect_defer_reason=g.get("defer_reason"))
        except Exception as e:  # as above: a non-JSON or empty 200 body raises out of the client, not RtError
            ok, clear_error = False, "%s: %s" % (type(e).__name__, str(e)[:200])
        if not ok:
            out["failed"].append(gid)
            row.update(action="release_clear_failed", error=clear_error)
            print("precondition-defer-recheck: release clear FAILED for %s: %s" % (gid, clear_error), file=sys.stderr)
            continue
        out["cleared"].append(gid)
        row["action"] = "release_cleared"
        # LOAD-BEARING: log ONLY after the clear succeeds, as the structured path does (rb-468 metrics integrity).
        _append_metric(metrics_path, {
            "type": "precondition_defer_cleared",
            "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
            "goal_id": gid,
            "source": g["_source"],
            "aspiration_id": g.get("_aspiration_id"),
            "age_hours_at_clear": round(_age_hours(g.get("defer_reason_set_at") or g.get("started") or g.get("created_at")) or 0, 2),
            "clear_reason": "release_provider",
            "release_marker": v["marker"],
            "defer_reason_before": g.get("defer_reason"),
            "agent": os.environ.get("MIND_AGENT", "") or None,
        })
    return out


# --- Pull-request states and the stored waits on a closed PR () -----
#
# A stored pr_merged or pr_ready wait on a PR that reads CLOSED without merge can never pass. The selector withholds a
# goal behind a failing stored wait, deferred or not, and predicate.py's "CLOSED without merge" verdict had no reader,
# so such a goal stayed hidden for good. This lane gives each one an Unblock goal and a note, once; it clears nothing.
# The world release provider reads PR states through the same reader, for a wait written in words.

NONEXISTENT_PR = 999999999  # no repository reaches this number: a state read for it shows a reader inventing states
_PR_WAIT_TYPES = ("pr_merged", "pr_ready")
_LIVE_STATUSES = ("pending", "in-progress", "blocked")


class PrStates:
    """The pull-request states one sweep pass acts on: "MERGED", "OPEN", "CLOSED", or None for unknown.

    Two controls run once, before the first reading is used: a nonexistent PR of that repository must be unreadable,
    and an open PR of a waited repository must read OPEN. With either failed every reading is unknown, so nothing is
    filed, noted or cleared on a reader that cannot tell a finished PR from an open or an absent one. When no waited
    repository has an open PR to read, each repository answers for itself: one PR that GitHub lists in each state must
    read in that state, and only the states so read count there (one misread or failed call, and none do). The state comes
    from predicate.py's pr_merged read and its cache, so the sweep and the selector judge one thing; a stale cached
    answer after a failed read counts as unknown here."""

    def __init__(self, repos=()):
        self.repos = list(dict.fromkeys(repos))  # where the open-PR control may look, besides the repo asked about
        self.controls = None  # (passed, detail), set at the first ask
        self._proven = None  # with no open PR to read: {repo: (the states it read right, what was read)}
        self._seen = {}

    def _run_controls(self, repo):
        try:
            state = probe_pr_state(repo, NONEXISTENT_PR)
        except Exception:  # noqa: BLE001 - unreadable is the expected answer
            pass
        else:
            return False, "the nonexistent-PR control read %s on %s" % (state, repo)
        proven = {}
        for candidate in [repo] + [r for r in self.repos if r != repo]:
            try:
                numbers = listed_pr_numbers(candidate, "OPEN")
            except Exception as e:  # noqa: BLE001 - try the next repo
                proven[candidate] = (), "the open PRs of %s could not be listed: %s: %s" % (
                    candidate, type(e).__name__, str(e)[:160])
                continue
            if not numbers:
                continue
            try:
                state = probe_pr_state(candidate, numbers[0])
            except Exception as e:  # noqa: BLE001
                return False, "the open-PR control is unreadable: %s: %s" % (type(e).__name__, str(e)[:160])
            if state != "OPEN":
                return False, "the open-PR control read %s on %s#%d" % (state, candidate, numbers[0])
            return True, "%s#%d read OPEN and %s#%d was unreadable" % (candidate, numbers[0], repo, NONEXISTENT_PR)
        self._proven = proven
        read = [self._prove(r) for r in dict.fromkeys([repo] + self.repos)]
        return any(states for states, _ in read), "; ".join(
            ["no open PR found for the open-PR control"] + [detail for _, detail in read])

    def _prove(self, repo):
        """The states this pass may believe in `repo` when no open PR could be read, and what showed it."""
        if repo not in self._proven:
            self._proven[repo] = self._read_listed(repo)
        return self._proven[repo]

    @staticmethod
    def _read_listed(repo):
        right = {}
        try:
            for listed in ("OPEN", "MERGED", "CLOSED"):
                for number in listed_pr_numbers(repo, listed):
                    state = probe_pr_state(repo, number)
                    if state != listed:
                        return (), "%s#%d is listed %s but read %s" % (repo, number, listed, state)
                    right[listed] = "%s#%d read %s" % (repo, number, listed)
        except Exception as e:  # noqa: BLE001 - one failed call leaves the whole repository unknown
            return (), "%s could not be checked: %s: %s" % (repo, type(e).__name__, str(e)[:160])
        return tuple(right), ", ".join(right.values()) or "%s: it lists no PR" % repo

    def state(self, repo, pr):
        if self.controls is None:
            self.controls = self._run_controls(repo)
            if not self.controls[0]:
                print("precondition-defer-recheck: every PR state is unknown this pass: %s" % self.controls[1],
                      file=sys.stderr)
        if not self.controls[0]:
            return None
        if (repo, pr) not in self._seen:
            result = evaluate_all([{"type": "pr_merged", "repo": repo, "pr": pr}], mode="all", include_skippable=True)[0]
            seen = result.observed_value if isinstance(result.observed_value, dict) else {}
            state = None if seen.get("source") == "stale-cache" else seen.get("state")
            if self._proven is not None and state not in self._prove(repo)[0]:
                state = None
            self._seen[(repo, pr)] = state
        return self._seen[(repo, pr)]


def _stored_pr_waits(goal):
    """The (repo, pr) of the goal's stored PR waits. A wait handoff-watch woke (an anchor and delay_seconds 0) has
    ended without a probe and is left out."""
    out = []
    for p in (goal.get("verification") or {}).get("preconditions") or []:
        if not (isinstance(p, dict) and p.get("type") in _PR_WAIT_TYPES):
            continue
        repo, pr = p.get("repo"), p.get("pr")
        if not (isinstance(repo, str) and "/" in repo and isinstance(pr, int) and not isinstance(pr, bool) and pr > 0):
            continue
        if not (p.get("anchor") and p.get("delay_seconds") == 0):
            out.append((repo, pr))
    return list(dict.fromkeys(out))


def _checks_state(pcs_raw, struct_pcs, pc_results):
    """What the stored preconditions of a goal the structured path left say, for the release provider: "none" (it has
    none), "pass", "fail", or "unverifiable" (a string, box-local or not_machine_checkable precondition)."""
    if any(not r.passed for r in pc_results):
        return "fail"
    if len(struct_pcs) != len(pcs_raw) or any(r.type == "not_machine_checkable" for r in pc_results):
        return "unverifiable"
    return "pass" if pc_results else "none"


def _signal_closed_wait(goal, closed, every_goal, apply, out):
    """File the Unblock goal for a wait on closed PRs (unless one is open) and note the waiting goal, once."""
    gid, source = goal["id"], goal["_source"]
    prs = ", ".join(sorted(closed))
    marker = "closedpr-" + hashlib.sha256(prs.encode("utf-8")).hexdigest()[:10]
    if _append_goal_note(source, goal, "", marker, dry_run=True)[0] == "already":
        out["already"].append(gid)
        return
    signal = qualified_signal("unblock:", gid, source)
    unblock = next((u.get("id") for u in every_goal
                    if u.get("origin_signal") == signal and u.get("status") in _LIVE_STATUSES), None)
    if unblock is None and not apply:
        out["would_file"].append(gid)
    elif unblock is None:
        record = {
            "title": compose_title("Unblock:", goal.get("title") or "", sep=" ", tail=" — awaited PR closed",
                                   fallback="Unblock: a goal whose awaited PR closed unmerged"),
            "priority": goal.get("priority") if goal.get("priority") in ("HIGH", "MEDIUM", "LOW") else "MEDIUM",
            "participants": ["agent"],
            "category": goal.get("category") or "framework-architecture",
            "origin_signal": signal,
            "description": (
                "%s waits on %s, which reads CLOSED without merge, so the wait can never pass and the selector withholds "
                "the goal. Read where the work went (the pull request's comments and the goal's notes), then re-point the "
                "stored wait to the pull request that carries it, or close or re-plan %s. Found by "
                "precondition-defer-recheck." % (gid, prs, gid)),
            "verification": {"outcomes": [
                "The stored wait of %s names a pull request that can still merge, or %s is closed or re-planned; its "
                "record says which, and what was read." % (gid, gid)]},
        }
        try:
            reply = _rt.aspirations_add_goal(goal["_aspiration_id"], record, source=source)
            unblock = (reply or {}).get("goal_id") or (reply or {}).get("id")
            if not unblock:
                raise ValueError("the reply names no goal: %s" % str(reply)[:200])
        except Exception as e:  # no note without the goal, so the next pass tries again
            why = "%s: %s" % (type(e).__name__, str(getattr(e, "body", None) or e)[:300])
            out["failed"].append({"goal_id": gid, "why": why})
            print("precondition-defer-recheck: no Unblock filed for %s: %s" % (gid, why), file=sys.stderr)
            return
        out["filed"].append(unblock)
    note = ("A stored wait of this goal can never pass: %s reads CLOSED without merge (%s, precondition-defer-recheck). "
            "Nothing was cleared. Re-point the wait to the pull request that carries the work, or close or re-plan the "
            "goal%s." % (prs, dt.datetime.now().isoformat(timespec="seconds"),
                         "; %s is this goal's open Unblock" % unblock if unblock else ""))
    status, detail = _append_goal_note(source, goal, note, marker, dry_run=not apply)
    if status == "appended":
        out["noted"].append(gid)
    elif status == "would_append":
        out["would_note"].append(gid)
    elif status == "failed":
        out["failed"].append({"goal_id": gid, "why": detail})


def _run_closed_pr_waits(goals, every_goal, states, apply):
    """Signal each live goal whose stored wait names a PR that reads CLOSED without merge. An OPEN or MERGED PR is left
    to the selector; an unreadable one is reported as unknown. -> the summary dict."""
    out = {"waiting_goals": 0, "closed": [], "unknown": [], "filed": [], "would_file": [], "noted": [], "would_note": [],
           "already": [], "failed": []}
    for g in goals:
        waits = _stored_pr_waits(g) if g.get("status") in _LIVE_STATUSES else []
        if not waits:
            continue
        out["waiting_goals"] += 1
        closed = []
        for repo, pr in waits:
            state = states.state(repo, pr)
            if state is None:
                out["unknown"].append({"goal_id": g["id"], "pr": "%s#%d" % (repo, pr)})
            elif state == "CLOSED":
                closed.append("%s#%d" % (repo, pr))
        if closed:
            out["closed"].append({"goal_id": g["id"], "source": g["_source"], "prs": closed})
            _signal_closed_wait(g, closed, every_goal, apply, out)
    return out


# --- Main --------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(
        description=("Re-evaluate structured-precondition defers and clear "
                     "when all predicates pass. Avoids vacuous-truth bug via "
                     "explicit empty-list skip. Sibling: defer-recheck.py."),
    )
    ap.add_argument("--max-age-hours", type=float, default=2.0,
                    help="Minimum defer age before recheck (default 2h). A goal whose "
                         "every structured wait was unmet at store time gets a 10-minute "
                         "floor instead (g-378-18900); this flag is the floor for the rest.")
    ap.add_argument("--apply", action="store_true",
                    help="Actually clear defer_reason + defer_reason_set_at "
                         "(default: dry-run, reports would_clear list).")
    ap.add_argument("--output", choices=["json", "human"], default="json")
    ap.add_argument("--goal", default=None,
                    help="Recheck only this goal, with every filter and guard of the full sweep "
                         "(close-review-verdict.py runs it when a verdict lands).")
    ap.add_argument("--source", choices=["world", "agent"], default=None,
                    help="With --goal: the queue that holds it (ids repeat across queues).")
    ap.add_argument("--metrics-log", default=None,
                    help=("Path to JSONL metrics log. Default: "
                          "<WORLD_PATH>/precondition-defer-recheck-metrics.jsonl. "
                          "Pass empty string to disable."))
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                    help=("Goals whose predicates are evaluated at once "
                          "(default %d); 1 evaluates one goal at a time."
                          % DEFAULT_WORKERS))
    args = ap.parse_args()
    # : wall_s on the run_summary row (lane wall, monotonic).
    _t0 = time.monotonic()
    metrics_path = _resolve_metrics_log(args.metrics_log)

    every_goal = _read_goals("world") + _read_goals("agent")
    all_goals = every_goal
    if args.goal:
        all_goals = [g for g in every_goal if g.get("id") == args.goal
                     and args.source in (None, g.get("_source"))]
    pr_states = PrStates(repo for g in all_goals for repo, _pr in _stored_pr_waits(g))

    # Gather the eligible goals, evaluate their predicates (overlapped), then
    # decide and apply below in queue order ().
    candidates = []
    for g in all_goals:
        cand = _recheck_candidate(g, args.max_age_hours)
        if cand is not None:
            age_h, pcs_raw, struct_pcs = cand
            # Box-local predicates are set aside BEFORE evaluation ():
            # their verdict is this box's, and the clear below is fleet-wide.
            struct_pcs, box_local_pcs = _split_box_local(struct_pcs)
            candidates.append((g, age_h, pcs_raw, struct_pcs, box_local_pcs))
    pc_results_by_goal = _evaluate_goals([c[3] for c in candidates], args.workers)

    scanned = len(all_goals)
    eligible = len(candidates)
    evaluated = 0
    skipped_free_form = 0
    skipped_uncovered_gate = 0
    uncovered_gate_goals = []
    uncovered_gate_would_clear = []
    cleared = 0
    would_clear = []
    details = []

    for (g, age_h, pcs_raw, struct_pcs, box_local_pcs), pc_results in zip(
            candidates, pc_results_by_goal):
        reason = g.get("defer_reason") or ""
        # Named on every row, so a skip or a clear shows what was left out of it.
        aside = ({"box_local_set_aside": [{"type": p.get("type"), "id": p.get("id")}
                                          for p in box_local_pcs]}
                 if box_local_pcs else {})

        if not struct_pcs:
            # Vacuous-truth guard: zero structured predicates ≠ "all pass".
            # The defer is free-form / string-only — LLM judgment territory.
            # Do NOT clear. Report skip with explicit reason.
            skipped_free_form += 1
            details.append({
                "goal_id": g["id"],
                "source": g["_source"],
                "age_hours": round(age_h, 1),
                "action": "skipped",
                "reason": (_ALL_BOX_LOCAL_REASON if box_local_pcs else
                           "no structured preconditions to evaluate — defer "
                           "is free-form, LLM judgment required"),
                "struct_pc_count": 0,
                "raw_pc_count": len(pcs_raw),
                **aside,
            })
            continue

        # pc_results is this goal's evaluate_all result, computed in
        # _evaluate_goals above (in-process, mode="all").
        evaluated += 1
        failed = [r for r in pc_results if not r.passed]

        if failed:
            details.append({
                "goal_id": g["id"],
                "source": g["_source"],
                "age_hours": round(age_h, 1),
                "action": "skipped",
                "reason": f"{len(failed)}/{len(pc_results)} structured predicates still failing",
                "struct_pc_count": len(struct_pcs),
                "failing_predicates": [
                    {"type": r.type,
                     "id": r.predicate_id,
                     "reason": r.reason}
                    for r in failed
                ],
                **aside,
            })
            continue

        # A not_machine_checkable predicate passes by design and checked nothing
        # (predicate.py), so its "pass" cannot license a clear ().
        unverifiable = [r.predicate_id for r in pc_results
                        if r.type == "not_machine_checkable"]
        if unverifiable:
            details.append({
                "goal_id": g["id"],
                "source": g["_source"],
                "age_hours": round(age_h, 1),
                "action": "skipped",
                "reason": ("not_machine_checkable predicate(s) %s checked nothing, "
                           "so the defer stays (g-378-18123)"
                           % ", ".join("<no id>" if i is None else str(i)
                                       for i in unverifiable)),
                "struct_pc_count": len(struct_pcs),
                "unverifiable_predicate_ids": unverifiable,
                **aside,
            })
            continue

        # All structured predicates pass — but that is not yet a licence to
        # clear. THE SELECTION KEY AND THE TESTED PREDICATE ARE TWO DIFFERENT
        # THINGS (): this sweep selects on the defer TEXT's
        # `precondition_unmet:` prefix and then tests `verification.
        # preconditions`. When a goal's structured preconditions were satisfied
        # long ago and a LATER defer cites a NEW gate that was never added to
        # that list, "all pass" is true of a question nobody asked, and the
        # clear destroys a live protection while leaving its gate untouched.
        # Measured on  (, a boosted closing lane): its one
        # structured precondition was discharged 2026-09-16, a 2026-09-17 defer
        # named  (still pending), and by 2026-09-18 the defer was gone.
        # That goal's remaining outcome needs a BILLED live vessel against a
        # channel that is still wrong on main, so the wrongly-cleared defer
        # converts a protected gate into a paid run with a guaranteed-misleading
        # result.
        #
        # THIS IS DELIBERATELY A SKIP, NOT A NARROWER CLEAR (guard-3628 — "the
        # sweep decided not to act" must be distinguishable from "the sweep
        # failed to catch it", so it is reported with its own action, reason and
        # the offending refs). The REJECTED alternative was remedy (b): require
        # the defer text to name a precondition ID carried by the structured
        # list, treating an unfindable name as free-form. Rejected because it
        # silently re-classifies every defer written before that convention
        # existed — which is all of them — turning a targeted safety skip into a
        # blanket one, and because it makes the SAFE behaviour depend on authors
        # adopting a new id-citation habit, i.e. it fails open on exactly the
        # inattention that produced the defect. This remedy fails CLOSED instead:
        # an unrecognised reference means do not clear. Do not re-litigate.
        #
        # The entry below is also the standing measurement for how often the old
        # predicate would have been wrong: a detail row carrying BOTH
        # all_passed=true AND a non-empty uncovered_gate_refs is, exactly, a
        # defer the pre-fix sweep would have cleared.
        uncovered = _uncovered_gate_refs(reason, struct_pcs, g.get("id"))
        if uncovered:
            skipped_uncovered_gate += 1
            uncovered_gate_goals.append(g["id"])
            # : say which holds rest on the extra reference alone.
            opened = _opened_net_ids(struct_pcs, dt.datetime.now())
            if opened:
                note = ("%s passed on an opened safety net, which measures nothing: read what "
                        "it waits for before clearing" % ", ".join(opened))
            else:
                uncovered_gate_would_clear.append(g["id"])
                note = ("no safety net has opened, so it would clear if %s is not a gate"
                        % ", ".join(uncovered))
            details.append({
                "goal_id": g["id"],
                "source": g["_source"],
                "age_hours": round(age_h, 1),
                "action": "skipped",
                "reason": ("all %d structured predicate(s) pass, but the defer "
                           "text names %s which no structured precondition "
                           "mentions — the tested gate is not the named gate, "
                           "so clearing would destroy an untested protection "
                           "(g-115-10231); %s"
                           % (len(struct_pcs), ", ".join(uncovered), note)),
                "struct_pc_count": len(struct_pcs),
                "all_passed": True,
                "uncovered_gate_refs": uncovered,
                "would_have_cleared_pre_fix": True,
                "opened_nets": opened,
                **aside,
            })
            continue

        # All structured predicates pass AND the defer names no gate outside
        # them — clearable.
        entry = {
            "goal_id": g["id"],
            "source": g["_source"],
            "age_hours": round(age_h, 1),
            "action": "would_clear",
            "struct_pc_count": len(struct_pcs),
            "all_passed": True,
            **aside,
        }
        would_clear.append(g["id"])

        if args.apply:
            ok, clear_error = _clear_defer(g["_source"], g["id"])
            entry["action"] = "cleared" if ok else "clear_failed"
            if not ok:
                # Surface the daemon body, not just the count (rb-10397).
                entry["clear_error"] = clear_error
                print("precondition-defer-recheck: clear FAILED for %s: %s"
                      % (g["id"], clear_error), file=sys.stderr)
            if ok:
                cleared += 1
                # LOAD-BEARING: log ONLY after the clear succeeds — same
                # invariant as defer-recheck.py (rb-468 metrics integrity).
                _append_metric(metrics_path, {
                    "type": "precondition_defer_cleared",
                    "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
                    "goal_id": g["id"],
                    "source": g["_source"],
                    "aspiration_id": g.get("_aspiration_id"),
                    "age_hours_at_clear": round(age_h, 2),
                    "struct_pc_count": len(struct_pcs),
                    "clear_reason": "all_structured_predicates_passed",
                    "agent": os.environ.get("MIND_AGENT", "") or None,
                })
        details.append(entry)

    # The world's release provider judges the eligible defers the structured path left (); what it clears counts with the
    # sweep's own clears, and its rows join the per-goal details.
    checks = {c[0]["id"]: _checks_state(c[2], c[3], r) for c, r in zip(candidates, pc_results_by_goal)}
    release = _run_release_provider(
        [c[0] for c in candidates if c[0]["id"] not in set(would_clear)],
        all_goals, args.apply, metrics_path, {"pr_state": pr_states.state, "checks": checks})
    details.extend(release.pop("details"))
    would_clear.extend(release["would_clear"])
    cleared += len(release["cleared"])
    closed_waits = _run_closed_pr_waits(all_goals, every_goal, pr_states, args.apply)
    pr_controls = pr_states.controls and {"passed": pr_states.controls[0], "detail": pr_states.controls[1]}

    # Per-run summary — emitted regardless of clears, so consumers can compute
    # rate with a real denominator. Dry-runs log too (apply=false).
    _append_metric(metrics_path, {
        "type": "run_summary",
        "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
        "scanned": scanned,
        "eligible": eligible,
        "evaluated": evaluated,
        "skipped_free_form": skipped_free_form,
        "skipped_uncovered_gate": skipped_uncovered_gate,
        "would_clear_count": len(would_clear),
        "cleared": cleared,
        "release_provider": release["status"],
        "release_cleared": len(release["cleared"]),
        "release_noted": len(release["noted"]),
        "closed_pr_waits": len(closed_waits["closed"]),
        "closed_pr_filed": len(closed_waits["filed"]),
        "pr_unknown": len(closed_waits["unknown"]),
        "pr_controls": pr_controls,
        "apply": args.apply,
        "max_age_hours": args.max_age_hours,
        "agent": os.environ.get("MIND_AGENT", "") or None,
        # : lane wall of THIS run (monotonic, rounded to ms). The
        # ring reader in iteration-open computes per-lane walls; this makes the
        # defer-recheck lane's wall a read instead of a re-derivation.
        "wall_s": round(time.monotonic() - _t0, 3),
    })

    result = {
        "scanned": scanned,
        "eligible": eligible,
        "evaluated": evaluated,
        "skipped_free_form": skipped_free_form,
        "skipped_uncovered_gate": skipped_uncovered_gate,
        "uncovered_gate_goals": uncovered_gate_goals,
        "uncovered_gate_would_clear": uncovered_gate_would_clear,
        "cleared": cleared,
        "would_clear": would_clear,
        "details": details,
        "release_provider": release,
        "closed_pr_waits": closed_waits,
        "pr_controls": pr_controls,
        "apply": args.apply,
        "metrics_log": str(metrics_path) if metrics_path else None,
    }

    if args.output == "human":
        print(f"scanned={scanned} eligible={eligible} evaluated={evaluated} "
              f"skipped_free_form={skipped_free_form} "
              f"skipped_uncovered_gate={skipped_uncovered_gate} "
              f"would_clear={len(would_clear)} cleared={cleared} "
              f"release_provider={release['status']} release_noted={len(release['noted'])} "
              f"closed_pr_waits={len(closed_waits['closed'])}")
        for d in details:
            print(f"  {d['goal_id']}: {d['action']} ({d.get('reason','')})")
    else:
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
