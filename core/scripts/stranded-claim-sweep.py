#!/usr/bin/env python3
"""Stranded Claim Sweep — release in-progress claims orphaned by autocompact.

Canonical incident (bravo session-35, g-115-23, 2026-05-21): autocompact
fires AFTER aspirations-claim.sh succeeds but BEFORE Phase 4 execution
starts. The post-compaction session inherits a stranded in-progress claim
(status=in-progress, claimed_by=self, team-state.in_flight set) with no
execution-diary entry for that goal in the current session — the next
iteration's selector sees the goal as "owned" and skips it; the goal sits
frozen until /felt-sense-checkin Phase 2 happens to catch it on its
75-goal cadence.

Sweep logic per g-115-1044:

  for each goal where claimed_by == MIND_AGENT AND status == "in-progress":
      if execution-diary has an EXECUTION entry for this goal_id AFTER claimed_at
         (the claim-time breadcrumb does not count — CLAIM_BREADCRUMB_MARKER):
          NOT stranded (work is in progress)
      elif (now - claimed_at) < stale_threshold_minutes (default 5):
          NOT stranded (fresh claim, race-condition window)
      elif claimed_by_sid is set AND != this process's MIND_SID:
          if age < foreign_sid_grace_minutes (default 120): NOT stranded
              (g-115-4004 — another live INSTANCE of this same agent holds it)
          elif the holder is LIVE — its body carrier is fresh (alive on another
              box; fresh includes a carrier that recorded a provider usage-limit
              reset, judged from that reset: g-115-12841), else its own
              transcript on THIS box is fresh (box-local fallback for a Body
              whose carrier never reached the store; see the CORRECTION below):
              NOT stranded only with EVIDENCE IT IS ON THIS GOAL — this agent's
              in_flight_bodies[claimed_by_sid] row (or the reducer in_flight row
              that claim stamped) names the goal, or a coordination post within
              --progress-window-hours (24) TAGS it or names it in its text next
              to a pull-request reference; or when the shard or the
              board could not be read (an unreadable store cannot authorize a
              release, guard-980). A live holder with neither is STRANDED.
              (Claim take-back change 1, 2026-11-17: liveness is per SESSION,
              never per goal — see core/config/rationale/claim-hold-evidence.md.)
          else: STRANDED
      elif team-state in_flight still names the goal (own session):
          NOT stranded (mid-execution after a compaction resume)
      else:
          STRANDED

Before a claim is released, two store reads can still keep it: the store's copy
of the agent-wide diary (g-306-193), then the claim holder's own Body diary
carrier (g-115-16300). From a box without the runner claim, a worker Body's diary
rows reach the store only through that carrier (g-306-555), so the first read can
miss them. A carrier row counts when it is newer than both claimed_at and the
foreign-session grace. Each run also reports whether this box's copy of the
agent-wide diary is split from the store's (`diary_divergence`).

CORRECTION 2026-09-04 (g-306-439) — the ladder's transcript rung used to
justify itself with "a worker mid-unit writes no carrier". That was written
2026-08-30 04:52 (cee4d3c2a), 34 hours AFTER g-115-8200 (67b154406,
2026-08-28 18:51) made it false: bash-agent-inject.py now fires
heartbeat-tick.sh --body-only before EVERY Bash tool call, throttled by
_shared_tick.SHARED_HEARTBEAT_INTERVAL_S (600s), so a worker's carrier is
refreshed at TOOL-CALL cadence rather than once per unit. Measured live on
a fleet box the same day: 4 of 6 Bodies carried `fresh-correct` carriers aged
1.5-8.1 min while holding claims.

This matters beyond tidiness: the stale sentence was read as a live finding
and a HIGH goal (g-306-439) was filed to build a mid-unit carrier refresh
that had already shipped a week earlier. A comment that outlives the
behaviour it describes does not merely mislead — it manufactures work
(guard-1710: when a conclusion is corrected, sweep EVERY artifact asserting
the old one). The transcript rung is still correct and still earns its place
as the box-local fallback for a carrier that never reached the store; only
its stated reason was wrong.

Foreign-session guard (g-115-4004): every other test above reads the execution
diary under agents/<agent>/session/ to judge a SHARED subject (a claim in
aspirations.jsonl).

CORRECTION 2026-08-03 (g-306-132-c) — this paragraph used to call that diary
BOX-LOCAL, "excluded by .gitignore's **/session/ and kept machine-local by
own-cloud". THE SECOND HALF IS FALSE, and it is load-bearing for every guard
below. .gitignore does exclude it from git, but own-cloud does NOT keep it
machine-local: session-manifest.yaml gives execution-diary.jsonl
`sync_tier: continuity`, and OwnCloudBackend._machine_local() returns False for
it (measured directly) — S3 is authoritative and the local tree is a
read-through cache. Contrast the sibling `execute-in-flight`, which IS
`sync_tier: machine_local`, chosen deliberately because "a goal mid-execution on
one machine is NOT in flight on another". The diary is keyed PER-AGENT and its
entries carry no session id at all, so once this box pulls, a peer INSTANCE's
entries are indistinguishable from this box's own.

What survives the correction: the guard's SHAPE is still right — local-ish
evidence, global subject — and a peer's entries are absent until a pull, so the
"reads as abandoned" failure is real, just not guaranteed. What does NOT survive
is any inference of the form "diary activity here proves THIS box did the work".
Comparing
claimed_by_sid (stamped by aspirations-claim.sh, g-115-3176) against this
process's MIND_SID makes "stranded" mean "no live INSTANCE holds this"
instead of "no local diary entry exists". The grace window keeps a dead
instance from freezing a goal forever (this module prefers a recoverable flip
over a permanent freeze — see _read_all_in_flight_goal_ids).

  with --apply:
      - POST /v1/aspirations/release           # strips claimed_by + claimed_at
                                               # and returns in-progress work to
                                               # pending (); no status
                                               # write follows (,
                                               # see _release_goal)
      - POST /v1/team-state/clear-in-flight    # if_goal=<id> — CAS, see below
      - POST /v1/board/post                    # WORLD source only — guard-1610,
                                               # see _announce_release. Added
                                               # : without it the
                                               # release was silent by
                                               # construction and the goal's
                                               # only board trace stayed an
                                               # unpaired --type claim post.

Output (JSON to stdout): {"scanned": K, "scanned_no_claim": J,
"stranded": [...], "released": N, "kept": M, "status_changed_after_scan": R,
"dry_run": bool, "agent": "<name>", "now": "<iso>"}.

Second shape (g-115-1691): the claimed_by==MIND_AGENT query above is
structurally blind to agent-source goals that went in-progress WITHOUT a
claim. [HISTORICAL premise, expired -- see CORRECTION below] Agent-source
goals skipped aspirations-claim.sh (loop digest Phase 4 claimed only IF
source==world), and that wrapper is the sole writer of
claimed_by — so a stranded agent-source in-progress goal carries
claimed_by=unset and never matches the query. The sweep ALSO scans the
agent-source active aggregate for status==in-progress goals with no
claimed_by, using last_modified as the stale-age basis (no claimed_at
exists — claimed_by/claimed_at are written together by the claim wrapper).
For a genuinely stranded goal (no writes after it went in-progress)
last_modified == the in-progress-transition moment; the diary check carries
the primary detection weight regardless. A no-claim stranded goal has
nothing to release (no claim) and no team-state in_flight to clear
(in_flight is written at claim time): the operative action is the
status->pending flip that returns it to the selectable pool. The flip lands
only over the status the scan read (g-115-15398, see _flip_pending_no_claim).

CORRECTION 2026-12-07 (zeta, g-001-07): the second shape's premise, that
agent-source goals skip aspirations-claim.sh, EXPIRED. g-306-238 made the claim
endpoint honor &source=agent and g-306-249 dropped the loop digest's
`IF source==world` guard, so the claim, and the claimed_by it writes, lands for
agent-source goals too. A no-claim in-progress agent-source goal therefore now
means the claim was SKIPPED or stripped (measured 2026-12-07: g-001-07
occurrence 87 ran with no claim after a post-compaction resume carried the old
belief). The scan above is unchanged and still right -- its conclusion
survives, only its stated reason is retired.

Third shape (g-115-2417): the no-claim scan originally covered ONLY the
agent source, on the premise "world goals always claim". Falsified
2026-07-16: felt-sense Phase 2 found 3 WORLD goals (g-115-2156, g-115-2243,
g-350-14) stuck status=in-progress with claimed_by=null and no live
activity — frozen for selection (the selector skips in-progress) yet
invisible to both scans above. Producing mechanisms: a release path strips
claimed_by/claimed_at without resetting status, or a session dies between
the two writes. The no-claim scan therefore runs for BOTH sources. The
world queue is shared, so the world pass carries one extra guard the
agent pass does not need: if ANY agent's team-state in_flight names the
goal, it is kept (a peer is live on it even though the claim record is
missing — flip would yank a goal mid-execution). Cross-box TZ skew
(g-115-2418: peer UTC stamps read up to 4h in the FUTURE on an EDT box)
makes age negative for fresh peer writes — negative age < stale threshold
lands on the KEEP side, the safe direction; a same-TZ box's sweep flips
the genuinely stale ones.

Exit codes:
  0 — sweep ran (dry-run or apply). Output is JSON.
  1 — fatal error (missing MIND_AGENT, daemon unreachable, etc.). Diagnostic
      on stderr.

Invoked by:
  - .claude/skills/aspirations/SKILL.md Phase -0.5c (after compact-restore-slots.sh)
  - User / debugging via the .sh wrapper

Implementation note: framework Python scripts on Windows cannot subprocess
to bash wrappers (rb-225/rb-247 — every bash invocation form fails or
hangs). The canonical Python -> daemon client is `_rt.py`.

CORRECTION 2026-08-03 (g-306-167) — this note used to continue "team-state
has no daemon endpoint so we invoke its CLI via sys.executable". THE PREMISE
WAS FALSE and had been for some time: `mind_api/src/world/team_state_write.py`
registers POST /v1/team-state/{update,in-flight,clear-in-flight,init,
retire-agent}, and this module was already reading team-state through _rt two
functions away. rb-225/rb-247 remains sound — it forbids Python -> BASH — but
it answers "how do I subprocess safely?" when the prior question, "do I need a
subprocess at all?", was never asked. guard-555 puts a typed _rt client FIRST
and names calling the underlying .py CLI directly as the forbidden fallback
(it writes behind the live daemon). So the team-state clear is now an _rt call.

What survives: `_has_pending_background_work` STILL invokes pending-agents.py /
background-jobs.py via sys.executable, and that is correct — neither registers
a daemon route (verified: zero matches in mind_api/src routes). The invocation
rule was never wrong; the endpoint-does-not-exist claim was, and only for
team-state.

Cross-references:
  - g-115-1044 — originating Idea goal
  - rb-428 — sentinel-lifecycle pattern (related)
  - .claude/rules/stop-hook-compliance.md — claim/in_flight invariants
  - core/scripts/_rt.py — canonical Python -> daemon client
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_ROOT = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_ROOT.parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _rt  # canonical Python -> daemon client  # noqa: E402
import body_manners  # noqa: E402  (body_present: is this a Mind with a body, )
from _paths import agent_dir  # type: ignore  # noqa: E402
from _goal_wait_waits import encode_command as _encode_command  # noqa: E402  ()
from _goal_wait_waits import find_named_waits as _find_named_waits  # noqa: E402  ()
from gates.body_hold import (  # noqa: E402  ()
    BLOCKED_KIND as _BLOCKED_KIND,
    BLOCKED_UNTIL as _BLOCKED_UNTIL,
    evaluate_carrier as _body_carrier_eval,
)

DEFAULT_STALE_MINUTES = 5
# : how long the no-claim branch holds a chat-goal lane goal before
# treating it as orphaned. The lane files the goal in-progress with no claim and
# its interactive session works it without diary rows, so the 5-minute rule
# alone returned it to the pool mid-work. Measured from last_modified, so any
# write to the goal renews the hold.
INTERACTIVE_HOLD_MINUTES = 24 * 60
# Grace window for a claim held by a DIFFERENT session of this same agent
# (). 120m = 24x DEFAULT_STALE_MINUTES: long enough to cover a deep
# multi-hour goal on a peer box whose diary this box cannot read, short enough
# that a genuinely dead instance cannot freeze a shared world goal for a day.
DEFAULT_FOREIGN_SID_GRACE_MINUTES = 120
#: How recent the HOLDER's own transcript on THIS box (its Claude Code
#: `<sid>.jsonl` or its zakcode `sessions/<sid>.json`) must be for the holder to
#: count as ALIVE past the foreign-sid grace. Sibling of the body carrier, which
#: is written only at a worker's cycle top — a worker mid-unit for hours writes
#: no carrier, but every model step it takes lands in its transcript. Same
#: default as the carrier window, for the same reason: above the measured step
#: gap (~7 min on a shared local pod), below the grace.
DEFAULT_HOLDER_FRESH_MINUTES = 100
#: The content marker aspirations-claim.sh stamps into the execution diary AT
#: CLAIM TIME (). It is CLAIM evidence, never EXECUTION evidence: it
#: lands the same second as claimed_at, so an inclusive "entry at or after
#: claimed_at" test was satisfied by construction for every claim ever made.
#: Measured 2026-08-30 (coach): 6 of 6 in-progress claims came back
#: `possible-displacement (do NOT auto-act)`, one of them held by a session
#: dead for 18 h, and the sweep had released nothing since the breadcrumb
#: shipped. The scan below skips it; liveness is judged by the carrier, the
#: holder transcript and in_flight instead. The literal MUST match the writer
#: (aspirations-claim.sh) — test_claim_time_diary_breadcrumb.py pins both ends.
CLAIM_BREADCRUMB_MARKER = "claim-time liveness breadcrumb"


def _now_iso() -> str:
    return dt.datetime.now().replace(microsecond=0).isoformat()


def _parse_iso(s: str) -> Optional[dt.datetime]:
    try:
        return dt.datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def _agent_name() -> str:
    name = (os.environ.get("MIND_AGENT") or "").strip()
    if not name:
        raise SystemExit(
            "MIND_AGENT not set — sweep cannot run without an agent binding"
        )
    return name


# Statuses a claim can be stranded IN. `in-progress` is the classic autocompact
# shape this module was written for. `pending` was added by  and is NOT
# a widening for its own sake — it closes a gap that had NO other authority:
#
#   the selector (goal-selector.py sibling_body predicate) deliberately SKIPS a
#   goal claimed by the same mind from a different Body, and its own comment
#   names this sweep as "the authority for actually releasing a dead Body's
#   claim". But both of this module's shapes filtered status == in-progress —
#   the claimed query here, and the no-claimed_by aggregate scan below — so a
#   pending+claimed goal matched NEITHER. The designated authority was
#   structurally unable to act on the case the delegator delegated to it.
#
# Measured specimen: , HIGH, user_directive, deadline 2026-08-07,
# claimed by a dead alpha ASSISTANT session, status=pending. goal-selector
# returned 804 candidates and it was absent from all of them; it would have
# stayed invisible for claim_timeout_hours (4h) on the day before an investor
# submission, with no partner covering it.
#
# Nothing downstream is relaxed. These goals flow through the SAME liveness
# gates as in-progress ones (foreign-SID grace, body-heartbeat, diary staleness),
# so a live sibling mid-claim is still protected; only the status PREFILTER
# changes. Queried as separate calls because the endpoint takes one
# `goal_status` value, not a set.
_STRANDABLE_STATUSES = ("in-progress", "pending")


def _is_unknown_goal_field(e):
    """True when an RtError is the daemon's `unknown_goal_field` 400.

    The daemon derives its goal_field_name allowlist FROM THE LIVE CORPUS, so
    `claimed_by` is a valid field name exactly while a claim is outstanding and
    an INVALID one exactly when there is nothing to sweep. That 400 therefore
    means "zero claims in this status" -- the documented safe case -- not a
    failure.

    Reads status + body because that is where the code actually is; str(e)
    carries only "daemon HTTP <code> for <method> <path>". Prefers the parsed
    JSON `error` field and falls back to a substring scan of the raw body, so a
    non-JSON or truncated body still degrades to the old (correct) behaviour
    rather than raising a second exception inside an exception handler.
    """
    if getattr(e, "status", None) != 400:
        return False
    body = getattr(e, "body", None) or ""
    try:
        parsed = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return "unknown_goal_field" in body
    if isinstance(parsed, dict) and parsed.get("error") == "unknown_goal_field":
        return True
    return "unknown_goal_field" in body


def _query_claimed_goals(agent: str) -> List[Dict[str, Any]]:
    """Daemon: GET /v1/aspirations/query — claimed goals in any strandable status.

    Returns the union over _STRANDABLE_STATUSES, de-duplicated by goal id: a
    goal cannot hold two statuses at once, but the dedup keeps a mid-flight
    status transition between the two calls from yielding the same goal twice
    and releasing it twice.
    """
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for status in _STRANDABLE_STATUSES:
        try:
            raw = _rt.rt_call(
                "GET",
                "/v1/aspirations/query",
                query={
                    "goal_status": status,
                    "goal_field_name": "claimed_by",
                    "goal_field_value": agent,
                },
            )
        except _rt.RtError as e:
            # The daemon derives its goal_field_name allowlist FROM THE LIVE
            # CORPUS, so `claimed_by` is a valid field name exactly while a
            # claim is outstanding and an INVALID one exactly when there is
            # nothing to sweep. A 400 unknown_goal_field here therefore means
            # "zero claims in this status", which is the documented safe case
            # ({scanned: 0}), not a failure -- re-raising it killed the sweep
            # on every iteration of an idle fleet ().
            #
            # READ e.status/e.body, NEVER str(e) (). _rt.py raises
            # RtError("daemon HTTP %s for %s %s" % (code, method, path),
            # status=code, body=err_body) -- the daemon's error CODE lives ONLY
            # in the JSON body. The original tolerance tested `in str(e)`, whose
            # message is always "daemon HTTP 400 for GET /v1/aspirations/query",
            # so it could never match and this handler fell through to
            # SystemExit on exactly the idle-fleet case it was written to
            # tolerate. It shipped inert WITH a passing test, because that test
            # monkeypatched a message shape ("rt_call failed: 400
            # unknown_goal_field: ...") that production never emits -- guard-920
            # / rb-9476: replicate the LITERAL production shape, not the
            # contract-ideal one.
            if _is_unknown_goal_field(e):
                continue
            raise SystemExit(f"aspirations query failed: {e}") from e
        try:
            data = json.loads(raw or "[]")
        except json.JSONDecodeError as e:
            raise SystemExit(f"aspirations query returned non-JSON: {raw!r}") from e
        for g in (data if isinstance(data, list) else []):
            gid = g.get("goal_id") or g.get("id") or ""
            if gid and gid in seen:
                continue
            if gid:
                seen.add(gid)
            out.append(g)
    return out


def _read_goal_claim_fields(
    asp_id: str, goal_id: str, source: str,
) -> Dict[str, Optional[str]]:
    """Pull claimed_at + claimed_by_sid from the live aspiration record.

    The query endpoint omits both (intentional — query is identity info
    only), so we hit the active aggregate read. Deliberately ONE pass
    returning BOTH fields: this read walks the whole active aggregate per
    claimed goal, so a second function for the sid would double that cost
    on the common path.

    `claimed_by_sid` is stamped by aspirations-claim.sh (g-115-3176) and is
    the per-SESSION — therefore per-INSTANCE — identity of whoever claimed.
    Returns {"claimed_at": str|None, "claimed_by_sid": str|None}; a missing
    or non-string value reads as None so legacy pre-g-115-3176 claims (and
    any test fixture that omits it) fall through to the pre-existing
    behavior unchanged.
    """
    out: Dict[str, Optional[str]] = {"claimed_at": None, "claimed_by_sid": None}
    try:
        raw = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError:
        return out
    # raw can be aggregate JSON ({"aspirations": [...]}) or raw list.
    try:
        decoded = _rt.tolerant_decode_aggregate("active", raw)
    except Exception:
        return out
    asps = decoded.get("aspirations", []) if isinstance(decoded, dict) else decoded
    for asp in asps or []:
        if asp.get("id") != asp_id:
            continue
        for g in asp.get("goals", []):
            if g.get("id") == goal_id:
                ca = g.get("claimed_at")
                sid = g.get("claimed_by_sid")
                out["claimed_at"] = ca if isinstance(ca, str) and ca else None
                out["claimed_by_sid"] = sid if isinstance(sid, str) and sid else None
                return out
    return out


# --- completed-not-closed guard () -----------------------------
# WHY THIS EXISTS. Every gate above asks "is anyone WORKING on this?" and
# reads a liveness signal (diary, carrier, in_flight, bg jobs). None of them
# asks the prior question: "has the work already HAPPENED?" A worker Body
# finishes a goal, writes a full outcome_note, and deliberately leaves the
# record at in-progress so the reducer verifies and closes it — the Mind/Body
# hand-off. No liveness signal survives that, because the worker is correctly
# idle. So the sweep saw the claim correctly, applied its rule correctly, and
# released FINISHED work: the verdict was rendered over a population from
# which the answer had been silently excluded (guard-1242 / guard-2403 class).
#
# MEASURED 2026-08-06 (alpha): one --apply run released 32 goals, of
# which 22 were completed-not-closed — notes 3,723-13,693 chars, 13 saying
# "Held at in-progress" verbatim, 14 naming a worker Body, several
# naming MERGED PRs. Because the released rows carry fresh high-scoring
# metadata, the selector then ranks them FIRST: 10 of the top 12 candidates
# on that box came from this batch, and a partner re-claimed one and was
# about to re-run a 181MB/705k-line log analysis that had finished 6h earlier.
#
# THIS IS A KEEP PREDICATE, NEVER A CLOSE. The verdict `completed-not-closed`
# means STOP AND READ, not "this is done" — guard-2852(c) is explicit that
# LENGTH IS NOT VERDICT: of 6 phantom-pending goals measured the same day,
# five notes said DONE and one 5,701-char note opened "ACCEPTANCE NOT MET —
# do NOT close this." A reader who pattern-matches "big note => finished"
# retires real work silently, which is worse than the duplicate execution
# this guard prevents. So the record carries `note_head` — the note's first
# VERDICT-BEARING line — precisely so the next reader judges the verdict
# rather than the size.
#
# "first verdict-bearing line", NOT "first line" (, measured
# 2026-08-15 over the live population of 334 candidates on alpha). This
# comment used to say the verdict lives on the first line. For 180 of 334
# (53.9%) it does not: a worker Body opens its note with a PROVENANCE STAMP
# (`alpha worker Body @ hostname <box>, uname -r 6.8.0-136-generic, ...`) and
# puts the verdict on line 2 (`BUILT AND LIVE. 4 commits: ...`). 92 heads were
# provenance carrying no verdict word at all, so a reader following this
# field's own instruction got NOTHING — on the majority of exactly the
# population it exists to serve. That is the mechanical reason the
# completed-not-closed backlog reached 334 while the lane reporting it worked
# correctly the whole time: the tool was right, the population was right, and
# the one field a reader is told to judge by was blank.
#
# The unit test pinning this field (`test_completed_not_closed_note_keeps_and_
# quotes_first_line`) passed throughout, because its fixture opens with a bare
# verdict line and no provenance preamble — the production shape is what it
# does not replicate (guard-920).
#
# DISPLAY-ONLY: the KEEP decision is `note_len >= _NOTE_EVIDENCE_MIN_CHARS`
# and never this field, so changing the extraction cannot change any verdict,
# release, or keep. Fallback is the original first line, so it can never
# return empty and never returns LESS than the previous behaviour.
_NOTE_EVIDENCE_MIN_CHARS = 1000

# Matches a provenance/attribution preamble line — who/where/on-what-kernel a
# note was written. Deliberately narrow: it names the box-identity tokens the
# fleet actually stamps, not a general "looks boring" heuristic, because a
# false match here SKIPS a line that might have been the verdict.
_PROVENANCE_HEAD_RE = re.compile(
    r"(worker\s+Body|hostname\s+cc-|uname\s+-r|STORAGE_BACKEND=)", re.I)

# Bound the skip. A note whose first 3 non-empty lines are all provenance is
# pathological; scanning further would risk walking into body prose and
# quoting a mid-argument sentence as though it were the verdict.
_MAX_PROVENANCE_SKIP = 3


def _verdict_head(note: str) -> str:
    """First verdict-bearing line of `note` — see the block comment above.

    Skips up to `_MAX_PROVENANCE_SKIP` leading provenance lines. Falls back to
    the original first non-empty line when every candidate is provenance-shaped
    (or the note has nothing else), so this is a strict improvement on the
    previous `first non-empty line` behaviour and never returns empty for a
    non-empty note.
    """
    lines = [ln.strip() for ln in note.splitlines() if ln.strip()]
    if not lines:
        return ""
    for ln in lines[:_MAX_PROVENANCE_SKIP]:
        if not _PROVENANCE_HEAD_RE.search(ln):
            return ln
    return lines[0]

# Recurring goals are EXCLUDED, and this is load-bearing rather than tidy: on
# a standing cadence a populated outcome_note is the PREVIOUS cycle's note and
# is not evidence about THIS cycle at all. Keeping them would freeze every
# recurring goal in the fleet permanently. Measured on the live world queue:
# 2 of the 42 note-bearing in-progress goals are recurring ( at
# 168h,  at 10.67h) — both would have been wrongly frozen.
_RECURRING_MARKERS = (
    "recurring", "interval_hours",
    "original_interval_hours", "recurring_interval_hours",
)

# Resolution-side back-references ONLY. The originating goal named exactly one
# field, `resolved_goal` — which is carried by 1 of 56 resolved pipeline
# records (the single specimen it was filed from), so a predicate keyed on it
# alone would have been ~2% effective and read as working. The union of the
# four resolution-side names covers 9.
#
# `source_goal` (48 records) and `origin_goal` are deliberately NOT here. They
# name the goal that FORMED the hypothesis, not the one that RESOLVED it —
# different questions, and including them would keep goals whose hypothesis
# was merely filed under them, freezing genuinely stranded work. The
# originating specimen proves the split by itself: hypothesis
# 2026-07-27_position-fix-moves-failure-downstream carries
# source_goal= but resolved_goal=, so a source_goal
# predicate would have kept the WRONG goal and still released the one this
# whole goal was filed about. In all 9 records carrying both, they differ.
_PIPELINE_RESOLUTION_FIELDS = (
    "resolved_goal", "resolution_goal", "resolved_in_goal", "resolved_by_goal",
)

# Caches: one aggregate read per source and one pipeline read per process,
# serving BOTH sweep branches. Strictly cheaper than the per-goal aggregate
# walk `_read_goal_claim_fields` already pays on the claimed path.
_NOTE_MAP_CACHE: Dict[str, Dict[str, Dict[str, Any]]] = {}
_RESOLVED_GOALS_CACHE: Optional[set] = None
#  leg 1: one board window read per process, shared by the goal-evidence
# pass AND the repeat-release counter, so the "ONE board read per run" contract
# (test_stranded_claim_sweep_goal_evidence) keeps holding after leg 1. Keyed by
# window so a caller asking a different window is not silently served a stale one.
_BOARD_WINDOW_CACHE: Dict[float, "tuple[List[Dict[str, Any]], Optional[str]]"] = {}


def _is_recurring_goal(g: Dict[str, Any]) -> bool:
    """True if any recurring marker is set. Absent/False/0 all read as False."""
    return any(bool(g.get(k)) for k in _RECURRING_MARKERS)


def _note_evidence_map(source: str) -> Dict[str, Dict[str, Any]]:
    """{goal_id: {note_len, note_head, recurring}} for one queue source.

    Fail-open: any read/parse failure yields {}, so the sweep reverts to
    exactly its pre-g-115-5177 behavior. A missed keep costs one re-claimable
    goal; a crash here would break the whole sweep.
    """
    if source in _NOTE_MAP_CACHE:
        return _NOTE_MAP_CACHE[source]
    out: Dict[str, Dict[str, Any]] = {}
    try:
        raw = _rt.aspirations_read(source=source, active=True)
        decoded = _rt.tolerant_decode_aggregate("active", raw)
        asps = decoded.get("aspirations", []) if isinstance(decoded, dict) else decoded
        for asp in asps or []:
            for g in asp.get("goals", []) or []:
                gid = g.get("id")
                if not gid:
                    continue
                note = g.get("outcome_note")
                note = note if isinstance(note, str) else ""
                head = _verdict_head(note)
                out[gid] = {
                    "note_len": len(note),
                    "note_head": head[:220],
                    "recurring": _is_recurring_goal(g),
                }
    except Exception:
        return {}
    _NOTE_MAP_CACHE[source] = out
    return out


def _pipeline_resolved_goal_ids() -> set:
    """Goal ids named RESOLUTION-side by any resolved pipeline record.

    Fail-open to an empty set for the same reason as `_note_evidence_map`.
    """
    global _RESOLVED_GOALS_CACHE
    if _RESOLVED_GOALS_CACHE is not None:
        return _RESOLVED_GOALS_CACHE
    ids: set = set()
    try:
        raw = _rt.rt_call("GET", "/v1/pipeline/read", query={"stage": "resolved"})
        data = json.loads(raw or "[]")
        recs = data.get("records", data) if isinstance(data, dict) else data
        if isinstance(recs, dict):
            recs = list(recs.values())
        for r in recs or []:
            if not isinstance(r, dict):
                continue
            for f in _PIPELINE_RESOLUTION_FIELDS:
                v = r.get(f)
                if isinstance(v, str) and v:
                    ids.add(v)
    except Exception:
        _RESOLVED_GOALS_CACHE = set()
        return _RESOLVED_GOALS_CACHE
    _RESOLVED_GOALS_CACHE = ids
    return ids


def _completion_evidence(
    goal_id: str, source: str, min_chars: int,
) -> Optional[Dict[str, Any]]:
    """Evidence that this goal's WORK already happened, or None.

    Two predicates, checked in the order of their measured yield:
      1. a substantial outcome_note on the row already in hand (21 of 22)
      2. a resolution-side pipeline back-reference (the note-less case, 1 of 22)
    Predicate 2 is kept despite its small share precisely because it catches
    the goal whose note was never written, which predicate 1 cannot see.
    """
    info = _note_evidence_map(source).get(goal_id) or {}
    if info.get("recurring"):
        return None  # standing cadence — a stale note is the PREVIOUS cycle
    note_len = int(info.get("note_len") or 0)
    if note_len >= min_chars:
        return {
            "predicate": "outcome_note",
            "note_len": note_len,
            "note_head": info.get("note_head", ""),
        }
    if goal_id in _pipeline_resolved_goal_ids():
        return {"predicate": "pipeline_resolution_ref", "note_len": note_len}
    return None


def _apply_completion_guard(
    record: Dict[str, Any], summary: Dict[str, Any],
    goal_id: str, source: str, min_chars: int,
) -> bool:
    """Stamp the completed-not-closed verdict on `record` if evidence exists.

    Returns True when the caller must KEEP (and `continue`). One helper for
    both sweep branches so the verdict text cannot drift between two copies —
    the release is equally destructive on either path.
    """
    summary["completion_checks"] = summary.get("completion_checks", 0) + 1
    comp = _completion_evidence(goal_id, source, min_chars)
    if not comp:
        return False
    record["verdict"] = "completed-not-closed"
    record["completion_evidence"] = comp
    if comp["predicate"] == "outcome_note":
        record["reason"] = (
            f"COMPLETED-NOT-CLOSED — STOP AND READ, do not re-execute and do "
            f"not blind-close. This goal carries a {comp['note_len']}-char "
            f"outcome_note, so work under it already happened; a worker Body "
            f"holds a finished goal at in-progress ON PURPOSE so the reducer "
            f"verifies and closes it, and releasing it converts 'held for the "
            f"reducer' into 'available to anyone' — whereupon the scorer ranks "
            f"it FIRST because its metadata is fresh. LENGTH IS NOT VERDICT "
            f"(guard-2852c): read the note's own verdict line, quoted here, "
            f"before deciding — some long notes say ACCEPTANCE NOT MET. "
            f"Verdict line: {comp['note_head']!r} (g-115-5177). This is the "
            f"first line that is not a provenance stamp, NOT necessarily line "
            f"1 — 53.9% of live notes open with a box/kernel attribution and "
            f"carry the verdict below it (g-115-6337)."
        )
    else:
        record["reason"] = (
            f"COMPLETED-NOT-CLOSED — STOP AND READ. A resolved pipeline record "
            f"names this goal on the RESOLUTION side, so the hypothesis it "
            f"existed to settle is already resolved even though its "
            f"outcome_note was never written ({comp['note_len']} chars). Close "
            f"the record rather than re-running the work "
            f"(g-115-5177 / guard-2852)."
        )
    summary["kept"] += 1
    summary["kept_completed_not_closed"] += 1
    summary["stranded"].append(record)
    return True


def _local_sid() -> Optional[str]:
    """This process's Claude Code session id, or None.

    bash-agent-inject.py exports MIND_SID into every Bash call, and this
    script runs as a python child of one — verified present in-process.
    None (unset) disengages the foreign-session guard entirely, which is the
    fail-open direction: an unknown local identity must not start KEEPING
    claims it cannot compare, or the sweep would stop recovering anything.

    So the guard is BEST-EFFORT, not guaranteed: bash-agent-inject.py is what
    exports MIND_SID, and that hook FAILS OPEN ON TIMEOUT (CLAUDE.md, Python
    Invocation). On a timed-out injection this returns None and the sweep
    reverts to exactly its pre-g-115-4004 behavior — box-local diary evidence
    only. That is the right way to fail (a missed keep costs one re-claimable
    goal; a wrong keep would freeze work), but do NOT read a green run as proof
    the guard was engaged. `local_sid` is echoed in the summary for precisely
    this reason: a null there means the guard did not run, not that it passed.
    """
    v = os.environ.get("MIND_SID", "").strip()
    return v or None


_ATF_MODULE = None


def _assistant_turn_freshness_module():
    """assistant-turn-freshness.py, loaded by path (its filename is hyphenated)."""
    global _ATF_MODULE
    if _ATF_MODULE is None:
        import importlib.util
        path = SCRIPT_DIR / "assistant-turn-freshness.py"
        spec = importlib.util.spec_from_file_location("assistant_turn_freshness", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _ATF_MODULE = mod
    return _ATF_MODULE


def _holder_transcript_verdict(sid: str, fresh_minutes: float, now: dt.datetime,
                               transcripts_dir: Optional[Path] = None,
                               zakcode_home: Optional[str] = None) -> Dict[str, Any]:
    """Is the session that holds a claim demonstrably ALIVE on THIS box?

    Reads the holder's own transcript — the Claude Code `<sid>.jsonl` under the
    project's transcripts dir, else the zakcode `sessions/<sid>.json` document —
    through the same readers recovery-gate's Path D veto uses
    (assistant-turn-freshness.py), and returns one of:

      alive      newest credible assistant turn <= fresh_minutes old
      stale      a transcript exists, newest turn older than that (dead or parked)
      absent     no transcript for this sid here (the holder lives on another box —
                 the body carrier is the cross-box signal; this one is box-local)
      unreadable a transcript exists but could not be read (fail toward the
                 caller's existing ladder, never toward a verdict)

    Why it exists: the body carrier is written at a worker's cycle top only, so a
    worker mid-unit for hours has none and the execution diary carries nothing
    between claim and close by construction (g-115-6677) — yet every model step
    the holder takes lands in its transcript. Measured 2026-08-30 (coach):
    4 of 6 live holders had no carrier while the dead one's transcript had been
    silent for 18 h. Box-local by design: a fresh reading is proof of life, an
    `absent` reading is not proof of death.
    """
    out: Dict[str, Any] = {"verdict": "absent", "sid": (sid or "")[:8],
                           "fresh_minutes": fresh_minutes}
    if not sid:
        return out
    try:
        atf = _assistant_turn_freshness_module()
        tdir = Path(transcripts_dir) if transcripts_dir else atf.default_transcripts_dir(PROJECT_ROOT)
        path = tdir / f"{sid}.jsonl"
        reader = atf.newest_assistant_timestamp
        source = "claude-code"
        if not path.is_file():
            zdoc = atf.zakcode_session_doc(sid, PROJECT_ROOT, zakcode_home)
            if zdoc is None:
                return out
            path, reader, source = Path(zdoc), atf.newest_assistant_timestamp_zakcode, "zakcode"
        out["source"] = source
        out["path"] = str(path)
        newest = reader(path, now)
    except Exception as exc:  # a liveness probe must never traceback the sweep
        out["verdict"] = "unreadable"
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    if newest is None:
        out["verdict"] = "stale"
        out["age_minutes"] = None
        return out
    age_min = round((now - newest).total_seconds() / 60.0, 2)
    out["newest_assistant_at"] = newest.isoformat()
    out["age_minutes"] = age_min
    out["verdict"] = "alive" if age_min <= fresh_minutes else "stale"
    return out


#: The host's own end-of-run records, in the workspace root of a sidecar home
#: (). `.run-stop-reason` is three lines: the session id of the run
#: that ended, a closed reason word (mind_stopped, duration_cap, ...) and an
#: environment id. The next Start moves it to `.run-stop-reason.prev-<stamp>`
#: and writes its own, so the pair of names covers the run before the live one.
#: `.current-session` is one line: the id of the newest Start.
RUN_STOP_FILE = ".run-stop-reason"
RUN_CURRENT_FILE = ".current-session"


def _first_line(path: Path) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.readline().strip()


def _holder_run_end_verdict(sid: str, claimed_at: dt.datetime,
                            root: Optional[Path] = None) -> Dict[str, Any]:
    """Did the host RECORD that the run of session `sid` ended, after it claimed?

    A killed Start keeps its goal claims, and the next Start's own diary rows
    (the diary is per agent and carries no session id) read as activity on them,
    so the sweep answered possible-displacement and released nothing. This reads
    the one record the host writes for the run itself, not for the goal:

      ended     a stop record names `sid` on its first line and was written
                at or after `claimed_at` (an older record of the same id says
                nothing about this claim)
      alive     `.current-session` names `sid` and no stop record names it
      no-record neither file names `sid` (another box, an older home, a
                displaced holder that is still running): NOT a verdict
      unreadable a file exists but could not be read: NOT a verdict

    Only `ended` releases; every other answer leaves the claim to the ladder
    that ran before this existed, so a missing or odd record can only fall back.
    """
    out: Dict[str, Any] = {"verdict": "no-record", "sid": (sid or "")[:8]}
    if not sid:
        return out
    base = Path(root) if root else PROJECT_ROOT
    try:
        stops = [base / RUN_STOP_FILE] + sorted(base.glob(RUN_STOP_FILE + ".prev-*"))
        for p in stops:
            if not p.is_file() or _first_line(p) != sid:
                continue
            wrote = dt.datetime.fromtimestamp(p.stat().st_mtime)
            if wrote < claimed_at:
                continue
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            reason = lines[1].strip() if len(lines) > 1 else ""
            out.update(verdict="ended", record=p.name, written_at=wrote.isoformat(timespec="seconds"),
                       reason=reason if re.fullmatch(r"[a-z_]{1,40}", reason) else "")
            return out
        cur = base / RUN_CURRENT_FILE
        if cur.is_file() and _first_line(cur) == sid:
            out["verdict"] = "alive"
    except Exception as exc:  # a proof probe must never traceback the sweep
        out["verdict"] = "unreadable"
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def _is_claim_breadcrumb(entry: Dict[str, Any]) -> bool:
    """True iff `entry` is the claim-time breadcrumb aspirations-claim.sh writes.

    Recognised by content, not entry_type: the breadcrumb is a plain
    `observation`, the same type real Phase-4 observations use.
    """
    return CLAIM_BREADCRUMB_MARKER in str(entry.get("content", ""))


def _scan_diary_text(text: str, goal_id: str, since_iso: str) -> bool:
    """True iff `text` (diary JSONL) has an EXECUTION entry for goal_id with ts >= since_iso."""
    return _latest_execution_ts(text, goal_id, since_iso) is not None


def _latest_execution_ts(text: str, goal_id: str, since_iso: str) -> Optional[str]:
    """The newest EXECUTION entry's timestamp for goal_id at or after
    since_iso in `text` (diary JSONL), or None.

    Shared by the box-local, store-of-record and holder-carrier readers below so
    they can never drift apart on parsing: they answer the SAME question over
    DIFFERENT bytes.

    The claim-time breadcrumb (see CLAIM_BREADCRUMB_MARKER) is skipped: it is
    written by the claim itself, so counting it would make this predicate true
    for every claim from the moment it exists and the sweep could never release
    anything.
    """
    since_dt = _naive(_parse_iso(since_iso))
    if since_dt is None:
        return None
    newest: Optional[dt.datetime] = None
    newest_raw: Optional[str] = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("goal_id") != goal_id:
            continue
        if _is_claim_breadcrumb(entry):
            continue
        ts = _naive(_parse_iso(entry.get("timestamp", "")))
        if ts is None:
            continue
        if ts >= since_dt and (newest is None or ts > newest):
            newest, newest_raw = ts, entry.get("timestamp")
    return newest_raw


def _diary_has_entry_after(agent: str, goal_id: str, since_iso: str) -> bool:
    """True iff the BOX-LOCAL execution-diary.jsonl has an entry for goal_id.

    Deliberately still a local read, and that is not an oversight (g-306-193).
    The two directions are not symmetric: a local HIT is conclusive — the entry
    exists, so work happened — while a local MISS is worth nothing on an
    own-cloud box, because the diary is `sync_tier: continuity` and this tree is
    a read-through cache. So this stays the cheap fast-KEEP path, and only the
    destructive branch pays for `_diary_has_entry_after_authoritative` below.
    """
    diary_path = agent_dir(agent) / "session" / "execution-diary.jsonl"
    try:
        # errors="replace": a head torn mid-codepoint must not abort the sweep
        # for every claim of this agent. _scan_diary_text skips a line that
        # fails json.loads, so a hit on a valid entry still counts ().
        text = diary_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return _scan_diary_text(text, goal_id, since_iso)


def _diary_has_entry_after_authoritative(
    agent: str, goal_id: str, since_iso: str
) -> tuple[bool, str]:
    """Store-of-record twin of `_diary_has_entry_after`. Returns (hit, provenance).

    WHY THIS EXISTS (g-306-193, guard-980). `_diary_has_entry_after` reads the
    LOCAL file, and its False is the sweep's licence to release a claim.
    `execution-diary.jsonl` is `sync_tier: continuity` and
    `OwnCloudBackend._machine_local()` returns False for it — measured again on
    2026-08-05 — so S3 is authoritative and a peer Body's entries are
    simply ABSENT here until this box pulls. Cache-cold therefore reads as "no
    work is happening" and the sweep releases a LIVE worker's claim. That is the
    destructive direction, which is why the check is paid here and not skipped.

    ONLY A POSITIVE HIT IS LOAD-BEARING. `absent` (the store of record
    positively reports no diary), `local-mirror` and `error` all return False,
    so the caller falls through to exactly the behaviour that shipped before
    this function existed. Same idiom as `_body_carrier_verdict`: the probe can
    only ever make the sweep MORE conservative, never introduce a new way to
    freeze work. Provenance is returned so the RECORD can say which of those
    four cases produced the False — an unreadable store and an empty one are
    otherwise the same answer (rb-6650).
    """
    try:
        from _fleet_diary import read_agent_diary

        # `.parent` of PROJECT_ROOT/agents/<agent> is the agents-parent dir,
        # which is what read_agent_diary's `base` wants. This is the sanctioned
        # single-.parent use (CLAUDE.md Agent-dir Resolution), NOT the
        #  class where a .parent result is mistaken for PROJECT_ROOT.
        # Routing through agent_dir() also keeps the test seam: the suite
        # patches agent_dir, so this honours the tmp root without a second knob.
        base = agent_dir(agent).parent
        text, provenance = read_agent_diary(agent, base=base)
    except Exception:  # noqa: BLE001 — never let the probe abort the sweep
        return False, "error"
    if provenance != "authoritative" or not text:
        return False, provenance
    return _scan_diary_text(text, goal_id, since_iso), provenance


# Trust order for a MISS, worst first. A fleet probe reads N diaries and a miss
# is only as trustworthy as its WEAKEST read: `authoritative` and `absent` are
# real answers from the store of record, while `local-mirror` and `error` mean
# the store was never reached — and an unreadable store cannot authorise a
# destructive act (guard-980, rb-6650). So the provenance recorded for a fleet
# miss is the MINIMUM observed, never the best.
_PROVENANCE_RANK = {"error": 0, "local-mirror": 1, "absent": 2, "authoritative": 3}


def _authoritative_diary_probe(
    agent: str, goal_id: str, since_iso: str, fleet: bool
) -> tuple[bool, str, Dict[str, Any]]:
    """Store-of-record diary probe — self-scoped or FLEET-scoped ( F-002).

    WHY THE FLEET SCOPE EXISTS, AND WHY ONLY ON ONE BRANCH. The claimed path
    queries `claimed_by == agent`, so its population is by construction this
    agent's own claims and a self-scoped probe is exactly right (the
    two-Bodies-of-one-Mind case shares one diary path). The no-claim WORLD path
    is different: `_query_inprogress_no_claim` never filters by agent — the
    parameter is unused in its body — so it enumerates in-progress world goals
    the WHOLE fleet may be executing, which is precisely why the sibling
    in_flight guard directly above it is fleet-wide. A self-scoped diary probe
    on that population answers a question about the wrong agent.

    MEASURED, not assumed (4/4, 2026-08-06, alpha on a fleet box). For four goals with
    a structured diary entry under a peer and none under alpha — g-335-847
    (bravo), g-335-898 (echo), g-350-120 (foxtrot), g-001-10 (zeta) — the
    self-scoped probe returned `hit=False, provenance=authoritative`: a
    CONFIDENT miss, the shape that licenses the destructive flip, on goals a
    partner was working that same day. The fleet probe hit the named owner every
    time. Negative control `g-999-99999` missed on every agent, so the probe
    discriminates rather than always-hitting.

    NOT `read_fleet_diaries()`, though that is the obvious helper and was the
    remedy this goal's own description prescribed. Its docstring is explicit
    that it discards provenance because "this iterator's callers analyse content
    and have no destructive branch", and names `read_agent_diary` as the entry
    point for callers that do. This IS the destructive branch, and provenance is
    the field that distinguishes "the store says no work is happening" from "I
    could not reach the store" — so it iterates `fleet_agent_names` and reuses
    the provenance-preserving single-agent probe above.

    Self is probed FIRST: it is the modal hit and short-circuits the rest.
    """
    if not fleet:
        hit, prov = _diary_has_entry_after_authoritative(agent, goal_id, since_iso)
        return hit, prov, {"scope": "self", "probed": [agent], "hit_agent":
                           agent if hit else None}
    try:
        from _fleet_diary import fleet_agent_names

        # Same sanctioned single-`.parent` + agent_dir() test seam as
        # `_diary_has_entry_after_authoritative` above — see its comment.
        names = list(fleet_agent_names(agent_dir(agent).parent))
    except Exception:  # noqa: BLE001 — never let the probe abort the sweep
        names = []
    names = [agent] + [n for n in names if n != agent]
    probed: List[str] = []
    worst: Optional[str] = None
    for name in names:
        hit, prov = _diary_has_entry_after_authoritative(name, goal_id, since_iso)
        probed.append(name)
        if hit:
            return True, prov, {"scope": "fleet", "probed": probed,
                                "hit_agent": name}
        if worst is None or _PROVENANCE_RANK.get(prov, 0) < _PROVENANCE_RANK.get(
                worst, 3):
            worst = prov
    return False, worst or "error", {"scope": "fleet", "probed": probed,
                                     "hit_agent": None}


def _holder_carrier_diary_probe(
    agent: str, sid: str, goal_id: str, since_iso: str
) -> Dict[str, Any]:
    """The claim holder's OWN diary rows, read from its Body carrier ().

    A worker Body on a box without the runner claim cannot get its rows into the
    store's agent-wide diary (the fence refuses that box's push), so every worker
    Body also mirrors its rows to `world/body-diaries/<agent>/<sid>.jsonl`
    (g-306-555, body_diary_carrier). The agent-wide probe above can therefore
    miss the Body whose progress it is asked about. This reads only the carrier
    of the sid named on the claim, so no other Body's rows can vouch.

    `since_iso` is the BOUND, and it is load-bearing: carriers are never
    trimmed, so "any row since the claim" would keep a dead Body's claim for
    good. The caller passes the later of claimed_at and now minus the
    foreign-session grace, so one milestone diary line buys one more grace window.
    A hit keeps under any provenance: the row is there, so it was written.
    """
    try:
        import body_diary_carrier as _bdc

        rows, provenance = _bdc.read_body_lines(agent, sid)
    except Exception:  # noqa: BLE001 — never let the probe abort the sweep
        rows, provenance = [], "error"
    row_ts = _latest_execution_ts("\n".join(rows), goal_id, since_iso)
    return {"hit": row_ts is not None, "row_ts": row_ts, "provenance": provenance,
            "since": since_iso, "sid": sid[:8]}


#: A diary row younger than this may simply not have synced yet ().
DIARY_DIVERGENCE_LAG_MINUTES = 20
#: Older rows are left out: iteration-close trims the local copy at 8 hours, and
#: a row trimmed here would otherwise read as one only the store holds.
DIARY_DIVERGENCE_HORIZON_HOURS = 6


def _diary_rows_between(text: str, start: dt.datetime, end: dt.datetime) -> Dict[str, str]:
    """The diary lines of `text` dated within [start, end], as line -> timestamp."""
    out: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        ts = _naive(_parse_iso(entry.get("timestamp", "")))
        if ts is not None and start <= ts <= end:
            out[line] = str(entry.get("timestamp"))
    return out


def _diary_divergence(agent: str, now: dt.datetime) -> Dict[str, Any]:
    """Is this box's copy of the agent-wide diary split from the store's copy?

    `both-diverged` means each copy holds rows the other lacks. On a box without
    the runner claim such a split does not heal by itself (that box's push of
    this file is refused) and records no conflict streak (only the push sweep
    feeds that map). Only rows dated between the horizon and the lag are
    compared, and only against an AUTHORITATIVE read of the store; anything else
    reads `unmeasured`.
    """
    try:
        local = (agent_dir(agent) / "session" / "execution-diary.jsonl").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return {"verdict": "unmeasured", "why": "no local diary"}
    try:
        from _fleet_diary import read_agent_diary

        store, provenance = read_agent_diary(agent, base=agent_dir(agent).parent)
    except Exception:  # noqa: BLE001 — never let the probe abort the sweep
        return {"verdict": "unmeasured", "provenance": "error"}
    if provenance != "authoritative" or store is None:
        return {"verdict": "unmeasured", "provenance": provenance}
    start = now - dt.timedelta(hours=DIARY_DIVERGENCE_HORIZON_HOURS)
    end = now - dt.timedelta(minutes=DIARY_DIVERGENCE_LAG_MINUTES)
    mine = _diary_rows_between(local, start, end)
    theirs = _diary_rows_between(store, start, end)
    local_only = [mine[k] for k in mine.keys() - theirs.keys()]
    store_only = [theirs[k] for k in theirs.keys() - mine.keys()]
    return {
        "verdict": "both-diverged" if local_only and store_only else "not-split",
        "provenance": provenance,
        "local_only": len(local_only),
        "store_only": len(store_only),
        "newest_local_only": max(local_only, default=None),
        "newest_store_only": max(store_only, default=None),
    }


def _record_auth_check(
    summary: Dict[str, Any], record: Dict[str, Any],
    hit: bool, prov: str, detail: Dict[str, Any],
) -> None:
    """Stamp one authoritative-diary check onto the record AND the summary.

    The arrival counter is the whole point (g-306-220 F-001). Eagerly
    initialising `kept_authoritative_diary` to 0 removed one ambiguity (is this
    an old build that lacks the counter?) and left the one that matters: a 0
    still cannot separate "the gate ran N times and stopped nothing" from "the
    gate was never reached" — two readings that imply OPPOSITE actions (trust
    the guard vs. go find out why it is dead), which is the guard-1419 shape the
    eager init was meant to remove. `authoritative_checks` is the count of times
    the gate was REACHED, so the pair reads unambiguously, and the provenance
    histogram sums to it by construction (one entry per check).
    """
    record["authoritative_diary"] = {"hit": hit, "provenance": prov, **detail}
    summary["authoritative_checks"] += 1
    hist = summary["authoritative_provenance"]
    hist[prov] = hist.get(prov, 0) + 1


# CALIBRATED AGAINST THE CARRIER'S WRITE CADENCE, NOT AGAINST THE GRACE IT
# OVERRIDES (). A freshness window must exceed the longest plausible
# gap between two writes of the signal it reads, or it manufactures false-stale
# verdicts on live holders. The carrier is written by heartbeat-tick.sh, whose
# only worker call site is worker-loop Phase -0.4 — the TOP OF EACH CYCLE, not a
# wall-clock timer — so its write cadence IS the worker unit cadence, measured at
# 15-92 min (core/config/rationale/worker-loop-phase-notes.md). At the former value of 15
# the veto covered only the first 15 minutes of a cycle: a worker on a 92-minute
# unit was demonstrably-alive 16% of the time and fell through to release for the
# rest — the mid-execution claim pop () this veto exists to prevent.
# 100 clears the measured 92 max with margin and stays 20 min below the
# 120-minute foreign-sid grace, so the grace stays reachable. Both bounds are
# pinned by test_carrier_window_brackets_the_worker_cycle_cadence.
#
# A Body whose provider refuses it writes nothing for the whole wait, and the waits
# measured (171-211 min) run past any window this number can be while the grace stays
# reachable. So the window is not what covers them: stop-failure-hook.sh records the
# reset the provider named on the carrier, and gates.body_hold.evaluate_carrier measures
# this window from that reset ().
DEFAULT_CARRIER_FRESH_MINUTES = 100

try:
    # SSOT for the reap threshold lives with the decision logic, not here — a
    # second literal would be a dual source of truth and would drift silently
    # (communication-clarity rule 5). Guarded so a missing sibling module can
    # never stop this sweep from doing its pre-existing job.
    from body_row_reaper import (  # type: ignore  # noqa: E402
        DEFAULT_REAP_STALE_MINUTES as _REAP_STALE_MINUTES_DEFAULT,
    )
except Exception:  # noqa: BLE001 — the reaper leg self-disables below
    _REAP_STALE_MINUTES_DEFAULT = 180.0


def _body_carrier_verdict(
    agent: str, sid: str, fresh_minutes: int
) -> tuple[str, Dict[str, Any]]:
    """Is the Body holding `sid` demonstrably alive on ANOTHER box?

    Returns (verdict, evidence). SIX verdicts, not two, and the extra ones are
    the point:

        fresh-correct  carrier present, ts within window (or, for a Body that
                       recorded a provider usage-limit reset, that reset within
                       it: g-115-12841), its embedded sid MATCHES, and its
                       body_state is not closed -> the holder is alive
                       elsewhere. The ONLY verdict that keeps a claim.
        fresh-wrong    carrier fresh but written by a DIFFERENT sid. guard-358:
                       "mtime alone cannot distinguish designated writer is
                       alive from wrong writer is touching". A carrier cannot
                       vouch for a body that did not write it.
        closed         carrier fresh and its own, but its body_state is in the
                       closed set: the Body ended (g-375-50).
        stale          carrier present, ts older than the window.
        absent         no carrier (never written, or not yet synced).
        unreadable     present but undecodable / no usable ts.

    Only `fresh-correct` is load-bearing; every other verdict falls through to
    the pre-existing flat grace, so this probe can only ever make the sweep MORE
    conservative than it already was. That is why `absent` and `unreadable` are
    reported SEPARATELY rather than folded into `stale` — they take the same
    action today, but collapsing them now would erase the signal that tells a
    future reader whether the carrier pipeline is working at all (guard-2418:
    the absent path and the legitimately-false path must not share one
    observable).

    READ IS STORE-ROUTED, and the absolute path is load-bearing rather than
    stylistic: OwnCloudBackend.read_authoritative_bytes derives its S3 key via
    _s3_key, which raises ValueError for a path outside a configured root — and
    the method CATCHES that and silently returns local-mirror bytes. A relative
    path is indistinguishable from a genuinely out-of-root one, so the caller
    gets cache bytes from the one method that promises never to read the cache.
    _fleet_diary.py's module docstring records this measured (a probe reported
    local==authoritative for 5 agents while 4 were diverged). Hence .resolve()
    and the assert, mirroring that helper exactly.
    """
    ev: Dict[str, Any] = {"sid": sid[:8], "fresh_minutes": fresh_minutes}
    path = (agent_dir(agent) / "session" / f"body-heartbeat-{sid}.json").resolve()

    raw: Optional[str] = None
    try:
        from storage_backend import get_backend  # noqa: PLC0415 — optional dep

        backend = get_backend()
        assert path.is_absolute(), f"non-absolute carrier path: {path}"
        raw = backend.read_authoritative_bytes(path).decode("utf-8", errors="replace")
        ev["read_via"] = "authoritative"
    except FileNotFoundError:
        return "absent", ev
    except SystemExit:
        # DELIBERATELY explicit, and not defensive boilerplate. zeta measured
        # (msg-20260804-150658-zeta-5293) that two sibling readers in THIS file
        # promise fail-open via `except Exception` while the aggregate decoder
        # they call signals a malformed body with sys.exit(1) — SystemExit is a
        # BaseException, so it escapes, and the sweep hard-exits every iteration
        # while its docstring says that cannot happen. Any read reached from a
        # CLI-shaped helper can do this; catching it here costs one clause and
        # keeps the fail-open promise this function actually makes.
        ev["read_via"] = "systemexit"
        raw = None
    except Exception:  # noqa: BLE001 — backend absent/erroring: try the mirror
        ev["read_via"] = "fallback-local"
        raw = None

    if raw is None:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return "absent", ev
        except OSError:
            return "unreadable", ev

    try:
        doc = json.loads(raw)
        if not isinstance(doc, dict):
            raise ValueError("carrier is not an object")
    except (json.JSONDecodeError, ValueError):
        return "unreadable", ev

    # ONE CARRIER VERDICT (): the judgement is gates.body_hold.evaluate_carrier,
    # the conjuncts the goal selector and the claim endpoint apply to the same file.
    # This door never read `body_state`, so a CLOSED Body's fresh carrier kept its claims
    # here while the other doors released them. That case is now its own verdict,
    # `closed`, which like every verdict but `fresh-correct` keeps nothing (and past
    # the grace `fresh-correct` keeps only with evidence it is on the goal: change 1).
    judged = _body_carrier_eval(doc, sid=sid, now=dt.datetime.now(),
                                fresh_minutes=fresh_minutes)
    if judged["age_minutes"] is None:
        return "unreadable", ev
    ev["carrier_age_minutes"] = round(judged["age_minutes"], 1)
    ev["carrier_host"] = doc.get("host")
    # : what the carrier says about a provider usage limit, whatever the verdict.
    # A record the verdict refused (the reset long past, or older than the last tick) is the
    # evidence that explains a release; `held_by_block` marks the verdict resting on one.
    if doc.get(_BLOCKED_UNTIL):
        ev["carrier_blocked_until"] = str(doc[_BLOCKED_UNTIL])[:19]
        ev["carrier_blocked_kind"] = str(doc.get(_BLOCKED_KIND) or "")[:32]
    if judged["live"]:
        if judged["blocked_until"]:
            ev["held_by_block"] = True
        return "fresh-correct", ev
    fresh = "carrier_fresh" not in judged["failed"]
    if "carrier_is_its_own" in judged["failed"]:
        ev["carrier_sid"] = str(doc.get("sid") or "")[:8]
        return ("fresh-wrong" if fresh else "stale"), ev
    if fresh:
        ev["carrier_body_state"] = str(doc.get("body_state") or "")
        return "closed", ev
    return "stale", ev


# --- goal evidence for a LIVE holder (claim take-back change 1, 2026-11-17) --------
# A live holder keeps a claim past the grace only with evidence it is on THIS goal.
# Liveness (the carrier, the transcript) is read per SESSION, so on its own it kept
# every claim a live session held, worked or not. Why, and the measurements behind
# the window: core/config/rationale/claim-hold-evidence.md.
#: How far back a coordination post that names the goal (by tag, or next to a
#: pull-request reference) counts as evidence (hours).
DEFAULT_PROGRESS_WINDOW_HOURS = 24.0
#: Post types that never count: a claim or release says who holds the goal, not
#: that anyone is working it.
_NON_PROGRESS_POST_TYPES = frozenset({"claim", "release"})
#: The `<word>` of a `<word>:<goal id>` tag, e.g. target:<goal id>.
_TAG_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
#: A pull-request reference in post text: "PR 413", "PR (#983)", "PRs 12",
#: "pull request 9", or a bare "#983" (two digits or more).
_PR_REF_RE = re.compile(
    r"(?:\bPRs?\s*\(?\s*#?\d+|\bpull requests?\s*#?\d+|(?<![\w#])#\d{2,})", re.I)
#: A clause break between a goal id and a PR reference: a full stop before
#: whitespace or the end, a semicolon, or a newline. A dot inside a file name is not.
_CLAUSE_BREAK_RE = re.compile(r"\.(?=\s|$)|[;\n]")
#: The most characters that may sit between the goal id and the PR reference.
_PR_NEAR_CHARS = 25
#: The reducer in_flight row carries no sid (guard-6256). It is stamped by the claim
#: and again by the loop's Phase 4 stamp just after it, so a stamp inside this window
#: of the goal's claimed_at (minutes, row minus claim) was written by the claim that
#: named claimed_by_sid; one outside it belongs to another claim event.
_REDUCER_STAMP_WINDOW_MINUTES = (-2.0, 15.0)


def _naive(ts: Optional[dt.datetime]) -> Optional[dt.datetime]:
    """A timestamp as naive UTC (the fleet's stamps are naive UTC; a few carry Z)."""
    if ts is not None and ts.tzinfo is not None:
        ts = ts.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return ts


def _tag_names_goal(tag: Any, goal_id: str) -> Optional[str]:
    """How a board tag names `goal_id`: "exact", "<word>:", or None.

    Exact match, or `<word>:<goal id>` split at the FIRST colon. A tag that only
    contains the id (requires_action_by:<goal id>-holder) does not name it.
    """
    t = str(tag or "").strip()
    if not t or not goal_id:
        return None
    if t == goal_id:
        return "exact"
    head, sep, tail = t.partition(":")
    if sep and tail == goal_id and _TAG_WORD_RE.fullmatch(head):
        return f"{head}:"
    return None


def _post_tags(post: Dict[str, Any]) -> List[str]:
    tags = post.get("tags")
    if isinstance(tags, str):
        return tags.split(",")
    if isinstance(tags, list):
        return [str(t) for t in tags]
    return []


def _pr_ref_next_to_goal(text: Any, goal_id: str) -> Optional[str]:
    """The pull-request reference `text` names `goal_id` beside, or None.

    Beside means at most _PR_NEAR_CHARS characters apart, either order, with no
    clause break between them ("PR 413 (<id>)", "#983 (<id>)", "<id>, PR 946").
    A post names a goal next to a PR because that PR is the goal's work in the
    merge line; any other text mention is the false-fire class (rb-101598).
    """
    s = str(text or "")
    if not s or not goal_id or goal_id not in s:
        return None
    refs = list(_PR_REF_RE.finditer(s))
    if not refs:
        return None
    for g in re.finditer(r"(?<![\w-])" + re.escape(goal_id) + r"(?![\w-])", s):
        for r in refs:
            if r.end() <= g.start():
                gap = s[r.end():g.start()]
            elif g.end() <= r.start():
                gap = s[g.end():r.start()]
            else:
                continue
            if len(gap) <= _PR_NEAR_CHARS and not _CLAUSE_BREAK_RE.search(gap):
                return " ".join(r.group(0).replace("(", " ").split())
    return None


def _read_holder_shard(agent: str) -> "tuple[Optional[Dict[str, Any]], str]":
    """(row, provenance): this agent's team-state shard from the store of record.

    The read goal-selector.py _sibling_body_holds makes, with the provenance kept:
    only "authoritative" can say a row does NOT name a goal. Never raises.
    """
    try:
        from _paths import WORLD_DIR  # noqa: PLC0415 — lazy, cycle-proof
        from _team_state import (  # noqa: PLC0415
            read_shard_authoritative_with_provenance,
        )
        row, prov = read_shard_authoritative_with_provenance(str(WORLD_DIR), agent)
        return (row if isinstance(row, dict) else None), str(prov)
    except Exception as exc:  # noqa: BLE001 — a failed read keeps, never raises
        return None, f"error: {type(exc).__name__}: {exc}"[:200]


def _read_board_window(hours: float) -> "tuple[List[Dict[str, Any]], Optional[str]]":
    """(posts, why_unverified): the coordination posts of the last `hours`.

    Through the daemon's read route, never a bash subprocess (rb-225). `why` is
    None only when the read returned records and every line decoded: an empty
    window, a plain-text reply (no channel) or an undecodable line cannot show
    that NO post tags a goal, so it can keep a claim but never release one.
    """
    minutes = max(1, int(math.ceil(float(hours) * 60.0)))
    #  leg 1: one board window read per process, shared by the
    # goal-evidence pass AND the repeat-release counter, so the "ONE board read
    # per run" contract keeps holding. The evidence pass already reads this same
    # window; without the cache leg 1 would add a second read per released goal.
    cached = _BOARD_WINDOW_CACHE.get(minutes)
    if cached is not None:
        return cached
    try:
        raw = _rt.rt_call("GET", "/v1/board/read", query={
            "channel": "coordination", "since": f"{minutes}m", "json": "1"})
    except Exception as exc:  # noqa: BLE001 — RtError or transport: unreadable
        result = ([], f"board read failed: {type(exc).__name__}: {exc}"[:200])
        _BOARD_WINDOW_CACHE[minutes] = result
        return result
    posts: List[Dict[str, Any]] = []
    bad = 0
    # LF only (guard-7881): the reply is ensure_ascii=False, and splitlines() would
    # cut a post at a raw U+2028/U+2029/U+0085 in its text, leaving the window unread.
    for line in str(raw or "").split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            doc = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(doc, dict):
            posts.append(doc)
        else:
            bad += 1
    if bad:
        result = (posts, (f"{bad} line(s) of the board reply were not post records, "
                          f"so the window was not fully read"))
    elif not posts:
        result = (posts, (f"the board read returned no posts for the last {hours:g}h, "
                          f"which a blind read also returns"))
    else:
        result = (posts, None)
    _BOARD_WINDOW_CACHE[minutes] = result
    return result


def _row_evidence(shard: Optional[Dict[str, Any]], provenance: str, sid: str,
                  goal_id: str, claimed_at_iso: str) -> "tuple[str, Dict[str, Any]]":
    """Does this agent's team-state row for the claim's session name the goal?

    Returns (kind, detail), kind one of: "row" (in_flight_bodies[sid] names it),
    "reducer-row" (the reducer in_flight row names it and was stamped by this
    claim, see _REDUCER_STAMP_WINDOW_MINUTES), "none" (an authoritative read
    names something else or nothing), "unreadable" (no authoritative read: a row
    that names the goal still counts, a row that does not proves nothing).
    """
    detail: Dict[str, Any] = {"shard_provenance": provenance}
    if not isinstance(shard, dict):
        detail["why"] = f"no team-state row was read (provenance {provenance})"
        return "unreadable", detail
    bodies = shard.get("in_flight_bodies")
    row = bodies.get(sid) if isinstance(bodies, dict) else None
    if isinstance(row, dict):
        detail["row_goal"] = row.get("goal_id")
    elif row is not None:
        detail["row_goal"] = f"<{type(row).__name__}>"
    if isinstance(row, dict) and row.get("goal_id") == goal_id:
        return "row", detail
    red = shard.get("in_flight")
    if isinstance(red, dict) and red.get("goal_id"):
        detail["reducer_goal"] = red.get("goal_id")
        if red.get("goal_id") == goal_id:
            stamp = _naive(_parse_iso(str(red.get("claimed_at") or "")))
            claim = _naive(_parse_iso(str(claimed_at_iso or "")))
            if stamp is not None and claim is not None:
                gap = round((stamp - claim).total_seconds() / 60.0, 1)
                detail["reducer_gap_minutes"] = gap
                lo, hi = _REDUCER_STAMP_WINDOW_MINUTES
                if lo <= gap <= hi:
                    return "reducer-row", detail
    if provenance != "authoritative":
        detail["why"] = (f"the team-state row was read from {provenance}, not the "
                         f"store of record")
        return "unreadable", detail
    return "none", detail


def _board_evidence(posts: List[Dict[str, Any]], goal_id: str, hours: float,
                    now: dt.datetime) -> List[Dict[str, Any]]:
    """The posts of the last `hours` that name `goal_id`, newest first.

    A post names it by a TAG (exact id, or `<word>:<goal id>`), or in its TEXT
    next to a pull-request reference (_pr_ref_next_to_goal; such a hit carries
    "pr_ref" and "tag": None). Claim and release posts never count. Any other
    text mention is not evidence here (rb-101598: text matching is the
    false-fire class).
    """
    hits: List[Dict[str, Any]] = []
    for p in posts:
        if not isinstance(p, dict):
            continue
        if str(p.get("type") or "").strip().lower() in _NON_PROGRESS_POST_TYPES:
            continue
        how = next((h for h in (_tag_names_goal(t, goal_id) for t in _post_tags(p)) if h),
                   None)
        pr_ref = None if how else _pr_ref_next_to_goal(p.get("text"), goal_id)
        if not how and not pr_ref:
            continue
        ts = _naive(_parse_iso(str(p.get("timestamp") or "")))
        if ts is None:
            continue
        ago = (now - ts).total_seconds() / 3600.0
        if ago > hours:
            continue
        hit = {"id": p.get("id"), "author": p.get("author"),
               "type": p.get("type"), "hours_ago": round(ago, 2), "tag": how}
        if pr_ref:
            hit["pr_ref"] = pr_ref
        hits.append(hit)
    hits.sort(key=lambda h: h["hours_ago"])
    return hits


def _evidence_sentence(ev: Dict[str, Any], goal_id: str, sid: str) -> str:
    """One sentence naming what kept a live holder's claim (it goes in the reason)."""
    kind = ev.get("kind")
    prov = ev.get("shard_provenance")
    if kind == "row":
        return (f"Evidence it is on THIS goal: its in_flight_bodies row for "
                f"sid={sid[:8]} names {goal_id} (shard read {prov}).")
    if kind == "reducer-row":
        return (f"Evidence it is on THIS goal: this agent's reducer in_flight row "
                f"names {goal_id} and was stamped {ev.get('reducer_gap_minutes')}m "
                f"after the claim, so the claiming session wrote it (shard read {prov}).")
    if kind == "board":
        posts = ev.get("posts") or []
        n = ev.get("post_count", len(posts))
        top = posts[0] if posts else {}
        tag = top.get("tag")
        how = (f"tag {goal_id if tag == 'exact' else f'{tag}{goal_id}'}" if tag else
               f"named in its text next to {top.get('pr_ref')}")
        return (f"Evidence it is on THIS goal: {n} coordination post(s) in the last "
                f"{ev.get('window_hours'):g}h tag {goal_id} or name it next to a "
                f"pull-request reference (claim and release posts excluded); newest "
                f"{top.get('id')} by {top.get('author')} ({top.get('type')}, "
                f"{top.get('hours_ago')}h ago, {how}).")
    return (f"Kept WITHOUT evidence either way: {ev.get('why')}. An unreadable store "
            f"cannot authorize a release (guard-980); the next run reads again.")


def _has_pending_background_work(agent: str) -> bool:
    """True iff ``agent`` has pending background work — mirrors stop-hook
    Gate 2.5, which checks BOTH ``pending-agents.sh has-pending`` (Claude
    sub-agents) AND ``background-jobs.sh has-pending`` (long-running OS jobs).
    g-115-1925.

    Used to SKIP releasing a claim that LOOKS stranded (no post-claim diary
    marker + age >= stale threshold) but is legitimately paused across a turn
    boundary awaiting REGISTERED background work. This is the complement to
    rb-1533's phase-4 diary-marker defense: rb-1533 keeps a claim whose Phase 4
    wrote a ``phase-4-execute --goal <id>`` diary entry (which covers the
    harness ``run_in_background`` Bash-task case, detected by
    ``_diary_has_entry_after``); THIS check covers the registered-bg-work case
    where no fresh diary marker exists but the agent is genuinely busy.

    Fail-SAFE toward RELEASING: on ANY error (wrapper missing, subprocess
    failure, timeout) returns False, so a probe failure never SUPPRESSES a
    legitimate release (that would strand the sweep itself). The diary-marker
    check remains the primary keep-signal.
    """
    core = Path(__file__).resolve().parent
    env = {**os.environ, "MIND_AGENT": agent}
    # Invoke the .py backends via sys.executable (Python on Python, never
    # through bash). The .sh wrappers just `exec python3 <the .py> "$@"`, and a
    # Python->bash subprocess fails/hangs on Windows (rb-225/rb-247, guard-580,
    # guard-581; see the module docstring). This is the LAST subprocess in the
    # module and it is the right call here: neither pending-agents nor
    # background-jobs registers a daemon route, so there is no _rt client to
    # prefer (guard-555's first branch). Contrast _clear_team_in_flight, which
    # cited the same rule to justify a CLI call the daemon DID expose an
    # endpoint for — a sound rule applied to an unasked question ().
    for backend in ("pending-agents.py", "background-jobs.py"):
        script = core / backend
        if not script.exists():
            continue
        try:
            proc = subprocess.run(
                [sys.executable, str(script), "has-pending"],
                capture_output=True,
                timeout=15,
                env=env,
            )
        except (OSError, subprocess.SubprocessError):
            continue  # probe failure -> "not pending" (fail toward release)
        if proc.returncode == 0:
            return True
    return False


def _decode_team_state_field(raw: str) -> Any:
    """Decode a /v1/team-state/read field response (fresh-eyes ).

    The daemon serializes dict-valued fields as YAML and IGNORES a
    format=json query param (live-probed 2026-07-17; the .sh wrapper's
    --json output is a wrapper-side conversion, not a daemon behavior).
    Scalar/absent fields come back as plain text / empty. Try JSON first
    (cheap, covers null/scalars), then YAML. Returns None on any failure.
    """
    raw = (raw or "").strip()
    if not raw or raw == "null":
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    try:
        import yaml  # deferred — only dict-valued reads pay the import
        return yaml.safe_load(raw)
    except Exception:
        return None


def _release_goal(goal_id: str, source: str,
                  scanned_status: str) -> Dict[str, Any]:
    """Release the claim and report where the release left the goal.

    ONE daemon write (g-115-15398). release() also returns an in-progress goal
    to pending, under its own write lock and only from in-progress
    (g-306-260), and it answers with the goal as it wrote it, so the status in
    that answer is the effect, read without a second call. This sweep used to
    follow the release with its own status write of "pending". The daemon had
    already made that write redundant, and it reopened a goal closed between
    the scan and the write: since g-115-15270 the reopen carries a reopened_at
    stamp, which lets it win the goal merge on every box.

    "pending" in the answer means the goal is back in the pool. Any other
    status that is not `scanned_status` means the status changed after the
    scan read it (the goal closed, or someone moved it), so nothing went back
    to the pool: the result is marked `status_changed`, and main() counts it
    on its own (guard-3881). The claim is gone either way, which is harmless
    on a goal that has closed. An answer that still reads `scanned_status` (a
    daemon older than g-306-260) or carries no status is a failure the caller
    keeps.
    """
    try:
        raw = _rt.rt_call(
            "POST",
            "/v1/aspirations/release",
            query={"id": goal_id, "source": source},
        )
    except _rt.RtError as e:
        return {
            "ok": False,
            "step": "aspirations-release",
            "error": str(e)[:400],
        }
    try:
        goal = json.loads(raw or "{}").get("goal")
    except (json.JSONDecodeError, AttributeError):
        goal = None
    after = goal.get("status") if isinstance(goal, dict) else None
    if after == "pending":
        return {"ok": True, "step": "released+pending"}
    if not after or after == scanned_status:
        # The release may still have landed (guard-6940). Nothing here redoes
        # it: a later sweep finds the goal again only if the claim is still held.
        return {
            "ok": False,
            "step": "aspirations-release",
            "error": (f"the release of {goal_id} answered with status "
                      f"{after!r}, not 'pending', so the goal is not known to "
                      f"be back in the pool"),
        }
    return {
        "ok": False,
        "step": "aspirations-release",
        "status_changed": True,
        "scanned_status": scanned_status,
        "status_after_release": after,
        "detail": (f"after the release {goal_id} is {after!r}, not pending: its "
                   f"status changed after the scan read {scanned_status!r}, so "
                   f"it did not return to the pool"),
    }


# The words of a sweep release post that say WHO released it. _announce_release writes
# them and leg 1's counter (_count_prior_releases) matches them, so the two cannot drift
# apart (): a worker's own release writes no such post, so matching them counts
# the SWEEP's releases and nothing else.
_SWEEP_RELEASE_MARK = "by the automated stranded-claim sweep"


def _announce_release(goal_id: str, source: str, agent: str,
                      record: Dict[str, Any]) -> Dict[str, Any]:
    """Post the matching release to the coordination board (guard-1610).

    WHY THIS EXISTS. `_release_goal` / `_flip_pending_no_claim` above update
    the QUEUE only — neither touches the board. (`aspirations-release.sh`, which
    they mirror, posts its own release since g-306-794; this sweep calls the
    daemon directly, so it posts here.) So an automated release was SILENT
    BY CONSTRUCTION: the only board trace of the goal stayed the agent's
    original `--type claim` post, unpaired forever. guard-1610 states the
    obligation ("you MUST post the matching release") but is addressed to the
    AGENT, so it never reached this sweep — a correct, retrievable rule that
    nothing READS at the moment of the action.

    Measured specimen (g-306-169, 2026-08-04, zeta on a fleet box): world goal
    g-315-518 was claimed by alpha at 14:28:22, its work landed on origin/main
    at 15:56:13Z (commit 66530d33, 2 files / 387 insertions), and this sweep
    released it at 18:53:22 with no board post. 22.3h later it was still
    `pending` and unclosed, and the only board event naming it inside 72h was
    the original claim. Work-done -> release was 2h57m09s; close was never.
    The handoff was not delayed, it was destroyed.

    SCOPE — world only. An agent-source queue is private (no partner can
    select from it), so a board post about one would be pure noise on the
    shared coordination channel. guard-1610 is scoped to world goals for the
    same reason.

    PAIRING — read `goal-pickup-coordination-check.supersede_released_claims`
    before changing the author. It pairs claim->release PER AUTHOR with
    latest-event-wins, and its docstring is explicit that "a release by zeta
    cannot clear a live claim by bravo". On the CLAIMED path that is exactly
    right: `_query_claimed_goals` filters `claimed_by == agent`, so the
    releasing author IS the prior holder and the pair closes. On the NO-CLAIM
    path the claim record is already gone, so no author can be established
    from the record; that post is INFORMATIONAL only (the pairing helper's own
    word for a release with no preceding claim) and clears nobody's lien. It
    is emitted anyway, because the lien is only half the defect — the other
    half is that nothing tells the fleet the goal became selectable again.

    `author` is passed EXPLICITLY rather than left to the endpoint's
    X-Mind-Agent fallback. The fallback would resolve to the same name today,
    but the pairing above depends on the author being exactly the prior
    holder, so that is a load-bearing argument, not a decorative one.

    _rt, not a subprocess to board-post.sh: `POST /v1/board/post` is a real
    daemon route (mind_api/src/endpoints/board_write.py), so guard-555's first
    branch applies. This is the same question g-306-167 found unasked for the
    team-state clear — "do I need a subprocess at all?" — and the answer here
    is no.

    LIVENESS EVIDENCE (g-115-12409). The post also names what the sweep's own
    liveness checks said about the holder when it decided: the body carrier's
    verdict, age, freshness window and host, and the holder-transcript verdict.
    It used to carry only rung 1's reason, so a live holder that lost its claim
    could not tell which signal failed it, and the carrier reading reached only
    the caller's captured output (g-353-176, 2026-10-11 15:25:40: its release
    post named no carrier verdict and the reading could not be recovered
    afterwards). Only a claim whose holder sid the sweep read carries
    `body_carrier` (a foreign claim past grace, or an own-branch claim with a
    holder sid, g-115-16995), so a no-sid or no-claim post names nothing the
    sweep never read. The text is built OUTSIDE the try below and the callers do not
    wrap this function, so these reads are type-guarded: a raise here would
    crash the sweep after the queue writes landed, leaving a goal released
    with no announcement.

    FAIL-OPEN, unconditionally, catching broad. The queue writes have ALREADY
    landed and are NOT rolled back, so a board failure must never be reported
    as a failed release. The failure is returned explicitly on the record and
    printed to stderr by the caller — never swallowed into a plausible-looking
    default (guard-1534), because a silent announce-failure would recreate the
    exact defect this helper exists to fix.
    """
    if source != "world":
        return {"posted": False, "reason": "agent-source queue is private — "
                                           "no partner can select it"}

    parts = [
        f"RELEASING {goal_id} -- returned to the world queue as pending "
        f"{_SWEEP_RELEASE_MARK} running as {agent}."
    ]
    reason = record.get("reason")
    if reason:
        parts.append(f"Reason: {reason}.")
    age = record.get("age_minutes")
    if age is not None:
        parts.append(f"Age at release: {age}m.")
    sid = record.get("claimed_by_sid")
    if sid:
        parts.append(f"Prior holder session: {str(sid)[:8]}.")
    if record.get("foreign_sid_grace_expired"):
        parts.append("The holder was a DIFFERENT session of this same agent "
                     "and its foreign-session grace had expired.")
    if record.get("holder_alive_not_on_goal"):
        # Claim take-back change 1: say plainly that the holder was alive.
        parts.append("That session was ALIVE but showed no sign of working THIS "
                     "goal (no team-state row naming it, no coordination post "
                     "tagging it). If it is working the goal, it can re-claim it.")
    # : what the liveness checks said (see LIVENESS EVIDENCE above).
    # Every read is type-guarded — this text is built outside the try below.
    checks = []
    carrier = record.get("body_carrier")
    if isinstance(carrier, dict) and carrier.get("verdict"):
        facts = []
        if carrier.get("carrier_age_minutes") is not None:
            facts.append(f"{carrier['carrier_age_minutes']}m old against a "
                         f"{carrier.get('fresh_minutes')}m freshness window")
        if carrier.get("carrier_host"):
            facts.append(f"host {carrier['carrier_host']}")
        if carrier.get("carrier_blocked_until"):
            # : a release that went ahead despite a recorded reset says so.
            facts.append(f"it recorded a {carrier.get('carrier_blocked_kind') or 'provider'} "
                         f"usage-limit reset of {carrier['carrier_blocked_until']}")
        checks.append(f"body carrier {carrier['verdict']}"
                      + (f" ({', '.join(facts)})" if facts else ""))
    transcript = record.get("holder_transcript")
    if isinstance(transcript, dict) and transcript.get("verdict"):
        checks.append("holder transcript on the sweeping box "
                      f"{transcript['verdict']}"
                      + (f" ({transcript['age_minutes']}m old)"
                         if transcript.get("age_minutes") is not None else ""))
    if checks:
        parts.append(("Liveness checks (alive no longer keeps a claim on its own): "
                      if record.get("holder_alive_not_on_goal") else
                      "Liveness checks that did not keep it: ")
                     + "; ".join(checks) + ".")
    if record.get("shape") == "no-claim":
        parts.append("NOTE: the claim record was already absent, so this "
                     "release cannot be paired against any author's claim "
                     "post -- it is informational only.")
    parts.append("Any agent may claim it now. If you were working this goal, "
                 "your claim was released without your knowledge -- re-claim "
                 "before resuming.")
    text = " ".join(parts)

    try:
        _rt.rt_call(
            "POST",
            "/v1/board/post",
            query={
                "channel": "coordination",
                "type": "release",
                "author": agent,
                "tags": f"{goal_id},{agent}",
            },
            body=text,
        )
    except Exception as e:  # noqa: BLE001 — fail-open by contract, see docstring
        return {"posted": False, "error": str(e)[:300]}
    return {"posted": True, "channel": "coordination", "type": "release"}


# ---  leg 1: the repeat-release finding ---------------------------
# WHY THIS EXISTS. A goal whose progress_note says it WAITS on another goal, but
# whose blocked_by never recorded that edge, reads READY to the selector. The
# sweep then keeps releasing it (the holder parks the claim instead of encoding
# the wait, rb-12760) and nothing in the loop notices the repetition. Measured
# on  (2026-12-06, bravo owner-seat heartbeat): 3 claims and 2 releases
# in 24 h with nothing done, the note naming waits on  /  that
# blocked_by lacked (releases msg-20261206-164429-bravo-824 and
# msg-20261206-204505-bravo-1171). guard-458 asks for the edge when a goal is
# FILED; nothing asks when a LATER note names a wait, and nothing notices a goal
# the sweep keeps releasing. This leg notices the repetition.
#
# SCOPE — advisory only. It never writes blocked_by and never refuses the
# release: a prose match is fuzzy and freezing a goal on a wrong match is the
# worse error (the goal's own words). Releasing live claims ACROSS boxes is a
# separate mechanism owned by ; do NOT fix that here.
#
# WHERE IT RUNS. Both release paths (a claimed goal and a no-claim flip), for
# every holder shape. Both  releases were a foreign session past its
# grace whose carrier was long stale: the dead-holder path, which reads neither
# the shard nor the board to DECIDE. The count reads the board AFTER the release
# has landed, so no read can hold a release up, and a goal-evidence read made in
# the same run is reused (_BOARD_WINDOW_CACHE), so a run still makes one.

# First words of the finding. They open its headline (the insight-trigger sweep
# splices that line into the goal it files) and are the marker the counter looks
# for, so a goal gets one finding per 24 h however many times it is released.
_REPEAT_FINDING_HEAD = "REPEAT RELEASE: "


def _count_prior_releases(goal_id: str, source: str) -> "tuple[int, List[str], bool]":
    """(prior sweep releases of this goal, their times oldest first, whether a
    repeat-release finding for it is already posted) over the last 24 h of the
    coordination board.

    A prior release is a post of type release that carries this goal's id as a
    whole tag and _SWEEP_RELEASE_MARK in its text: the post _announce_release
    writes. A claim post, a worker's own release, a post that merely names the
    goal, and the release of a goal whose id begins with this one's are none of
    them a sweep release of THIS goal, and none is counted.

    CALL IT BEFORE _announce_release. A read made after the announce sees this
    run's own post, so a goal released for the first time would count as released
    twice.

    (-1, [], True) means "not counted": an agent-source goal (no board post is
    ever made for one), or a window that was not fully read. The caller then posts
    no finding: fail-closed on the POST, never on the release, because a false
    "this is a repeat" on a board that could not be read is worse than silence."""
    if source != "world":
        return -1, [], True
    posts, why = _read_board_window(24.0)
    if why:
        return -1, [], True
    times: List[str] = []
    finding_posted = False
    finding_head = f"{_REPEAT_FINDING_HEAD}{goal_id} "
    for p in posts:
        if not isinstance(p, dict):
            continue
        ptype = str(p.get("type") or "").strip().lower()
        text = str(p.get("text") or "")
        if ptype == "finding" and text.startswith(finding_head):
            finding_posted = True
        elif (ptype == "release" and _SWEEP_RELEASE_MARK in text
              and goal_id in (t.strip() for t in _post_tags(p))):
            times.append(str(p.get("timestamp") or "?"))
    return len(times), sorted(times), finding_posted


def _post_repeat_release_finding(goal_id: str, source: str, agent: str,
                                 record: Dict[str, Any],
                                 prior_times: List[str]) -> Dict[str, Any]:
    """Post ONE coordination finding that this goal was released more than once
    in 24 h: the release times, and the goal ids its latest progress_note names as
    waits that blocked_by does not record, with the command that records them.

    It goes to the goal's intended_agent, else to the sweeping agent (on the
    claimed path that is the claim's holder: _query_claimed_goals returns only
    this agent's claims; an aspiration carries no lane-owner field to use). It
    carries an action_type, so the insight-trigger sweep files it as a goal
    (g-115-11989: a requires_action_by with no action_type is dropped), and an
    affects tag, so a goal that closes in the meantime is not chased (that sweep
    re-probes the target) and the filed goal inherits the goal's priority.

    FAIL-OPEN: the release has ALREADY landed; a board failure here must never
    be reported as a failed release. The failure is returned on the record."""
    # The scan record carries no progress_note, blocked_by or intended_agent (the
    # query projection omits them), so read the active aggregate once, the route
    # _read_goal_claim_fields uses. An unreadable record still posts the
    # repetition, without the waits detail: the repetition is the finding.
    note, blocked_by, intended = "", None, ""
    try:
        raw = _rt.aspirations_read(source=source, active=True)
        decoded = _rt.tolerant_decode_aggregate("active", raw)
        asps = decoded.get("aspirations", []) if isinstance(decoded, dict) else decoded
        for asp in asps or []:
            if record.get("asp_id") and asp.get("id") != record.get("asp_id"):
                continue
            goal = next((g for g in asp.get("goals", []) if g.get("id") == goal_id), None)
            if goal:
                note = str(goal.get("progress_note") or "")
                blocked_by = goal.get("blocked_by")
                intended = str(goal.get("intended_agent") or "").strip()
                break
    except Exception:  # noqa: BLE001 — fail-open, see above
        pass
    target = agent if intended.lower() in ("", "either") else intended
    unrecorded = _find_named_waits(note, blocked_by, self_id=goal_id)[1]
    now_iso = dt.datetime.now().replace(microsecond=0).isoformat()
    lines = [
        f"{_REPEAT_FINDING_HEAD}{goal_id} was released by the stranded-claim sweep "
        f"{len(prior_times) + 1} times in the last 24 h.",
        f"Released at {', '.join(prior_times + [now_iso])}.",
    ]
    if unrecorded:
        lines.append(
            f"Its latest progress_note names {', '.join(unrecorded)} as a wait that "
            f"{goal_id}.blocked_by does not record, so the selector reads the goal "
            f"READY and each holder parks the claim instead of encoding the wait "
            f"(rb-12760). To encode the edge: "
            f"{_encode_command(goal_id, source, blocked_by, unrecorded)}")
    else:
        lines.append(
            "Its latest progress_note names no wait that blocked_by lacks, so the "
            "repetition has another cause: a live holder this box cannot see "
            "(releasing live claims across boxes is g-115-16995's), or work claimed "
            "again and again without being done.")
    verb = "encode-blocked-by" if unrecorded else "investigate"
    try:
        _rt.rt_call(
            "POST",
            "/v1/board/post",
            query={
                "channel": "coordination",
                "type": "finding",
                "author": agent,
                "tags": (f"{goal_id},{agent},affects:{goal_id},"
                         f"requires_action_by:{target},action_type:{verb}"),
            },
            body="\n".join(lines),
        )
    except Exception as e:  # noqa: BLE001 — fail-open by contract
        return {"posted": False, "error": str(e)[:300]}
    return {"posted": True, "channel": "coordination", "type": "finding",
            "target": target, "action_type": verb, "unrecorded_waits": unrecorded}


def _report_repeat_release(goal_id: str, source: str, agent: str,
                           record: Dict[str, Any],
                           prior: "tuple[int, List[str], bool]") -> None:
    """Leg 1's tail for both release paths: put the count on the record and, on a
    repeat with no finding posted yet, post the finding. `prior` is what
    _count_prior_releases answered BEFORE this release was announced."""
    prior_n, prior_times, finding_posted = prior
    record["prior_release_count_24h"] = prior_n
    if prior_n < 1 or finding_posted:
        return
    finding = _post_repeat_release_finding(goal_id, source, agent, record, prior_times)
    record["repeat_release_finding"] = finding
    if finding.get("error"):
        print(f"[stranded-claim-sweep] REPEAT-FINDING-FAILED {goal_id}: "
              f"{finding['error']}", file=sys.stderr)


def _clear_team_in_flight(agent: str, goal_id: str) -> Dict[str, Any]:
    """Clear team-state in_flight ONLY if the LIVE goal_id matches (server-side).

    The scoped semantics are DELIBERATE, not vestigial — this was re-derived
    for g-306-167 rather than assumed, because "a stranded row has no live
    claimant, so an unconditional clear is fine" is a plausible reading that
    the evidence does not support. `in_flight` is ONE slot per AGENT, not one
    per goal. This sweep's mandate is "goal_id is stranded"; it holds no
    mandate over whatever else that slot may name. And a concurrent writer to
    this exact field is a condition this module ALREADY models: the
    g-115-4004 foreign-SID grace exists precisely because another live
    INSTANCE of this same agent can hold and re-stamp the row — and the
    release path that reaches this function fires when that grace EXPIRED,
    i.e. when the holder is only "almost certainly" gone. So the comparison
    stays.

    What changed is WHERE it happens. It used to run HERE: read the row,
    compare in Python, then call a clear that blanked whatever was present.
    That is a check-then-act — a sibling claim landing between the read and
    the write is destroyed regardless of the check, and the surrounding
    docstring made it read as guarded. `if_goal` moves the comparison into
    the write's own lock (make_clear_in_flight_modifier under
    locked_modify_yaml, shared by the CLI and daemon twins per
    guard-2323/guard-547), so it is atomic against a concurrent
    POST /v1/team-state/in-flight on the same row file. The client-side
    pre-read is GONE rather than kept as a cheap early-out: keeping it would
    leave the misleading shape in place while the endpoint's response already
    reports the same outcomes, and names the goal that blocked the clear.

    Invocation re-derived, not inherited — see the module docstring's
    CORRECTION: the endpoint exists, so guard-555's "typed _rt client first"
    branch applies and the subprocess is removed rather than fixed.
    """
    try:
        raw = _rt.rt_call(
            "POST",
            "/v1/team-state/clear-in-flight",
            query={"agent": agent, "if_goal": goal_id},
        )
    except _rt.RtError as e:
        return {"cleared": False, "reason": str(e)[:400] or "clear-in-flight failed"}
    try:
        res = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        res = {}
    if not isinstance(res, dict):
        res = {}
    if res.get("cleared"):
        return {"cleared": True, "reason": "matched and cleared"}
    skipped = res.get("skipped_goal_id")
    if skipped:
        # The CAS declined: the row moved to another goal between the sweep's
        # verdict and this write. Naming it makes the decline auditable.
        return {"cleared": False,
                "reason": f"in_flight holds {skipped}, not {goal_id}"}
    if res.get("row_survived") is True:
        # Also a decline, but of a row carrying no goal_id to name — so the
        # branch above cannot see it and it read as "already absent"
        # (). A sweep reason is an audit record: reporting a standing
        # row as absent hides the row from whoever reads the sweep output.
        return {"cleared": False,
                "reason": "in_flight row present but carries no comparable "
                          f"goal_id (not {goal_id}); left alone unverified"}
    return {"cleared": False, "reason": "in_flight already absent"}


def _query_inprogress_no_claim(agent: str, source: str = "agent") -> List[Dict[str, Any]]:
    """ (+ ): in-progress goals with NO claimed_by.

    The claimed-by query path (_query_claimed_goals) cannot see these:
    aspirations-claim.sh is the only claimed_by writer, so a goal that went
    in-progress without a (surviving) claim never matches the
    claimed_by==agent filter. Agent-source goals skip the claim wrapper by
    design (g-115-1691); world-source goals reach this state through broken
    flows — a release that strips the claim without resetting status, or a
    session dying between the two writes (g-115-2417, 3 observed). Read the
    source's active aggregate directly and surface in-progress goals with no
    claim, carrying last_modified as the stale-age basis (no claimed_at
    exists). Fail-open: any read/decode error yields an empty list (the
    sweep degrades gracefully, never crashes).
    """
    try:
        raw = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError:
        return []
    try:
        decoded = _rt.tolerant_decode_aggregate("active", raw)
    except Exception:
        return []
    asps = decoded.get("aspirations", []) if isinstance(decoded, dict) else decoded
    out: List[Dict[str, Any]] = []
    for asp in asps or []:
        asp_id = asp.get("id", "")
        for g in asp.get("goals", []) or []:
            if g.get("status") != "in-progress":
                continue
            if g.get("claimed_by"):  # has a claim — the claimed path handles it
                continue
            out.append({
                "goal_id": g.get("id", ""),
                "asp_id": asp_id,
                "source": source,
                "title": g.get("title", ""),
                "last_modified": g.get("last_modified"),
                # The status this scan read; the flip asserts it ().
                "status": g.get("status"),
                # : the chat-goal lane's goals are unclaimed by design.
                "chat_goal": str(g.get("origin_signal") or "").startswith("chat-goal:"),
            })
    return out


def _query_parked_inprogress(source: str) -> List[Dict[str, Any]]:
    """Fourth shape (2026-08-21 selection-stack review): PARKED in-progress —
    status == "in-progress" AND a non-null defer_reason, claimed or not.

    Not crash residue: an agent that discovers mid-execution it cannot finish
    (wrong box, missing dependency) and writes a defer_reason WITHOUT
    resetting status has deliberately parked the goal in a state the model
    cannot express. The selector skips in-progress (never a candidate) and
    collect_blocked's SKIP_STATUSES excludes it (never classified) — so the
    goal is invisible in BOTH directions, with no timeout, until someone
    converts it. Live specimen: g-326-256 (echo, parked 2026-08-15, found
    2026-08-21 — 6 days absent from every surface while its defer_reason
    said exactly what it was waiting on).

    DETECT-ONLY: the sanctioned conversion (status->pending + blocked_by
    [<dep>] when the defer names a dependency so it auto-releases on
    completion, else pending with the defer kept) is a judgment call about
    the parker's intent, so this leg reports and never mutates — regardless
    of --apply. Fail-open like the sibling queries: any read/decode error
    yields an empty list.
    """
    try:
        raw = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError:
        return []
    try:
        decoded = _rt.tolerant_decode_aggregate("active", raw)
    except Exception:
        return []
    asps = decoded.get("aspirations", []) if isinstance(decoded, dict) else decoded
    out: List[Dict[str, Any]] = []
    for asp in asps or []:
        asp_id = asp.get("id", "")
        for g in asp.get("goals", []) or []:
            if g.get("status") != "in-progress" or not g.get("defer_reason"):
                continue
            out.append({
                "goal_id": g.get("id", ""),
                "asp_id": asp_id,
                "source": source,
                "claimed_by": g.get("claimed_by"),
                "defer_head": str(g.get("defer_reason"))[:120],
                "last_modified": g.get("last_modified"),
            })
    return out


def _read_all_in_flight_goal_ids() -> set:
    """Goal-ids ANY agent's team-state in_flight currently names ().

    Guard for the world-source no-claim scan: the world queue is shared, so a
    claim-less in-progress world goal MIGHT still be live on a peer whose
    claim record was lost (partial release). in_flight is written at claim
    time and cleared at verify — a live peer usually still carries it. Keep
    such goals instead of flipping them out from under the peer.

    Fail-open toward the scan (empty set on any error): an unreadable
    team-state must not suppress legitimate flips — the flip is recoverable
    (a live peer's next status write or re-claim restores it), a permanently
    frozen goal is not. Mirrors _has_pending_background_work's fail direction.
    """
    try:
        raw = _rt.rt_call(
            "GET",
            "/v1/team-state/read",
            query={"field": "agent_status"},
        )
    except _rt.RtError:
        return set()
    data = _decode_team_state_field(raw)
    if not isinstance(data, dict):
        return set()
    out = set()
    for st in data.values():
        if isinstance(st, dict):
            infl = st.get("in_flight")
            if isinstance(infl, dict) and infl.get("goal_id"):
                out.add(infl["goal_id"])
    return out


# : the no-claim scan and its flip are separate daemon calls, so a
# goal closed between them was written back to pending, and since 
# the daemon stamps reopened_at on that write, which lets the reopen win the
# goal merge on every box. The field precondition () moves the
# compare inside the daemon's write lock: this header carries sha256 of the
# status the scan read, and a mismatch is a 409 that writes nothing.
_EXPECT_FIELD_SHA_HEADER = "X-Mind-Expect-Field-Sha256"


def _flip_pending_no_claim(goal_id: str, source: str,
                           scanned_status: str) -> Dict[str, Any]:
    """Flip a stranded no-claim in-progress goal back to pending ().

    No claim to release (claimed_by was never set) and no team-state in_flight
    to clear (in_flight is written at claim time). The single operative action
    is the status->pending flip that returns the goal to the selectable pool.

    The flip lands only over `scanned_status`, the status the scan read
    (g-115-15398). A precondition refusal returns the failure record marked
    `status_changed`: the goal's status is no longer the one the scan read (it
    closed, or someone moved it), so the write must not land. That is neither
    a failure to keep nor one to retry: the goal no longer matches the scan
    (rb-8935), and main() counts it on its own (guard-3881). Any other error
    returns the record this writer has always returned.

    The daemon echoes a precondition it checked. A daemon that predates the
    header ignores it and still answers 200 (guard-5505), so a 200 without the
    echo stands (it is the old unconditional write, no worse than before) but
    is marked `precondition_unconfirmed` and reported on stderr (rb-11604).
    """
    expect = hashlib.sha256(scanned_status.encode("utf-8")).hexdigest()
    try:
        raw = _rt.rt_call(
            "POST",
            "/v1/aspirations/update-goal",
            query={"id": goal_id, "field": "status", "source": source},
            body=json.dumps("pending"),
            headers={_EXPECT_FIELD_SHA_HEADER: expect},
        )
    except _rt.RtError as e:
        out: Dict[str, Any] = {
            "ok": False,
            "step": "aspirations-update-goal-status",
            "error": str(e)[:400],
        }
        # e.status and e.body, never str(e): the daemon's code is only in the
        # body (, _is_unknown_goal_field), and only its parsed "error"
        # field decides; the body is always Response.error's JSON object.
        if getattr(e, "status", None) == 409:
            try:
                parsed = json.loads(getattr(e, "body", None) or "")
            except (json.JSONDecodeError, TypeError):
                parsed = None
            if (isinstance(parsed, dict)
                    and parsed.get("error") == "field_precondition_failed"):
                out["status_changed"] = True
                out["scanned_status"] = scanned_status
                if parsed.get("detail"):
                    out["detail"] = str(parsed["detail"])[:400]
        return out
    try:
        echo = json.loads(raw or "{}").get("precondition")
    except (json.JSONDecodeError, AttributeError):
        echo = None
    if not (isinstance(echo, dict) and echo.get("checked") is True
            and echo.get("sha256") == expect):
        print(f"[stranded-claim-sweep] PRECONDITION-UNCONFIRMED {goal_id}: "
              f"status written without the daemon confirming it compared the "
              f"scanned status {scanned_status!r} (a daemon that predates the "
              f"field precondition ignores it, guard-5505), so a goal closed "
              f"after the scan may have been reopened.", file=sys.stderr)
        return {"ok": True, "step": "flipped-pending",
                "precondition_unconfirmed": True}
    return {"ok": True, "step": "flipped-pending"}


def _reap_stale_body_rows(
    agent: str,
    self_sid: Optional[str],
    stale_minutes: float,
    apply_changes: bool,
) -> Dict[str, Any]:
    """Reap `in_flight_bodies` rows whose Body died without a clean close ().

    The body-keyed sibling of the reducer row this sweep already reclaims. The
    decision is pure and lives in `body_row_reaper`; this function is only the
    I/O around it — read rows, read the per-sid carrier verdict, read the claim
    map, then (under --apply) call the EXISTING `clear_body_row` primitive. No
    new write path is introduced.

    OWNING-AGENT ONLY, and that is load-bearing rather than tidy:
    `merge_team_state_shard` reconciles a diverged shard by whole-snapshot
    last-writer-wins, so a non-owner pruner's write loses to the owner's fresher
    state. It reads and writes `agent` — this process's own — and nothing else.

    Fail-open in every direction, like the rest of this file: it runs inside a
    per-iteration sweep and must never raise.
    """
    out: Dict[str, Any] = {
        # Paired counters, per this file's convention: an arrival count AND a
        # fired count, so 0 can never mean both "nothing to reap" (healthy) and
        # "never ran" (structurally dead) — the guard-1419 shape.
        "rows_examined": 0,
        "reap_candidates": 0,
        "reaped": 0,
        "verdict_counts": {},
        "decisions": [],
        "shard_provenance": None,
        "claims_via": None,
        # Paired with claims_via for the same guard-1419 reason: a run that
        # reaped nothing because no goal was terminal and a run that reaped
        # nothing because the queues were unreadable must not print alike.
        "terminal_via": None,
        # Third provenance field, and the one it is least safe to omit
        # (): the vanished-goal predicate reaps on ABSENCE, so "no row
        # named a vanished goal" and "the census never happened" are the same
        # zero on the surface and opposite underneath. guard-6002 — a clean
        # sweep is not a clean population until its DOMAIN is stated beside it.
        "known_via": None,
        "known_population": None,
        "errors": [],
    }
    try:
        from _paths import WORLD_DIR  # noqa: PLC0415 — lazy, cycle-proof
        from _team_state import (  # noqa: PLC0415
            read_shard_authoritative_with_provenance,
        )
        from worker_stall import (  # noqa: PLC0415
            read_claims_union,
            read_goal_meta,
            read_known_goal_ids,
            read_terminal_goal_ids,
        )
        import body_row_reaper as _reaper  # noqa: PLC0415
        from worker_close_in_flight_clear import clear_body_row  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001 — optional deps; never break the sweep
        out["errors"].append(f"import: {type(exc).__name__}: {exc}")
        return out

    def _read_rows() -> "tuple[Dict[str, Any], Optional[str]]":
        try:
            row, prov = read_shard_authoritative_with_provenance(str(WORLD_DIR), agent)
        except Exception as exc:  # noqa: BLE001
            # None, NOT {} — guard-2418: an unreadable shard and a genuinely
            # empty one take the same action but mean opposite things, and
            # collapsing them would render a read FAILURE as
            # "vanished-before-write" below, i.e. as evidence the row is gone.
            out["errors"].append(f"shard-read: {type(exc).__name__}: {exc}")
            return None, None
        bodies = (row or {}).get("in_flight_bodies")
        return (bodies if isinstance(bodies, dict) else {}), prov

    rows, provenance = _read_rows()
    out["shard_provenance"] = provenance
    if rows is None:
        return out
    out["rows_examined"] = len(rows)
    if not rows:
        return out

    def _read_claims() -> "Optional[tuple[Dict[str, str], str]]":
        # BOTH queues a Body of THIS agent can claim into (). The
        # world-only read made an agent-queue-only claim read as NO claim, which
        # is the one condition under which body_row_reaper reaps — so the sweep's
        # own safety invariant ("the SID owns no non-terminal claim") was true of
        # a narrower store than the invariant states. Only the OWNING agent's
        # queue is unioned, not every agent's: the reaper is owning-agent-only
        # and a session of agent X cannot claim into agent Y's queue, so this is
        # one extra read rather than one per agent.
        try:
            claims, via = read_claims_union(
                Path(WORLD_DIR) / "aspirations.jsonl",
                agent_dir(agent) / "aspirations.jsonl",
            )
        except Exception as exc:  # noqa: BLE001
            # The CONDEMNING half of the join. Unreadable claims must not be
            # read as "no claim" — that would flip every stale row straight to
            # reapable — so signal failure rather than degrade to an empty map.
            out["errors"].append(f"claims-read: {type(exc).__name__}: {exc}")
            return None
        if via == "none":
            # The except above cannot reach this case, and the comment in it was
            # describing a protection that did not exist: read_claims does not
            # RAISE on an unreadable store, it returns ({}, "none"). So the
            # degrade-to-empty the comment forbids was happening silently, one
            # layer below. Provenance is the only signal that separates "read
            # fine, no live claims" from "no layer answered" — check it, or the
            # union above is hollow the moment either half is unreadable.
            out["errors"].append("claims-read: no layer answered (provenance=none)")
            return None
        return claims, via

    first = _read_claims()
    if first is None:
        return out
    claims, claims_via = first
    out["claims_via"] = claims_via

    def _read_terminal() -> "Optional[set]":
        """Ids of FINISHED goals across both queues, or None when unanswered.

        `None`, never an empty set, on any failure: the reaper reads None as
        NOT MEASURED and an empty set as "read fine, nothing is terminal". Both
        decline every reap today, so the distinction costs nothing now and is
        the entire difference the moment anyone reads `goal_is_terminal` out of
        a decision record (guard-2298 — a parser that converts absence into a
        confident value).
        """
        try:
            ids, via = read_terminal_goal_ids(
                Path(WORLD_DIR) / "aspirations.jsonl",
                agent_dir(agent) / "aspirations.jsonl",
            )
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"terminal-read: {type(exc).__name__}: {exc}")
            return None
        out["terminal_via"] = via
        if via == "none":
            out["errors"].append(
                "terminal-read: no layer answered (provenance=none)")
            return None
        return ids

    terminal_ids = _read_terminal()

    def _read_known() -> "Optional[set]":
        """Ids of goals that EXIST anywhere, or None when the census is partial.

        THREE stores, not the two the terminal read uses, and the third is not
        thoroughness — it is what keeps the predicate from inverting. The reaper
        treats absence from this set as grounds to DELETE, so every store omitted
        converts its whole population into phantoms. MEASURED on a fleet box
        2026-09-04 at authoritative provenance: world 2,921 + alpha queue 32 +
        archive 2,480 = 5,432. A two-store census would have declared those 2,480
        archived goals "resolving nowhere" (guard-3379: an absence claim must name
        which layers were censused, and one store is never enough).

        `None`, never a partial set, on any failure — including a provenance of
        "none" from ANY layer. This is the mandatory degradation the filing goal
        specifies: an unreadable store must never be able to mint a reap, and
        `read_known_goal_ids` reports the WEAKEST provenance precisely so this
        caller can refuse on it rather than silently reaping on a hole.
        """
        try:
            ids, via = read_known_goal_ids(
                Path(WORLD_DIR) / "aspirations.jsonl",
                agent_dir(agent) / "aspirations.jsonl",
                Path(WORLD_DIR) / "aspirations-archive.jsonl",
            )
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"known-read: {type(exc).__name__}: {exc}")
            return None
        out["known_via"] = via
        if via == "none":
            out["errors"].append(
                "known-read: no layer answered (provenance=none)")
            return None
        # The DOMAIN this sweep's zero is measured against. Recorded whether or
        # not anything reaps, so a later reader can tell a real clean sweep from
        # a census that came back nearly empty (guard-6002).
        out["known_population"] = len(ids)
        return ids

    known_ids = _read_known()

    def _read_goal_meta() -> "Optional[Dict[str, dict]]":
        """Per-goal {recurring, lastAchievedAt, claimed_by_sid} for the
        OCCURRENCE-OVER reap, or None when unanswered (g-306-509).

        The TWO LIVE queues, like `_read_terminal` and NOT `_read_known` — a
        recurring goal that is still cycling lives in a live queue with its
        current `lastAchievedAt`; the archive would only supply a stale one, so
        it is deliberately excluded (see `read_goal_meta`).

        Returns None on `via == "none"` for parallelism with its siblings, but
        this is conservatism, not correctness: the reaper reaps on the PRESENCE of
        a fact here, so a missing/partial census can only ever MISS a reap, never
        mint one (the exact inverse of `_read_known`, where None is mandatory).
        """
        try:
            meta, via = read_goal_meta(
                Path(WORLD_DIR) / "aspirations.jsonl",
                agent_dir(agent) / "aspirations.jsonl",
            )
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(
                f"goal-meta-read: {type(exc).__name__}: {exc}")
            return None
        out["goal_meta_via"] = via
        if via == "none":
            out["errors"].append(
                "goal-meta-read: no layer answered (provenance=none)")
            return None
        return meta

    goal_meta = _read_goal_meta()

    def _verdicts(sids) -> Dict[str, Any]:
        got: Dict[str, Any] = {}
        for sid in sids:
            try:
                got[sid] = _body_carrier_verdict(agent, sid, int(stale_minutes))
            except Exception as exc:  # noqa: BLE001
                out["errors"].append(f"carrier[{sid[:8]}]: {type(exc).__name__}: {exc}")
                got[sid] = (None, {})  # unrecognised -> KEEP, never reap
        return got

    decision = _reaper.decide(rows, _verdicts(rows.keys()), claims, self_sid,
                              terminal_ids, known_ids, goal_meta)
    out["verdict_counts"] = decision["verdict_counts"]
    out["decisions"] = decision["decisions"]
    out["reap_candidates"] = len(decision["reapable"])

    if not apply_changes:
        return out

    for cand in decision["reapable"]:
        sid = cand["sid"]
        # guard-3020: NEVER write from a snapshot captured earlier in the turn.
        # Re-read the shard AND re-derive the verdict immediately before the
        # delete — a Body resurrected between the scan and here must not be
        # reaped on the strength of a reading that is now historical.
        fresh_rows, _ = _read_rows()
        if fresh_rows is None:
            # Distinct from the vanish below on purpose (guard-2418): "I could
            # not look" is not "it is gone", even though both decline the reap.
            cand["apply_result"] = "shard-unreadable-at-write"
            continue
        if sid not in fresh_rows:
            cand["apply_result"] = "vanished-before-write"
            continue
        # The claim map is HALF the decision, so it gets the same treatment as
        # the rows and the carrier: re-read here, not reused from the scan. A
        # sid that acquired a live claim in between is no longer an orphan, and
        # deciding that from a snapshot taken earlier in the turn is exactly the
        # read-modify-write guard-3020 forbids. An unreadable map declines the
        # reap rather than degrading to "no claim" (which would reap everything).
        fresh_claims = _read_claims()
        if fresh_claims is None:
            cand["apply_result"] = "claims-unreadable-at-write"
            continue
        # The terminal-id set is a THIRD half of the decision ( item
        # 3) and gets the same guard-3020 treatment as the rows and the claim
        # map: re-read here, never reused from the scan. Unlike the other two
        # this one can move in BOTH directions between scan and write — a goal
        # reopened mid-sweep must stop being reapable, and one that finished
        # mid-sweep legitimately becomes reapable — so it is re-read rather
        # than merely re-validated.
        fresh_terminal = _read_terminal()
        # The known-id census is the FOURTH half and gets the same treatment,
        # and here it is not merely consistency — omitting it would make the
        # whole  predicate INERT AT APPLY TIME. `known_goal_ids`
        # defaults to None, and None means NOT MEASURED, so a recheck that
        # skipped this read would hand every vanished candidate a
        # `goal_vanished=None` and decline it as `recheck-declined` forever. The
        # scan would keep reporting candidates and the sweep would keep reaping
        # none of them — a defect that looks like healthy conservatism from the
        # outside (guard-1943: pinning the decision says nothing about the
        # wiring). Pinned by a test that asserts the reap actually applies.
        fresh_known = _read_known()
        # The occurrence-over census is the FIFTH half () and gets the
        # same guard-1943 treatment as `fresh_known` above: re-read here, never
        # reused from the scan. `goal_meta_by_id` defaults to None, and None means
        # NOT MEASURED, so a recheck that skipped this read would hand every
        # occurrence-over candidate `goal_occurrence_over=None` and decline it as
        # `recheck-declined` forever — the scan would keep reporting candidates and
        # the apply loop would reap none, the INERT-at-apply defect that looks like
        # healthy conservatism from outside. Pinned by a test that asserts the reap
        # actually applies.
        fresh_goal_meta = _read_goal_meta()
        recheck = _reaper.decide(
            {sid: fresh_rows[sid]}, _verdicts([sid]), fresh_claims[0], self_sid,
            fresh_terminal, fresh_known, fresh_goal_meta
        )
        if not recheck["reapable"]:
            cand["apply_result"] = "recheck-declined"
            cand["recheck_verdict"] = recheck["decisions"][0]["verdict"]
            continue

        print(f"[stranded-claim-sweep] REAPING body row "
              f"{json.dumps(cand, ensure_ascii=False)}", file=sys.stderr)
        try:
            token = clear_body_row(agent, sid)
        except Exception as exc:  # noqa: BLE001
            cand["apply_result"] = f"error: {type(exc).__name__}: {exc}"
            continue
        cand["clear_token"] = token

        # guard-2305: a team-state write can report success over a no-op, so the
        # token is not evidence. Read the field back and let the STORE say.
        after, _ = _read_rows()
        if after is None:
            # The write may well have succeeded, but an unverifiable write is
            # not a verified one and must not be counted as such — the whole
            # point of guard-2305 is that the token is not evidence.
            cand["apply_result"] = "readback-unreadable"
            out["errors"].append(f"readback[{sid[:8]}]: shard unreadable after {token}")
            continue
        if sid in after:
            cand["apply_result"] = "verify-failed-row-still-present"
            out["errors"].append(f"readback[{sid[:8]}]: row survived {token}")
            continue
        cand["apply_result"] = "reaped"
        out["reaped"] += 1

    return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Release stranded in-progress claims (post-autocompact recovery)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually release stranded claims. Without this flag, the sweep "
             "is dry-run (reports findings but mutates nothing).",
    )
    parser.add_argument(
        "--stale-minutes",
        type=int,
        default=DEFAULT_STALE_MINUTES,
        help=f"Minimum age (minutes) of claimed_at before a claim with no "
             f"diary activity is considered stranded. Default: "
             f"{DEFAULT_STALE_MINUTES} (race-condition guard — claims younger "
             f"than this may legitimately be mid-Phase-4 setup).",
    )
    parser.add_argument(
        "--foreign-sid-grace-minutes",
        type=int,
        default=DEFAULT_FOREIGN_SID_GRACE_MINUTES,
        help=f"How long to KEEP a claim stamped with a different session id "
             f"than this process's MIND_SID (i.e. held by another live "
             f"instance of this same agent, whose work is invisible in this "
             f"box's execution diary). Past this age the claim stays only while "
             f"the holder reads alive AND shows evidence it is on this goal "
             f"(--progress-window-hours); otherwise it falls through to the "
             f"normal release path, so an instance cannot freeze a goal it is "
             f"not working, dead or alive. Default: "
             f"{DEFAULT_FOREIGN_SID_GRACE_MINUTES}.",
    )
    parser.add_argument(
        "--carrier-fresh-minutes",
        type=int,
        default=DEFAULT_CARRIER_FRESH_MINUTES,
        help=f"How recent the cross-box body carrier "
             f"(<agent>/session/body-heartbeat-<SID>.json) must be for its "
             f"holder to count as demonstrably ALIVE past "
             f"--foreign-sid-grace-minutes (alive then HOLDS the claim only with "
             f"evidence it is on that goal, --progress-window-hours). CALIBRATE IT AGAINST THE "
             f"CARRIER'S WRITE CADENCE, not against that grace. Since "
             f"g-115-8200 (2026-08-28) there are TWO writers: worker-loop "
             f"Phase -0.4 at the top of each cycle, and the tool-call hooks "
             f"(--body-only, one per-SID stamp throttled by "
             f"_shared_tick.SHARED_HEARTBEAT_INTERVAL_S = 600s): "
             f"bash-agent-inject.py before every Bash call and, since "
             f"g-375-80, presence-tick.py after every tool call. The tool-call "
             f"writer normally dominates, but it is not guaranteed, so this "
             f"window is still calibrated against the SLOWER per-cycle writer: "
             f"measured unit gaps run 15-92 min. A window under that gap "
             f"reports a live worker stale and releases its claim "
             f"mid-execution. Bounded on BOTH "
             f"sides: above the measured gap, and below the grace (at or past "
             f"the grace the grace becomes unreachable). A Body that recorded a "
             f"provider usage-limit reset on its carrier is judged from that "
             f"reset instead (g-115-12841). Default: "
             f"{DEFAULT_CARRIER_FRESH_MINUTES}.",
    )
    parser.add_argument(
        "--holder-fresh-minutes",
        type=float,
        default=DEFAULT_HOLDER_FRESH_MINUTES,
        help=f"How recent the claim holder's OWN transcript on this box (its "
             f"Claude Code <sid>.jsonl or zakcode sessions/<sid>.json) must be "
             f"for the holder to count as ALIVE past --foreign-sid-grace-minutes "
             f"when it has no fresh body carrier. Reaching this probe means the "
             f"carrier never got to the store (push failure, pre-g-115-8200 "
             f"code, or no bound session dir) — a worker DOES refresh its "
             f"carrier mid-unit; every model step also lands in its "
             f"transcript. Box-local: a fresh reading counts as alive (the claim "
             f"then stays only with evidence it is on that goal); an absent "
             f"transcript (holder on another box) changes nothing. Default: "
             f"{DEFAULT_HOLDER_FRESH_MINUTES}.",
    )
    parser.add_argument(
        "--progress-window-hours",
        type=float,
        default=DEFAULT_PROGRESS_WINDOW_HOURS,
        help=f"Past the foreign-session grace, a LIVE holder (fresh carrier or "
             f"transcript) keeps the claim only with evidence it is on THIS goal: "
             f"its in_flight_bodies row (or the reducer row its claim stamped) "
             f"names the goal, or a coordination post inside this window tags it "
             f"(exact id or <word>:<id>) or names it in its text within "
             f"{_PR_NEAR_CHARS} characters of a pull-request reference, with no "
             f"clause break between (claim and release posts do not count). "
             f"Liveness is per session, never per goal. A live holder with "
             f"neither falls through to the release gates; an unreadable shard or "
             f"board keeps. Default: {DEFAULT_PROGRESS_WINDOW_HOURS:g}.",
    )
    parser.add_argument(
        "--completion-note-min-chars",
        type=int,
        default=_NOTE_EVIDENCE_MIN_CHARS,
        help=f"outcome_note length at or above which a NON-RECURRING goal is "
             f"treated as completed-not-closed and KEPT rather than released "
             f"(g-115-5177). Not a completion judgement — it routes the goal to "
             f"a human/reducer read, because LENGTH IS NOT VERDICT "
             f"(guard-2852c). Measured on the live world queue: the 40 at-risk "
             f"in-progress goals carry notes of 3,579-15,360 chars while "
             f"genuinely note-less ones carry 0, so any threshold in that gap "
             f"separates them; the default sits well below the observed "
             f"minimum. Raise it to release more aggressively, set it "
             f"absurdly high to disable this predicate (the pipeline "
             f"resolution-reference predicate still applies). "
             f"Default: {_NOTE_EVIDENCE_MIN_CHARS}.",
    )
    parser.add_argument(
        "--reap-stale-minutes",
        type=float,
        default=_REAP_STALE_MINUTES_DEFAULT,
        help=f"How stale this agent's OWN body-heartbeat carrier must be before "
             f"its `in_flight_bodies.<sid>` row is reaped as an unclean-death "
             f"orphan (g-306-191). Deliberately far longer than "
             f"--carrier-fresh-minutes: that one decides whether to HOLD a "
             f"claim (reversible next sweep), this one decides whether to "
             f"DELETE a row (not reversible — rows are written at claim time, "
             f"not per tick, so a wrongly-reaped live Body stays invisible for "
             f"the rest of its goal). Only rows whose sid holds NO non-terminal "
             f"claim are ever reaped. Default: {_REAP_STALE_MINUTES_DEFAULT}.",
    )
    args = parser.parse_args()

    agent = _agent_name()
    now = dt.datetime.now().replace(microsecond=0)
    #  leg 1: the board-window cache is process-global, so a second
    # main() in the same process (the test rig runs one per test) must not see
    # the first run's window. Clear it so each run reads a fresh board.
    _BOARD_WINDOW_CACHE.clear()
    stale_threshold = dt.timedelta(minutes=args.stale_minutes)
    foreign_grace = dt.timedelta(minutes=args.foreign_sid_grace_minutes)
    local_sid = _local_sid()

    claimed = _query_claimed_goals(agent)
    summary: Dict[str, Any] = {
        "agent": agent,
        "now": now.isoformat(),
        "stale_minutes": args.stale_minutes,
        "dry_run": not args.apply,
        "local_sid": local_sid,
        "foreign_sid_grace_minutes": args.foreign_sid_grace_minutes,
        "carrier_fresh_minutes": args.carrier_fresh_minutes,
        "holder_fresh_minutes": args.holder_fresh_minutes,
        # EACH GUARD REPORTS A PAIR: how many times it was REACHED, and how many
        # times it FIRED. Eager-0 on the fired-counter alone was not enough
        # ( F-001) — it separates "old build without this counter" from
        # "counter present", but leaves 0 meaning either "reached N times, fired
        # never" (guard healthy, nothing to stop) or "never reached at all"
        # (guard structurally dead). Those imply OPPOSITE actions, which is the
        # guard-1419 shape the eager init was written to remove. Only the
        # arrival counter closes it, so neither number is published alone.
        #
        # carrier_checks : times the body-carrier verdict was NEEDED.
        # carrier_reads  : times that cost a remote round trip (
        #   memo miss). checks - reads is the memo's saving on THIS run, and
        #   reads is what the wall-clock actually tracks (~0.9s each, measured
        #   on a fleet box). Both ship or neither: carrier_checks alone cannot
        #   distinguish a cheap run from an expensive one, which is the whole
        #   quantity this sweep was timing out on.
        # kept_live_carrier : times it kept a claim (verdict fresh-correct).
        # kept_recorded_block : the subset of those that rested on a provider
        #   usage-limit reset the holder recorded rather than on a fresh ts
        #   (); published beside its total, never alone.
        "carrier_checks": 0,
        "carrier_reads": 0,
        "kept_live_carrier": 0,
        "kept_recorded_block": 0,
        # holder_checks / kept_live_holder : the holder-transcript probe
        #   (box-local liveness of the claiming session; 2026-08-30).
        # kept_own_in_flight : own-session claims kept because team-state
        #   in_flight still names the goal (mid-execution after a compaction).
        "holder_checks": 0,
        "kept_live_holder": 0,
        # holder_run_end_checks / holder_run_ended : the host's run-end record
        #   for a foreign holder, and how many claims it proved ended ().
        "holder_run_end_checks": 0,
        "holder_run_ended": 0,
        "kept_own_in_flight": 0,
        # own_body_hold_checks : claims stamped with a holder sid that reached the
        #   own-session branch (this run's MIND_SID unset, or equal to the
        #   holder's) and were not kept by in_flight ().
        # kept_own_body_hold : the subset kept by the shared body hold: the
        #   holder's carrier fresh-correct AND its in_flight_bodies row naming
        #   the goal (gates/body_hold.py, the selector's and claim endpoint's hold).
        "own_body_hold_checks": 0,
        "kept_own_body_hold": 0,
        # goal_evidence_checks : times a LIVE holder past the grace reached the
        #   is-it-on-THIS-goal check (claim take-back change 1). It splits, by
        #   construction, into kept_goal_row (its team-state row names the goal)
        #   + kept_goal_board (a coordination post tags it, or names it next to
        #   a pull-request reference) +
        #   kept_evidence_unreadable (shard or board not read: keep, guard-980)
        #   + live_not_on_goal (neither: falls through to the release gates).
        # evidence_reads : the one shard read and the one board read a run makes
        #   (lazily, only when a candidate reaches the check), with provenance.
        "progress_window_hours": args.progress_window_hours,
        "goal_evidence_checks": 0,
        "kept_goal_row": 0,
        "kept_goal_board": 0,
        "kept_evidence_unreadable": 0,
        "live_not_on_goal": 0,
        "evidence_reads": {"shard": None, "board": None},
        # authoritative_checks : times the store-of-record diary gate was
        #   reached — i.e. release candidates that survived every cheaper guard.
        # kept_authoritative_diary : releases the LOCAL diary would have made
        #   and the AUTHORITATIVE one stopped ().
        # authoritative_provenance : histogram over read_agent_diary's four
        #   provenance values, one entry per check, so it sums to
        #   authoritative_checks by construction. A miss under `local-mirror` or
        #   `error` is a miss the store of record never actually confirmed, and
        #   the histogram is the only place that distinction survives into the
        #   summary (guard-980, rb-6650).
        "authoritative_checks": 0,
        "kept_authoritative_diary": 0,
        "authoritative_provenance": {
            "authoritative": 0, "absent": 0, "local-mirror": 0, "error": 0,
        },
        # holder_carrier_diary_checks / kept_holder_diary_carrier : times the
        #   claim holder's Body diary carrier was read, and times it kept a claim
        #   the agent-wide diary would have released ().
        "holder_carrier_diary_checks": 0,
        "kept_holder_diary_carrier": 0,
        # diary_divergence : this box's agent-wide diary against the store's copy.
        "diary_divergence": _diary_divergence(agent, now),
        # completion_checks : times the completed-not-closed gate was REACHED
        #   (release candidates surviving every liveness guard, both branches).
        # kept_completed_not_closed : times it stopped a release because the
        #   work had already happened ().
        # Paired for the reason stated above: alone, kept=0 cannot separate
        # "no finished work is being released" (healthy) from "the gate never
        # runs" (dead) — and those imply opposite actions. If completion_checks
        # climbs while kept stays 0, the predicate is reaching real candidates
        # and declining them, which is the fail-open direction working; if
        # completion_checks itself is 0, nothing reached the gate at all.
        "completion_checks": 0,
        "kept_completed_not_closed": 0,
        "scanned": len(claimed),
        "stranded": [],
        "kept": 0,
        "released": 0,
        # status_changed_after_scan (): goals whose status was no
        #   longer the one the scan read when the sweep acted (they closed, or
        #   someone else moved them, in between), so nothing went back to the
        #   pool. Counted apart from kept and released, and always published,
        #   so 0 reads as "none happened" rather than "not counted".
        "status_changed_after_scan": 0,
        "skipped_bg": 0,
        "skipped_foreign_sid": 0,
        "possible_displacement": 0,
    }

    # : a split on a box without the runner claim records no conflict
    # streak, so say it here.
    # stderr: the loop merges 2>&1 and stdout stays one JSON document.
    split = summary["diary_divergence"]
    if split["verdict"] == "both-diverged":
        print(
            f"[stranded-claim-sweep] DIARY BOTH-DIVERGED: this box's copy of "
            f"agents/{agent}/session/execution-diary.jsonl and the store's copy "
            f"each hold rows the other lacks (this box only: {split['local_only']}, "
            f"newest {split['newest_local_only']}; store only: "
            f"{split['store_only']}, newest {split['newest_store_only']}; rows "
            f"{DIARY_DIVERGENCE_LAG_MINUTES}m to {DIARY_DIVERGENCE_HORIZON_HOURS}h "
            f"old). A box without the runner claim cannot push this file, so its "
            f"worker Bodies' rows reach the store only through their diary "
            f"carriers, which this sweep reads before it releases a claim. If this "
            f"box HOLDS the claim, its own rows are not reaching the store: "
            f"/reconcile-owncloud-conflicts.",
            file=sys.stderr,
        )

    # : lazily computed on the first would-be release/flip so the
    # has-pending subprocess cost is paid only when a release is actually about
    # to happen (never on the common scanned=0 / all-kept path).
    bg_pending: Optional[bool] = None
    live_in_flight_ids: Optional[set] = None

    # : per-RUN memo for the body-carrier probe, keyed by the same
    # (sid, fresh_minutes) the probe is a pure function of (agent is fixed for
    # the whole sweep). Each miss is ONE remote round trip —
    # _body_carrier_verdict calls backend.read_authoritative_bytes — and the
    # loop below is O(this agent's outstanding claims), so the cost is
    # claims x round-trip with nothing between them.
    #
    # MEASURED 2026-08-13 (zeta, uname -r 6.8.0-137-generic).
    # The runtime is NOT a property of the sweep; it is a property of how many
    # claims the running agent is holding, which is why the same code takes
    # 1.26s here and timed out twice on a fleet box:
    #   zeta   scanned=1   carrier_checks=0   -> 1.26s wall
    #   alpha  scanned=324 carrier_checks=307 -> 215s wall (~0.70s/check)
    # CARRY THE RUN MODE WITH EVERY FIGURE — there are TWO alpha runs from that
    # day and only the mode distinguishes them: 307 checks / 324 scanned / 215s
    # is the BACKGROUNDED --apply run that terminated; 234 checks / 249 scanned
    # is an earlier same-day DRY-RUN. Pairing the dry-run's check count with the
    # apply run's wall clock yields ~0.92s/check, inflating per-check cost 31% —
    # and per-check cost is exactly the number a future fix gets sized from.
    # That pairing was written here first and stood for one commit (guard-3104:
    # never compare raw counts across runs without checking the window matched).
    # Live world store the same day: alpha holds 318 claims (303 in-progress,
    # 313 past the 120m foreign grace, p50 age 90h, max 143h) against <=2 for
    # every other agent — and all 318 carry just SIX distinct claimed_by_sid
    # values (178/93/22/19/5/1). So the 307 probes resolve to 6 distinct reads;
    # everything else is the same file fetched again.
    #
    # WHY THIS IS SAFE — and NOT for the reason first written here. The original
    # comment argued the 900s freshness window is "an order of magnitude longer
    # than even the 215s run, so a carrier cannot cross the fresh/stale boundary
    # mid-sweep." That is FALSE: the boundary is `age_min <= fresh_minutes`, so
    # any carrier whose age starts within 215s of 15m crosses it during the run.
    # A long window does not prevent crossing; it only makes crossing require
    # the age to start near the boundary. Surfaced by sq-016 on this goal's own
    # close, one step after the patch shipped. The real argument is stronger:
    #
    #   1. The direction aging can hide is the SAFE one. Absent a new write a
    #      carrier only gets OLDER, so a memoized `fresh-correct` can outlive
    #      the truth by at most one run — and `fresh-correct` is the sole KEEP
    #      verdict. Keeping is this module's declared fail-direction ("the worst
    #      case is DELAY, never deadlock", foreign-session guard below).
    #   2. The unsafe direction needs the FILE TO CHANGE mid-run: a body
    #      resurrecting and writing a heartbeat, so a memoized `stale` is
    #      applied where a fresh read would now say `fresh-correct`. That
    #      exposure is NOT introduced here — pre-memo, every claim read BEFORE
    #      the resurrection carried the identical wrong verdict. The memo widens
    #      it to that body's remaining claims in the same run, and the run
    #      shrank ~30x in exchange.
    #   3. In return the memo REMOVES an incoherence. Pre-memo one body's 307
    #      claims were judged at 307 different instants, so a resurrection at
    #      t=100s released its early claims and kept its late ones — a split
    #      verdict on one body. Per-run memoization makes it all-or-nothing per
    #      body: one snapshot, one answer.
    #
    # Generalized as rb-7785: the safety of caching a TIME-DEPENDENT verdict is
    # never "the window is long relative to the run" — it is "which direction
    # can the cached value be wrong in, and is that the fail-safe direction?"
    #
    # Deliberately LOCAL rather than a decorator on _body_carrier_verdict: two
    # test modules monkeypatch that symbol, and a process-global cache would
    # also outlive a single main() call in-process. A local dict is per-run by
    # construction and leaves the probe itself untouched.
    #
    # The cached `ev` is COPIED out on every read (guard-1663 — never hand a
    # caller a mutable object owned by a cache; the consumer below splats it
    # into a record that later code writes to).
    carrier_memo: Dict[tuple, tuple] = {}

    def _carrier_verdict_memoized(sid: str, fresh_minutes: int) -> tuple:
        key = (sid, fresh_minutes)
        if key not in carrier_memo:
            # Counted HERE, at the round trip itself — never at the call site
            # from the memo's SIZE. A size-derived counter measures distinct
            # KEYS, which is invariant under deleting the cache: with the memo
            # defeated the dict still ends up the same size, so the counter
            # reports the same saving while every read is being paid. That was
            # this patch's first shape, and a mutation run (`if key not in` ->
            # `if True`) left both new tests GREEN — the tests were pinning a
            # number that could not move. The counter has to sit on the work.
            summary["carrier_reads"] += 1
            carrier_memo[key] = _body_carrier_verdict(agent, sid, fresh_minutes)
        verdict, ev = carrier_memo[key]
        return verdict, dict(ev)

    # Claim take-back change 1: ONE shard read and ONE board read per run, each
    # made only when a live holder past the grace first needs it. Both stores are
    # snapshots for the run, like the carrier memo above: a post or row that lands
    # mid-run is seen next run, and the cost of that is one run of delay.
    evidence_reads: Dict[str, Any] = {}

    def _hold_evidence(goal_id: str, sid: str, claimed_at_iso: str) -> Dict[str, Any]:
        if "shard" not in evidence_reads:
            evidence_reads["shard"] = _read_holder_shard(agent)
            summary["evidence_reads"]["shard"] = {"provenance": evidence_reads["shard"][1]}
        shard, prov = evidence_reads["shard"]
        kind, detail = _row_evidence(shard, prov, sid, goal_id, claimed_at_iso)
        ev: Dict[str, Any] = {"kind": kind, **detail,
                              "window_hours": args.progress_window_hours}
        if kind in ("row", "reducer-row"):
            return ev
        if "board" not in evidence_reads:
            evidence_reads["board"] = _read_board_window(args.progress_window_hours)
            posts_read, why_board = evidence_reads["board"]
            summary["evidence_reads"]["board"] = {"posts": len(posts_read),
                                                  "unverified": why_board}
        posts, why_board = evidence_reads["board"]
        hits = _board_evidence(posts, goal_id, args.progress_window_hours, now)
        if hits:
            ev.update(kind="board", post_count=len(hits), posts=hits[:3])
            return ev
        if kind == "unreadable" or why_board:
            ev["kind"] = "unreadable"
            ev["why"] = "; ".join(w for w in (ev.get("why"), why_board) if w)
            return ev
        ev["kind"] = "none"
        return ev

    for entry in claimed:
        goal_id = entry.get("goal_id", "")
        asp_id = entry.get("asp_id", "")
        source = entry.get("source", "world")
        title = entry.get("title", "")
        if not goal_id or not asp_id:
            continue

        claim_fields = _read_goal_claim_fields(asp_id, goal_id, source)
        claimed_at_iso = claim_fields["claimed_at"]
        claimed_by_sid = claim_fields["claimed_by_sid"]

        if not claimed_at_iso:
            summary["stranded"].append({
                "goal_id": goal_id,
                "asp_id": asp_id,
                "source": source,
                "title": title,
                "verdict": "kept",
                "reason": "claimed_at missing/unreadable — release manually if persistent",
            })
            summary["kept"] += 1
            continue

        claimed_at = _parse_iso(claimed_at_iso)
        if claimed_at is None:
            summary["stranded"].append({
                "goal_id": goal_id,
                "asp_id": asp_id,
                "source": source,
                "title": title,
                "verdict": "kept",
                "reason": f"claimed_at unparseable ({claimed_at_iso!r})",
            })
            summary["kept"] += 1
            continue

        has_recent_diary = _diary_has_entry_after(agent, goal_id, claimed_at_iso)
        age = now - claimed_at

        # --- a holder whose run the host recorded as ENDED () ------
        # The per-agent diary carries no session id, so the NEXT Start's own rows
        # read as activity on a killed Start's claims (possible-displacement,
        # nothing released). Only a record the host wrote for that run decides:
        # `ended` drops the diary reading for this claim and skips the liveness
        # ladder below; every other answer changes nothing.
        holder_ended = None
        if claimed_by_sid and local_sid and claimed_by_sid != local_sid:
            holder_end = _holder_run_end_verdict(claimed_by_sid, claimed_at)
            summary["holder_run_end_checks"] += 1
            if holder_end["verdict"] == "ended":
                holder_ended = holder_end
                has_recent_diary = False
                summary["holder_run_ended"] += 1

        # --- displaced-holder detection (-c) -------------------------
        # THE LOSER'S HALF of the same-agent claim conflict that
        # coordination_merge.py now registers. When two live instances of ONE
        # agent claim the same goal, the merge resolves to the older claimed_at
        # and rewrites claimed_by_sid to the winner's. Nothing told the loser: it
        # is mid-execution, so its OWN diary entries satisfy has_recent_diary
        # below and it early-returns "work is happening" every iteration,
        # forever. The foreign-session guard further down never sees it, because
        # that guard sits AFTER this early-return and only ever receives claims
        # with no local diary at all.
        #
        # WHAT THIS CANNOT TELL YOU, and it is the load-bearing caveat.
        # The first version of this block read "foreign sid AND local diary
        # activity => I am the displaced holder", on the premise stated ~50
        # lines below that the execution diary is box-local. THAT PREMISE IS
        # FALSE. Measured 2026-08-03: session-manifest.yaml gives
        # execution-diary.jsonl `sync_tier: continuity`, and
        # OwnCloudBackend._machine_local() returns False for it — S3 is
        # authoritative and the local tree is a read-through cache. (Contrast
        # `execute-in-flight`, which IS sync_tier: machine_local precisely
        # because "a goal mid-execution on one machine is NOT in flight on
        # another".) The diary is keyed PER-AGENT, not per-session, and its
        # entries carry no session id at all — only content/entry_type/
        # goal_id/phase/timestamp. So a peer INSTANCE's entries appear here
        # as soon as this box pulls, and "this box worked the goal" is not a
        # question the diary can answer.
        #
        # Both readings therefore fit the same evidence:
        #   (1) I claimed it, a peer won on older claimed_at, I was displaced.
        #   (2) A peer legitimately holds it and is working it; I never did.
        # Reading (2) is the ORDINARY peer-claim case, so this fires on it too.
        # The verdict is named `possible-displacement` and NOT `displaced` for
        # exactly that reason — do not read it as a conclusion, and do not wire
        # an automatic abort onto it ( carries that warning).
        #
        # A sound discriminator needs per-SESSION attribution, which no
        # box-local store currently provides; the coordination board is the
        # likeliest source (its claim posts are append-only, so BOTH claims
        # survive the overwrite) — tracked by .
        #
        # Kept rather than reverted because the case was previously INVISIBLE:
        # it early-returned "work is happening" every iteration with no signal
        # at all. An honestly-hedged advisory beats silence; a falsely
        # confident one does not.
        #
        # REPORT-ONLY, deliberately — and NOT what the originating goal's
        # description proposed ("the loser detects its sid is gone ... and
        # aborts/releases"). Releasing is WRONG here: after the merge the claim
        # legitimately belongs to the WINNER, so releasing would clear a live
        # holder's claim and re-open the goal to a third instance, converting a
        # detected conflict into a wider one. Aborting is the agent's decision on
        # reading this verdict, not a mutation this sweep may make — so this
        # branch never writes, and a false positive costs one advisory line.
        if (claimed_by_sid and local_sid and claimed_by_sid != local_sid
                and has_recent_diary):
            summary["stranded"].append({
                "goal_id": goal_id,
                "asp_id": asp_id,
                "source": source,
                "title": title,
                "claimed_at": claimed_at_iso,
                "claimed_by_sid": claimed_by_sid,
                "age_minutes": round(age.total_seconds() / 60.0, 2),
                "verdict": "possible-displacement",
                "ambiguous": True,
                "reason": (
                    f"POSSIBLE DISPLACEMENT (ambiguous — do NOT auto-act): the "
                    f"claim on {goal_id} carries claimed_by_sid="
                    f"{claimed_by_sid[:8]} != this session {local_sid[:8]}, and "
                    f"the agent's execution diary shows activity for it. Two "
                    f"readings fit: (1) you claimed it and another INSTANCE of "
                    f"this agent won on older claimed_at, or (2) a peer instance "
                    f"legitimately holds it and you never worked it. The diary "
                    f"CANNOT distinguish them — it is sync_tier: continuity "
                    f"(shared per-agent, S3-authoritative) and its entries carry "
                    f"no session id, so a peer's entries read as local ones. "
                    f"IF (1): abort your work — but do NOT release the claim, it "
                    f"is the winner's now. IF (2): ignore this. Confirm via the "
                    f"coordination board, whose claim posts are append-only so "
                    f"both claims survive (guard-1460). g-306-132-c / g-306-143."
                ),
            })
            summary["possible_displacement"] += 1
            continue

        if has_recent_diary:
            summary["kept"] += 1
            continue  # work is happening — not stranded

        if age < stale_threshold:
            summary["kept"] += 1
            continue  # too fresh — race window

        record: Dict[str, Any] = {
            "goal_id": goal_id,
            "asp_id": asp_id,
            "source": source,
            "title": title,
            "claimed_at": claimed_at_iso,
            "age_minutes": round(age.total_seconds() / 60.0, 2),
            "verdict": "stranded",
            "reason": "no diary entry after claimed_at AND age >= stale threshold",
        }
        record["claimed_by_sid"] = claimed_by_sid

        # --- foreign-session guard () -------------------------------
        # THE CORE FIX. Every check above decides "stranded" from a BOX-LOCAL
        # READ — the execution diary under agents/<agent>/session/, which
        # .gitignore excludes (**/session/). The SUBJECT of that verdict is a
        # claim in aspirations.jsonl, which is SHARED. So a second live instance
        # of THIS SAME AGENT on another box may leave zero diary entries visible
        # here, and its LIVE claim reads as abandoned. Restated: the read is
        # local, the subject is global.
        #
        # This comment used to say the diary was "kept machine-local by
        # own-cloud". IT IS NOT — that is the false premise the module docstring
        # corrects at length (-c), and this was its last surviving copy
        # in the file, still asserting it ~100 lines below the correction.
        # Re-measured on a fleet box 2026-08-05: sync_tier `continuity`, and
        # `OwnCloudBackend._machine_local()` returns False for it while
        # returning True for the sibling `execute-in-flight`. The diary is
        # REMOTE-AUTHORITATIVE with a read-through local cache, which is why the
        # store-of-record check below () exists at all: "machine-local"
        # would have meant a local miss was conclusive, and it is not.
        #
        # guard-1460 names exactly this — a claim is not proof no one else is
        # working it when the other worker could be another SESSION of the same
        # agent, because aspirations-claim.sh keys exclusion on the AGENT NAME
        # alone, so both instances "succeed" and neither is warned.
        #
        # claimed_by_sid makes "stranded" mean "no LIVE INSTANCE holds this"
        # rather than "no local diary entry exists". It needs NO write-side
        # change: aspirations-claim.sh already stamps it ( slice 1),
        # and that script's own header explicitly prescribes NOT inlining a
        # runner-token path here (it would need a 6th AGENTS_PARENT_DIR copy).
        # Reusing the identity already on the record is the cheaper half of the
        # same idea the originating goal proposed via runner-token.
        #
        # NOT permanent, deliberately. A genuinely dead instance's claim would
        # otherwise freeze forever, and this module's stated fail-direction
        # (see _read_all_in_flight_goal_ids) prefers a recoverable flip over a
        # permanent freeze. Past the grace window the claim falls through to the
        # normal logic, so the worst case here is DELAY, never deadlock.
        if claimed_by_sid and local_sid and claimed_by_sid != local_sid:
            if holder_ended:
                record["holder_run_ended"] = holder_ended
            if age < foreign_grace and not holder_ended:
                record["verdict"] = "kept"
                record["reason"] = (
                    f"foreign-session: claimed_by_sid={claimed_by_sid[:8]} != this "
                    f"session {local_sid[:8]} — another INSTANCE of this agent holds "
                    f"it and the box-local diary cannot see its work. Keeping until "
                    f"age >= {args.foreign_sid_grace_minutes}m "
                    f"(g-115-4004 / guard-1460)."
                )
                summary["kept"] += 1
                summary["skipped_foreign_sid"] += 1
                summary["stranded"].append(record)
                continue
            # Grace expired on the CLOCK. Before acting on that, ask whether
            # the holder is actually alive (). The flat grace is a
            # pure timer — it consults no liveness signal at all, so a
            # cross-box worker unit legitimately running longer than the window
            # gets its claim popped while it is still working, which is the
            #  class this goal exists to close.
            #
            # ONLY `fresh-correct` reads the holder as alive: carrier present,
            # recent, AND written by the very sid named on the claim; alive then
            # keeps the claim only with evidence it is on this goal (change 1,
            # below: claim-hold-evidence.md). Every other
            # verdict — including a fresh carrier written by a DIFFERENT body
            # (guard-358 fresh-wrong) — falls through to exactly the behavior
            # that shipped before this block existed. So the worst case of a
            # broken/never-synced carrier is today's behavior, never worse.
            carrier_verdict, carrier_ev = _carrier_verdict_memoized(
                claimed_by_sid, args.carrier_fresh_minutes
            )
            # carrier_checks counts how many times the verdict was NEEDED;
            # carrier_reads (incremented inside the memo, at the round trip)
            # counts how many times it cost one. Publishing only the first
            # would make the memo invisible, and this module's own convention
            # is that a counter never ships alone (see the arrival/fired pairs
            # above). carrier_checks - carrier_reads IS the saving, readable
            # straight off any production run.
            summary["carrier_checks"] += 1
            record["body_carrier"] = {"verdict": carrier_verdict, **carrier_ev}
            age_m = f"{age.total_seconds() / 60.0:.0f}m"
            live_by = None  # "carrier" | "transcript": the session is alive
            if holder_ended:
                # The host recorded this run's end: no liveness probe can overrule it.
                pass
            elif carrier_verdict == "fresh-correct":
                live_by = "carrier"
                if carrier_ev.get("held_by_block"):
                    # : stale by its own tick, and the holder said why.
                    live_reason = (
                        f"foreign-session HELD PAST GRACE: age {age_m} >= "
                        f"{args.foreign_sid_grace_minutes}m, and the body carrier for "
                        f"sid={claimed_by_sid[:8]} is "
                        f"{carrier_ev.get('carrier_age_minutes')}m old "
                        f"(> {args.carrier_fresh_minutes}m) on host "
                        f"{carrier_ev.get('carrier_host')}, but it records a "
                        f"{carrier_ev.get('carrier_blocked_kind') or 'provider'} "
                        f"usage-limit block until "
                        f"{carrier_ev.get('carrier_blocked_until')} — the holder is "
                        f"ALIVE and waiting on its provider, not dead (g-115-12841)."
                    )
                else:
                    live_reason = (
                        f"foreign-session HELD PAST GRACE: age {age_m} >= "
                        f"{args.foreign_sid_grace_minutes}m, but the body carrier for "
                        f"sid={claimed_by_sid[:8]} is fresh "
                        f"({carrier_ev.get('carrier_age_minutes')}m <= "
                        f"{args.carrier_fresh_minutes}m) on host "
                        f"{carrier_ev.get('carrier_host')} — the holder is ALIVE on "
                        f"another box (g-306-208)."
                    )
            else:
                # No fresh carrier — ask the holder's own transcript on THIS box
                # (2026-08-30). Since  (2026-08-28) a worker DOES refresh
                # its carrier mid-unit, so reaching here means the carrier never
                # got to the store (push failure, pre- code, or no bound
                # session dir) — not that workers write no carrier. A dead
                # session's transcript simply stops. `absent` (holder on another
                # box) and `unreadable` change nothing — this probe can only KEEP.
                holder = _holder_transcript_verdict(
                    claimed_by_sid, args.holder_fresh_minutes, now)
                summary["holder_checks"] += 1
                record["holder_transcript"] = holder
                if holder["verdict"] == "alive":
                    live_by = "transcript"
                    live_reason = (
                        f"foreign-session HELD PAST GRACE: no fresh body carrier for "
                        f"sid={claimed_by_sid[:8]}, but its {holder.get('source')} "
                        f"transcript on this box has an assistant turn "
                        f"{holder.get('age_minutes')}m old (<= "
                        f"{args.holder_fresh_minutes}m) — the holder is ALIVE here."
                    )
            if live_by:
                # Claim take-back change 1: alive is a fact about the SESSION; the
                # claim stays only with evidence the session is on THIS goal.
                ev = _hold_evidence(goal_id, claimed_by_sid, claimed_at_iso)
                record["goal_evidence"] = ev
                summary["goal_evidence_checks"] += 1
                if ev["kind"] != "none":
                    record["verdict"] = "kept"
                    record["reason"] = (live_reason + " "
                                        + _evidence_sentence(ev, goal_id, claimed_by_sid))
                    summary["kept"] += 1
                    summary["skipped_foreign_sid"] += 1
                    if live_by == "carrier":
                        summary["kept_live_carrier"] += 1
                        if carrier_ev.get("held_by_block"):
                            summary["kept_recorded_block"] += 1
                    else:
                        summary["kept_live_holder"] += 1
                    summary[{"row": "kept_goal_row", "reducer-row": "kept_goal_row",
                             "board": "kept_goal_board"}.get(
                                 ev["kind"], "kept_evidence_unreadable")] += 1
                    summary["stranded"].append(record)
                    continue
                # Alive, but nothing shows it on this goal: release it like a dead
                # holder's, through the same gates below. The holder can re-claim.
                record["holder_alive_not_on_goal"] = True
                summary["live_not_on_goal"] += 1
                row_said = (f"its in_flight_bodies row names {ev['row_goal']}"
                            if ev.get("row_goal") else
                            "it has no in_flight_bodies row")
                if ev.get("reducer_goal") == goal_id:
                    row_said += (f"; the reducer in_flight row names {goal_id} but "
                                 f"was stamped {ev.get('reducer_gap_minutes')}m from "
                                 f"the claim, so another claim event wrote it")
                record["reason"] = (
                    f"foreign-session ALIVE BUT NOT ON THIS GOAL: age {age_m} >= "
                    f"{args.foreign_sid_grace_minutes}m; the holder sid="
                    f"{claimed_by_sid[:8]} reads alive (its {live_by}), but nothing "
                    f"shows it working {goal_id}: {row_said}, and no coordination "
                    f"post in the last {args.progress_window_hours:g}h tags "
                    f"{goal_id} or names it next to a pull-request reference (claim "
                    f"and release posts do not count)"
                )
            # Not kept here — proceed exactly as before. The evidence stays on
            # the record so the release is explainable after the fact, and so a
            # reader can tell a genuinely-dead holder (stale) from a carrier that
            # never arrived (absent) without re-running anything.
            record["foreign_sid_grace_expired"] = True
        else:
            # OWN session (or an unstamped claim). Nothing in the diary between
            # claim and close is normal (), so "no diary rows" cannot
            # mean abandoned on its own. team-state in_flight is stamped at
            # claim and overwritten by the NEXT claim: while it still names
            # this goal, this session is mid-execution (an autocompact resume —
            # the sweep released  26 min into a live execution that
            # way, 2026-08-18); once a later claim has replaced it, the goal
            # was left behind and the original  release applies.
            if live_in_flight_ids is None:
                live_in_flight_ids = _read_all_in_flight_goal_ids()
            if goal_id in live_in_flight_ids:
                record["verdict"] = "kept"
                record["reason"] = (
                    f"own-session mid-execution: team-state in_flight still "
                    f"names {goal_id}, so this session is executing it (no "
                    f"diary row is expected before close — g-115-6677)."
                )
                summary["kept"] += 1
                summary["kept_own_in_flight"] += 1
                summary["stranded"].append(record)
                continue
            # : a worker Body's live claim reaches this branch too. A
            # run whose MIND_SID is unset (the injecting hook fails open on a
            # timeout, _local_sid) sends EVERY claim here, and so does a holder
            # sid equal to ours (a delegate runs on its parent's sid, rb-102393).
            # in_flight above holds reducer rows only; a worker writes
            # in_flight_bodies, so a Body mid-unit read as abandoned: 2026-12-01
            # 01:52 a zakcode Body's 271-minute claim went back with a release
            # post naming no liveness check. Apply the hold the goal selector and
            # the claim endpoint apply (gates/body_hold.py): the holder's own
            # carrier fresh-correct AND its row naming THIS goal. A dead Body's
            # carrier goes stale, so this keep cannot freeze a claim (rb-9759).
            if claimed_by_sid:
                summary["own_body_hold_checks"] += 1
                summary["carrier_checks"] += 1
                carrier_verdict, carrier_ev = _carrier_verdict_memoized(
                    claimed_by_sid, args.carrier_fresh_minutes
                )
                record["body_carrier"] = {"verdict": carrier_verdict, **carrier_ev}
                if carrier_verdict == "fresh-correct":
                    ev = _hold_evidence(goal_id, claimed_by_sid, claimed_at_iso)
                    if ev["kind"] in ("row", "reducer-row"):
                        record["goal_evidence"] = ev
                        record["verdict"] = "kept"
                        record["reason"] = (
                            f"own-branch body hold: this run could not judge "
                            f"sid={claimed_by_sid[:8]} as another session (its own "
                            f"sid is {(local_sid or 'unset')[:8]}), but that Body's "
                            f"carrier is fresh ({carrier_ev.get('carrier_age_minutes')}m "
                            f"<= {args.carrier_fresh_minutes}m on host "
                            f"{carrier_ev.get('carrier_host')}). "
                            + _evidence_sentence(ev, goal_id, claimed_by_sid)
                        )
                        summary["kept"] += 1
                        summary["kept_own_body_hold"] += 1
                        summary["stranded"].append(record)
                        continue

        # : bg-pending guard (mirrors stop-hook Gate 2.5). A claim
        # that looks stranded may be legitimately paused awaiting REGISTERED
        # background work (OS jobs / Claude sub-agents). Skip the release; the
        # next sweep after the bg work completes re-evaluates. rb-1533's
        # phase-4 diary marker covers the harness-bg-task case separately.
        if bg_pending is None:
            bg_pending = _has_pending_background_work(agent)
        if bg_pending:
            record["verdict"] = "kept"
            record["reason"] = ("stranded-skip-bg: agent has pending background "
                                "work (pending-agents/background-jobs "
                                "has-pending) — g-115-1925")
            summary["kept"] += 1
            summary["skipped_bg"] += 1
            summary["stranded"].append(record)
            continue

        # --- store-of-record diary check () -------------------------
        # THE LAST GATE BEFORE RELEASE. Every check above decided "stranded"
        # partly on `has_recent_diary`, which is a BOX-LOCAL read — and
        # execution-diary.jsonl is `sync_tier: continuity`, so a peer Body's
        # entries live in S3 and are simply ABSENT here until this box pulls
        # (guard-980). Cache-cold therefore reads as "no work is happening" and
        # this branch releases a LIVE worker's claim.
        #
        # PAID HERE, ONCE, ON THE DESTRUCTIVE BRANCH ONLY. The population that
        # reaches this line is already tiny — local diary miss AND past the
        # stale threshold AND past the foreign-sid, carrier and bg guards — so
        # the cost is one authoritative read per actual release candidate, not
        # one per claimed goal per iteration.
        #
        # RUNS IN DRY-RUN TOO, deliberately. An agent reads dry-run output to
        # decide whether a release is safe; a dry run reporting "stranded"
        # where --apply would report "kept" is the wrong kind of disagreement.
        #
        # SELF-SCOPED, and that is correct here rather than an oversight: this
        # loop's population comes from `_query_claimed_goals(agent)`, so every
        # goal in it is claimed BY this agent. The live holder is this Mind on
        # another box, and both Bodies write the SAME per-agent diary path — so
        # this agent's diary IS the store of record for this population. The
        # no-claim world branch below is the one that needs a fleet scope, for
        # the opposite reason ( F-002).
        if holder_ended:
            auth_hit = False  # per-agent rows are not this ended run's work ()
        else:
            auth_hit, auth_prov, auth_detail = _authoritative_diary_probe(
                agent, goal_id, claimed_at_iso, fleet=False)
            _record_auth_check(summary, record, auth_hit, auth_prov, auth_detail)
        if auth_hit:
            record["verdict"] = "kept"
            record["reason"] = (
                f"CACHE-COLD FALSE STRAND: the box-local diary showed no entry "
                f"for {goal_id} after {claimed_at_iso}, but the STORE OF RECORD "
                f"does. A live worker — this agent on another box — holds this "
                f"claim and its entries had not synced here yet. Releasing a "
                f"live worker's claim is the destructive direction this check "
                f"exists to stop (g-306-193 / guard-980)."
            )
            summary["kept"] += 1
            summary["kept_authoritative_diary"] += 1
            summary["stranded"].append(record)
            continue

        # --- holder's Body diary carrier () -----------------------
        # The read above can miss a worker Body's rows: from a box without the
        # runner claim they reach the store only through its carrier
        # (). Read the carrier of the sid on THIS claim, bounded to
        # the foreign-session grace.
        if claimed_by_sid:
            since = max(claimed_at, now - foreign_grace)
            carried = _holder_carrier_diary_probe(
                agent, claimed_by_sid, goal_id, since.isoformat())
            record["holder_diary_carrier"] = carried
            summary["holder_carrier_diary_checks"] += 1
            if carried["hit"]:
                record["verdict"] = "kept"
                record["reason"] = (
                    f"HOLDER DIARY CARRIER: world/body-diaries/{agent}/"
                    f"{claimed_by_sid}.jsonl holds an execution-diary row for "
                    f"{goal_id} at {carried['row_ts']} ({carried['provenance']} "
                    f"read), newer than claimed_at and within the "
                    f"{args.foreign_sid_grace_minutes}m foreign-session grace. "
                    f"From a box without the runner claim, a worker Body's rows "
                    f"reach the store only through this carrier (g-306-555, "
                    f"g-115-16300)."
                )
                summary["kept"] += 1
                summary["kept_holder_diary_carrier"] += 1
                summary["stranded"].append(record)
                continue

        # --- completed-not-closed guard () -------------------------
        # THE LAST GATE, deliberately after every liveness check above: those
        # ask "is anyone working on this NOW", this asks "did the work already
        # HAPPEN". A finished worker Body is correctly idle, so it passes every
        # liveness gate as abandoned. Runs in dry-run too, for the same reason
        # the authoritative diary check does — a dry run that disagrees with
        # --apply is the wrong kind of disagreement.
        if _apply_completion_guard(record, summary, goal_id, source,
                                   args.completion_note_min_chars):
            continue

        if args.apply:
            # Observability (): --apply is destructive, and a
            # follow-up dry-run reports 0 stranded — so WHICH claim was
            # released is unrecoverable from the sweep alone. Emit the
            # PRE-mutation record to stderr FIRST: stdout carries only the
            # post-hoc summary, and stderr still lands in the loop's captured
            # output even if the release dies mid-write.
            print(f"[stranded-claim-sweep] RELEASING "
                  f"{json.dumps(record, ensure_ascii=False)}", file=sys.stderr)
            rel = _release_goal(goal_id, source, entry.get("status"))
            record["release_result"] = rel
            if rel.get("ok"):
                clear = _clear_team_in_flight(agent, goal_id)
                record["team_state_clear"] = clear
                #  leg 1: count this goal's earlier sweep releases BEFORE this one
                # is announced: a board read made after the announce counts the post just
                # made. The release has landed, so the read decides nothing about it.
                prior = _count_prior_releases(goal_id, source)
                # guard-1610: the release is not complete until the fleet can
                # SEE it. Fires after the queue writes land, so a board failure
                # can never leave a goal released-but-still-claimed.
                ann = _announce_release(goal_id, source, agent, record)
                record["board_announce"] = ann
                if ann.get("error"):
                    print(f"[stranded-claim-sweep] ANNOUNCE-FAILED {goal_id}: "
                          f"{ann['error']} — the goal IS released; the board "
                          f"post is not. Post it by hand (guard-1610).",
                          file=sys.stderr)
                #  leg 1: ONE finding (not one per release) when this goal
                # was already released in the last 24 h. `prior` was counted above,
                # before the announce. Fail-open: nothing here can undo the release.
                _report_repeat_release(goal_id, source, agent, record, prior)
                summary["released"] += 1
                record["verdict"] = "released"
            elif rel.get("status_changed"):
                # : the status changed after the scan (the goal
                # closed, or someone else moved it), so the release did not
                # return it to the pool. No team-state clear and no announce;
                # and it is not kept for a retry, since the goal no longer
                # matches the scan.
                print(f"[stranded-claim-sweep] STATUS-CHANGED-AFTER-SCAN "
                      f"{goal_id}: {rel.get('detail') or rel.get('error')}",
                      file=sys.stderr)
                summary["status_changed_after_scan"] += 1
                record["verdict"] = "status-changed-after-scan"
            else:
                summary["kept"] += 1
                record["verdict"] = "release-failed"

        summary["stranded"].append(record)

    # : second shape — in-progress goals with NO claimed_by
    # (structurally invisible to the claimed_by==agent query above).
    # : third shape — the same scan over the WORLD source (a
    # release-without-status-reset or a death between the two writes leaves
    # world orphans too; 3 observed 2026-07-16). World entries carry one
    # extra guard: a goal named by ANY agent's team-state in_flight is kept.
    no_claim = _query_inprogress_no_claim(agent, "agent") \
        + _query_inprogress_no_claim(agent, "world")
    summary["scanned_no_claim"] = len(no_claim)
    # Lazily fetched on the first world-source candidate (cheap single read;
    # skipped entirely when no world orphans exist).
    live_in_flight: Optional[set] = None
    # : in a Mind with a body, a diary line from before this run began keeps nothing.
    # Measured 2026-12-22: one run left its only goal of substance in-progress with no claim and
    # wrote a line about it as it stopped; the next run read that line at each of three sweeps and
    # was never offered the goal. Such a Mind runs one session at a time, so the line's writer is
    # gone. The fleet keeps the old test (None): there the line can come from this agent's other
    # session on another box, still at work, and releasing its goal is the costly direction.
    run_began = (body_manners._run_started(agent_dir(agent))
                 if body_manners.body_present() else None)
    for entry in no_claim:
        goal_id = entry.get("goal_id", "")
        asp_id = entry.get("asp_id", "")
        source = entry.get("source", "agent")
        title = entry.get("title", "")
        lm_iso = entry.get("last_modified")
        if not goal_id or not asp_id:
            continue

        if not lm_iso or not isinstance(lm_iso, str):
            summary["stranded"].append({
                "goal_id": goal_id, "asp_id": asp_id, "source": source,
                "title": title, "shape": "no-claim", "verdict": "kept",
                "reason": "last_modified missing/unreadable — cannot age; "
                          "release manually if persistent",
            })
            summary["kept"] += 1
            continue

        lm = _parse_iso(lm_iso)
        if lm is None:
            summary["stranded"].append({
                "goal_id": goal_id, "asp_id": asp_id, "source": source,
                "title": title, "shape": "no-claim", "verdict": "kept",
                "reason": f"last_modified unparseable ({lm_iso!r})",
            })
            summary["kept"] += 1
            continue

        since_iso = run_began.isoformat() if run_began and run_began > lm else lm_iso
        has_recent_diary = _diary_has_entry_after(agent, goal_id, since_iso)
        age = now - lm

        if has_recent_diary:
            summary["kept"] += 1
            continue  # work is happening — not stranded

        if age < stale_threshold:
            # Also covers a NEGATIVE age from a cross-box future stamp
            # ( TZ skew) — keep is the safe direction there.
            summary["kept"] += 1
            continue  # too fresh — race / mid-transition window

        record = {
            "goal_id": goal_id, "asp_id": asp_id, "source": source,
            "title": title, "shape": "no-claim",
            "last_modified": lm_iso,
            "age_minutes": round(age.total_seconds() / 60.0, 2),
            "verdict": "stranded",
            "reason": "in-progress with no claimed_by, no diary entry after "
                      "last_modified AND age >= stale threshold",
        }

        # : chat-goal lane hold. An interactive session files its goal
        # in-progress with no claim (chat-goal-protocol-digest.md leg 1) and works
        # it from the chat, so this shape is expected for the life of the session.
        # Kept for INTERACTIVE_HOLD_MINUTES from last_modified; past that, a
        # session that died without closing has its goal released as before.
        if entry.get("chat_goal") and age < dt.timedelta(minutes=INTERACTIVE_HOLD_MINUTES):
            record["verdict"] = "kept"
            record["reason"] = ("chat-goal lane: filed in-progress by an interactive "
                                "session that works it without a claim; held "
                                f"{INTERACTIVE_HOLD_MINUTES} min from last_modified "
                                "(g-353-13674)")
            summary["kept"] += 1
            summary["stranded"].append(record)
            continue

        # : shared-queue guard — a world goal a peer is live on
        # (in_flight names it) is kept even though its claim record is gone;
        # flipping would yank the goal mid-execution. Agent-source goals are
        # private (no peer can be live on them) — guard skipped.
        if source == "world":
            if live_in_flight is None:
                live_in_flight = _read_all_in_flight_goal_ids()
            if goal_id in live_in_flight:
                record["verdict"] = "kept"
                record["reason"] = ("no-claim but a live team-state in_flight "
                                    "names this goal — peer mid-execution, "
                                    "claim record lost (g-115-2417)")
                summary["kept"] += 1
                summary["stranded"].append(record)
                continue

        # : bg-pending guard (mirrors the claimed-path guard above /
        # stop-hook Gate 2.5). A no-claim in-progress goal can be bg-paused too.
        if bg_pending is None:
            bg_pending = _has_pending_background_work(agent)
        if bg_pending:
            record["verdict"] = "kept"
            record["reason"] = ("stranded-skip-bg: agent has pending background "
                                "work (pending-agents/background-jobs "
                                "has-pending) — g-115-1925")
            summary["kept"] += 1
            summary["skipped_bg"] += 1
            summary["stranded"].append(record)
            continue

        # --- store-of-record diary check () -------------------------
        # Same gate as the claimed path above, on this path's own timestamp
        # (last_modified rather than claimed_at). This shape has NO claimed_by,
        # so the foreign-sid and carrier guards never run for it — the local
        # diary read is an even larger share of the evidence here, which makes
        # the authoritative confirmation more load-bearing, not less.
        #
        # FLEET-SCOPED ON WORLD, SELF-SCOPED ON AGENT ( F-002), which
        # is the same split the in_flight guard 30 lines up already makes and
        # for the same reason. Agent-source goals are private, so this agent's
        # diary is the store of record for them. World-source goals are not:
        # `_query_inprogress_no_claim` ignores its `agent` argument entirely, so
        # this loop enumerates in-progress world goals ANY fleet member may be
        # mid-execution on, and asking only this agent's diary answers a
        # question about the wrong agent. Until this split existed the branch
        # probed only self while the comment above claimed the check was "more
        # load-bearing" here — measured 4/4 on live peer-held goals, the
        # self-scoped probe returned `hit=False, provenance=authoritative`: a
        # CONFIDENT miss licensing the flip of work a partner was doing.
        auth_hit, auth_prov, auth_detail = _authoritative_diary_probe(
            agent, goal_id, since_iso, fleet=(source == "world"))
        _record_auth_check(summary, record, auth_hit, auth_prov, auth_detail)
        if auth_hit:
            record["verdict"] = "kept"
            record["reason"] = (
                f"CACHE-COLD FALSE STRAND: the box-local diary showed no entry "
                f"for {goal_id} after {since_iso}, but the STORE OF RECORD does — "
                f"a live worker is mid-execution and its entries had not synced "
                f"to this box yet (g-306-193 / guard-980). Holder per the "
                f"store of record: {auth_detail.get('hit_agent') or 'unknown'} "
                f"(probe scope: {auth_detail.get('scope')})."
            )
            summary["kept"] += 1
            summary["kept_authoritative_diary"] += 1
            summary["stranded"].append(record)
            continue

        # --- completed-not-closed guard () -------------------------
        # Same gate as the claimed path, for the same reason. A goal whose
        # claim record was stripped is not less finished than one that kept it,
        # and this branch's flip is equally destructive: it rewrites
        # in-progress -> pending, which is exactly what promotes finished work
        # to the top of the scorer.
        if _apply_completion_guard(record, summary, goal_id, source,
                                   args.completion_note_min_chars):
            continue

        if args.apply:
            # Observability () — same rationale as the claimed path.
            print(f"[stranded-claim-sweep] FLIPPING "
                  f"{json.dumps(record, ensure_ascii=False)}", file=sys.stderr)
            res = _flip_pending_no_claim(goal_id, source, entry.get("status"))
            record["flip_result"] = res
            if res.get("ok"):
                #  leg 1: counted BEFORE the announce, as on the claimed path.
                prior = _count_prior_releases(goal_id, source)
                # guard-1610 — same obligation, weaker pairing. The claim
                # record is gone, so this post is informational rather than
                # lien-clearing (see _announce_release "PAIRING"); the
                # visibility half is what it buys.
                ann = _announce_release(goal_id, source, agent, record)
                record["board_announce"] = ann
                if ann.get("error"):
                    print(f"[stranded-claim-sweep] ANNOUNCE-FAILED {goal_id}: "
                          f"{ann['error']} — the goal IS flipped to pending; "
                          f"the board post is not. Post it by hand "
                          f"(guard-1610).", file=sys.stderr)
                #  leg 1: repeat-release finding, same as the claimed path
                # (a no-claim flip is still a release of the goal).
                _report_repeat_release(goal_id, source, agent, record, prior)
                summary["released"] += 1
                record["verdict"] = "released"
            elif res.get("status_changed"):
                #  — same as the claimed path: the status changed
                # after the scan, so nothing is announced and nothing is kept.
                print(f"[stranded-claim-sweep] STATUS-CHANGED-AFTER-SCAN "
                      f"{goal_id}: {res.get('detail') or res.get('error')}",
                      file=sys.stderr)
                summary["status_changed_after_scan"] += 1
                record["verdict"] = "status-changed-after-scan"
            else:
                summary["kept"] += 1
                record["verdict"] = "release-failed"

        summary["stranded"].append(record)

    # --- body-row reaper () -------------------------------------
    # The body-keyed sibling of everything above. Runs unconditionally so its
    # paired counters are always published (a reader must be able to tell "no
    # orphans" from "leg never ran"); mutates only under --apply, exactly like
    # the claim legs. Wrapped because a sweep that already did its primary job
    # must not exit non-zero over an optional leg.
    try:
        summary["body_row_reaper"] = _reap_stale_body_rows(
            agent=agent,
            self_sid=local_sid,
            stale_minutes=args.reap_stale_minutes,
            apply_changes=args.apply,
        )
    except Exception as exc:  # noqa: BLE001
        summary["body_row_reaper"] = {
            "errors": [f"leg-failed: {type(exc).__name__}: {exc}"],
        }

    # --- parked in-progress detector (fourth shape, 2026-08-21) -----------
    # in-progress + defer_reason: deliberately parked mid-execution, invisible
    # to BOTH selector surfaces with no timeout (see _query_parked_inprogress).
    # DETECT-ONLY — reports identically under dry-run and --apply; conversion
    # is the reader's call. Wrapped like the body-row reaper: an optional leg
    # must never fail the sweep, and the paired counter is always published so
    # a reader can tell "no parks" from "leg never ran".
    try:
        parked = (_query_parked_inprogress("agent")
                  + _query_parked_inprogress("world"))
        summary["parked_in_progress"] = parked
        summary["parked_in_progress_count"] = len(parked)
    except Exception as exc:  # noqa: BLE001
        summary["parked_in_progress"] = []
        summary["parked_in_progress_count"] = 0
        summary["parked_in_progress_error"] = (
            f"leg-failed: {type(exc).__name__}: {exc}")

    print(json.dumps(summary, indent=2, ensure_ascii=False))

    # Point the reader at the triage lane at the exact moment this population is
    # computed (). These goals are KEPT deliberately -- finished work
    # held by a Body that then died -- and the count alone has never been enough
    # to act on: it sits inside a large JSON summary with no next step, so 260
    # finished goals accumulated over ~7 days with nobody closing them.
    #
    # stderr, and AFTER the stdout JSON above, so this can never corrupt the
    # machine-readable output that other consumers parse.
    _held = summary.get("kept_completed_not_closed") or 0
    if _held:
        print(
            f"[stranded-claim-sweep] {_held} goal(s) KEPT as "
            f"completed-not-closed: finished work whose holder may be gone. "
            f"This is not a backlog of unread records -- nothing closes them "
            f"but the reducer. To triage:\n"
            f"    bash core/scripts/completed-not-closed-triage.sh\n"
            f"  (report-only; it has no --apply and cannot change claim state)",
            file=sys.stderr,
        )
    _parked = summary.get("parked_in_progress_count") or 0
    if _parked:
        print(
            f"[stranded-claim-sweep] {_parked} goal(s) PARKED in-progress "
            f"(status in-progress + defer_reason set): invisible to BOTH "
            f"selector surfaces — never a candidate, never classified "
            f"blocked — with no timeout. Convert each to the sanctioned "
            f"shape: status->pending plus blocked_by:[<dep>] when the defer "
            f"names a dependency (auto-releases when the dep completes), "
            f"else pending with the defer kept. This sweep never converts "
            f"(detect-only leg).",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
