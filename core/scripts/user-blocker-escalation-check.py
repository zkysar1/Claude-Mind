#!/usr/bin/env python3
"""User-Blocker Escalation — the delivery-channel sibling of the aged-blocker family ().

Scan the world + agent goal queues for non-terminal goals that carry `user` in
`participants` OR a live `human_blocked:` defer (the second leg, g-115-9894 — see
main) and DELIVER ONE DIGEST EMAIL TO THE USER ON A FIXED CADENCE
(`user_blocker_escalation.cadence_hours`, default 72) — plus one
coordination-board record per digest that doubles as the shared schedule marker.

THE CADENCE IS A SCHEDULE, NOT A THRESHOLD (D2, g-115-4963 / g-115-4903)
-----------------------------------------------------------------------
Until 2026-08-08 this script fired whenever a goal CROSSED an age threshold
(`escalate_hours`, 48). The user replaced that by directive, verbatim: "I really
like the idea of once a week, but it may be too long. MAybe every 3 days?" — and
the stated reason is the whole design constraint: "Predictable is usually less
stressful than rare."

So the trigger is now THE CLOCK SINCE THE LAST DIGEST, and nothing else. Goal age
no longer gates membership at all; it is rendered per item because the reader
wants it, and it orders the list. Re-introducing ANY age predicate on membership
rebuilds the unpredictable ping in slower clothing, which is the specific failure
the directive names.

Two consequences that are easy to get wrong, both load-bearing:

  - THE PER-GOAL COOLDOWN IS GONE, deliberately. Under a schedule it would be
    actively harmful: a goal escalated in digest N would be suppressed from
    digest N+1 while STILL waiting on the user, so the list would drain toward
    empty and the all-clear below would fire while real work sat blocked. That
    converts a comfort signal into a false one. The SCHEDULE is the rate limit;
    one rate limiter, not two (communication-clarity rule 5). The user expects a
    set each time: "if we switch to every 3 days, then I presume there will be a
    set of these goals."
  - AN UNCOMPUTABLE AGE NO LONGER DISQUALIFIES. With no threshold there is
    nothing for a null age to fail, so those goals are now IN the digest with the
    age line saying so. This retires the g-115-4084 hole for this lane at the
    root rather than by naming it: 16 of 796 open world goals carry no
    created_at, 3 of them HIGH.

AN EMPTY LIST IS A SEND, NOT A SKIP (D3, same directive)
--------------------------------------------------------
VERBATIM: "And yes, I do like this, it would give me comfort". When the list is
empty the script sends the SHORT all-clear. This is a deliberate reversal of the
no-news-is-good-news default — the user has said silence is worse for them, so
the quiet case is the one that must still arrive.

This is the branch that silently regresses: every instinct in a sweep script says
"nothing to report, return early", and the regression is invisible because a
skipped send and a healthy quiet week produce the same empty inbox. `main` has no
`if batch:` guard around delivery for exactly that reason, and
`test_empty_list_sends_an_all_clear_not_a_noop` exists to keep one from
reappearing.

NOT BUILT, BY DIRECTIVE (D4): reply-to-close, or any per-item reply affordance.
VERBATIM: "No, I do not want this, because I want more than one goal per email".
The batch is designed around MANY goals per email; do not narrow it toward one.

WHY THIS EXISTS (the hole g-115-3926 measured, and why no sibling closes it)
---------------------------------------------------------------------------
Three escalators already sweep aged work: `dependency-timeout-check.py`
(blocked_by edges), `handoff-aging-check.py` (cross-agent handoff_to), and
`inbox-alert-age-check.py` (alert-derived Unblocks by origin_signal prefix).
Each is individually correct. EVERY ONE OF THEM POSTS TO THE COORDINATION
BOARD, which is agent-to-agent.

That is structurally incapable of discharging a goal whose blocking condition is
a HUMAN PHYSICAL ACTION: no agent reading the board can perform it. Measured
2026-07-29 — g-326-70 (HIGH, participants [agent, user], blocking g-326-63 and
g-250-227 under a ship-gate milestone) accumulated 10+ board posts from two
agents in one day while `proactive_escalation_log` stayed EMPTY and the user was
never told. The first user-facing notice that day was hand-written by an agent
that happened to pick the goal. Had it not, the block would have kept sitting.

The sibling sweeps miss it for reasons that are each correct in isolation:
  - 0.5b.1b matches an origin_signal prefix; this goal's is `unblock:g-326-63`
  - 0.5b.2  walks blocked_by edges; a physical human action has no goal-id to
            depend on, so there is no edge
  - 0.5b.2b matches handoff_to; unset on a human-blocked goal
This is the guard-1802 / guard-1890 family: a union of predicates strictly
narrower than the population, where every sweep reports clean forever.

DESIGN — family-conformant except where the family IS the defect (rb-5784)
-------------------------------------------------------------------------
A lone non-conforming member is a likelier defect shape than a family-wide
design error, so this script copies the siblings wherever they agree:

  - POPULATION: imported, never re-derived. `_find_user_participant_goals` from
    `audit-user-to-agent.py` is the single source of truth for "non-terminal
    goal carrying user" and its predicate was already widened from
    `participants == ["user"]` to `"user" in participants` (the guard-1802 fix;
    the narrow form had a live candidate set of ZERO against 28 real goals).
    Duplicating it here would re-open exactly that hole on a second predicate.
    The defer leg is imported the same way, from lane H's `is_live_human_blocked`.
  - COOLDOWN: shared + durable board scan, copied from handoff-aging-check.py
    (g-115-1531). The escalation's board record IS the cooldown record — one
    artifact, no ledger to keep in sync (communication-clarity rule 5). This
    replaces per-agent WM `proactive_escalation_log`, which had two
    production-confirmed bugs: N-agent duplication (6 agents each kept their own
    log and all escalated the same item — ~30 posts for ~7 handoffs on
    2026-06-18) and non-durability (a WM reset wiped it and re-fired).
  - FAIL-OPEN at every layer, exit 0 always. Delivery is ADDITIVE, never a
    destructive mutation, so a half-view means fewer escalations this run,
    recoverable next sweep. Aborting the precheck would be strictly worse.

  - DELIVERY: **email, not a board post.** This is the deliberate divergence and
    the entire point of the script. The actionable party is the human.

Two things the delivery path must get right, both load-bearing:

  1. CATEGORY MUST BE `blocker`. notify-user Step 1.5 runs an approval-request
     gate that refuses sends whose text asks the user to do something the agent
     could do itself. This population asks the user to act BY CONSTRUCTION, so an
     `info`/`update` send would trip that gate and be refused — silently
     reproducing the exact silence this script exists to fix. `blocker` is
     exempt (it is a status report about a real block, and it routes through
     CREATE_BLOCKER's capability gate at creation instead). `blocker` also
     selects the SendErrorAlert shape, so email-send.sh needs `--error`.
  2. TRUE PARKS ARE REPORTED, NOT ESCALATED — and a park is a ROUTING SHAPE,
     not a provenance. A goal that is `participants:['user']` ONLY *and* carries
     a deliberate-routing origin_signal (asp-314's park, "DO-NOT-TOUCH") is
     counted and labelled but never emailed; emailing it would nag the user
     about a choice they made on purpose. Tagged rather than dropped, because a
     silent skip is indistinguishable from a clean sweep, which is the failure
     this whole lane exists to correct.

     THIS TESTED `deliberate` ALONE UNTIL 2026-08-21 (g-115-6991), which is the
     WRONG FIELD: origin_signal is provenance (who asked for the WORK),
     participants is routing (who the work is waiting ON). A goal carries
     origin_signal=user_directive precisely BECAUSE the principal asked for it,
     so the filter was positively correlated with importance — the strongest
     claim on the user's attention had become the suppression criterion, and the
     digest reported itself clean throughout. Measured on this deployment at fix
     time: 39 candidates, 11 suppressed, of which 10 were `['agent','user']`
     goals wrongly hidden (5 HIGH, including an unanswered direct question from
     the principal about a RETURNED federal form). Only 1 was a real park.

     NOTE THE SAME TAG IS STILL CORRECT NEXT DOOR, and the asymmetry is the
     lesson rather than an inconsistency: audit-user-to-agent.py's drop lane
     refuses to remove `user` from ANY deliberate goal (verdict "deliberate",
     never touch). That guards a MUTATION — dropping the human is a one-way door
     — where refusing on provenance is right. This guards a NOTIFICATION, where
     refusing on provenance silences the user's own request. One tag, two
     consumers, opposite correct predicates.

  3. THE SECOND LEG HAS ITS OWN PARK FAMILY, AND IT IS NOT REACHABLE THROUGH
     ITEM 2 (g-353-102). Item 2 reads `shape == "user-only" and deliberate`, both
     off the CANDIDATE. The second leg (item below) appends every member with
     `deliberate: False` HARDCODED, so a goal the owner explicitly parked through
     a `human_blocked:` defer could not hit that branch by construction and was
     emailed every cadence. Measured 2026-09-15 (bravo): 4 of 9 second-leg
     members were owner-decided parks, one carrying the owner's verbatim "Do not
     re-ask, re-file or re-email" (board msg-20260902-231119-alpha-599).
     Re-derived on the live queue 2026-09-16 (echo): 10 members, same 4
     parks, the new member a genuine ask.

     THE EXEMPTION IS A DECLARED MARKER — `[owner-decided: <record-id>]` inside
     the defer — read through `gates/owner_decided_park.py`, which
     `completion_digest.py` imports too. Never a prose match: guard-4015 measured
     that an exemption harvested from free text fails as a silent MISS that
     DISABLES the protection. And unlike item 2 it tests the GOAL, not the
     candidate, so it still holds when a leg-1 scan exception re-admits a park
     through the second leg (bravo's fresh-eyes finding
     msg-20260915-092345-bravo-7135). Every failure of the predicate emails the
     goal, so this exemption fails toward telling the owner.

Called by aspirations-precheck. Dry-run by default; --apply to actually send.

Usage:
    py -3 user-blocker-escalation-check.py [--apply] [--cadence-hours N]
                                           [--agent <name>]                # default $MIND_AGENT
                                           [--board-escalation-log <path>] # tests only
                                           [--no-board] [--no-email]       # tests only
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_ROOT = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_ROOT.parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # guard-580: never hand-author a bare "bash" argv[0]

# The owner-decided park exemption (). Imported, never re-derived —
# completion_digest.py reads the SAME predicate, and two correct-looking copies
# of one exemption set is guard-4015's measured corollary (guard-2275).
#
# GUARDED because this module's whole posture is fail-open + exit 0 (see the
# docstring's FAIL-OPEN bullet). A bare module-level import that raised would
# kill the digest entirely, which is a fail-CLOSED on DELIVERY — strictly worse
# than the problem the exemption solves. On failure the fallback returns None
# for every goal, i.e. everything is emailed, and `owner_decided_predicate_loaded`
# in the JSON makes the degraded sweep visible instead of silent — the same
# shape as `human_blocked_predicate_loaded` next door.
try:
    from gates.owner_decided_park import owner_decided_ref
    _OWNER_DECIDED_LOADED = True
except Exception as _exc:  # noqa: BLE001
    sys.stderr.write(
        "user-blocker-escalation: could not import gates.owner_decided_park (%s) — "
        "fail-open, owner-decided parks will be EMAILED this sweep\n" % (_exc,))

    def owner_decided_ref(goal):  # type: ignore[misc]
        return None

    _OWNER_DECIDED_LOADED = False

# The owner-reply pointer (): a goal the owner's filed reply already answers is
# left off the digest instead of asked again (the 2026-11-09 re-ask of three questions 11 h
# after the owner answered). Imported, never re-derived: the drain's writer and every
# reader share ONE module (guard-2275). GUARDED like the park import above, for the same
# reason: on failure the fallback returns None for every goal, i.e. everything is LISTED,
# and `owner_reply_predicate_loaded` in the JSON makes the degraded sweep visible.
try:
    from gates.owner_reply_filed import owner_reply_ref
    _OWNER_REPLY_LOADED = True
except Exception as _exc:  # noqa: BLE001
    sys.stderr.write(
        "user-blocker-escalation: could not import gates.owner_reply_filed (%s) — "
        "fail-open, goals with a filed owner reply will be LISTED this sweep\n" % (_exc,))

    def owner_reply_ref(goal):  # type: ignore[misc]
        return None

    _OWNER_REPLY_LOADED = False

DEFAULT_CADENCE_HOURS = 72.0  # D2: every 3 days, fixed schedule
BOARD_TAG = "user-blocker-escalated"   # kept so existing peer greps still match
DIGEST_TAG = "user-digest-sent"        # the schedule marker — see _read_last_digest_age
# Bound on how many goal ids ride along as board tags. The ids are also in the
# post BODY (unbounded), so this caps tag sprawl without dropping information.
MAX_TAGGED_GOAL_IDS = 25


def _load_population_predicate():
    """Import `_find_user_participant_goals` from audit-user-to-agent.py.

    The filename is hyphenated so a plain import cannot reach it; loading via
    spec_from_file_location is established house pattern here (anchor-tripwire,
    guardrail-check, bare-bash-authoring-gate and others do the same).

    Importing rather than re-implementing is deliberate: that function IS the
    single source of truth for this population, and a second copy of the
    predicate is precisely how guard-1802's narrow-predicate hole appeared in
    the first place.

    FAIL-OPEN: returns None if unavailable, and the caller degrades to an empty
    candidate set with a stderr note rather than raising.
    """
    target = SCRIPT_DIR / "audit-user-to-agent.py"
    try:
        spec = importlib.util.spec_from_file_location("_aut_population", target)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return getattr(mod, "_find_user_participant_goals", None)
    except Exception as exc:
        sys.stderr.write(
            "user-blocker-escalation: could not load population predicate from %s (%s) "
            "— fail-open, zero candidates this sweep\n" % (target, exc))
        return None


def _load_human_blocked_predicate():
    """Import `is_live_human_blocked` from human-blocked-defer-join.py (lane H, 0.5b.15).

    The SECOND population leg (g-115-9894): goals that wait on a human through a
    `human_blocked:` defer while carrying no `user` in participants. Imported for
    the same reason as `_load_population_predicate` — a copied prefix/status set
    would be a second predicate free to drift from the lane that owns it.

    FAIL-OPEN: returns None; the caller runs the first leg alone and reports
    `human_blocked_predicate_loaded: false` so the narrower sweep is visible.
    """
    target = SCRIPT_DIR / "human-blocked-defer-join.py"
    try:
        spec = importlib.util.spec_from_file_location("_hbdj_population", target)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return getattr(mod, "is_live_human_blocked", None)
    except Exception as exc:
        sys.stderr.write(
            "user-blocker-escalation: could not load human_blocked predicate from %s "
            "(%s) — fail-open, first population leg only this sweep\n" % (target, exc))
        return None


def _read_cadence_hours(cli_value) -> float:
    """CLI wins; else config; else DEFAULT_CADENCE_HOURS. Never raises.

    Reads `cadence_hours`. The predecessor key `escalate_hours` is deliberately
    NOT accepted as a fallback: it named an age threshold, and this number is a
    schedule interval, so honouring the old key would silently run the new
    mechanism on a value chosen for the old one (48h instead of 72h) with
    nothing to show that it happened. A stale config should land on the stated
    default, not on a number that means something else.
    """
    if cli_value is not None:
        return float(cli_value)
    try:
        from _yaml_load import safe_load as _safe_load  # noqa: PLC0415
        cfg_path = CORE_ROOT / "config" / "aspirations.yaml"
        with open(cfg_path, "r", encoding="utf-8") as fh:
            cfg = _safe_load(fh) or {}
        block = cfg.get("user_blocker_escalation") or {}
        val = block.get("cadence_hours")
        if val is not None:
            return float(val)
    except Exception:
        pass
    return DEFAULT_CADENCE_HOURS


def _age_hours(ts, now: dt.datetime):
    """Hours between an ISO-ish timestamp and now. None when unparseable.

    Naive timestamps throughout this framework are UTC wall time by fiat
    (CLAUDE.md Naming Rules), so a naive-vs-naive subtraction is correct here.
    """
    if not ts or not isinstance(ts, str):
        return None
    raw = ts.strip().replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            parsed = dt.datetime.strptime(raw[:len(fmt) + 2].rstrip("T"), fmt)
            return (now - parsed).total_seconds() / 3600.0
        except Exception:
            continue
    try:
        parsed = dt.datetime.fromisoformat(raw)
        if parsed.tzinfo is not None:
            parsed = parsed.replace(tzinfo=None)
        return (now - parsed).total_seconds() / 3600.0
    except Exception:
        return None


def _goal_age_hours(goal: dict, now: dt.datetime):
    """Age of the BLOCK, preferring blocked_since over creation.

    A goal blocked yesterday but filed a month ago has been *waiting on the
    user* for a day, not a month — escalating on creation age would fire
    instantly on every long-lived goal the moment it first blocks.
    """
    for field in ("blocked_since", "blocked_at", "created_at", "created"):
        age = _age_hours(goal.get(field), now)
        if age is not None:
            return age, field
    return None, None


def _cadence_window_str(cadence_hours: float) -> str:
    """board-read --since window, rounded UP so it covers the full cadence.

    cadence+1h is deliberate: a digest OLDER than the window falls out of the
    scan and reads as "never sent", which returns DUE — and at that age it is
    genuinely due, so the rounding error cannot manufacture an early send.
    """
    return "%dh" % (int(math.ceil(cadence_hours)) + 1)


def _schedule_verdict(read_ok: bool, hours_since_last, cadence_hours: float):
    """Pure. -> (due: bool, reason: str). The whole trigger lives here.

    Kept pure and separate so every branch is directly testable without a board,
    an email, or a queue — same shape as `reducer_self_fence.decide`.

    THE FAIL DIRECTION IS INVERTED HERE, AND ONLY HERE. Every other layer of
    this script fails OPEN (a broken layer means fewer emails, never an aborted
    precheck) because delivery is additive. A SCHEDULE gate cannot inherit that:
    "I could not read when I last sent" fails open to "so send now", and this
    script runs from aspirations-precheck on EVERY loop iteration — so a
    persistent board-read failure would mail the user on every iteration, all
    day. That is unbounded, outward-facing and irreversible.

    Failing closed costs one sweep, recovered on the next (minutes, not days),
    and the miss is announced on stderr rather than swallowed. The asymmetry is
    decisive, so the schedule refuses to send on an unreadable clock.
    """
    if not read_ok:
        return False, "schedule_unreadable"
    if hours_since_last is None:
        return True, "no_prior_digest"
    if hours_since_last < cadence_hours:
        return False, "within_cadence"
    return True, "cadence_elapsed"


def _read_last_digest_age(cadence_hours: float, now: dt.datetime,
                          board_log_path: Path = None):
    """Age in hours of the most recent digest send. -> (read_ok, age_or_None).

    The board post made by `_post_digest_board_record` IS the schedule marker —
    shared (all agents read one board) and durable (survives WM resets, and
    survives the reducer moving between boxes, which a machine-local marker file
    would not). See the module docstring for the two per-agent-WM bugs this
    shape fixes.

    `read_ok=False` means the board could not be read at all, which is NOT the
    same as "no digest has been sent" — see `_schedule_verdict` for why that
    distinction is the one thing standing between a board outage and a mailbox
    full of duplicate digests.

    Keys on DIGEST_TAG, not BOARD_TAG. The predecessor design posted one
    BOARD_TAG record per escalated GOAL, and those posts are still in board
    history — reusing that tag would read a pre-cutover per-goal post as "a
    digest was already sent" and suppress the first digest under the new cadence
    for up to a full window, silently.
    """
    posts = []
    read_ok = True
    if board_log_path is not None:
        # Test seam: a missing/empty file means "no prior digest", not a failed
        # read. Tests that need the failed-read branch call _schedule_verdict.
        try:
            with open(board_log_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            posts = data if isinstance(data, list) else []
        except Exception:
            posts = []
    else:
        try:
            proc = subprocess.run(
                bash_cmd(SCRIPT_DIR / "board-read.sh",
                         "--channel", "coordination",
                         "--type", "status",
                         "--since", _cadence_window_str(cadence_hours),
                         "--json"),
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=30,
            )
            if proc.returncode == 0:
                for line in (proc.stdout or "").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        posts.append(json.loads(line))
                    except Exception:
                        continue
            else:
                read_ok = False
                sys.stderr.write(
                    "user-blocker-escalation: board-read.sh exit=%d stderr=%s — "
                    "SCHEDULE UNREADABLE, no digest this sweep (retries next)\n"
                    % (proc.returncode, (proc.stderr or "").strip()[:200]))
        except Exception as exc:
            read_ok = False
            sys.stderr.write(
                "user-blocker-escalation: board-read.sh exception (%s) — "
                "SCHEDULE UNREADABLE, no digest this sweep (retries next)\n" % exc)

    newest = None
    for p in posts:
        if not isinstance(p, dict):
            continue
        if DIGEST_TAG not in (p.get("tags") or []):
            continue
        age = _age_hours(p.get("timestamp") or p.get("ts"), now)
        if age is None:
            # An unparseable timestamp on a digest record cannot date the last
            # send. Treating it as "no send" would return DUE and could mail on
            # every sweep, so it degrades the READ instead — fail-closed, same
            # reasoning as _schedule_verdict.
            read_ok = False
            sys.stderr.write(
                "user-blocker-escalation: digest board record has an unparseable "
                "timestamp (%r) — SCHEDULE UNREADABLE, no digest this sweep\n"
                % (p.get("timestamp") or p.get("ts")))
            continue
        if newest is None or age < newest:
            newest = age
    return read_ok, newest


# ───────────────────── stalled detector findings (2026-09-10, ) ────
# WHY THIS SECTION EXISTS. The digest above carries goals that need the USER.
# A detector finding needs the AGENT — so it is invisible here by construction,
# and that is the gap this section closes. Measured 2026-09-10: `/reflect`
# () had not fired for 147.5h; `recurring-starvation-check` DID detect
# it and DID file a HIGH Unblock, but that Unblock carries
# `participants: ["agent"]` while this digest's membership predicate is
# `"user" in participants` (imported SSOT, `audit-user-to-agent.py`). The two
# sets never intersect, so no detector finding about agent work could ever
# reach the one channel that reaches the user on a schedule. Six days dark; it
# surfaced only because someone ran `git status` for an unrelated reason.
#
# It is NOT folded into the predicate above. That predicate answers "who is this
# waiting ON", and widening it would both break guard-1802's fix and turn the
# comfort email into a list of things the user cannot action.
DETECTOR_ORIGIN_PREFIX = "unblock:recurring-starved-"
_NON_TERMINAL_STATUSES = ("pending", "in-progress", "blocked")
_SUBJECT_ID_RE = re.compile(r"(g-\d+-\d+)")
_ANCHOR_RE = re.compile(r"-(\d{14})$")
# How many findings the email lists in full. The COUNT is always exact;
# this bounds only the rendered detail.
MAX_DETECTOR_ITEMS = 5


def _load_goal_reader():
    """Import `_load_jsonl` from audit-user-to-agent.py.

    Deliberately a SEPARATE loader from `_load_population_predicate` rather than
    a refactor of it: that function resolves the SSOT for the user-participant
    population, and this lane must not be able to perturb it. A second module
    exec on a 72h-cadence script costs nothing.

    FAIL-OPEN: returns None, and the caller degrades to zero findings.
    """
    target = SCRIPT_DIR / "audit-user-to-agent.py"
    try:
        spec = importlib.util.spec_from_file_location("_aut_reader", target)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return getattr(mod, "_load_jsonl", None)
    except Exception as exc:
        sys.stderr.write(
            "user-blocker-escalation: could not load goal reader from %s (%s) "
            "— fail-open, zero detector findings this sweep\n" % (target, exc))
        return None


def _find_stalled_detector_findings(sources, now) -> list:
    """Open detector-filed findings, each rendered with its subject's LIVE state.

    MEMBERSHIP IS STRUCTURAL — "a detector finding is still open" — and is NOT a
    re-run of the detector's own predicate. That choice is load-bearing, not
    laziness (guard-2197): `recurring-starvation-check` measures staleness from
    `lastAchievedAt`, and `recurring-precondition-sweep.py` ADVANCES
    `lastAchievedAt` on every iteration where a structured precondition fails,
    while never writing `achievedCount`. So a SHELVED goal — the worst case, the
    one most worth surfacing — stops looking starved to the detector. Had
    membership been "re-run the detector, keep what still fires", this section
    would go quiet exactly when the subject was most stuck, which is the silent
    failure it exists to catch.

    So: an open finding is IN, and the discriminator is RENDERED for the reader
    rather than compiled into a predicate that can go dark (guard-4649 — a
    caveat in prose is not a filter; and its converse, do not bury a judgment
    the reader needs inside a filter that cannot express it).

    Returns a list of dicts; never raises.
    """
    load_jsonl = _load_goal_reader()
    if load_jsonl is None:
        return []
    findings, subjects = [], {}
    for label, path in sources:
        try:
            records = load_jsonl(Path(path))
        except Exception as exc:
            sys.stderr.write(
                "user-blocker-escalation: detector-finding scan failed for %s (%s) "
                "— continuing\n" % (label, exc))
            continue
        for asp in records:
            for goal in (asp.get("goals") or []):
                gid = goal.get("id") or ""
                if gid:
                    subjects[gid] = goal
                origin = str(goal.get("origin_signal") or "")
                if not origin.startswith(DETECTOR_ORIGIN_PREFIX):
                    continue
                if (goal.get("status") or "") not in _NON_TERMINAL_STATUSES:
                    continue
                tail = origin[len(DETECTOR_ORIGIN_PREFIX):]
                m = _SUBJECT_ID_RE.search(tail)
                a = _ANCHOR_RE.search(tail)
                findings.append({
                    "finding_id": gid,
                    "source": label,
                    "status": goal.get("status"),
                    "title": (goal.get("title") or "").strip(),
                    "subject_id": m.group(1) if m else None,
                    "anchor": a.group(1) if a else None,
                    "open_hours": _goal_age_hours(goal, now)[0],
                })
    # Second pass attaches each subject's CURRENT state. Subjects were collected
    # during the same walk, so this costs no extra read.
    for f in findings:
        subj = subjects.get(f["subject_id"] or "")
        if not subj:
            f["subject_found"] = False
            continue
        f["subject_found"] = True
        f["achieved_count"] = subj.get("achievedCount")
        f["last_achieved_at"] = subj.get("lastAchievedAt")
        f["subject_status"] = subj.get("status")
        anchor, last = f.get("anchor"), f.get("last_achieved_at")
        if anchor and last:
            # The anchor IS the subject's `lastAchievedAt` as captured when the
            # finding was filed, formatted YYYYmmddHHMMSS.
            f["stamp_moved"] = re.sub(r"\D", "", str(last))[:14] != anchor
        else:
            f["stamp_moved"] = None
    return findings


def _compose_detector_section(findings: list) -> list:
    """Render the stalled-findings section. Returns [] when there is nothing.

    TONE IS A CONSTRAINT here, not styling. This email once "caused anxiety"
    (g-115-4815) because the reader could not tell what was being asked of them.
    Nothing in this section is an ask, so it says so on its first line and sits
    BELOW the user-facing asks — a reader who stops at the top has lost nothing.
    """
    if not findings:
        return []
    ordered = sorted(findings, key=lambda x: -(x.get("open_hours") or 0.0))
    shown, hidden = ordered[:MAX_DETECTOR_ITEMS], ordered[MAX_DETECTOR_ITEMS:]
    out = [
        "",
        "— Also: stalled on our side (nothing needed from you) —",
        "",
        "%d detector finding(s) are still open. These are agent work, listed"
        % len(findings),
        "because they have been sitting — not because they need you.",
    ]
    if hidden:
        # CAP, not a filter. The full count is stated above and the oldest are
        # shown, because age is the best available proxy for genuinely stuck.
        # An uncapped list is the failure this email already had once: a wall
        # of text trains the reader to skip it, which is a louder silence than
        # not sending at all ().
        out.append("Showing the %d oldest; %d more are open."
                   % (MAX_DETECTOR_ITEMS, len(hidden)))
    for f in shown:
        oh = f.get("open_hours")
        age = ("open %.1fd" % (oh / 24.0)) if oh else "open (age unknown)"
        # The finding's title is goal text too, and this section rides in the
        # SAME fenced body, so it is quoted for the reason the digest items'
        # titles are (); the id header stays authored here.
        out += ["", "  [%s]" % (f.get("finding_id") or "?")]
        ftitle = " ".join(str(f.get("title") or "").split())
        if ftitle:
            out.append("    > %s" % ftitle)
        if not f.get("subject_found"):
            out.append("    subject %s — not found in the queues"
                       % (f.get("subject_id") or "?"))
            out.append("    %s" % age)
            continue
        out.append("    subject %s: achievedCount=%s, last stamp %s"
                   % (f.get("subject_id"), f.get("achieved_count"),
                      f.get("last_achieved_at")))
        if f.get("stamp_moved") is True:
            # guard-2197: the stamp advances without the goal ever achieving.
            out.append("    NOTE: stamp moved since filing but the finding is"
                       " still open — trust achievedCount,")
            out.append("    not the stamp (a failing precondition advances the"
                       " stamp on its own).")
        elif f.get("stamp_moved") is False:
            out.append("    stamp UNCHANGED since filing — nothing has run.")
        out.append("    %s" % age)
    return out


def _reply_filed_lines(reply_filed: tuple) -> list:
    """The one transparency line for goals left off because the owner's reply is filed.

    `reply_filed` is (count, [directive ids]). COUNT AND DIRECTIVE IDS ONLY: naming the
    goals again would be listing them, which is what leaving them off is for, and their
    ids ride in the JSON sweep record. The wording offers no reply-to-close (guard-5063,
    pinned by test_digest_footer_makes_no_reply_to_close_offer): the sentence that says
    "reply" names no state change, and an agent still closes the goal.
    """
    count, directives = reply_filed
    if not count:
        return []
    return ["Left off this list: %d goal(s) your reply is already filed against "
            "(directive %s)." % (count, ", ".join(directives)),
            "They stay open, and an agent will write back if anything about them is unclear."]


def _compose_all_clear_body(cadence_hours: float, reply_filed: tuple = (0, [])) -> str:
    """The SHORT all-clear (D3). Sent when the list is empty — never skipped.

    Deliberately short, because its whole job is to be reassuring at a glance:
    "And yes, I do like this, it would give me comfort". A long empty-state email
    makes the reader hunt for the ask that is not there, which is the opposite of
    the effect asked for.

    It says WHEN the next one arrives, because the value the user named is
    predictability — an all-clear that does not date the next check-in leaves
    them wondering whether the schedule is still running.

    WORDING CONSTRAINT: this body must not read as a request. /notify-user Step
    1.5 refuses sends whose text asks the user to do something the agent could do
    itself ("waiting for you to", "user must", "please approve", ...). That gate
    is skill pseudocode and does not execute on this script's direct
    notify-build-payload path, so it is not what stops us today — but the phrasing
    stays clear of those shapes anyway, because a category or transport change
    later must not turn the comfort email into a refused one.
    """
    extra = _reply_filed_lines(reply_filed)
    return "\n".join([
        "Nothing needs you right now.",
        "",
        "No open goal is waiting on a decision, an approval, or an unblock from",
        "you. This is the every-%.0f-hour check-in, and it goes out on that"
        % cadence_hours,
        "schedule whether the list has items or is empty — so a short note like",
        "this one means the queue is genuinely clear, not that the check was",
        "skipped.",
        *([""] + extra if extra else []),
        "",
        "Next check-in in about %.0f hours." % cadence_hours,
    ])


def _compose_digest_body(batch: list, cadence_hours: float,
                         reply_filed: tuple = (0, [])) -> str:
    """ONE body covering every goal waiting on the user, oldest first.

    ORDER IS THE POINT: the asks come first and the framework background last.
    That is not styling — the user's 2026-08-03 reply (g-115-4815) said this
    email "caused anxiety" and that they could not tell "what you need the user
    to do", and the body opened with six lines of our own archaeology before a
    single actionable word.

    Per-goal shape, in this order: title, NEEDS FROM YOU, age + creation date,
    what it blocks, quoted description. Every line of goal-written text is
    quoted with `> `, the prefix finding-disproof-gate exempts under
    --fenced-quotes (g-353-278). Detail stays bounded — a digest that
    reproduces 14 full descriptions is not a digest, and the goal_id is the
    handle for the full record — but bounded now means a 1200-char clip that
    reports how much it dropped, not a 400-char clip that silently landed in the
    middle of the background.

    Descriptions are clipped but never paraphrased — a paraphrase is where a
    concrete "connect the plugin on DEV" ask degrades into something the reader
    cannot act on, which is the failure mode that produced this whole lane.
    """
    ordered = sorted(batch, key=lambda t: -(t[2] or 0.0))
    lines = [
        "%d goal(s) need something from you. Oldest first."
        % len(ordered),
    ]
    for idx, (cand, goal, age, age_field) in enumerate(ordered, 1):
        gid = goal.get("id", "") or "(unknown)"
        desc = (goal.get("description") or "").strip()
        blocks = goal.get("blocks") or goal.get("blocking") or []
        # THE TITLE IS QUOTED GOAL TEXT, exactly as the description below is
        # (). Only the description and the human_blocked defer text
        # carried the `> ` prefix finding-disproof-gate strips under
        # --fenced-quotes, so a universal/causal marker in ANY member's title was
        # read as this script's own assertion and the gate refused the WHOLE
        # digest; with no schedule marker written on failure, one such title
        # wedged the lane on every retry (rb-6388). The numbered header stays
        # unquoted because it is authored here, from the id. Whitespace is
        # folded as the description's is: strip_quoted() is line-oriented, so a
        # newline inside a title would leave its tail outside the quote.
        title = " ".join((goal.get("title") or "").split())
        lines += ["", "%d. [%s]" % (idx, gid)]
        if title:
            lines += ["   > %s" % title]
        # NEEDS-FROM-YOU line, FIRST per item and never omitted ( A4:
        # "I am unable to tell what you need the user to do"). `user_leg_scope`
        # is the field that answers it and it was rendered NOWHERE — measured
        # 2026-08-03: populated on 16 of 45 live user-carrying goals, with
        # exactly the right vocabulary (credential-grant, architecture-decision,
        # deployment-approval, restart-timing-approval-for-live-agent). When it
        # is ABSENT the line still prints and says so, rather than silently
        # dropping out: a missing answer the reader can see is actionable
        # ("nobody recorded why I am on this"), a missing LINE is not.
        scope = " ".join((goal.get("user_leg_scope") or "").split())
        defer = str(goal.get("defer_reason") or "").strip()
        if scope:
            # QUOTED for the title's reason (): user_leg_scope is
            # agent-written prose, folded onto one line above so the quote holds.
            lines += ["   > NEEDS FROM YOU: %s" % scope]
        elif defer.lower().startswith("human_blocked"):
            # SECOND-LEG POPULATION ( added it,  renders it).
            # Since  this digest also lists goals whose ONLY human
            # marker is a live `human_blocked:` defer. Those carry no
            # `user_leg_scope`, so the else-branch below rendered "not recorded
            # on this goal" for every one of them — measured 2026-09-15, 9 of 26
            # scanned goals. That line is FALSE for this population: the ask IS
            # recorded, in `defer_reason`, and this script referenced that field
            # nowhere. Telling the owner nobody wrote down what he is needed for,
            # while the sentence naming it sits one field away, is worse than
            # saying nothing — he cannot act, and he cannot tell it is our bug.
            # Precedent: completion_digest.py already uses this same defer text
            # as the needs line for exactly this population.
            #
            # QUOTED, and that is not cosmetic (). Defer text is
            # agent-written prose, so a universal/causal marker inside any one
            # member's text would make finding-disproof-gate refuse the WHOLE
            # digest; because the caller records no cooldowns on failure, that
            # wedges this entire lane on every retry. `> ` puts it inside
            # strip_quoted() exactly as the description below is, so this
            # population cannot take the lane down.
            need = defer.split(":", 1)[1].strip() if ":" in defer else defer
            need = " ".join(need.split())
            lines += ["   NEEDS FROM YOU — recorded as a human_blocked defer:"]
            # Clipped like the description, and clipped SEPARATELY: this is the
            # ask itself, so it gets its own smaller budget rather than
            # competing with the background prose below for the 1200.
            needs_budget = 400
            if len(need) > needs_budget:
                lines += ["   > %s" % need[:needs_budget],
                          "   > [...%d more characters withheld to keep this "
                          "email short. Reply asking for the full text of %s "
                          "and we will send it.]"
                          % (len(need) - needs_budget, gid)]
            else:
                lines += ["   > %s" % need]
        else:
            lines += ["   NEEDS FROM YOU: not recorded on this goal — if the "
                      "description below does not make it obvious, that is our "
                      "bug, not yours; say so and we will fix the goal."]
        # AGE-vs-NOVELTY (A5: "are these newly assigned to me, or just old
        # ones"). Under the fixed cadence a goal that still needs the user
        # REAPPEARS in every digest until it is discharged, so an item may be
        # months old and also have been listed last time — the reader cannot tell
        # that from an age figure alone. Render the creation date beside the
        # aged-from clock. Deliberately NOT claiming "first time you have seen
        # this": that would need a full board-history scan this function does not
        # run, and an unmeasured claim here is exactly what the reader would rely
        # on (verify-before-assuming.md).
        created = str(goal.get("created_at") or goal.get("created") or "")[:10]
        # A NULL AGE IS RENDERED AS UNKNOWN, NEVER AS ZERO. `age or 0.0` would
        # print "waiting 0h" for a goal carrying no parseable timestamp, which
        # reads as brand-new and sorts the reader's attention away from it —
        # the same null-fused-into-a-substantive-verdict shape as ,
        # moved from the skip counter into the rendering.
        if age is None:
            clock = "   waiting (age unknown — no parseable timestamp on this goal)"
        else:
            clock = "   waiting %.0fh (aged-from=%s)" % (age, age_field or "?")
        lines += [
            "%s%s | aspiration=%s priority=%s" % (
                clock,
                (" | goal first created %s" % created) if created else "",
                cand.get("aspiration_id") or "?",
                goal.get("priority") or "unset"),
        ]
        if blocks:
            # QUOTED for the title's reason (). Nothing in the store sets
            # this field today (the dependency field is `blocked_by`), so the line
            # is dormant; if a writer ever fills it, one marked entry would refuse
            # the whole digest. Quoting costs one character and needs no argument
            # about what the field happens to hold.
            lines += ["   > blocks: %s"
                      % " ".join(", ".join(str(b) for b in blocks).split())]
        if desc:
            # `> ` marks this as QUOTED goal text, not agent assertion. Two
            # jobs, one character: the human reader sees whose words these are,
            # and finding-disproof-gate's strip_quoted() excludes it from the
            # universal/causal scan. Without it, a marker inside ANY member's
            # description refuses the whole digest and — because the caller
            # records no cooldowns on failure — wedges this entire lane on
            # every retry ().
            #
            # CLIP BUDGET RAISED 400 -> 1200 (A4: "these goals seem to be cut
            # off and not have all the information"). Descriptions in this fleet
            # routinely OPEN with diagnosis and context and reach the ask later,
            # so a 400-char head-clip was landing on the background and cutting
            # before the request. Still clipped — the docstring's point that a
            # digest reproducing full descriptions is not a digest still holds —
            # but the truncation now SAYS how much it dropped instead of a bare
            # ellipsis, so the reader knows whether to open the goal.
            #
            # AND THE WITHHELD-TEXT NOTICE NAMES A RETRIEVAL THE READER CAN
            # ACTUALLY PERFORM (). "read the full goal by id above"
            # is an instruction to query a JSONL store the owner has no access
            # to and no reason to learn — so for its actual reader the notice
            # reported a loss and offered no way to undo it. The footer already
            # invites a reply to the agent, so this email IS an interface to the
            # fleet and the recoverable route is the one the reader is already
            # holding: reply and ask. The budget is deliberately NOT
            # raised (this goal's outcome 4, and the 2026-08-03 "caused anxiety"
            # feedback that a longer email is itself the complaint) — what
            # changes is that the clip stops being a dead end.
            budget = 1200
            flat = " ".join(desc.split())
            clipped = flat[:budget]
            if len(flat) > budget:
                lines += ["   > %s" % clipped,
                          "   > [...%d more characters withheld to keep this "
                          "email short. Reply asking for the full text of %s "
                          "and we will send it.]" % (len(flat) - budget, gid)]
            else:
                lines += ["   > %s" % clipped]
    extra = _reply_filed_lines(reply_filed)
    if extra:
        lines += [""] + extra
    lines += [
        "",
        "This goes out every %.0f hours on a fixed schedule, whether the list has"
        % cadence_hours,
        "items or is empty. Anything still waiting on you will be on the next one",
        "too, so nothing here quietly falls off the list by being ignored.",
        "",
        # REPLY-TO-CLOSE IS RETIRED (). The owner rejected it permanently
        # on 2026-08-25 (guard-5063): "I like forcing my self to talk to the agent
        # to close goals for me, because it gives chance for the agent to ask me
        # questions." Inbound mail may FILE a goal; it must never CLOSE one. So no
        # line below may ask for a bare "done" / "not needed" or tell the reader
        # that a reply closes, completes or unassigns an item. Pinned by
        # test_digest_footer_makes_no_reply_to_close_offer. The pre-retirement
        # footer and the modules behind it stay readable in git (the 
        # outcome_note names the last commit that holds them).
        "TO ANSWER OR ACT ON ANYTHING ABOVE, TELL THE AGENT: reply to this email or",
        "say it in chat. Your reply reaches the fleet as a new request. An agent",
        "reads it, may write back with a question, and works from your answer.",
        # A reply that is filed takes the goals it names off the NEXT list ().
        # The old sentence here said a reply changes nothing on the list, which stopped
        # being true then. It still offers no reply-to-close: the goals stay open.
        "Goals your reply names leave the next list and stay open until an agent has",
        "worked from your answer.",
        "",
        "--",
        "WHY YOU ARE HEARING ABOUT IT NOW (background, moved below the asks",
        "2026-08-03 — you told us this email led with our archaeology instead of",
        "your action):",
        "These goals carry `user` in participants or a `human_blocked:` defer, so",
        "part of each needs a human.",
        "Until g-115-3926 no escalation path covered this population at all — the",
        "three existing aged-work sweeps all post to the coordination board, which",
        "is agent-to-agent, so a block whose condition is a HUMAN action could",
        "accumulate board traffic for days without ever reaching you. It did.",
    ]
    return "\n".join(lines)


def _send_digest_email(agent: str, batch: list, cadence_hours: float,
                       no_email: bool, stalled: list | None = None,
                       reply_filed: tuple = (0, [])) -> tuple:
    """Deliver ONE digest — or the all-clear when the batch is empty.

    Returns (ok, detail). THERE IS NO EARLY RETURN ON AN EMPTY BATCH: D3 makes
    the quiet case a send. The caller must not guard this with `if batch`.

    Category is `user-digest` for a populated digest and `info` for the
    all-clear. Both are SendInfoAlert-shaped, so `--error` never fires below.

    It was `blocker` for both until 2026-08-08, on the reasoning that `blocker`
    is exempt from notify-user Step 1.5's approval-request gate and this digest
    quotes arbitrary goal descriptions — one containing "user must" would refuse
    the whole send, and this caller records no cooldowns on failure, so the lane
    would wedge on every retry (the g-115-4594 shape). TWO SEPARATE THINGS WERE
    WRONG WITH THAT. They were found independently, on different boxes, and both
    are measured:

      1. That gate does not run on this path AT ALL (g-115-4963). Step 1.5 is
         pseudocode in notify-user/SKILL.md; this script invokes
         notify-build-payload.py and email-send.sh directly and never enters the
         skill, so the exemption was never the binding constraint it was taken
         for. The all-clear body is still written clear of approval-request
         phrasing, so a future transport change that DOES route through the
         skill cannot turn it into a refused send.
      2. `blocker` carries a second effect nobody weighed at this call site
         (g-115-4962): it is the ONE category emitting the SendErrorAlert shape,
         and SendErrorAlert has no render_structured at all. So the user's
         routine to-do list arrived under "AyoAi Error Alert" / "An error has
         been detected from <agent>", entire body in a red-bordered pink
         `white-space: pre-wrap` box. That IS user directive D1's "they come
         across as raw text", and very likely also the g-115-4815 "caused
         anxiety" report — which was read as a content-ordering problem and
         answered by reordering the body while the framing went unexamined.

    Finding 1 alone would leave `blocker` looking merely unnecessary; finding 2
    is what makes it actively wrong for this population. `user-digest` is
    SendInfoAlert-shaped like everything but `blocker`, AND is listed in Step
    1.5's exempt tuple — so it stays correct under either transport. The
    category and the `--error` flag must move together; see the comment on
    CATEGORY_TO_INFOTYPE.

    NOT DONE HERE, deliberately: the body is still prose in one Body field, so
    render_structured renders it as escaped text inside its card frame. Emitting
    per-goal `Sections` would produce real cards, but that changes WHAT the
    digest says and overlaps directive D5 ("shrink the input"), which is a
    separate goal. This change is the transport/routing defect only.
    """
    # DO NOT ROUTE EITHER BRANCH THROUGH notification_routing_gate.decide
    # (). Both categories here are TRANSPORT-shape selectors for
    # notify-build-payload.py, and only one of them coincides with a routing
    # verdict. `user-digest` is ALWAYS_SEND in the gate, so that branch is
    # unaffected either way — but `info` is FLEET_HANDLEABLE, so feeding the
    # all-clear to the gate would SUPPRESS it. That is the one send in this
    # file the user asked for by name (D3: "yes, I do like this, it would give
    # me comfort"), and its whole value is that it arrives on a fixed schedule
    # whether or not anything is waiting — silence is the regression, and a
    # skipped send and a quiet week produce the identical empty inbox.
    #
    # So this caller satisfies the  outcome by the OTHER branch:
    # it carries an explicit recorded category justifying an unconditional
    # send, rather than by passing through the gate. The two categories differ
    # for transport-shape reasons documented at length above ();
    # collapsing them to one, or "completing the wiring" by adding a decide()
    # call, breaks a user-directed requirement.
    if batch:
        oldest = max((t[2] or 0.0) for t in batch)
        subject = "%d goal(s) waiting on you (oldest %.0fh)" % (len(batch), oldest)
        category, fenced = "user-digest", True
    else:
        subject = "Nothing waiting on you"
        category, fenced = "info", False
    if no_email:
        return True, "no_email"

    body = (_compose_digest_body(batch, cadence_hours, reply_filed) if batch
            else _compose_all_clear_body(cadence_hours, reply_filed))
    _section = _compose_detector_section(stalled or [])
    if _section:
        body = body + "\n" + "\n".join(_section)
        fenced = True
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(body)
            tmp_path = fh.name

        # A populated digest QUOTES each goal's description verbatim (see
        # _compose_digest_body). Declare it so the disproof gate scans only what
        # THIS script authored — . The all-clear quotes nothing, so it
        # does not claim to.
        argv = ([sys.executable, str(SCRIPT_DIR / "notify-build-payload.py"),
                 "--agent", agent, "--category", category]
                + (["--fenced-quotes"] if fenced else [])
                + ["--subject", subject, "--message-file", tmp_path])
        built = subprocess.run(
            argv,
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60,
        )
        if built.returncode != 0 or not (built.stdout or "").strip():
            return False, "payload_build_rc=%d %s" % (
                built.returncode, (built.stderr or "").strip()[:200])

        # world/ is an external path; resolve it rather than passing a bare
        # world/... arg, which is NOT hook-rewritten for Bash (path-resolution.md).
        world = os.environ.get("WORLD_PATH") or os.environ.get("MIND_WORLD") or ""
        if not world:
            try:
                probe = subprocess.run(
                    bash_cmd("-c", 'source "%s/_paths.sh" >/dev/null 2>&1; printf "%%s" "$WORLD_PATH"'
                             % SCRIPT_DIR),
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=30,
                )
                world = (probe.stdout or "").strip()
            except Exception:
                world = ""
        sender = Path(world) / "scripts" / "email-send.sh" if world else None
        if sender is None or not sender.exists():
            return False, "email-send.sh not resolvable (WORLD_PATH=%r)" % world

        # `--error` selects the SendErrorAlert transport and MUST track the
        # category the payload was built with — the builder emits the
        # SendErrorAlert shape only for `blocker`. NEITHER branch above uses
        # `blocker` any more (), so this never fires today. It is kept
        # as the invariant rather than deleted, because the mismatch it guards
        # fails SILENTLY: an info-shaped payload posted to the error endpoint
        # still reports a successful send.
        sender_argv = [sender] + (["--error"] if category == "blocker" else [])
        sent = subprocess.run(
            bash_cmd(*sender_argv),
            input=built.stdout, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
        if sent.returncode == 4:
            # The framework dispatcher (email-send.sh re-enters it) refused the
            # send because a `user-digest` already went out inside the fleet
            # window -- since 2026-08-17 that is the daily FLEET DIGEST from
            # agent-completion-report, which lists this exact population (same
            # audit-user-to-agent predicate) with more context. The user has
            # been told; this cadence is satisfied, not failed. Treating rc 4
            # as failure would re-fire the escalation every run and file noise.
            return True, "superseded_by_fleet_digest"
        if sent.returncode != 0:
            return False, "email_rc=%d %s" % (
                sent.returncode, (sent.stderr or "").strip()[:200])
        return True, "sent"
    except Exception as exc:
        return False, "exception:%s" % exc
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def _post_digest_board_record(batch: list, cadence_hours: float,
                              no_board: bool) -> tuple:
    """ONE coordination-board record per digest. It IS the schedule marker.

    Posted even though delivery is by email, for two jobs in one artifact:
    peers must be able to see the human was already told (otherwise every agent
    re-escalates), and `_read_last_digest_age` reads this post's timestamp to
    decide when the next digest is due.

    ONE post, not one per goal — the predecessor posted per escalated goal, which
    made N board records per sweep AND made the schedule a per-goal question. The
    schedule is a property of the digest, so it gets exactly one record.

    Posted on the ALL-CLEAR too (empty batch). Skipping it there would leave the
    schedule marker unwritten on every quiet sweep, so the next sweep would read
    "no prior digest", find DUE, and send again — the all-clear would fire on
    every precheck iteration instead of every cadence window.
    """
    gids = [(g.get("id") or "") for _c, g, _a, _f in batch if g.get("id")]
    if gids:
        oldest = max((t[2] or 0.0) for t in batch)
        msg = ("User-participant digest SENT (%d goal(s), oldest %.0fh) — emailed "
               "the user; next digest due in %.0fh. Goals: %s"
               % (len(gids), oldest, cadence_hours, ", ".join(gids)))
    else:
        msg = ("User-participant digest SENT (all-clear, 0 goals waiting) — "
               "emailed the user; next digest due in %.0fh." % cadence_hours)
    if no_board:
        return True, "no_board"
    tags = [DIGEST_TAG, BOARD_TAG] + gids[:MAX_TAGGED_GOAL_IDS]
    try:
        proc = subprocess.run(
            bash_cmd(SCRIPT_DIR / "board-post.sh",
                     "--channel", "coordination",
                     "--type", "status",
                     "--tags", ",".join(tags)),
            input=msg, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60,
        )
        if proc.returncode != 0:
            return False, "board_rc=%d %s" % (
                proc.returncode, (proc.stderr or "").strip()[:200])
        return True, (proc.stdout or "").strip()[:80]
    except Exception as exc:
        return False, "exception:%s" % exc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true",
                    help="actually send + post (default is dry-run)")
    # Renamed from --escalate-hours, which named an age threshold. The number
    # means something genuinely different now (a schedule interval), so the old
    # spelling is gone rather than aliased — an alias would let a caller keep
    # passing a threshold value and silently get a cadence.
    ap.add_argument("--cadence-hours", type=float, default=None)
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT", ""))
    ap.add_argument("--board-escalation-log", default=None, help="tests only")
    ap.add_argument("--no-board", action="store_true", help="tests only")
    ap.add_argument("--no-email", action="store_true", help="tests only")
    ap.add_argument("--world-aspirations", default=None, help="tests only")
    ap.add_argument("--agent-aspirations", default=None, help="tests only")
    args = ap.parse_args()

    now = dt.datetime.now()
    cadence_hours = _read_cadence_hours(args.cadence_hours)
    agent = args.agent or "unknown"

    find_pop = _load_population_predicate()
    sources = []
    if args.world_aspirations:
        sources.append(("world", Path(args.world_aspirations)))
    if args.agent_aspirations:
        sources.append(("agent", Path(args.agent_aspirations)))
    if not sources:
        try:
            import _paths  # noqa: PLC0415
            sources.append(("world", Path(_paths.WORLD_DIR) / "aspirations.jsonl"))
            sources.append(("agent", Path(_paths.AGENT_DIR) / "aspirations.jsonl"))
        except Exception as exc:
            sys.stderr.write(
                "user-blocker-escalation: path resolution failed (%s) — fail-open\n" % exc)
    candidates = []
    scan_errors = []
    failed_leg1_sources = set()
    if find_pop is not None:
        for label, path in sources:
            try:
                candidates.extend(find_pop(label, path))
            except Exception as exc:
                sys.stderr.write(
                    "user-blocker-escalation: population scan failed for %s (%s) — "
                    "continuing with other sources\n" % (label, exc))
                scan_errors.append(
                    {"leg": "user_participant", "source": label,
                     "error": "%s: %s" % (type(exc).__name__, exc)})
                failed_leg1_sources.add(label)
    user_participant_count = len(candidates)

    # SECOND LEG: goals waiting on a human by DEFER, not by participants
    # (). Measured 2026-09-13: 23 goals carried a `human_blocked:` defer
    # and only 9 carried `user`, so 14 (7 HIGH) could never reach this digest, and
    # an empty first leg would have sent the all-clear over them. The daily fleet
    # digest (completion_digest.py) already lists this union. The first leg is
    # deliberately NOT widened: lane P consumes `_find_user_participant_goals` too,
    # and a defer-only goal has no user leg to drop (guard-4392). Same sources, and
    # the aspiration filter mirrors `_find_user_participant_goals`
    # (audit-user-to-agent.py), so the union is one snapshot; deduped by goal id.
    hb_pred = _load_human_blocked_predicate()
    load_jsonl = _load_goal_reader() if hb_pred is not None else None
    human_blocked_count = 0
    seen_ids = {(c.get("goal") or {}).get("id") for c in candidates}
    if load_jsonl is not None:
        for label, path in sources:
            # A source whose leg-1 scan FAILED is skipped in leg 2 as well:
            # leg 2 would re-admit the goals leg 1 lost, un-doing the
            # failure's effect on the population (guard-2081: a failure of
            # ANY source voids the aggregate).
            if label in failed_leg1_sources:
                continue
            try:
                for asp in load_jsonl(Path(path)):
                    if asp.get("status") in ("archived", "retired", "completed"):
                        continue
                    for g in (asp.get("goals") or []):
                        if not hb_pred(g):
                            continue
                        human_blocked_count += 1
                        if g.get("id") in seen_ids:
                            continue
                        seen_ids.add(g.get("id"))
                        candidates.append({
                            "source": label, "aspiration_id": asp.get("id"),
                            "goal": g, "file_path": str(path),
                            "shape": "human-blocked-defer", "deliberate": False,
                        })
            except Exception as exc:
                sys.stderr.write(
                    "user-blocker-escalation: human_blocked scan failed for %s (%s) — "
                    "continuing with other sources\n" % (label, exc))
                scan_errors.append(
                    {"leg": "human_blocked_defer", "source": label,
                     "error": "%s: %s" % (type(exc).__name__, exc)})

    # THE SCHEDULE GATE — the only trigger. Read BEFORE the population loop so
    # the JSON reports it even on a not-due sweep, which is the common case.
    read_ok, hours_since_last = _read_last_digest_age(
        cadence_hours, now,
        Path(args.board_escalation_log) if args.board_escalation_log else None)
    due, schedule_reason = _schedule_verdict(read_ok, hours_since_last,
                                             cadence_hours)

    scanned = len(candidates)
    eligible, applied, results = 0, 0, []
    skipped_deliberate = 0
    skipped_owner_decided = 0
    owner_decided_refs = []
    skipped_owner_reply = 0
    owner_reply_refs = []
    unknown_age = 0
    batch = []  # every goal waiting on the user — delivered as ONE digest

    for cand in candidates:
        goal = cand.get("goal") or {}
        gid = goal.get("id") or ""
        age, age_field = _goal_age_hours(goal, now)

        if cand.get("shape") == "user-only" and cand.get("deliberate"):
            # A TRUE PARK, and both halves are required (). Reported,
            # never emailed — nagging a deliberate choice is the wrong
            # correction. Counted so the skip is visible, not silent. This is the
            # ONLY membership filter left: under a fixed cadence, age decides
            # nothing (D2), so there is no threshold and no per-goal cooldown for
            # a goal to fall through.
            #
            # `deliberate` ALONE was the bug: it is PROVENANCE (who asked for the
            # work), and a park is ROUTING (who the work waits on). See the
            # module docstring for the measured population.
            #
            # WHY THE `and`, WHEN A SHAPE-ONLY TEST MEASURES IDENTICALLY TODAY:
            # both forms suppress exactly the same 1 goal on the live queue (0
            # difference), because no `user-only`-but-not-deliberate goal exists
            # right now. They diverge the moment one does — shape-only would
            # silence it, which is a NEW suppression of the same family. The
            # ANDed form is also what makes this predicate byte-identical to the
            # "left alone" bucket in audit-user-to-agent.py
            # (`shape == "user-only" and c["deliberate"]`), whose complement
            # `user-only and NOT deliberate` that file already treats as
            # ACTIONABLE. Reconciling the two consumers is the point; picking the
            # form that only happens to agree on today's data is not.
            skipped_deliberate += 1
            results.append({"goal_id": gid, "action": "skip",
                            "reason": "deliberate_user_routing",
                            "age_hours": age})
            continue

        # THE OWNER-DECIDED PARK (). The branch above is leg 1's park:
        # `user-only and deliberate`, both halves read off the CANDIDATE. The
        # second leg admits its goals with `deliberate: False` HARDCODED and
        # `shape: "human-blocked-defer"`, so a goal the owner explicitly parked
        # through a `human_blocked:` defer could not reach that branch by
        # construction — it was emailed every cadence. Measured 2026-09-15
        # (bravo): 4 of the 9 second-leg members were owner-decided
        # parks, one of them carrying the owner's verbatim "Do not re-ask,
        # re-file or re-email". Re-derived on the live queue 2026-09-16 (echo,
        # on a fleet box): population now 10, the same 4 parks, the 6th ask being new.
        #
        # THIS TESTS THE GOAL, NOT THE CANDIDATE, AND THAT IS LOAD-BEARING.
        # bravo's fresh-eyes pass (msg-20260915-092345-bravo-7135) showed the
        # leg-1 park skip is only reachable when leg 1 SUCCEEDS: an exception
        # anywhere in `_find_user_participant_goals` loses that source's whole
        # first leg, and the second leg then re-admits the same goals as
        # `human-blocked-defer` / `deliberate: False`, bypassing the branch
        # above. A predicate that reads `goal` alone cannot be bypassed that
        # way, so this branch holds in the degraded case too — which is why it
        # is not folded into the candidate-shaped test above.
        #
        # DECLARED MARKER, NEVER A PROSE MATCH (guard-4015, named as binding by
        # this goal's own description): the exemption is honoured only for the
        # literal `[owner-decided: <record-id>]` token. A defer that merely SAYS
        # "do not re-ask" is still emailed. Every failure of the predicate —
        # absent marker, malformed ref, import failure — returns None and the
        # goal IS emailed, so this exemption fails toward telling the owner.
        owner_ref = owner_decided_ref(goal)
        if owner_ref:
            # Reported, never emailed, and COUNTED — a silent skip is
            # indistinguishable from a clean sweep, which is the failure this
            # whole lane exists to correct (guard-3752). The ref rides in the
            # result so a reader can open the decision record instead of
            # taking the suppression on trust.
            skipped_owner_decided += 1
            owner_decided_refs.append({"goal_id": gid, "ref": owner_ref})
            results.append({"goal_id": gid, "action": "skip",
                            "reason": "owner_decided_park",
                            "owner_decision_ref": owner_ref,
                            "shape": cand.get("shape"),
                            "age_hours": age})
            continue

        # THE OWNER'S REPLY IS ALREADY FILED (). The drain files an owner reply
        # as a directive and appends a pointer note to each goal the reply's quoted digest
        # lists; this branch leaves such a goal off the digest instead of asking again.
        # On 2026-11-09 three question goals were listed again 11 h after the owner had
        # answered, and the owner's answer sat 27 h unread.
        #
        # LEFT OFF, NEVER CLOSED: the goal stays open and an agent closes it after working
        # from the reply (guard-5063: inbound mail files goals and never closes one). It is
        # COUNTED, carries the directive id in the result, and the digest body says how many
        # were left off, so the omission is visible to the owner and to the sweep's reader
        # and a silent skip never looks like a clean sweep (guard-3752).
        #
        # TESTS THE GOAL, NOT THE CANDIDATE, for the park branch's reason: it must hold in the
        # degraded case where leg 1 failed and leg 2 re-admitted the same goals. Declared
        # marker only: the predicate honours a whole `[appended:owner-reply-filed-<id>]`
        # line, never prose, and every failure of it returns None, i.e. the goal is LISTED.
        reply_ref = owner_reply_ref(goal)
        if reply_ref:
            skipped_owner_reply += 1
            owner_reply_refs.append({"goal_id": gid, "ref": reply_ref})
            results.append({"goal_id": gid, "action": "skip",
                            "reason": "owner_reply_filed",
                            "owner_reply_directive": reply_ref,
                            "shape": cand.get("shape"),
                            "age_hours": age})
            continue

        if age is None:
            # INCLUDED, not skipped. The predecessor dropped these because they
            # could never reach the age threshold; with no threshold there is
            # nothing left for a null age to fail, so the goal belongs in the
            # digest and the age line says the age is unknown. Retires the
            #  hole for this lane at the root (16 of 796 open world
            # goals carry no created_at, 3 of them HIGH) rather than by naming
            # it in a skip counter nobody reads.
            unknown_age += 1

        eligible += 1
        results.append({"goal_id": gid,
                        "age_hours": None if age is None else round(age, 1),
                        "age_field": age_field,
                        "aspiration_id": cand.get("aspiration_id"),
                        "shape": cand.get("shape"),
                        "action": "would_escalate" if due else "would_wait"})
        batch.append((cand, goal, age, age_field))

    # ONE DIGEST, NOT N EMAILS (reclaim-routed-work.md rule 5: "Batch them into
    # a digest for the next user check-in"). The first live dry-run returned 14
    # eligible goals aged 78-103h — a per-goal send would have delivered 14
    # separate emails in one sweep. For a sweep whose entire purpose is to make
    # the user aware of a backlog, that volume is self-defeating: it trains the
    # recipient to filter the sender, which is a louder version of the silence
    # this script exists to fix. D4 reinforces it from the user's side: "I want
    # more than one goal per email".
    #
    # THE CONDITION IS `due`, AND DELIBERATELY NOT `due and batch` (D3). An empty
    # batch sends the all-clear. Adding `and batch` here is the one-token change
    # that silently reverts this goal, because the regression is invisible from
    # the outside: a skipped send and a genuinely quiet window produce the same
    # empty inbox. `test_empty_list_sends_an_all_clear_not_a_noop` is the pin.
    stalled = _find_stalled_detector_findings(sources, now)

    ok_mail = None
    mail_detail = board_detail = None
    ok_board = None
    if args.apply and due:
        # Passed only when a goal WAS left off, so the call keeps the shape every earlier
        # caller and test double was written against.
        send_kw = ({"reply_filed": (len(owner_reply_refs),
                                    sorted({r["ref"] for r in owner_reply_refs}))}
                   if owner_reply_refs else {})
        ok_mail, mail_detail = _send_digest_email(agent, batch, cadence_hours,
                                                  args.no_email, stalled, **send_kw)
        if ok_mail:
            # The board record is the schedule marker, so it is written ONLY on
            # successful delivery: marking the schedule for an email that never
            # sent would start the next window from a send that did not happen
            # and suppress the retry for a full cadence — the exact silence this
            # lane exists to fix.
            ok_board, board_detail = _post_digest_board_record(
                batch, cadence_hours, args.no_board)
            applied = len(batch)
            for r in results:
                if r.get("action") == "would_escalate":
                    r.update({"action": "escalated", "email": mail_detail,
                              "board": board_detail, "board_ok": ok_board})
        else:
            board_detail = "not_posted_no_schedule_marker_recorded"
            for r in results:
                if r.get("action") == "would_escalate":
                    r.update({"action": "failed", "email": mail_detail,
                              "board": board_detail})
            sys.stderr.write(
                "user-blocker-escalation: digest delivery FAILED (%s) — schedule "
                "marker NOT recorded for %d goal(s), will retry next sweep\n"
                % (mail_detail, len(batch)))

    print(json.dumps({
        "agent": agent,
        "now": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "cadence_hours": cadence_hours,
        "stalled_detector_findings": stalled,
        "schedule": {
            "due": due,
            "reason": schedule_reason,
            "read_ok": read_ok,
            "hours_since_last_digest": (None if hours_since_last is None
                                        else round(hours_since_last, 1)),
            "hours_until_next": (
                None if (not read_ok or hours_since_last is None or due)
                else round(cadence_hours - hours_since_last, 1)),
        },
        "dry_run": not args.apply,
        "predicate_loaded": find_pop is not None,
        # A scan that FAILED for any source is NOT a clean population: the
        # aggregate is incomplete, and a consumer that only sees the JSON
        # (the always-run battery drops stderr) must see the failure.
        # Top-level, because _findings_for reads TOP-LEVEL keys only
        # (guard-3531). `population_complete` is False iff scan_errors is
        # non-empty; the lane registers it in finds.false.
        "population_complete": not scan_errors,
        "scan_errors": scan_errors,
        # `scanned` is the deduped UNION of both legs; the leg counts overlap.
        "population": {
            "user_participant": user_participant_count,
            "human_blocked_defer": human_blocked_count,
            "human_blocked_only": scanned - user_participant_count,
            "human_blocked_predicate_loaded": load_jsonl is not None,
            # False means gates.owner_decided_park did not import, so EVERY
            # owner-decided park was emailed this sweep. Reported for the same
            # reason as the line above it: a degraded sweep that looks clean is
            # the failure mode this lane exists to correct.
            "owner_decided_predicate_loaded": _OWNER_DECIDED_LOADED,
            # False means gates.owner_reply_filed did not import, so EVERY goal with a
            # filed owner reply was listed this sweep (the safe direction).
            "owner_reply_predicate_loaded": _OWNER_REPLY_LOADED,
        },
        "scanned": scanned,
        "eligible": eligible,
        "applied": applied,
        "all_clear": due and not batch,
        # DELIVERY IS REPORTED SEPARATELY FROM `applied`, which counts GOALS.
        # On a sent all-clear `applied` is 0 — correct (zero goals escalated) and
        # indistinguishable from "nothing was sent" if it were the only signal.
        # For a lane whose entire defect was a send that nobody could tell had
        # not happened, that ambiguity is not acceptable in its own output.
        "delivery": {
            "attempted": args.apply and due,
            "shape": None if not (args.apply and due) else (
                "digest" if batch else "all_clear"),
            "ok": ok_mail,
            "detail": mail_detail,
            "board": board_detail,
            "board_ok": ok_board,
        },
        "skipped": {"deliberate": skipped_deliberate,
                    "owner_decided": skipped_owner_decided,
                    "owner_reply_filed": skipped_owner_reply},
        # The decision record behind each owner-decided suppression, so the
        # skip is auditable from the sweep's own output rather than by
        # re-reading ten defer_reasons (guard-3752: a reported, not-sent item
        # was NOT told to the owner — keep the skip visible with a reason).
        "owner_decided_parks": owner_decided_refs,
        # The directive behind each goal left off because the owner's reply is filed
        # (): the goal ids live here and not in the email, which says only
        # how many were left off, so the audit trail is this record.
        "owner_reply_filed": owner_reply_refs,
        "unknown_age": unknown_age,
        "results": results,
    }, indent=2))
    # A verdict buried in a JSON blob is still invisible — this lane exists
    # because a goal that cannot reach the user goes unnoticed until someone
    # looks. Say the two non-obvious outcomes on stderr, where the precheck
    # operator actually reads.
    if not read_ok:
        sys.stderr.write(
            "user-blocker-escalation: SCHEDULE UNREADABLE — no digest sent this "
            "sweep. This fails CLOSED on purpose (see _schedule_verdict); it "
            "retries next sweep, but a PERSISTENT read failure means the user "
            "stops hearing from this lane entirely.\n")
    if unknown_age:
        sys.stderr.write(
            "user-blocker-escalation: %d goal(s) carry no parseable timestamp — "
            "included in the digest with age reported as unknown: %s\n"
            % (unknown_age,
               ", ".join(r["goal_id"] for r in results
                         if r.get("action") != "skip"
                         and r.get("age_hours") is None)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
