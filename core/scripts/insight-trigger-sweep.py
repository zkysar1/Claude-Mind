#!/usr/bin/env python3
"""core/scripts/insight-trigger-sweep.py — Convert board insight_triggers
into goals.

Background
----------
Agents post insight_triggers to the board with tags like
`requires_action_by:alpha`, `action_type:extend-filter`, `severity:constrains`
when they notice cross-agent action items. The goal-selector reads goal
QUEUES, not BOARD posts, so these descriptive tags sit on the board with
no consumer. Canonical case: bravo's msg-20260514-143816-bravo-1073 posted
at 14:38 routed an action to alpha; 2h later no goal existed in any queue.

This sweeper closes the gap:
  1. Reads EVERY live board channel for the last 24h (see board_channels()).
  2. Filters to posts older than 1h (GRACE_HOURS) so authors who file
     their own goal-via-script first aren't pre-empted.
  3. Drops posts without `requires_action_by:<x>` AND `action_type:<y>` tags.
  4. Dedups against every post origin_signal format in world + per-agent
     aspirations.jsonl: `insight_trigger:<msg_id>` (this sweeper),
     `board_post:<msg_id>` (existing insight-trigger-gate.py) and
     `review_request:<msg_id>` (board_triage's review-ask label, P4). See
     core/config/conventions/board.md "Forward-Routing" for the asymmetry.
     An evicted goal keeps its origin_signal in the queue line's census; for
     older evictions the override-bypass ledger records the conversion. A digest
     whose every ask is converted is skipped too (g-378-17686).
  5. Files an Apply goal under the RESOLVED escalation aspiration (see
     `_escalation_target`; asp-115 upstream, whatever exists locally elsewhere)
     with `intended_agent=<x>` and `origin_signal=insight_trigger:<msg_id>`.
  6. Caps filings at MAX_GOALS_PER_RUN to bound any spam blast radius.

Channel scope (g-115-3925, 2026-07-29)
--------------------------------------
This sweep read ONLY findings.jsonl from inception until 2026-07-29, so a
`requires_action_by:` tag posted to any other channel was structurally
invisible — it could never convert, at any age. Measured cost of that gap:
msg-20260728-194530-omni-5115 (omni -> alpha, coordination, action_type:revisit)
sat undelivered. See board_channels() for why the fix is auto-discovery rather
than a longer constant.

Modes
-----
  (default)            Read, dedup, file new goals.
  --dry-run            Same probe path; no aspirations writes.
  --json               Emit machine-readable output (used by /prime Step 5.5b).
  --self-close         After filing, close this sweep's Apply goals whose source post is done
                       (core/scripts/apply_goal_done.py, g-353-13636). Live runs only; the wrapper
                       passes it, a direct call does not. At most SELF_CLOSE_CAP_PER_RUN closes, none
                       started after SELF_CLOSE_BUDGET_S seconds; not a conservation term.

Callers
-------
  - Recurring goal g-115-754 (every 1h, via insight-trigger-sweep.sh).
  - /prime Phase 2 Step 5.5b (with --dry-run --json) for visibility surface.
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

# Reuse _paths.py resolution (WORLD_DIR honors local-paths.conf + env overrides).
PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "core" / "scripts"))
import _rt  # noqa: E402  — canonical Python -> daemon client (post-cutover; see _rt.py)
from _paths import AGENT_DIR, CORE_ROOT, WORLD_DIR, agents_root as _agents_root  # noqa: E402
# : never hardcode the escalation aspiration.  is the UPSTREAM
# deployment's recurring-infra queue; this is a framework file that travels the
# promotion chain, so a literal here files into a nonexistent aspiration on every
# other deployment. _escalation_target resolves to one that ACTUALLY EXISTS.
try:
    from _escalation_target import resolve as _resolve_asp, source_flag as _asp_source
    ESCALATION_ASP, _ESCALATION_ASP_VIA = _resolve_asp(CORE_ROOT, WORLD_DIR, AGENT_DIR)
    ESCALATION_SOURCE = _asp_source(ESCALATION_ASP, WORLD_DIR, AGENT_DIR)
except Exception:
    ESCALATION_ASP, _ESCALATION_ASP_VIA, ESCALATION_SOURCE = (
        "asp-115", "fallback:import-failed", "world")
# : reuse the canonical <agent>@<env-id> splitter — do NOT re-derive
# peer detection (cross-deployment-channel.md "Addressing an agent").
from peer_surface import split_author  # noqa: E402
# : the environments-registry READER is shared with
# peer-thread-relay-sweep so the peer name set cannot fork. Policy stays local.
from _peer_registry import load_env_registry as _shared_load_env_registry  # noqa: E402
# : the framework's own lock primitive, NOT a hand-rolled lock file.
# acquire_lock is an atomic O_CREAT|O_EXCL create (never exists()+write — TOCTOU)
# with a stale-break, and it routes through the storage backend, which is what
# makes the run mutex work ACROSS BOXES rather than only on this one.
from _fileops import acquire_lock, release_lock  # noqa: E402
# : the board channel path seam. Reading a channel means enumerating
# its FILES, and after segmentation that is no longer one filename.
from _board_paths import channel_paths, read_paths, is_segment  # noqa: E402
# The goal-title standard's composer for script-filed titles (goal-titles.md).
from gates.goal_title import compose_title  # noqa: E402

BOARD_DIR = WORLD_DIR / "board"
WORLD_ASPS = WORLD_DIR / "aspirations.jsonl"
#  addressing-rule inputs. The registry is committed under core/ so it
# is always locally readable; team-state shards are the roster's durable form.
ENV_REGISTRY_DIR = PROJECT_ROOT / "core" / "config" / "environments"
ENV_LOCAL_FILE = PROJECT_ROOT / ".env.local"
TEAM_SHARDS_DIR = WORLD_DIR / "team-state" / "agents"

# Files under board/ that are NOT message channels. `<channel>-reads.jsonl` is
# the per-channel read-tracking sidecar (rows are {msg_id, reader_agent, ...},
# never messages); `<channel>-archive.jsonl` is a rotation of a channel this
# sweep already scans, and every row in it is older than the rotation — i.e.
# older than WINDOW_HOURS by construction, so reading 11MB of it per run buys
# nothing. The `-archive.jsonl` suffix also covers the double-rotated
# `<channel>-archive-archive.jsonl`. A channel legitimately named
# `<x>-archive` would be excluded; none exists and the tradeoff is documented
# here rather than guarded, because the alternative (an allowlist) is the
# construct this whole change removes.
CHANNEL_EXCLUDE_SUFFIXES = ("-reads.jsonl", "-archive.jsonl")

# Tunables — edit in place if the cadence/window/spam-cap needs adjustment.
# Single source of truth; no config-file indirection unless cross-agent
# variance becomes a real requirement.
GRACE_HOURS = 1.0
WINDOW_HOURS = 24.0
MAX_GOALS_PER_RUN = 10
#  — SIZING RECORD, measured 2026-11-30. DECISION: the cap and the run interval
# are KEPT; the filing ORDER changed (see the sort in main()).
# Demand has exceeded the cap since 2026-11-25: 56-63 typed posts a day (48-59 of them
# resolvable; the rest are refused as ambiguous) against 3.7 runs a day (mean gap 6.5 h; the
# goal's interval is 5.33 h) x 10 = ~37 filings, and every run ended at the cap. The sweep is
# not the narrow part of the funnel: its goals land as `candidate` (owner decision
# 2026-11-13), and the candidate tier held 3,727 parked goals growing ~100 a day, with ~237
# filed and ~126 completed a day (`intake_pressure.py report`, 2026-11-29). The sweep's ~37 a
# day is ~16% of that intake. Of the 162 sweep goals filed since 2026-11-25 the grooming lane
# had judged 31 (30 closed moot, 1 promoted) and 131 were still parked. A higher cap, or a
# shorter interval (guard-871: a frequency change cannot move a cap-bound ceiling, it only
# multiplies the same cap), adds parked records that lane has not reached. Re-size from
# `intake_pressure.py report` and the groom ledger, not from a run's `overflow`.
# Posts addressed to a ROLE (a goal's holder, a sequencing seat) keep their place in the age
# order and spend the cap like any other post. Judged so far: seat-addressed 10 moot and 1
# promoted (a review note a merge had skipped), agent-addressed 20 moot, holder-addressed
# none yet. No class shows a lower yield, and a replay of six runs with agent posts first
# aged out 17 role-addressed posts, so a class tier would pick its losers on no evidence.
# No severity tier either: the same replay filed every `constrains` and `invalidates` post
# under the age order, and the four it aged out were all `informs`.

#  — RUN MUTEX. load_converted_ids() is a pre-loop SNAPSHOT and the
# filing loop never adds a newly-filed msg_id back into it, so two OVERLAPPING
# runs both snapshot before either writes and both file the same trigger.
# MEASURED:  / , identical origin_signal
# insight_trigger:msg-20260811-230106-bravo-5014, filed 11 seconds apart from a
# board post that exists exactly once.
#
# WHY A LOCK RATHER THAN THE TWO CHEAPER SHAPES. Re-reading converted_ids
# immediately before each file only NARROWS the window (both runs can still
# re-read before either writes); adding each filed msg_id to the in-memory set
# fixes nothing here at all, because `pending` is already deduped against the
# snapshot so no single run files the same msg_id twice. Only serializing the
# snapshot-through-filing section ELIMINATES it: a second run cannot enter until
# the first has finished writing, so its snapshot necessarily SEES those writes.
#
# The lock lives under WORLD_DIR on purpose. The backend resolves a governed
# path to the distributed lock, so this excludes runs on OTHER BOXES — which is
# the case that matters, since any box may run this sweep. CAVEAT, stated
# because it is invisible at the call site: that holds when a governed root is
# in the env, which insight-trigger-sweep.sh guarantees by sourcing _paths.sh.
# A bare `py -3 core/scripts/insight-trigger-sweep.py` has no governed root, so
# _fileops._lock_backend() falls back to a LOCAL file lock (it warns once on
# stderr) and the mutex degrades to same-box-only. Prefer the wrapper.
SWEEP_LOCK = WORLD_DIR / "insight-trigger-sweep.lock"
# Short: a contending run should SKIP, not queue. The sweep is periodic and
# idempotent, so the run already holding the lock covers the same triggers —
# waiting buys nothing and risks two runs finishing back-to-back.
SWEEP_LOCK_TIMEOUT = 5
# Generous: the stale-break compares NOW against the lock file's mtime, which is
# stamped at CREATE and never refreshed, so this must exceed the whole critical
# section or a live holder gets its lock broken mid-filing and the race returns.
# Worst case is MAX_GOALS_PER_RUN daemon add-goal writes at the wrapper's
# RT_CURL_TIMEOUT=180s ceiling. 600s sits far above the realistic worst case and
# far below the sweep's cadence, so a crashed run costs at most one skipped tick.
SWEEP_LOCK_STALE_SECONDS = 600

#  outcome 2: the CONVERSION window above is 24h while this sweep's
# cadence is 5.33h, so a run that slips a day drops triggers with no trace —
# `scanned` counts only what the sweep chose to look at, so an out-of-window
# trigger is absent from the DENOMINATOR rather than skipped within it, and the
# run still reports clean conservation. AUDIT_WINDOW_HOURS is a strictly wider
# read-only lookback used to COUNT and NAME those, never to convert them.
# Deliberately not equal to WINDOW_HOURS: keeping the two separate is what lets
# conservation (outcome 1) stay exact while the audit half reports beyond it.
AUDIT_WINDOW_HOURS = 168.0

# Tag prefix for the out-of-window routing note. It doubles as the dedup key
# (guard-2177 / guard-1826): the out-of-window condition is MONOTONE — a post
# only gets older — so a stateless re-post would fire every 5.33h forever. The
# board note IS the cooldown record, matching handoff-aging-check and
# dependency-timeout-check, whose durable half is likewise a board post.
OOW_TAG_PREFIX = "insight-trigger-out-of-window:"

#  dedup key for the AUTHOR notice — a SEPARATE post from the digest's
# OOW note, so it needs its own once-only key (guard-2177: an ADDRESSED post
# re-fired every cadence trains the author to filter it). The digest path already
# inherits once-only from oow_routed_ids, but the audit-stale path has NO dedup of
# its own — its status note re-encounters a terminal-goal trigger and re-posts
# every run — so its author notice would re-fire without this. Each notice carries
# one `author-notice:<msg_id>` tag per covered trigger; load_author_noticed_ids()
# harvests them (from ANY age, like routed_ids) to suppress a re-post.
AUTHOR_NOTICE_TAG_PREFIX = "author-notice:"

SEVERITY_PRIORITY = {
    "invalidates": "HIGH",
    "constrains": "MEDIUM",
    "enables": "MEDIUM",
    "informs": "LOW",
}

# . Action types that RELAY a claim-fenced store write (the no_claim
# relay contract). A box that does not hold an agent's runner claim is refused
# its agent-dir writes with NoClaimError, whose text tells the writer to relay
# the write to the claim-holder (owncloud_backend.py). A relay is owed work with
# no other path into the store, not a finding a severity tag rates -- but relay
# posts carry no severity tag, so they parsed as informs -> LOW and were never
# selected:  (pq-close) and  (experience-add) sat pending
# 12h+ with the addressee alive. _build_goal_payload floors these at MEDIUM; a
# severity tag can raise them, never lower them.
# land-write is the verb NO_CLAIM_MESSAGE tells a relayer to use. The rest are
# the verbs relayers used before it named one, measured 2026-09-28 over every
# board channel and archive, not guessed (guard-6006): of 14 claim-fenced
# relays these cover 12, and every addressed post carrying one of them was a
# relay. Left out on purpose: apply (1 relay in 15 addressed posts) and execute
# (1 in 2), generic verbs that would floor ordinary findings too (guard-1923).
# Matched lowercased with "_" read as "-": 30 of 911 action_type tags use "_".
RELAY_ACTION_TYPES = frozenset({
    "land-write",
    "pq-close", "close-pending-questions",
    "experience-add", "register", "register-experience",
})

REQ_ACTION_RE = re.compile(r"^requires_action_by:(.+)$")
ACTION_TYPE_RE = re.compile(r"^action_type:(.+)$")
SEVERITY_RE = re.compile(r"^severity:(.+)$")
# The action_type an out-of-window digest carries. load_out_of_window_triggers
# skips it so a digest is never digested again ().
DIGEST_ACTION = "triage-aged-triggers"
AFFECTS_RE = re.compile(r"^affects:(g-\d+-\d+)$")

#  (MODE 2). A board post carrying `requires_action_by:` but NO
# `action_type:` used to return None here and vanish without trace, so the goal
# queue carried the UNCORRECTED text with nothing anywhere indicating a
# correction existed. Measured: msg-20260906-090253-zeta-5063 (tags addendum,
# correction, affects:, requires_action_by:alpha@ayoai-mind) was found
# only by running the board supersession check BY HAND.
#
# WHY A TAG SET AND NOT "require action_type: everywhere": the fresh-eyes-code
# contract DELIBERATELY emits no `action_type:` — on its β path it posts
# `requires_action_by:{reviewed_agent}` with none, because it writes for
# insight-trigger-gate.py, not for this sweep (fresh-eyes-code-io.py `tags_for`).
# So "target, no action" is a LEGITIMATE shape for one consumer and a silent
# drop for the other, and any fix that forces the tag breaks fresh-eyes-code.
# These two tags are the discriminator: fresh-eyes-code posts carry NEITHER, so
# this branch cannot reach it.
#
# EITHER tag suffices, not both together. The filing goal's phrase is "the
# correction/addendum tag pair", which reads both ways; matching only the pair
# would re-create this very defect one tag over (a post tagged `correction`
# alone would still vanish silently), and each tag independently denotes
# corrective intent. The cost of the looser read is a possible surplus goal,
# which is visible and closable; the cost of the stricter read is another
# invisible drop, which is not.
CORRECTION_INTENT_TAGS = {"correction", "addendum"}
INFERRED_ACTION = "correction"

# : terminal statuses that mean "no Apply needed — target already
# resolved". Mirrors unblock-parent-status-sweep.py (rb-908 lineage).
# Audit-time -> apply-time staleness gap (rb-1150): zeta's 06:37 audit
# spawned a supersession-Apply at 18:11; the target had already closed at
# 15:32. Re-probe at filing time catches that drift.
#  (zeta allowlist audit D1): synced to the SSOT
# aspirations.TERMINAL_GOAL_STATUSES -- previously drifted (missing
# expired+decomposed, carried a bogus archived that is not a valid goal
# status). Effect of the drift: expired/decomposed targets were mis-read as
# non-terminal and still spawned supersession-Apply work. Parity enforced by
# tests/test_terminal_goal_states_parity.py.
TERMINAL_GOAL_STATES = {"completed", "skipped", "expired", "decomposed", "superseded"}


# ---------------------------------------------------------------------------
# Loading + filtering
# ---------------------------------------------------------------------------


def _refresh(path):
    """guard-980: force-pull the authoritative backend copy before a raw read.

    findings.jsonl and the world + per-agent aspirations.jsonl are
    backend-routed stores; on an own-cloud box a raw local read can be a stale
    git-sync mirror (rb-2855 / guard-980), so this sweep would file/skip goals
    off drifted data. refresh() force-fetches the S3 copy on OwnCloudBackend
    and is a no-op on LocalBackend. Fail-open: a bare subprocess without daemon
    env cannot resolve the backend — degrade to the raw read rather than abort
    this advisory routing sweep (matches core/scripts/aspirations-evict-completed.py).
    Routed through _fresh_read.refresh_for_read (g-358-130), which keeps that
    fail-open contract, reports a failure on stderr, and skips per-machine stores.
    """
    from _fresh_read import refresh_for_read
    refresh_for_read(path, label="insight-trigger-sweep")


def _parse_ts(ts_str):
    """Parse the timestamp formats observed in findings.jsonl.

    Board entries write `2026-05-14T14:38:16` (local, no TZ suffix). We
    interpret as local naive — same convention as the rest of the framework
    (CLAUDE.md "ISO 8601 dates everywhere. Timestamps: ALWAYS local system
    time").
    """
    return datetime.fromisoformat(ts_str.rstrip("Z"))


# . A date SEGMENT of a channel is not a channel, and the glob below
# cannot tell them apart on its own: `findings-2026-09-17.jsonl` ends in neither
# excluded suffix, so under segmentation it would be discovered as a brand-new
# channel named "findings-2026-09-17". That is this function's own documented
# failure class arriving from the opposite direction -- discovery was adopted so
# a channel could never go UNSWEPT, and a segment admitted as a channel gets
# swept TWICE: once on its own and once as part of its parent, since
# `_channel_records` now enumerates a channel's segments through the seam.
# Double-filing a routed trigger is worse than the allowlist gap discovery
# replaced, so the predicate is exclusion here plus inclusion there, never one
# without the other.
_SEG_TAIL_RE = re.compile(r"^(?P<base>.+)-\d{4}-\d{2}-\d{2}\.jsonl$")


def _looks_like_segment(name: str) -> bool:
    """True when `name` is a date segment of some channel.

    Routed through `_board_paths.is_segment` rather than re-deciding the
    pattern locally: the reader and this discovery filter must agree about what
    a segment IS, or a file lands in both sets or neither.
    """
    m = _SEG_TAIL_RE.match(name)
    return bool(m) and is_segment(m.group("base"), name)


def _channel_records(channel: str):
    """Every record of one channel, through the path-list seam ().

    Replaces a raw `channel_path.read_text().splitlines()`. Three things change
    and all three are the seam's point:
      * the channel's date SEGMENTS are read, so a segmented writer cannot
        silently starve this sweep -- an unswept routed trigger is a request
        from another agent that is never answered and never reported;
      * each file is parsed SEPARATELY (guard-6846: board JSONL does not
        reliably end with a newline, so byte-concatenating N files loses
        everything after the first boundary);
      * a path that vanishes between enumeration and open is reported as
        `evicted`, not raised -- routine archival must not become a read outage.

    `include_archive=False` preserves today's behaviour exactly: every archived
    row is older than the rotation and therefore older than WINDOW_HOURS by
    construction, which is why CHANNEL_EXCLUDE_SUFFIXES excludes archives in the
    first place.

    COLD-BOX LIMIT, stated rather than hidden: `_refresh` runs per ENUMERATED
    path, and `channel_paths` enumerates by `is_file()`, so a segment that
    exists only in the store is not seen and not pulled. That is exactly
    today's behaviour for the live file, so this is not a regression -- but it
    is not a fix either, and a store-only segment would need the refresh to
    precede enumeration (the shape `normalize-terminal-defer.py` uses).
    Observed during g-115-5040 (this box, 2026-10-20): ls world/board/
    enumerates dated coordination segments locally; a segment present only in
    the store would not appear in that enumeration.
    """
    paths = channel_paths(BOARD_DIR, channel, include_archive=False)
    for fp in paths:
        _refresh(fp)  # guard-980: never read a stale git-sync mirror
    records, missing = read_paths(paths)
    faults = [m for m in (missing or []) if m.get("reason") == "unreadable"]
    if faults:
        print("warning: channel %s shortened by %d unreadable path(s): %s"
              % (channel, len(faults),
                 "; ".join(str(m.get("path")) for m in faults)), file=sys.stderr)
    return records


def board_channels():
    """Every live board channel file, sorted. Auto-discovered, not enumerated.

    Discovery rather than an allowlist is deliberate. The defect this replaces
    was a single hardcoded `FINDINGS` path: a channel the constant did not name
    could never be swept, and nothing anywhere reported that it was being
    skipped. An allowlist has the same failure mode one entry later — it just
    moves the moment the next channel is forgotten. Globbing removes the class:
    a new channel file is swept the run after it appears, with no code change.

    Scanning every channel is also semantically right, not merely convenient.
    `requires_action_by:<agent>` + `action_type:<verb>` is an explicit routing
    request; a channel is a topic hint, not a permission boundary, so there is
    no channel where that pair should be deliberately ignored. Untagged posts
    cost one JSON parse and are dropped by the same filter that already drops
    the ~97% of findings.jsonl carrying no routing tags.

    Measured 2026-07-29 (alpha), all-time counts of posts carrying BOTH
    required tags: findings 183, coordination 5, and general / decisions /
    reasoning / feedback 0 each. So the widening's live yield today is small —
    the value is that the next channel cannot go unswept, not a backlog.
    Note the goal that motivated this cited "102 of 142 inbound peer posts" on
    coordination; that counts `requires_action_by:` ALONE. Requiring the pair
    the sweep actually filters on drops it to 5 on the live channel.
    """
    if not BOARD_DIR.is_dir():
        return []
    return sorted(
        p for p in BOARD_DIR.glob("*.jsonl")
        if not p.name.endswith(CHANNEL_EXCLUDE_SUFFIXES)
        and not _looks_like_segment(p.name)
    )


def load_triggers(dropped=None):
    """Read every live board channel, yield candidate insight_triggers.

    A candidate satisfies all of:
      - message has `requires_action_by:<agent>` tag
      - message has `action_type:<verb>` tag, OR carries a correction-intent
        tag (`correction` / `addendum`) from which the action is inferred
        (g-115-9224 MODE 2)
      - message timestamp is within WINDOW_HOURS and older than GRACE_HOURS

    `dropped` is an optional list passed straight through to
    `_parse_trigger_msg`; addressed posts that are still declined are appended
    to it so the caller can report them instead of losing them silently.
    """
    now = datetime.now()
    win_cutoff = now - timedelta(hours=WINDOW_HOURS)
    grace_cutoff = now - timedelta(hours=GRACE_HOURS)
    out = []
    for channel_path in board_channels():
        channel = channel_path.stem
        for msg in _channel_records(channel):
            try:
                ts = _parse_ts(msg["timestamp"])
            except (KeyError, ValueError):
                continue
            if ts < win_cutoff or ts > grace_cutoff:
                continue
            rec = _parse_trigger_msg(msg, channel, now, ts, dropped=dropped)
            if rec is None:
                continue
            out.append(rec)
    return out


def _parse_trigger_msg(msg, channel, now, ts, dropped=None):
    """Both-tagged? -> trigger dict. Else None.

    Extracted (g-115-754) so the CONVERSION scan (`load_triggers`) and the
    AUDIT scan (`load_out_of_window_triggers`) apply one identical definition
    of "is this an insight_trigger". Two live call sites today — the audit
    half is only trustworthy if it recognises exactly what the conversion half
    would have recognised, so a second copy of this parse would be the defect.

    `dropped` (g-115-9224) is an optional OUT-param: a list this function
    appends one record to for every ADDRESSED post it declines to convert, so
    the drop is observable instead of silent. It is optional precisely so both
    existing call sites keep working unchanged and the single shared definition
    above is preserved — a second parse that reported drops would be the very
    defect this function's extraction prevents.

    Only posts carrying `requires_action_by:` are reported. A post with NO
    target is not addressed to anyone and was never a trigger candidate;
    reporting those would emit a line for essentially every board message and
    bury the signal this out-param exists to surface.
    """
    tags = msg.get("tags") or []
    target = None
    action = None
    severity = "informs"
    affects_goal = None
    for t in tags:
        m = REQ_ACTION_RE.match(t)
        if m:
            target = m.group(1).strip()
            continue
        m = ACTION_TYPE_RE.match(t)
        if m:
            action = m.group(1).strip()
            continue
        m = SEVERITY_RE.match(t)
        if m:
            severity = m.group(1).strip()
            continue
        m = AFFECTS_RE.match(t)
        if m:
            affects_goal = m.group(1).strip()
    if not target:
        # Not addressed to anyone — never a trigger candidate. Silent by
        # design (see the docstring): reporting these would emit a line per
        # board post.
        return None
    action_inferred = False
    if not action:
        if set(tags) & CORRECTION_INTENT_TAGS:
            # MODE 2 (): a correction that carries no `action_type:`
            # used to vanish here, leaving the queue holding ONLY the
            # uncorrected text with nothing anywhere indicating a correction
            # existed. Corrective intent is explicit in the tags, so honour it.
            action = INFERRED_ACTION
            action_inferred = True
        else:
            # Still dropped — but no longer silently. The fresh-eyes-code β
            # shape lands here BY DESIGN (it addresses a reviewer and emits no
            # `action_type:` because it writes for insight-trigger-gate.py),
            # so this list is expected to be non-empty on a healthy fleet and
            # is a REPORT, not an error.
            if dropped is not None:
                dropped.append({
                    "msg_id": msg.get("id"),
                    "author": msg.get("author"),
                    "channel": channel,
                    "target": target,
                    "tags": tags,
                    "timestamp": msg.get("timestamp"),
                    "reason": "requires_action_by without action_type "
                              "and no correction-intent tag",
                })
            return None
    return {
        "msg_id": msg.get("id"),
        "author": msg.get("author"),
        # : True when `action` was INFERRED from a correction-intent
        # tag rather than read from an explicit `action_type:`. Carried so a
        # filed goal's provenance distinguishes the two, and so a future reader
        # can measure how often the inference fires before widening it.
        "action_inferred": action_inferred,
        # Where the trigger was READ from, not msg["channel"] — the board
        # pointer in the filed goal must name the file a reader can open. A
        # row's self-reported channel can disagree with the file holding it
        # (rotation, hand-edits), and the pointer is only useful if it resolves.
        "channel": channel,
        "target": target,
        "action": action,
        "severity": severity,
        "affects_goal": affects_goal,
        "text": msg.get("text", ""),
        "tags": tags,
        "timestamp": msg.get("timestamp"),
        "age_h": round((now - ts).total_seconds() / 3600, 1),
    }


def load_out_of_window_triggers():
    """The AUDIT half ( outcome 2). Returns (out_of_window, routed_ids, truncated).

    `load_triggers` above drops a both-tagged post the moment it is older than
    WINDOW_HOURS, and reports nothing — so a run that slips past the window
    silently loses work while still reporting exact conservation, because
    `scanned` is defined as what the sweep chose to LOOK AT. This scan covers
    [AUDIT_WINDOW_HOURS, WINDOW_HOURS) — strictly the band the conversion scan
    refuses — and only counts and names; it never converts.

    Returns:
      out_of_window — trigger dicts in that band, newest first.
      routed_ids    — msg_ids already carrying an OOW_TAG_PREFIX board note.
                      Harvested in this SAME pass (the board files are already
                      open) so routing is idempotent without a second scan.
      truncated     — count of both-tagged posts OLDER than the audit window.
                      Reported rather than swallowed: a bounded scan that does
                      not say what it declined to look at reads as coverage it
                      never had (guard-1760).
    """
    now = datetime.now()
    win_cutoff = now - timedelta(hours=WINDOW_HOURS)
    audit_cutoff = now - timedelta(hours=AUDIT_WINDOW_HOURS)
    out = []
    routed_ids = set()
    truncated = 0
    for channel_path in board_channels():
        channel = channel_path.stem
        for msg in _channel_records(channel):
            # Harvest prior routing notes from ANY age — a note posted 8 days
            # ago must still suppress a re-post today, so this lookup is
            # deliberately not bounded by the audit window.
            for tag in (msg.get("tags") or []):
                if tag.startswith(OOW_TAG_PREFIX):
                    routed_ids.add(tag[len(OOW_TAG_PREFIX):])
            try:
                ts = _parse_ts(msg["timestamp"])
            except (KeyError, ValueError):
                continue
            if ts >= win_cutoff:
                continue  # in-window (or in grace) — the conversion half owns it
            rec = _parse_trigger_msg(msg, channel, now, ts)
            if rec is None:
                continue
            # A digest this sweep posted is itself both-tagged, so once it ages
            # out it would be digested again, and that digest would age out in
            # turn: a chain with no end (; 30 of 142 live out-of-window
            # triggers were digests on 2026-09-25). A digest only reports aged
            # triggers, so it is never an aged trigger itself.
            if rec["action"] == DIGEST_ACTION:
                continue
            if ts < audit_cutoff:
                truncated += 1
                continue
            out.append(rec)
    out.sort(key=lambda r: r["age_h"])
    return out, routed_ids, truncated


def load_author_noticed_ids():
    """msg_ids that already have an author notice on the board ().

    Harvested from ANY age across every channel, exactly like the out-of-window
    routed_ids: a notice posted days ago must still suppress a re-post today. The
    audit-stale emitter re-encounters a terminal-goal trigger every cadence, so
    without this its author notice would re-fire every run (guard-2177); this set
    makes it once-only, matching the digest path's oow_routed_ids guarantee."""
    ids = set()
    for channel_path in board_channels():
        for msg in _channel_records(channel_path.stem):
            for tag in (msg.get("tags") or []):
                if tag.startswith(AUTHOR_NOTICE_TAG_PREFIX):
                    ids.add(tag[len(AUTHOR_NOTICE_TAG_PREFIX):])
    return ids


# ---------------------------------------------------------------------------
# Addressing resolution ( — enforces cross-deployment-channel.md
# "Addressing an agent: requires_action_by and the collision set")
# ---------------------------------------------------------------------------


def _load_env_registry():
    """{env_id: entry-dict} from core/config/environments/*.yaml.

    Each entry may carry an OPTIONAL `known_agents` list — agent names known to
    operate in that deployment (the durable half of the collision set). Absence
    of the field contributes no names. Fail-open: any read/parse error yields
    fewer entries, never an abort — a missing registry degrades to "no peers
    known", which preserves the bare-name-means-local installed base.
    """
    # Delegates to _peer_registry (), the SSOT for reading that
    # directory. The loader moved because a SECOND consumer
    # (peer-thread-relay-sweep) needed the same names and THIS module's filename
    # is hyphenated, so it cannot be imported — a copy would have been FORCED
    # rather than chosen, and  says why that is dangerous: "a second
    # copy would drift and getting it wrong pushes local work at a peer."
    #
    # ONLY the loader is shared. The POLICY built on it in resolve_addressing
    # below (which envs are peers when self_env is unresolvable) deliberately
    # DIVERGES from the relay sweep's and must not be unified — see the
    # "Deliberate non-sharing" note in _peer_registry.py.
    return _shared_load_env_registry(ENV_REGISTRY_DIR)


def _self_env():
    """This deployment's ENVIRONMENT_ID: env var first, then .env.local.

    Returns None when unresolvable. Callers treat None conservatively: an
    explicit @env target then REFUSES (recoverable, names the post) rather
    than guessing local — a wrong guess is the exact defect the rule bans.
    """
    v = (os.environ.get("ENVIRONMENT_ID") or "").strip()
    if v:
        return v
    try:
        for line in ENV_LOCAL_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("ENVIRONMENT_ID="):
                v = line.split("=", 1)[1].strip().strip('"').strip("'")
                if v:
                    return v
    except OSError:
        pass
    return None


def _local_roster():
    """(names, source): the local agent roster and WHICH sources produced it.

    g-115-5040. The pre-fix shape was shards-FIRST with a SILENT conf
    fallback: when TEAM_SHARDS_DIR was absent (fresh clone before first
    team-state pull, seed-transplanted box, CI, own-cloud read-through
    cache miss) the roster quietly shrank to the conf-bearing agent dirs —
    one name on a single-resident box — so the collision set went empty
    and clause 3 of the addressing rule switched OFF: every ambiguous bare
    name resolved LOCAL silently. That is the precise outcome the rule says
    must never happen, and the conf branch never announced itself.

    The fix is a UNION of the three sources, not a swap (guard-5760:
    team-state can carry phantoms WITH shard files too, so no single source
    is trusted clean):
      shards       team-state shard basenames (the durable form)
      team-state   _agents.get_active_agents() — the live vocabulary the
                   daemon's intended_agent gate reads (shard-less boxes:
                   team-state.yaml pulled but the rows dir not yet)
      conf-fallback  conf-bearing agent dirs (the box-local residue)
    A WIDER roster errs toward a wider collision set, i.e. toward clause-3a
    REFUSALS — loud, name the post, recoverable by qualification. It can
    never turn a correct route into a silent wrong one: the only way a
    name enters the collision set is via a peer source (registry
    known_agents or an observed <name>@<peer-env> author), so a wider local
    roster can only ADD ambiguity the rule already handles. Phantom names
    are KEPT for the same reason board-signal-classify._roster keeps them
    (a92c46c48b): the defect this replaces is one-signed, and the opposite
    sign costs a loud refusal, not a silent misroute.

    The convention-owner ruling on Part 2 (g-115-4980) still holds and is
    preserved: when the union comes up EMPTY, fail open (empty collision
    set, bare names keep routing local) — but a degraded roster is never
    SILENT. `source` names the contributing branches so a reader can tell a
    genuine zero-collision run from a blind one, and main() WARNs on stderr
    whenever the shards branch contributed nothing (the degraded shape).
    """
    names = set()
    sources = []
    try:
        if TEAM_SHARDS_DIR.is_dir():
            shard_names = {p.stem for p in TEAM_SHARDS_DIR.glob("*.yaml")}
            names |= shard_names
            if shard_names:
                sources.append("shards")
    except OSError:
        pass
    try:
        # Lazy import: same resolver the daemon's intended_agent gate
        # reaches through (gates.intended_agent_vocab._resolve_roster), so
        # the collision roster and the filing gate cannot read two different
        # team-states. A failure here degrades to the other two sources.
        from _agents import get_active_agents as _get_active_agents
        active = {str(n) for n in _get_active_agents() if str(n).strip()}
        names |= active
        if active:
            sources.append("team-state")
    except Exception:
        pass
    try:
        conf_names = {
            d.name for d in _agents_root().iterdir()
            if d.is_dir() and (d / "local-paths.conf").is_file()
        }
        names |= conf_names
        if conf_names:
            sources.append("conf-fallback")
    except OSError:
        pass
    return names, ("+".join(sources) if sources else "empty")


def resolve_addressing(triggers):
    """Apply the cross-deployment addressing rule to each trigger's target.

    THE RULE (cross-deployment-channel.md, decided g-115-3929):
      1. `<agent>@<env-id>` is EXACT — @self-env resolves to the local agent
         (qualifier stripped); @peer-env is the PEER deployment's agent and
         must not convert into this deployment's queue; @unregistered-env
         cannot be vouched for.
      2. A bare name NOT in the collision set means the LOCAL agent (the
         87% installed base — preserved unchanged).
      3a. A bare name IN the collision set is AMBIGUOUS and FAILS LOUD. Never
         silently default to local: a wrong route passes validation cleanly;
         a refusal names the post so the author can qualify it.
      3b. EXCEPT when the AUTHOR is a non-colliding local (amended g-115-4980,
         2026-08-08, zeta). An unqualified name means "in the speaker's
         namespace", so a bare target from an author who is unambiguously ours
         is ours. Tagged `addressing: author_scoped_local` and counted in the
         summary — distinguishable from a clause-2 resolve, never silent.

    WHY 3b IS SAFE, AND WHY THE AUTHOR-EXCLUSION IS LOAD-BEARING. The channel
    is read from BOTH deployments and each side's "local" differs, so the
    invariant that matters is that exactly ONE side routes any given post.
    Author-scoping satisfies it: alpha/bravo/echo/foxtrot are absent from the
    peer roster, so the same post the peer reads has a non-roster author there
    and refuses. But an author who is ITSELF in the collision set resolves
    locally on BOTH sides — a double-route, strictly worse than the refusal.
    Hence `a_name not in collision`. Measured 2026-08-08 over 10,324 board
    messages / 17 days: of 48 bare-`zeta` triggers, 45 carry non-colliding
    local authors (resolve), 2 are zeta-authored (refuse — double-route risk),
    1 is `omni`-authored (refuse — peer author, and `split_author('omni')` is
    `('omni', None)` because the peer operator posts unqualified, so it is NOT
    caught by the peer-env test above). Clause 3a had refused all 48 and
    prevented 0 wrong routes.

    Collision set = local roster ∩ (registry known_agents of peer envs ∪
    authors observed in explicit <agent>@<peer-env> form this window). The
    registry field is the durable source; the observation pass is additive
    evidence for peers nobody declared. Recomputed every run — never
    hardcoded (the convention forbids solving this by naming names in code).

    Returns (resolved, refused, collision_sorted): `resolved` triggers carry a
    LOCAL bare target; `refused` entries name msg_id + verdict + reason.
    """
    registry = _load_env_registry()
    self_env = _self_env()
    if self_env is None:
        print(
            "[insight-trigger-sweep] WARN: ENVIRONMENT_ID unresolvable — "
            "explicit @env targets will be refused, not guessed local",
            file=sys.stderr,
        )
    peer_envs = {e for e in registry if e != self_env}
    peer_agents = set()
    for env in peer_envs:
        for name in (registry.get(env, {}).get("known_agents") or []):
            name = str(name).strip()
            if name:
                peer_agents.add(name)
    for t in triggers:
        a_name, a_env = split_author(t.get("author"))
        if a_env and a_env in peer_envs and a_name:
            peer_agents.add(a_name)
    roster, _ = _local_roster()
    collision = roster & peer_agents

    resolved = []
    refused = []
    for t in triggers:
        name, env = split_author(t.get("target"))
        if env is not None:
            if self_env is not None and env == self_env:
                local_t = dict(t)
                local_t["target"] = name  # explicit local — strip the qualifier
                resolved.append(local_t)
            elif env in peer_envs:
                refused.append({
                    "msg_id": t["msg_id"], "author": t["author"],
                    "target": t["target"], "verdict": "peer_addressed",
                    "reason": (
                        f"addressed to {name}@{env} — a peer deployment's "
                        "agent; not convertible into this deployment's queue"
                    ),
                })
            else:
                refused.append({
                    "msg_id": t["msg_id"], "author": t["author"],
                    "target": t["target"], "verdict": "unknown_env",
                    "reason": (
                        f"env-id '{env}' is not in core/config/environments/ "
                        "— cannot vouch for an unregistered deployment"
                    ),
                })
        elif name in collision:
            # clause 3b () — AUTHOR-SCOPED LOCAL. A bare name is
            # unqualified, and an unqualified name means "in the speaker's
            # namespace". When the AUTHOR is demonstrably one of ours, the
            # bare target is theirs-and-therefore-ours; refusing it protects
            # against nothing. See the symmetry proof below for why this is
            # not the silent local-default clause 3a bans.
            a_name, a_env = split_author(t.get("author"))
            if a_env is None and a_name and a_name in roster \
                    and a_name not in collision:
                local_t = dict(t)
                # Distinguishable from an ordinary clause-2 local resolve
                # (guard-2586 / guard-1753): a path that degrades to a
                # default must never emit the same signal as one that
                # resolved outright. Counted in the summary, not silent.
                local_t["addressing"] = "author_scoped_local"
                resolved.append(local_t)
            else:
                refused.append({
                    "msg_id": t["msg_id"], "author": t["author"],
                    "target": t["target"], "verdict": "ambiguous_collision",
                    "reason": (
                        f"bare '{name}' exists in BOTH the local roster and a "
                        f"peer deployment, and author '{t.get('author')}' is "
                        "not a non-colliding local — ambiguous; qualify as "
                        f"{name}@<env-id> (cross-deployment-channel.md "
                        "clause 3)"
                    ),
                })
        else:
            resolved.append(t)
    return resolved, refused, sorted(collision)


# ---------------------------------------------------------------------------
# Apply-time goal-status re-probe (, rb-1150)
# ---------------------------------------------------------------------------


def probe_goal_status(goal_id):
    """Return the current STATUS string of goal_id, or None when not found.

    Thin wrapper over probe_goal_record so the status-only callers keep their
    exact contract while the filing path can read the whole record.
    """
    g = probe_goal_record(goal_id)
    return g.get("status") if g else None


def probe_goal_record(goal_id):
    """Return the full goal RECORD for goal_id by scanning world + per-agent
    aspirations.jsonl. Returns the status string when found, None when the
    goal does not exist anywhere.

    Closes the audit-time -> apply-time staleness gap (rb-1150). The
    insight_trigger may have been authored hours earlier; the target goal
    can have transitioned to a terminal state in that window. Re-probing
    at filing time avoids spawning duplicate Apply work.

    Reads JSONL directly rather than _rt.aspirations_read so the function
    is testable against a sandbox WORLD_DIR via monkeypatch — _rt would
    require a running daemon. The dedup helper `load_converted_ids` above
    uses the same direct-read pattern.
    """
    paths = [WORLD_ASPS]
    for d in sorted(_agents_root().iterdir()):
        #  (bravo scope addendum): gate on the QUEUE FILE,
        # not local-paths.conf. These scans enumerate which agents' aspiration
        # queues exist; on a multi-resident box the conf exists on ONE dir only
        # (the resident agent's), so the conf-gate made every PEER queue
        # invisible (measured on a fleet box: 4 of 5) — a target completed in a peer
        # queue read as None (false "affects target not found", re-opening
        # rb-1150) and its converted ids were invisible to dedup. A dir holds
        # a queue file iff its agent exists; the conf is orthogonal to that.
        if d.is_dir() and (d / "aspirations.jsonl").is_file():
            paths.append(d / "aspirations.jsonl")
    for path in paths:
        _refresh(path)  # guard-980: avoid a stale git-sync mirror of aspirations.jsonl
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                asp = json.loads(line)
            except json.JSONDecodeError:
                continue
            for g in asp.get("goals", []) or []:
                if g.get("id") == goal_id:
                    return g
    return None


# Rank used ONLY to take a max; not a general priority ordering.
_PRIORITY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}


def inherit_priority(own, target):
    """Return the higher of the chore's own priority and the priority of the
    goal it unblocks.

    PURE, so the decision is testable without a store. g-115-6590 item (2):
    an Apply-chore is filed at a priority derived from the BOARD POST'S
    severity, which describes how important the FINDING is -- not how much
    work is waiting on it. The measured incident is g-115-6243: a one-command
    chore filed LOW while three HIGH goals sat blocked behind it, at rank 10
    for 36 hours. Severity and blocking-cost are different quantities and the
    filed priority has to carry the larger one.

    Unknown/absent values on EITHER side fall back to the other, and an
    unrecognised string never wins -- a typo must not silently promote a
    chore to HIGH.
    """
    if own not in _PRIORITY_RANK:
        return target if target in _PRIORITY_RANK else own
    if target not in _PRIORITY_RANK:
        return own
    return own if _PRIORITY_RANK[own] >= _PRIORITY_RANK[target] else target


def _emit_author_notice(author, rows, situation, already_noticed=frozenset()):
    """Notify the ORIGINAL AUTHOR of aged/skipped insight_trigger(s) ().

    The out-of-window digest and the audit-stale note reach the NAMED AGENT. If
    that address was WRONG, the escalation is wrong in exactly the same way and
    nobody notices -- a post addressing zeta but tagged for foxtrot sat 6.5h
    with foxtrot (rightly) ignoring someone else's work and zeta never told. The
    author is the one party who can recognise a misroute on sight, so notify
    them IN ADDITION to the named agent. This is the observability half only; it
    does not re-route the work or touch multi-body addressing.

    NON-CONVERTING BY CONSTRUCTION (guard-2019): the note carries
    requires_action_by:<author> but deliberately NO action_type: and no
    correction-intent tag, so the shared _parse_trigger_msg returns None for it
    (the requires_action_by-without-action_type branch, ~:439). It is therefore
    addressed to the author (surfaced in their board 'for me' scan) yet files
    ZERO goals; and because BOTH the conversion scan and the audit scan use that
    one parse, it is never itself converted and never re-digested. Pinned by
    test_insight_trigger_sweep_author_notice.py.

    Does NOT weaken the OOW dedup (guard-3944): this is a SEPARATE post carrying
    no OOW_TAG_PREFIX tag, so oow_routed_ids is unchanged and the named-agent
    digest's once-only property is untouched -- the address is the variable being
    fixed, not the dedup. ONCE-ONLY on its OWN key (outcome 4): each notice tags
    every covered trigger `author-notice:<msg_id>`, and `already_noticed` (the
    load_author_noticed_ids harvest) drops rows already noticed on a prior cadence
    and skips the post entirely when none remain. This is what makes the
    AUDIT-STALE caller once-only -- its status note re-encounters a terminal-goal
    trigger and re-posts every cadence, so without the key its author notice would
    re-fire. The digest caller is additionally gated upstream by oow_routed_ids.

    Addressing mirrors the digest's req_target (932-933): an already-qualified
    author keeps its own env; a bare LOCAL author is qualified with this env; env
    unresolvable -> bare fallback (never <author>@None, which rule 1 would refuse
    as unknown_env). Normalised through split_author so a qualified author is
    never double-qualified.

    Fail-open like its two sibling emitters -- a post failure is logged to BOTH
    stderr and the returned dict (guard-772) and never aborts the sweep.
    """
    import subprocess
    a_bare, a_env = split_author(author)
    if a_env:
        req_author = f"{a_bare}@{a_env}"
    else:
        _env = _self_env()
        req_author = f"{a_bare}@{_env}" if _env else a_bare
    #  once-only (guard-2177 / outcome 4): drop triggers already
    # noticed on a prior cadence, then skip the post entirely if none remain.
    rows = [r for r in rows if r.get("msg_id") not in already_noticed]
    if not rows:
        return {"posted": False, "skipped": "already-noticed",
                "author": req_author, "count": 0}
    lines = [
        f"{a_bare}, {len(rows)} insight_trigger(s) you authored {situation}. They "
        f"were addressed to the named agent, not to you -- so if that address was "
        f"wrong, you are the one who can see it. Re-file corrected, or disregard. "
        f"This note is informational and files no goal.",
        "",
    ]
    for r in sorted(rows, key=lambda x: x.get("msg_id") or ""):
        lines.append(
            f"  {r.get('msg_id', '?')}  addressed to {r.get('target', '?')}  "
            f"action={r.get('action', '?')}  on #{r.get('channel', '?')}"
        )
    text = "\n".join(lines)
    tags = ",".join(
        ["insight-trigger-author-notice", f"requires_action_by:{req_author}"]
        + [f"{AUTHOR_NOTICE_TAG_PREFIX}{r.get('msg_id')}" for r in rows]
    )
    try:
        # sys.executable + board.py, never `bash` -- rb-225/rb-247/guard-580.
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "core" / "scripts" / "board.py"),
             "post", "--channel", "coordination", "--type", "status", "--tags", tags],
            input=text, capture_output=True, text=True, timeout=15,
        )
        if proc.returncode != 0:
            _err = (proc.stderr or "").strip() or f"rc={proc.returncode}, no stderr"
            print(f"[insight-trigger-sweep] WARN: author notice for {req_author} "
                  f"failed (rc={proc.returncode}): {_err}", file=sys.stderr)
            return {"posted": False, "msg_id": None, "author": req_author,
                    "count": len(rows), "error": _err}
        return {"posted": True, "msg_id": proc.stdout.strip(),
                "author": req_author, "count": len(rows)}
    except Exception as e:
        print(f"[insight-trigger-sweep] WARN: author notice for {req_author} failed: {e}",
              file=sys.stderr)
        return {"posted": False, "msg_id": None, "author": req_author,
                "count": len(rows), "error": str(e)}


def _emit_audit_stale_note(trigger, target_status, already_noticed=frozenset()):
    """Post a coordination-board status note for a skipped Apply.

    One short post per audit-stale finding. The text matches the
    acceptance criteria shape (`Audit-stale: <finding-id> targeted
    <goal-id> already <status>`) so future grepping picks them up.

    Fail-open: board-post.sh errors are logged to stderr but do not
    abort the sweep — the metric record (returned to summary) is the
    durable audit trail.
    """
    import subprocess
    text = (
        f"Audit-stale: insight_trigger {trigger['msg_id']} from "
        f"{trigger['author']} targeted {trigger['affects_goal']} "
        f"(action={trigger['action']}) -- already {target_status}; "
        "Apply spawn skipped (rb-1150 audit-time vs apply-time gap)."
    )
    tags = (
        f"audit-stale,insight-trigger:{trigger['msg_id']},"
        f"target:{trigger['affects_goal']},target_status:{target_status}"
    )
    try:
        # board.py is invoked directly via sys.executable instead of `bash
        # board-post.sh` to avoid the Windows bash-subprocess hazard
        # (rb-225/rb-247): bash from Python on Windows resolves to the WSL
        # stub when PATH is wrong, hanging silently. sys.executable +
        # board.py reaches the same code path (the bash wrapper exec's
        # `python3 board.py post`) without the bash layer.
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "core" / "scripts" / "board.py"),
             "post", "--channel", "coordination", "--type", "status", "--tags", tags],
            input=text, capture_output=True, text=True, timeout=10,
        )
        if proc.returncode != 0:
            # SYMMETRY WITH THE except BRANCH BELOW (). This path used
            # to return {"posted": False} and DISCARD proc.stderr, so an exception
            # was loud and carried a reason while a non-zero exit was silent and
            # carried none — and capture_output=True eats board.py's own stderr,
            # so nothing reached the operator either. No DATA was lost (a failed
            # post writes no tags, so the next cadence retries), but the REASON
            # was: a systematic failure (auth, lock contention, a board schema
            # change) retried silently every cadence forever with zero diagnostic.
            # That is verify-before-assuming.md Rule 4 — a command whose error
            # output is discarded is ZERO signals, not one.
            _err = (proc.stderr or "").strip() or f"rc={proc.returncode}, no stderr"
            # BOTH surfaces, deliberately: guard-772 — a fail-open WARN written
            # ONLY to stderr is invisible when this runs in a backgrounded
            # subprocess, so the reason must also ride the returned dict.
            print(f"[insight-trigger-sweep] WARN: audit-stale board-post failed "
                  f"(rc={proc.returncode}): {_err}", file=sys.stderr)
            result = {"posted": False, "msg_id": None, "error": _err}
        else:
            result = {"posted": True, "msg_id": proc.stdout.strip()}
    except Exception as e:
        print(f"[insight-trigger-sweep] WARN: audit-stale board-post failed: {e}", file=sys.stderr)
        result = {"posted": False, "msg_id": None, "error": str(e)}
    # : notify the ORIGINAL AUTHOR too (guard-6670 covers BOTH
    # emitters). Independent of the audit-stale post's own success -- the author
    # deserves the notice whether or not the named-agent note landed.
    result["author_notice"] = _emit_author_notice(
        trigger["author"], [trigger],
        f"targeted {trigger['affects_goal']} which is already {target_status}; "
        "the Apply was skipped",
        already_noticed=already_noticed,
    )
    return result


def _emit_out_of_window_digest(target, triggers, already_noticed=frozenset()):
    """Route a target agent's aged-out triggers as ONE digest ( outcome 3).

    Outcome 3 asks that an aged-out unconverted trigger reach its target agent
    by name rather than being dropped. One post PER TRIGGER satisfies that
    literally and defeats it in practice: the first live run had 23 of them, and
    23 posts in one cadence trains every reader to scroll past the tag — a
    louder version of the silence being fixed. Same call made for the
    user-blocker digest (aspirations-precheck 0.5b.1c). Grouping by target keeps
    the addressing exact while bounding volume by the ROSTER (~6) instead of by
    the backlog, so no per-run cap is needed.

    Every msg_id is carried as its own OOW_TAG_PREFIX tag, so dedup stays
    per-trigger: a target whose digest went out yesterday gets a new one only
    for triggers that aged out since.

    The digest does NOT re-file the aged triggers themselves — they are days
    old, so filing them past the conversion window would re-introduce exactly
    the rb-1150 audit-time/apply-time staleness the affects-probe exists to
    prevent. Instead the digest carries `requires_action_by:<target>` +
    `action_type:triage-aged-triggers`, which makes it an ordinary in-window
    trigger, so the NEXT run converts it into ONE triage goal. N possibly-spent
    Applies become one live decision, and the aged work reaches the SELECTOR
    rather than only the board — which is the gap this whole sweeper exists to
    close. Bounded: the digest converts once (msg_id dedup).

    THIS DOCSTRING USED TO SAY the digest's own conversion runs the
    cross-deployment addressing check, "so ambiguous targets are refused there
    rather than duplicated here." That was wrong, and the correction is the
    reason this function is now called only with a pre-resolved target
    (g-115-4684). Deferring the check to conversion is sufficient for a
    TRANSIENT refusal — overflow self-heals, since several conversion attempts
    fit inside WINDOW_HOURS at this cadence. It is exactly WRONG for a
    DETERMINISTIC one: an ambiguous bare name is a property of the STRING, so
    the refusal repeats on every run, the digest never converts, it ages out,
    and it is re-digested for the same target forever — one new post per audit
    cycle, each about the previous one, with the routed work never arriving.

    The caller (main) therefore runs resolve_addressing over the aged batch and
    passes only resolvable targets here. `target` is already qualifier-stripped
    and known-local; do NOT re-derive it from a trigger's raw `target` field.

    Fail-open like its sibling — a post failure leaves no tag, so the next run
    retries rather than losing the finding.
    """
    import subprocess
    # The tag written below is READ BACK by resolve_addressing on the NEXT run --
    # that read IS the conversion mechanism, so this function is a producer for a
    # validator living in the same file. `target` arrives bare and
    # qualifier-stripped (see above), and rule 3 REFUSES a bare name in the
    # collision set. So a digest for such a target could never convert, and
    # guard-2177 correctly forbids re-posting it, making the loss PERMANENT
    # rather than late. Both halves were individually right; the defect existed
    # only in their disagreement, which is why neither
    # test_insight_trigger_sweep_out_of_window.py nor
    # test_insight_trigger_sweep_addressing.py could see it. Emit rule 1's EXACT
    # form instead.
    #
    # Qualify UNCONDITIONALLY, not only on a collision: the collision set is
    # recomputed every run from the registry, so a name that is unambiguous today
    # joins it the moment a peer declares it -- and this post can never be
    # reissued to catch up. @self-env resolves to the local agent with the
    # qualifier stripped, so the non-colliding majority path is unchanged.
    # With ENVIRONMENT_ID unresolvable there is no qualified form to write: fall
    # back to bare rather than emitting `<target>@None`, which rule 1 would
    # refuse as unknown_env -- strictly worse than the status quo.
    _env = _self_env()
    req_target = f"{target}@{_env}" if _env else target
    lines = [
        f"{len(triggers)} insight_trigger(s) addressed to {target} aged out of the "
        f"{WINDOW_HOURS}h conversion window with no converting goal in any queue. "
        f"This sweep did NOT file them: at this age the premise may be spent, and "
        f"filing would re-introduce the rb-1150 audit-time/apply-time gap. "
        f"{target} decides — file the work, or reply that it is moot.",
        "",
    ]
    for t in sorted(triggers, key=lambda r: r["age_h"]):
        lines.append(
            f"  {t['msg_id']}  from {t['author']} on #{t['channel']}  "
            f"action={t['action']}  severity={t['severity']}  age={t['age_h']}h"
        )
    lines += [
        "",
        f"This post is itself tagged requires_action_by:{req_target} + "
        "action_type:triage-aged-triggers, so the NEXT run of this sweep converts "
        "it into one triage goal in your queue — the aged triggers reach the "
        "selector as a single decision, not as N re-filed stale Applies. It "
        "converts exactly once (msg_id dedup), and cross-deployment addressing is "
        "checked there, not here.",
        "",
        "No reminder follows: this note IS the dedup record. The sweep keeps "
        "reporting these under `audit:` every run, but a re-post would fire every "
        "cadence forever, because a post only gets older (guard-2177).",
    ]
    text = "\n".join(lines)
    tags = ",".join(
        ["insight-trigger-out-of-window", f"requires_action_by:{req_target}",
         f"action_type:{DIGEST_ACTION}"]
        + [f"{OOW_TAG_PREFIX}{t['msg_id']}" for t in triggers]
    )
    try:
        # sys.executable + board.py, never `bash` — rb-225/rb-247/guard-580.
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "core" / "scripts" / "board.py"),
             "post", "--channel", "coordination", "--type", "status", "--tags", tags],
            input=text, capture_output=True, text=True, timeout=15,
        )
        if proc.returncode != 0:
            # Same asymmetry, same fix as _emit_audit_stale_note ().
            # This emitter is additionally the LAST routing chance for aged-out
            # triggers, so a silent failure here strands them with no diagnostic.
            _err = (proc.stderr or "").strip() or f"rc={proc.returncode}, no stderr"
            print(f"[insight-trigger-sweep] WARN: out-of-window digest for {target} "
                  f"failed (rc={proc.returncode}): {_err}", file=sys.stderr)
            result = {"posted": False, "msg_id": None,
                      "count": len(triggers), "error": _err}
        else:
            result = {"posted": True,
                      "msg_id": proc.stdout.strip(),
                      "count": len(triggers)}
    except Exception as e:
        print(f"[insight-trigger-sweep] WARN: out-of-window digest for {target} failed: {e}",
              file=sys.stderr)
        result = {"posted": False, "msg_id": None, "count": len(triggers), "error": str(e)}
    # : notify each distinct ORIGINAL AUTHOR that their trigger(s)
    # aged out, IN ADDITION to the named agent above (guard-6670 covers BOTH
    # emitters). Grouped by author so one author with several aged triggers gets
    # ONE notice, not one per trigger. Once-only rides the digest's own dedup:
    # main() gates each trigger by oow_routed_ids, so a trigger reaches here
    # exactly once. Does NOT touch req_target or the OOW tags above (guard-3944).
    by_author = {}
    for t in triggers:
        by_author.setdefault(t["author"], []).append(t)
    result["author_notices"] = [
        _emit_author_notice(
            a, arows,
            f"aged out of the {WINDOW_HOURS:g}h conversion window with no "
            "converting goal in any queue",
            already_noticed=already_noticed)
        for a, arows in sorted(by_author.items())
    ]
    return result



# ---------------------------------------------------------------------------
# Dedup
# ---------------------------------------------------------------------------


_CONVERTED_ID_RE = re.compile(r'"(?:insight_trigger|board_post|review_request):([^"]+)"')
# : a digest folded into an open goal leaves no goal of its own, so the goal it folded into carries
# the converted-id record: the marker goal-field-append writes beside the occurrence note.
_FOLDED_ID_RE = re.compile(r'\[appended:digest-fold-([^\]\s"\\]+)\]')
# A conversion this sweep made, as the daemon audits its --override-all in
# world/override-bypass-ledger.jsonl after the goal is written: the one trace left of
# a goal evicted before eviction kept origin_signal ().
_LEDGER_CONVERSION_RE = re.compile(
    r'"justification": "insight-trigger conversion \([^)]*\): (msg-[\w-]+)')


def load_converted_ids():
    """Single-pass scan of world + per-agent aspirations.jsonl, plus the
    override-bypass ledger beside the world queue. Returns the set of msg_ids
    already converted via ANY post origin_signal format:
      - insight_trigger:<msg_id> — this sweeper's convention
      - board_post:<msg_id> — existing insight-trigger-gate.py convention
      - review_request:<msg_id> — board_triage's label for a review-request post (P4)
      - [appended:digest-fold-<msg_id>] — a digest the duplication gate folded into an open goal, in the
        goal's live progress_note or in the rotation archive that note's oldest blocks were moved to
    Dual recognition keeps the two routing mechanisms from filing duplicates
    if/when insight-trigger-gate.py gets fully wired into precheck.

    Returns a set, called ONCE per sweep run. Per-trigger dedup is then an
    O(1) set membership check in main() — single source of truth for the
    "what's already converted" view."""
    paths = [WORLD_ASPS]
    for d in sorted(_agents_root().iterdir()):
        #  (bravo scope addendum): gate on the QUEUE FILE,
        # not local-paths.conf. These scans enumerate which agents' aspiration
        # queues exist; on a multi-resident box the conf exists on ONE dir only
        # (the resident agent's), so the conf-gate made every PEER queue
        # invisible (measured on a fleet box: 4 of 5) — a target completed in a peer
        # queue read as None (false "affects target not found", re-opening
        # rb-1150) and its converted ids were invisible to dedup. A dir holds
        # a queue file iff its agent exists; the conf is orthogonal to that.
        if d.is_dir() and (d / "aspirations.jsonl").is_file():
            paths.append(d / "aspirations.jsonl")
    scans = [(p, _CONVERTED_ID_RE) for p in paths]
    scans.append((WORLD_ASPS.parent / "override-bypass-ledger.jsonl", _LEDGER_CONVERSION_RE))
    ids = set()
    for path, pattern in scans:
        _refresh(path)  # guard-980: avoid a stale git-sync mirror of the store
        if not path.is_file():
            continue
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                for m in pattern.finditer(line):
                    ids.add(m.group(1))
                if "[appended:digest-fold-" in line:
                    for m in _FOLDED_ID_RE.finditer(line):
                        ids.add(m.group(1))
    # goal-field-append rotates an oversize progress_note: its oldest blocks, fold markers included, move to this
    # sink (rotate_oversize, _sink_path). A marker that left the live field is still the record that its digest was
    # folded, so the sink is read too, or the sweep offers that digest again (foxtrot's note 4, ).
    sink = WORLD_ASPS.parent / "audit-reports" / "goal-note-archive"
    if sink.is_dir():
        for archived in sorted(sink.glob("*.progress_note.md")):
            try:
                text = archived.read_text(encoding="utf-8")
            except OSError:
                continue
            ids.update(m.group(1) for m in _FOLDED_ID_RE.finditer(text))
    return ids


# ---------------------------------------------------------------------------
# Goal filing
# ---------------------------------------------------------------------------

# Longest headline this sweep takes from a post for a goal title. Titles here
# carry a verb, so the subject is what makes the line readable in the selector's
# ranked output; compose_title then fits it to the title limit.
TITLE_SUBJECT_MAX = 100


def _title_subject(text, limit=TITLE_SUBJECT_MAX):
    """First meaningful line of the board post, trimmed for a goal title.

    `trigger['action']` is the bare `action_type:<verb>` tag, so a generic verb
    ("implement", "investigate", "fix") produced a title naming NO OBJECT at all.
    guard-6141 is the governing rule — every consumer validates the RECORD, none
    validates the TASK, so the selector ranks a non-action as high as real work.
    Measured 2026-09-20 (zeta) over the 317 goals this sweep has filed:
    34 read `Apply: <verb> (from <author> insight_trigger <msg-id>)`, ALL 34
    still pending, oldest g-115-913 from 2026-05-18. By fleet convention the
    post's first line IS the finding's headline, so it supplies the object.

    Returns "" when nothing usable is found, so the caller falls back to the
    previous title shape rather than emitting a fragment. No ellipsis is
    appended on a trim: guard-6141 counts a trailing ellipsis as a fragment
    tell, so an over-long headline is cut on a word boundary instead.

    Dedup is unaffected by this — the sweep keys on `origin_signal`
    (`load_converted_ids`), never on the generated title, which is exactly the
    machine key guard-3751 prescribes. Checked before changing the template.
    """
    for line in (text or "").splitlines():
        # `-` is decoration at the END of a banner but MEANING at the start of a
        # line. Measured 2026-09-20 (zeta, fresh-eyes probe on this very
        # helper): a symmetric strip turned the headline "-40% latency after the
        # fix" into "40% latency after the fix", INVERTING a measurement in the
        # one field the selector renders. So a leading `-` run is removed ONLY
        # when the line is a symmetric banner ("--- X ---"), never from a line
        # that merely opens with a minus or a CLI flag. `=#*` carry no leading
        # meaning and stay symmetric.
        line = line.strip()
        if line.startswith("-") and line.endswith("-"):
            line = line.strip("-")
        line = line.lstrip("=#* ").rstrip("=#*- ").strip()
        if len(line) < 12:
            continue
        if len(line) <= limit:
            return line
        cut = line[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—-")
        return cut or line[:limit]
    return ""


def _build_goal_payload(trigger):
    """Build the JSON payload passed via stdin to aspirations.py add-goal.

    The optional `_target_record` key on `trigger` is the live goal record named
    by the trigger's `affects:<goal-id>` tag, stashed by the filing loop when it
    probes (one scan, two consumers). It is carried on the trigger rather than
    added as a parameter because file_goal is STUBBED by this sweep's own test
    suites — a new kwarg breaks every stub for no behavioural gain, and this file
    already treats the trigger dict as a mutable carrier (see the addressing
    code's local_t["target"] rewrite).
    """
    priority = SEVERITY_PRIORITY.get(trigger["severity"], "MEDIUM")
    #  item (2). Severity measures the FINDING; it says nothing about
    # how much work is queued behind the chore. Inherit upward so a chore that
    # unblocks a HIGH goal is not filed LOW (the  incident: LOW, rank
    # 10, 36h, three HIGH goals waiting).
    inherited_from = None
    target_record = trigger.get("_target_record")
    if target_record:
        promoted = inherit_priority(priority, target_record.get("priority"))
        if promoted != priority:
            inherited_from = target_record.get("id")
            priority = promoted
    # . A relayed store write is floored at MEDIUM (RELAY_ACTION_TYPES).
    # Applied after inheritance, so each description note below names its own raise.
    floored = False
    if trigger["action"].lower().replace("_", "-") in RELAY_ACTION_TYPES:
        raised = inherit_priority(priority, "MEDIUM")
        floored = raised != priority
        priority = raised
    # . Splice the finding's headline in so the title names an OBJECT
    # (guard-6141). compose_title fits it to the goal-title standard: cut before
    # any id it carries and on a word boundary to fit, never with "..." added.
    # The "(from <author> insight_trigger <msg-id>)" provenance left the title on
    # 2026-12-11 (goal-titles.md rules 3 and 5): origin_signal keeps the msg id,
    # the description the author and the board pointer. A headline that leaves
    # nothing usable (a bare "VERDICT:" line) names the goal the post affects;
    # with neither, the title is the bare "Apply: <verb>" (apply_goal_done.py
    # reads the verb).
    _head = f"Apply: {trigger['action']}"
    title = compose_title(_head, _title_subject(trigger.get("text", "")))
    if title == _head and target_record and target_record.get("title"):
        title = compose_title(_head, target_record["title"])
    # intended_agent vocabulary normalization (selection-stack review
    # 2026-08-21). resolve_addressing() settles WHICH DEPLOYMENT a target
    # belongs to but never checks roster MEMBERSHIP, so loose board tags
    # (requires_action_by:any / :reducer / :agent) used to be copied verbatim
    # — 5 such goals measured live. The daemon add path now REFUSES off-vocab
    # values (gates.intended_agent_vocab), so filing verbatim would error the
    # sweep on the first loose tag. Off-roster => "either", byte-identical to
    # how the read side already treats these values (); the
    # to:<target> tag below keeps the author's original addressing for
    # provenance. Empty/unreadable roster fails open to verbatim (rb-1028) —
    # matching the gate, which skips its check in the same condition.
    intended = trigger["target"]
    #  (the measured-ACTIVE half, 2026-09-15 'omni' rc=400). The
    # downgrade is keyed on the DAEMON's live vocabulary — the thing that
    # actually refuses off-vocab values at the add path (gates.
    # intended_agent_vocab, resolved via _agents.get_active_agents) — NOT on
    # this box's local roster. The pre-fix predicate keyed on
    # _local_roster(), which on a shared board is a strict SUPERSET of the
    # daemon vocabulary (shard basenames include peer-deployment names and
    # test-fixture shards), so every target in (roster - daemon_vocab)
    # slipped past the downgrade and died at the daemon as filing_failed.
    # The SSOT for "who may be an intended_agent" is the gate; the sweep
    # carries no second opinion. Mirror the gate's own fail-open (rb-1028):
    # an unresolvable or EMPTY vocabulary skips the check and files the
    # target verbatim (the gate skips in the same condition, so the
    # verbatim value cannot bounce at the add path either).
    _live_vocab = None
    try:
        from _agents import get_active_agents as _get_active_agents
        _live_vocab = {str(n) for n in _get_active_agents() if str(n).strip()} | {"either"}
    except Exception:
        _live_vocab = None
    if _live_vocab is not None and len(_live_vocab) > 1 and intended not in _live_vocab:
        print(f"[insight-trigger-sweep] NOTE: target {intended!r} "
              f"({trigger['msg_id']}) is not in the live agent vocabulary "
              f"{sorted(_live_vocab)}; filing intended_agent='either' "
              f"(read-side equivalent, g-115-3482); original kept in the "
              f"to:{intended} tag.", file=sys.stderr)
        intended = "either"
    desc_parts = [
        f"Insight trigger from {trigger['author']} @ {trigger['timestamp']}.",
        "",
        trigger["text"],
        "",
        f"Tags: {', '.join(trigger['tags'])}",
        f"Board pointer: world/board/{trigger['channel']}.jsonl ({trigger['msg_id']})",
        "",
        "Filed automatically by core/scripts/insight-trigger-sweep.py — closes",
        "the routing gap where board action items did not reach the goal queue",
        "(canonical incident: msg-20260514-143816-bravo-1073).",
    ]
    if inherited_from:
        desc_parts[-1:] = desc_parts[-1:] + [
            "",
            f"Priority inherited: raised to {priority} from {inherited_from}, "
            f"which this chore unblocks (g-115-6590 item 2). The board post's "
            f"severity ({trigger['severity']}) would have filed this "
            f"{SEVERITY_PRIORITY.get(trigger['severity'], 'MEDIUM')}.",
        ]
    if floored:
        desc_parts[-1:] = desc_parts[-1:] + [
            "",
            f"Priority floor: raised to {priority} because action_type "
            f"{trigger['action']} relays a claim-fenced store write that has no "
            f"other path to the store (g-115-11274). The board post's severity "
            f"({trigger['severity']}) alone would have filed this LOW.",
        ]
    payload = {
        "title": title,
        "description": "\n".join(desc_parts),
        "priority": priority,
        "participants": ["agent"],
        "intended_agent": intended,
        "origin_signal": f"insight_trigger:{trigger['msg_id']}",
        "tags": ["insight-trigger-conversion", f"from:{trigger['author']}", f"to:{trigger['target']}"],
        #  (folds ): 118 of 119 sweep-filed goals stated no bar, so each close was graded
        # against nothing. This is the condition apply_goal_done.py's self-close lane tests, so a worker's close
        # and the lane's close meet one criterion.
        "verification": {"outcomes": [
            f"The ask in board post {trigger['msg_id']} is taken up: the work it names is done, or its addressee "
            "replied to it or marked it HANDLED, or the goal its affects tag names is terminal. The closing note "
            "cites the work, the reply, the receipt or that goal."]},
    }
    # Carry the target's category so the chore lands in the same lane as the
    # work it unblocks. Only when the target HAS one — never invent a category,
    # and never override a value the payload already carries.
    if target_record and target_record.get("category"):
        payload["category"] = target_record["category"]
    if inherited_from:
        payload["tags"].append(f"priority-inherited-from:{inherited_from}")
    return payload


def _fold_detector_repeat(refusal_text):
    """The duplication gate refused this filing because an open goal already carries every subject it names
    (its detector_repeat check, g-353-13709). The finding has an owner (guard-4986): append the occurrence note
    there and answer as a filed trigger (rc 0, `folded_into`), so load_converted_ids retires the post. A note
    that could not be appended answers rc 1, so the next run tries again. None for any other refusal."""
    try:
        from gates import detector_repeat as _dr
        rep = _dr.extract_repeat(refusal_text)
        if rep is None:
            return None
        ok, detail = _dr.fold(rep)
    except Exception:  # noqa: BLE001 - a fold problem leaves the original refusal shape intact
        return None
    if ok:
        return {"would_file": False, "rc": 0, "stdout": f"folded into {rep['survivor']}",
                "stderr": "", "folded_into": rep["survivor"]}
    return {"would_file": False, "rc": 1, "stdout": "",
            "stderr": f"detector repeat of {rep['survivor']}; note not appended: {detail}"[:500]}


def file_goal(trigger, *, dry_run=False):
    payload = _build_goal_payload(trigger)
    if dry_run:
        return {"would_file": True, "payload": payload}
    # --override-all: bypass every gate with one audited justification. This
    # conversion path has:
    #   - already dedup'd by msg_id substring (covers duplication-gate concern)
    #   - source board post IS the investigation artifact (covers
    #     scaffolded-exploration-gate concern)
    #   - origin_signal is correctly formed (covers origin-signal-gate)
    #   - no stale-read concern — we read findings.jsonl fresh each run
    # Override is logged to world/override-bypass-ledger.jsonl per the
    # override-bypass-ledger convention (blast radius bounded — one goal per
    # msg, msg dedup'd).
    #
    # Route via _rt.aspirations_add_goal — the canonical Python -> daemon
    # client identified by  (zeta investigation, 2026-05-17) and
    # adopted by the sibling insight-trigger-gate.py. The prior
    # subprocess.run(['bash', 'aspirations-add-goal.sh', ...]) shape resolved
    # 'bash' to the WSL stub on Windows (rc=127 / WinError 193) and inherited
    # CRLF under autocrlf=true. _rt skips bash entirely: pure urllib POST to
    # the local daemon. `overrides={"All": justification}` maps to the
    # X-Mind-Override-All header that --override-all used to set
    # (see _rt.aspirations_add_goal).
    justification = (
        f"insight-trigger conversion (sweep): {trigger['msg_id']} "
        f"from {trigger['author']} (msg-id dedup'd; source post is "
        "the investigation artifact)"
    )
    try:
        resp = _rt.aspirations_add_goal(
            ESCALATION_ASP, payload, source=ESCALATION_SOURCE,
            overrides={"All": justification},
        )
        return {
            "would_file": False,
            "rc": 0,
            "stdout": json.dumps(resp)[:500],
            "stderr": "",
        }
    except _rt.RtError as e:
        err_text = (e.body or str(e)).strip()
        folded = _fold_detector_repeat(err_text)
        if folded is not None:
            return folded
        return {
            "would_file": False,
            "rc": getattr(e, "status", None) or 1,
            "stdout": "",
            "stderr": err_text[:500],
        }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _filing_order_key(t):
    """The order the per-run cap spends in: oldest post first at the 0.1 h grain `age_h`
    carries, then msg_id.

    Named rather than an inline lambda so a test can put the old channel-file-name
    order back in as the positive control of `order_inversions`.
    """
    return (-t["age_h"], t["msg_id"])


# : closes one sweep tick's self-close lane may make. A backlog drains through
# `apply-goal-done.sh --apply --cap N` (a receipted one-time pass), not through the hourly tick.
SELF_CLOSE_CAP_PER_RUN = 10
# One close takes about 15 s (measured 2026-12-03: 20 closes in 310 s), and the recurring goal that runs this
# sweep accepts it on its exit code. After this many seconds the lane starts no new close, so a tick grows by
# about a minute at most, whatever the cause of a slow close.
SELF_CLOSE_BUDGET_S = 45


def _self_close_lane(enabled, dry_run):
    """Close the Apply goals this sweep filed once their source post is done ().

    Opt-in: the wrapper passes --self-close and a direct main() call (every sweep test) does not, so no test
    reaches the live goal queue through it. Skipped on a dry run: /prime runs one on its critical path and
    the lane reads the whole board. Fail-open: a failure here never costs the filing lane its run."""
    if not enabled:
        return {"mode": "off", "reason": "--self-close not passed"}
    if dry_run:
        return {"mode": "skipped-dry-run"}
    try:
        import apply_goal_done
        result = apply_goal_done.self_close_pass(dry_run=False, cap=SELF_CLOSE_CAP_PER_RUN,
                                                 budget_s=SELF_CLOSE_BUDGET_S)
        result.pop("slate", None)  # the receipt holds the slate; the summary stays short
        return result
    except Exception as e:  # noqa: BLE001 - see the docstring: this lane must not fail the sweep
        print(f"[insight-trigger-sweep] WARN: self-close lane failed (the filing lane is unaffected): {e!r}",
              file=sys.stderr)
        return {"mode": "failed", "error": repr(e)[:300]}


def main():
    # NOT "findings-channel" — this said so until 2026-08-19 () while the
    # module docstring above correctly said "EVERY live board channel", and the run
    # scans 9 (board_channels()). Measured that day: of 1853 insight_triggers on the
    # board, 497 are OUTSIDE findings (coordination 16, coordination-archive 36,
    # decisions 1, findings-archive 444). A reader trusting --help would conclude
    # those channels are uncovered and file work to "add" coverage that already
    # exists. --help is the surface a reader checks first; keep it in step with the
    # docstring.
    ap = argparse.ArgumentParser(description="Convert insight_triggers from every live board channel to goals.")
    ap.add_argument("--dry-run", action="store_true", help="Probe-only mode; no writes.")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    ap.add_argument("--self-close", action="store_true",
                    help="After filing, close this sweep's Apply goals whose source post is done "
                         "(apply_goal_done.py). Live runs only.")
    args = ap.parse_args()

    dry_run = args.dry_run

    #  outcome 3: collect the addressed-but-declined posts so a drop
    # that DOES still occur is reported rather than silent. Expected non-empty
    # on a healthy fleet (the fresh-eyes-code β shape lands here by design), so
    # it is reported as a count + sample, never as an error.
    untyped_dropped = []
    raw_triggers = load_triggers(dropped=untyped_dropped)
    # : harvest existing author notices ONCE so both emitters suppress
    # a re-notify for the same message (outcome 4). Read-only; only the live run
    # emits, so a dry run skips the scan.
    author_noticed_ids = load_author_noticed_ids() if not dry_run else frozenset()
    # : addressing resolution BEFORE dedup/filing — a refused target
    # must never reach the filing loop, and refusal-first beats dedup (the
    # safety verdict outranks the bookkeeping one).
    triggers, addressing_refused, collision_set = resolve_addressing(raw_triggers)
    #  Part 1: the roster SOURCE is part of the run's scope, so it
    # is reported, not inferable. A degraded shape (no shard rows — fresh
    # clone before first team-state pull, seed-transplanted box, CI,
    # own-cloud read-through cache miss) is still fail-OPEN (the Part 2
    # ruling, : keep clause 2 alive on exactly those boxes) but
    # must not be SILENT — that silence is the defect the goal names.
    # resolve_addressing() already computed the same union (mtime-cached
    # resolver, one extra stat per run); this call exists only to read the
    # source label for the summary.
    _roster_names, roster_source = _local_roster()
    if "shards" not in roster_source:
        print(
            f"[insight-trigger-sweep] WARN: roster degraded — no team-state "
            f"shard rows read; source={roster_source}. The collision set is "
            f"computed from {'; '.join(s for s in roster_source.split('+') if s != 'shards') or 'nothing'} "
            f"only, so bare names that collide with a peer deployment may "
            f"resolve LOCAL instead of refusing (clause 3 off). Fail-open is "
            f"deliberate (g-115-4980); a genuine zero-collision run from a "
            f"full shard roster reports roster_source containing 'shards'.",
            file=sys.stderr,
        )
    #  CRITICAL SECTION opens here and closes after the filing loop.
    # It spans exactly snapshot -> file, because that pair IS the race; the
    # read-only work above (load_triggers, resolve_addressing) is deliberately
    # left outside so the lock is held for as little time as possible.
    #
    # --dry-run does NOT take the lock, and that is deliberate rather than an
    # oversight. A dry run writes nothing, so it cannot produce a duplicate; and
    # taking the lock would break this goal's own regression guard, which calls
    # for a --dry-run IMMEDIATELY AFTER a live run to confirm it reports filed=0
    # / skipped=N. If the dry run blocked on the live run's lock it could report
    # nothing at all, destroying the diagnostic. /prime Step 5.5b's
    # `--dry-run --json` consumer is unaffected for the same reason.
    sweep_lock_held = False
    if not dry_run:
        try:
            acquire_lock(SWEEP_LOCK, timeout=SWEEP_LOCK_TIMEOUT,
                         stale_seconds=SWEEP_LOCK_STALE_SECONDS)
            sweep_lock_held = True
        except TimeoutError:
            # Another live run holds the mutex. SKIP — do not wait, do not file.
            # This is a success, not a failure: the holder is sweeping the same
            # triggers, so there is no work to lose and rc=0 keeps the recurring
            # tick from reporting a phantom error.
            #
            # The output is deliberately LOUD and structurally distinct. A bare
            # `filed: 0` here is TRUE but reads exactly like a clean no-op run,
            # which is the false-clean shape this fleet keeps rediscovering
            # (guard-1760: report what was NOT looked at, never only what was).
            skip_summary = {
                "mode": "skipped-another-run-holds-lock",
                "lock_skipped": True,
                "lock_path": str(SWEEP_LOCK),
                "scanned": 0,
                "filed": 0,
                "skipped": 0,
                "reason": ("another insight-trigger-sweep run holds the run mutex; "
                           "this run filed nothing and inspected nothing"),
            }
            if args.json:
                print(json.dumps(skip_summary, indent=2))
            else:
                print("[insight-trigger-sweep] SKIPPED — another run holds the run "
                      f"mutex ({SWEEP_LOCK}). Nothing was scanned and nothing was "
                      "filed; the run that holds it covers these triggers. "
                      "This is not an error.")
            return 0
    try:
        converted_ids = load_converted_ids()
        pending = []
        skipped = []
        for t in triggers:
            if t["msg_id"] in converted_ids:
                skipped.append({"msg_id": t["msg_id"], "reason": "already_converted"})
                continue
            # : a digest whose every ask is converted has nothing to triage.
            carried = [tag[len(OOW_TAG_PREFIX):] for tag in t["tags"]
                       if tag.startswith(OOW_TAG_PREFIX)]
            if t["action"] == DIGEST_ACTION and carried and converted_ids.issuperset(carried):
                skipped.append({"msg_id": t["msg_id"], "reason": "digest_all_converted"})
                continue
            pending.append(t)

        # : the cap below spends in THIS order, so this sort decides which post
        # waits. load_triggers() reads channels sorted by FILE NAME, and before this sort a
        # channel that sorts late only ever saw the capacity the earlier channels left over:
        # measured 2026-11-30, no goal had been filed from the findings channel since
        # 2026-11-17, and none of its 27 resolvable typed posts of the last seven days had
        # converted. Every trigger has the same window, so its deadline is its post time +
        # WINDOW_HOURS and oldest-first is earliest-deadline-first: for a given cap it leaves
        # the fewest posts to age out. Replay of the six runs of 2026-11-28/29 on the board as
        # it stood: file-name order aged out 10 asks (all from one channel, among them the
        # only `invalidates` and the only `constrains` post), oldest-first aged out 4, all
        # `informs`. `age_h` is the one age every trigger carries; msg_id breaks ties so the
        # order is the same on every box.
        pending.sort(key=_filing_order_key)

        filed = []
        overflow = []
        audit_stale = []  # : skipped because target already terminal
        affects_missing = []  # : filed-with-warning when target not found
        for t in pending:
            if len(filed) >= MAX_GOALS_PER_RUN:
                overflow.append(t)
                continue
            #  / rb-1150: re-probe affects:<goal-id> target status
            # before filing the Apply. Authors of insight_triggers tag with
            # `affects:<goal-id>` when the action points at a specific goal;
            # absent that tag we file unchanged (no probe target available).
            target_record = None
            if t.get("affects_goal"):
                # ONE scan, two consumers: the terminal check below and the
                # priority/category inheritance in _build_goal_payload. Calling
                # probe_goal_status here as well would scan every queue twice.
                target_record = probe_goal_record(t["affects_goal"])
                target_status = target_record.get("status") if target_record else None
                if target_status in TERMINAL_GOAL_STATES:
                    note_result = {"posted": False, "msg_id": None}
                    if not dry_run:
                        note_result = _emit_audit_stale_note(
                            t, target_status, already_noticed=author_noticed_ids)
                    audit_stale.append({
                        "msg_id": t["msg_id"],
                        "author": t["author"],
                        "affects_goal": t["affects_goal"],
                        "target_status": target_status,
                        "action": t["action"],
                        "note_result": note_result,
                    })
                    continue
                elif target_status is None:
                    # Target not found — file as-is with a warning (per
                    # acceptance criteria: "target missing -> file as-is with
                    # warning"). The warning lands in the affects_missing list
                    # and is surfaced in the summary.
                    affects_missing.append({
                        "msg_id": t["msg_id"],
                        "affects_goal": t["affects_goal"],
                        "warning": "affects target not found in any queue at filing time",
                    })
            if target_record:
                t["_target_record"] = target_record
            result = file_goal(t, dry_run=dry_run)
            filed.append({"trigger": t, "result": result})
    finally:
        # : released the instant filing ends, so the out-of-window
        # digest half below runs OUTSIDE the mutex. That half writes board
        # digests, not goals, and carries its own dedup (oow_routed_ids), so it
        # is not this goal's race — and holding the lock across it would extend
        # the critical section well past what the stale window is sized for.
        if sweep_lock_held:
            release_lock(SWEEP_LOCK)

    # : the instrument for "the cap did not choose by channel name". An overflow
    # trigger OLDER than one this run filed is a post that lost its place to a younger one;
    # the age sort above makes that impossible, so a non-zero count means the cap is spending
    # out of age order again. Reported on every run, the healthy 0 included.
    _youngest_filed_age = min((f["trigger"]["age_h"] for f in filed), default=None)
    order_inversions = 0 if _youngest_filed_age is None else sum(
        1 for t in overflow if t["age_h"] > _youngest_filed_age)

    if dry_run:
        filed_count = len(filed)
        filing_failed_count = 0
    else:
        filed_count = sum(1 for f in filed if f["result"].get("rc") == 0)
        #  fresh-eyes F-2. Counted independently rather than derived as
        # `len(filed) - filed_count`, but be clear about what that does and does
        # NOT buy — the first draft of this comment claimed the stronger thing and
        # a positive control refuted it.
        #
        # MEASURED (both forms, same tests): IDENTICAL behavior, 5/5 green either
        # way. `rc == 0` and `rc != 0` are exact complements over one list, so the
        # two counts always sum to len(filed) however they are written. The change
        # is honesty-of-naming (this line counts what it says it counts, and a
        # third rc state would surface rather than hide), NOT a new guarantee.
        #
        # THE LIMITATION SURVIVES THE FIX, so do not read `conservation.holds` as
        # covering this: `filed + filing_failed` reconstructs `attempted` BY
        # CONSTRUCTION, so the identity below is structurally blind to a bug in
        # this split and no phrasing of these two lines can change that. The real
        # guarantee is a VALUE assertion in the tests — test_case_C's `filed == 1`
        # and test_split_is_exhaustive_and_valued's per-term checks, both of which
        # go red on a genuine miscount (measured). This is guard-3092 again: the
        # identity is necessary, never sufficient.
        filing_failed_count = sum(1 for f in filed if f["result"].get("rc") != 0)

    #  outcomes 2+3: the AUDIT half. Kept strictly out of the
    # conservation identity above — `scanned` is what the sweep chose to look
    # at, and folding aged-out triggers into it would silently redefine the one
    # number outcome 1 pins. Reported alongside, never inside.
    oow, oow_routed_ids, oow_truncated = load_out_of_window_triggers()
    oow_converted = [t for t in oow if t["msg_id"] in converted_ids]
    oow_unconverted = [t for t in oow if t["msg_id"] not in converted_ids]
    # Route as ONE digest per TARGET, not per trigger — see
    # _emit_out_of_window_digest for why (23 posts in one cadence on the first
    # live run). Already-routed triggers are excluded from the digest entirely,
    # so a target only ever hears about what aged out since its last digest.
    oow_unrouted = [t for t in oow_unconverted if t["msg_id"] not in oow_routed_ids]
    # Resolve the DIGEST'S OWN addressing before emitting it ().
    #
    # The digest is itself an in-window trigger by this sweep's own definition
    # (_parse_trigger_msg accepts anything with requires_action_by + action_type,
    # and there is no exclusion for action_type:triage-aged-triggers). That is
    # deliberate — it is what makes aged work reach the SELECTOR. But it means a
    # digest carrying an UNRESOLVABLE target can never convert: it ages out, its
    # own msg_id is not in oow_routed_ids (that set holds the ids it CARRIES),
    # so it is re-digested into a new digest for the same target, refused for
    # the same reason, forever — one new digest per audit cycle, each about the
    # previous one, with the routed work never arriving.
    #
    # Deferring the check to the digest's own conversion is sufficient only for
    # a TRANSIENT refusal (overflow self-heals: ~4 conversion attempts fit inside
    # WINDOW_HOURS at this cadence). It is exactly wrong for a DETERMINISTIC one
    # — an ambiguous bare name is a property of the STRING, so it repeats every
    # run and the refusal lands where nothing can act on it.
    #
    # resolve_addressing is the SSOT for the rule, so it is REUSED rather than
    # reimplemented. It is passed the FULL unconverted set (routed and unrouted)
    # plus raw_triggers, for two reasons:
    #
    #   (1) COLLISION SET. Its observation half keys on authors seen this window,
    #       and a narrower set means FEWER refusals — the unsafe direction. So it
    #       is computed over every trigger this run observed, in BOTH windows.
    #   (2) THE CLEANUP HALF DEPENDS ON IT. See below.
    #
    # The extra in-window entries are filtered back out by msg_id (the two
    # windows are disjoint by construction), so the conservation identity above
    # is untouched. Fail-open is inherited: an unreadable env registry yields an
    # empty peer set, hence an empty collision set, hence digests still emit
    # (guard-142 — a gate must not block work on its own dependency errors).
    #
    # CLEANUP for the debris this defect already produced, and the reason the
    # resolve runs over oow_unconverted rather than oow_unrouted. A digest
    # emitted BEFORE this fix carries OOW tags for the triggers it named, so
    # those ids sit in oow_routed_ids and are excluded from oow_unrouted —
    # "routed" into a post that can never convert. A target in that state has
    # NOTHING unrouted, therefore produces NO refusal. Keying the stranding
    # report off the refusal set would make it inert in precisely the case it
    # was written for: it would report clean forever while the debris sat there.
    # (Measured on the first dry-run of this fix — all 21 unconverted triggers
    # were already_routed, so a refusal-keyed report saw zero. That is the same
    # vacuous-bucket class as the omitted out-of-window count this whole goal
    # exists to close, reproduced inside its own remedy.)
    #
    # Resolving the WHOLE unconverted set instead splits the refusals by which
    # bucket the msg_id came from: unrouted -> blocked now; already-routed -> its
    # prior digest was unconvertible, so it is stranded (guard-1532 — a refusal
    # whose consequence is unnamed pushes the reader onto whatever exit remains).
    oow_ids = {t["msg_id"] for t in oow_unrouted}
    _oow_res, _oow_ref, oow_collision = resolve_addressing(oow_unconverted + raw_triggers)
    oow_resolved = [t for t in _oow_res if t["msg_id"] in oow_ids]
    oow_digest_refused = [r for r in _oow_ref if r["msg_id"] in oow_ids]
    oow_stranded_by_prior_digest = {}
    for r in _oow_ref:
        if r["msg_id"] in oow_ids or r["msg_id"] not in oow_routed_ids:
            continue
        oow_stranded_by_prior_digest.setdefault(r["target"], []).append(r["msg_id"])
    for v in oow_stranded_by_prior_digest.values():
        v.sort()
    by_target = {}
    for t in oow_resolved:
        by_target.setdefault(t["target"], []).append(t)
    oow_digests = []
    for target in sorted(by_target):
        batch = by_target[target]
        if dry_run:
            res = {"posted": False, "msg_id": None, "count": len(batch), "reason": "dry_run"}
        else:
            res = _emit_out_of_window_digest(target, batch, already_noticed=author_noticed_ids)
        oow_digests.append({
            "target": target,
            "count": len(batch),
            "msg_ids": [t["msg_id"] for t in batch],
            "result": res,
        })
    oow_details = [
        {"msg_id": t["msg_id"], "author": t["author"], "channel": t["channel"],
         "target": t["target"], "action": t["action"], "severity": t["severity"],
         "age_h": t["age_h"], "already_routed": t["msg_id"] in oow_routed_ids}
        for t in oow_unconverted
    ]
    oow_newly_routed = sum(d["count"] for d in oow_digests if d["result"].get("posted"))

    #  fresh-eyes F-1: computed ONCE. The sum was written twice below
    # (for "sum" and again inside "holds"); an editor changing one and not the
    # other yields a `holds` that disagrees with the `sum` printed beside it,
    # and nothing would catch it. Asserted by test_terms_match_source, which
    # now also pins `holds == (sum == scanned)`.
    _conservation_sum = (
        filed_count + filing_failed_count + len(addressing_refused)
        + len(skipped) + len(audit_stale) + len(overflow)
    )

    # : the lane runs AFTER filing, so a goal filed this tick for an already-answered post is
    # closed in the same tick, and the closed goal stays as the converted-id tombstone that the dedup and
    # the out-of-window audit read.
    self_close = _self_close_lane(args.self_close, dry_run)

    summary = {
        "mode": "dry-run" if dry_run else "sweep",
        "window_hours": WINDOW_HOURS,
        "grace_hours": GRACE_HOURS,
        # : report the channels actually read. A silently-narrow
        # scan is the exact defect this replaces, so the scope must be
        # visible in the output rather than inferable from the source.
        "channels_scanned": [p.stem for p in board_channels()],
        "scanned": len(raw_triggers),
        #  Part 1: which roster sources produced this run's
        # collision set (shards / team-state / conf-fallback, or "empty").
        # A reader must be able to tell a genuine zero-collision run from a
        # blind one — the degraded shape (no shard rows) is fail-open by the
        # Part 2 ruling () but was SILENT before this field, which
        # is the defect the goal names.
        "roster_source": roster_source,
        # : refusals must be VISIBLE in the output, not inferable
        # from source — a silent skip is the defect class the rule bans.
        "collision_set": collision_set,
        "addressing_refused": len(addressing_refused),
        "addressing_refused_details": addressing_refused,
        # clause 3b (): a collision-set name that resolved because
        # its author is a non-colliding local. Surfaced for the same reason
        # refusals are — this is the ONE path that resolves a name the rule
        # otherwise refuses, so it must be countable, not inferable.
        "addressing_author_scoped": sum(
            1 for t in triggers if t.get("addressing") == "author_scoped_local"
        ),
        "skipped_already_converted": len(skipped),
        "audit_stale": len(audit_stale),
        # : affects_missing is an ANNOTATION on the filed set, NOT a
        # disposition. :936-945 appends here and then FALLS THROUGH to file_goal,
        # so its members are ALSO counted in attempted/filed. Including it as an
        # identity term double-counts (measured case A: scanned=1, sum=2). It is
        # reported here for visibility and deliberately excluded from
        # `conservation` below — see the key name, which now says so.
        "affects_missing_annotation": len(affects_missing),
        "filed": filed_count,
        "attempted": len(filed),
        # : an attempted filing that returned rc != 0 is in `filed` but
        # excluded from `filed_count` (:952), so before this key it landed in NO
        # bucket at all (measured case B: scanned=1, sum=0). The two errors
        # CANCEL when one of each occurs in the same run (measured case C:
        # scanned=2, sum=2, identity holds, goals actually created=1) — which is
        # why a bare `scanned` assertion could never catch either.
        "filing_failed": filing_failed_count,
        "overflow": len(overflow),
        # : overflow triggers older than a trigger this run filed. 0 while the cap
        # spends oldest-first; read it beside `overflow`, which cannot show an order fault.
        "order_inversions": order_inversions,
        # : the conservation identity, COMPUTED rather than asserted in
        # prose. Four prose defenses claimed this "stays exact" (:105-110, the
        # companion test docstring, 's acceptance criterion) and no test
        # ever summed the terms — so both defects below survived every green run.
        # Emitting `holds` makes the invariant checkable by the recurring goal
        # that depends on it, instead of hand-verified in close notes.
        # guard-3092: conservation is NECESSARY BUT NOT SUFFICIENT — a run where
        # the terms sum correctly can still have created zero goals (case C), so
        # read `filed` alongside `holds`, never `holds` alone.
        "conservation": {
            "terms": [
                "filed", "filing_failed", "addressing_refused",
                "skipped_already_converted", "audit_stale", "overflow",
            ],
            "sum": _conservation_sum,
            "scanned": len(raw_triggers),
            "holds": _conservation_sum == len(raw_triggers),
        },
        #  outcome 3: addressed posts declined for want of an
        # `action_type:` and any correction-intent tag. NOT a term of the
        # conservation identity (these were never `scanned` triggers) and NOT
        # an error — the fresh-eyes-code β shape lands here by design. The
        # count existing at all is the point: before this, the drop left no
        # trace anywhere and was found only by a hand-run supersession check.
        "untyped_dropped": len(untyped_dropped),
        "untyped_dropped_sample": [
            {k: d[k] for k in ("msg_id", "author", "channel", "target")}
            for d in untyped_dropped[:5]
        ],
        "action_inferred": sum(
            1 for t in raw_triggers if t.get("action_inferred")),
        # --- audit half (). NOT terms of the conservation identity. ---
        "audit_window_hours": AUDIT_WINDOW_HOURS,
        "out_of_window": len(oow),
        "out_of_window_converted": len(oow_converted),
        "out_of_window_unconverted": len(oow_unconverted),
        "out_of_window_newly_routed": oow_newly_routed,
        "out_of_window_already_routed": sum(1 for d in oow_details if d["already_routed"]),
        "out_of_window_digests": oow_digests,
        # : digests REFUSED because their own target is unresolvable.
        # Reported as a first-class count including the healthy zero — the whole
        # lineage of this goal is that an omitted bucket reads identically to an
        # empty one, and this bucket names work that is now reaching NOBODY.
        "out_of_window_digest_refused": len(oow_digest_refused),
        "out_of_window_digest_refused_details": oow_digest_refused,
        # Collision set for the AUDIT pass. Deliberately separate from
        # `collision_set` above: this one is computed over both windows' authors,
        # so the two can legitimately differ and a reader must be able to see
        # which one produced a given refusal.
        "out_of_window_collision_set": oow_collision,
        # Triggers a PRE-FIX digest already claimed to have routed, whose digest
        # was unconvertible. Suppressed from re-routing by their own OOW tags.
        "out_of_window_stranded_by_prior_digest": oow_stranded_by_prior_digest,
        # Both-tagged posts older than AUDIT_WINDOW_HOURS. Named so a reader can
        # tell "none aged out" from "I stopped looking" (guard-1760).
        "audit_truncated_older_than_window": oow_truncated,
        # : Apply goals closed because their source post is done. NOT a conservation term: it acts
        # on goals filed in EARLIER runs, not on this run's scanned triggers.
        "self_close": self_close,
        "out_of_window_details": oow_details,
        "pending": [
            {
                "msg_id": t["msg_id"],
                "author": t["author"],
                "target": t["target"],
                "action": t["action"],
                "severity": t["severity"],
                "affects_goal": t.get("affects_goal"),
                "age_h": t["age_h"],
            }
            for t in pending
        ],
        "filed_details": filed,
        "audit_stale_details": audit_stale,
        "affects_missing_details": affects_missing,
        "overflow_details": [{"msg_id": t["msg_id"], "target": t["target"]} for t in overflow],
    }

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        # Human-readable
        print(f"[insight-trigger-sweep] mode={summary['mode']} "
              f"channels={','.join(summary['channels_scanned']) or 'none'} "
              f"scanned={summary['scanned']} "
              f"addressing_refused={summary['addressing_refused']} "
              f"addressing_author_scoped={summary['addressing_author_scoped']} "
              f"skipped={summary['skipped_already_converted']} filed={summary['filed']} "
              f"audit_stale={summary['audit_stale']} "
              f"filing_failed={summary['filing_failed']} "
              f"overflow={summary['overflow']} "
              # : rendered AFTER overflow and named as an annotation,
              # so the human line groups the six identity terms together and
              # cannot be misread as a seventh disposition (which is how the
              # double-count went unnoticed inline at the old position).
              f"| affects_missing_annotation={summary['affects_missing_annotation']} "
              f"conservation={'OK' if summary['conservation']['holds'] else 'BROKEN'}")
        for r in addressing_refused:
            tag = r["verdict"].upper().replace("_", "-")
            print(f"  REFUSED-{tag}: {r['msg_id']} from {r['author']} "
                  f"target={r['target']} -- {r['reason']}")
        for f in filed:
            t = f["trigger"]
            r = f["result"]
            status = "DRY-RUN-WOULD-FILE" if dry_run else ("OK" if r.get("rc") == 0 else f"FAIL rc={r.get('rc')}")
            print(f"  {status}: {t['msg_id']} {t['author']}->{t['target']} action={t['action']} severity={t['severity']}")
            if not dry_run and r.get("rc") != 0:
                print(f"    stderr: {r.get('stderr')[:200]}")
        for a in audit_stale:
            print(f"  AUDIT-STALE: {a['msg_id']} targeted {a['affects_goal']} (action={a['action']}) -- already {a['target_status']}")
        for am in affects_missing:
            print(f"  WARN: {am['msg_id']} affects_goal={am['affects_goal']} not found in any queue; filed as-is")
        if overflow:
            print(f"  WARN: {len(overflow)} additional triggers exceeded MAX_GOALS_PER_RUN={MAX_GOALS_PER_RUN} "
                  f"(order_inversions={order_inversions})")
        # Audit half — printed on its own line so it can never be misread as a
        # conservation term. Always printed, including the zero case: "0 aged
        # out over a 168h audit" is the reassurance the sweep previously could
        # not give, and a line that appears only on trouble teaches readers that
        # its absence means nothing was checked.
        print(f"  audit: window={AUDIT_WINDOW_HOURS}h out_of_window={summary['out_of_window']} "
              f"(converted={summary['out_of_window_converted']} "
              f"unconverted={summary['out_of_window_unconverted']}) "
              f"routed_now={summary['out_of_window_newly_routed']} "
              f"already_routed={summary['out_of_window_already_routed']} "
              f"digest_refused={summary['out_of_window_digest_refused']} "
              f"older_than_audit_window={summary['audit_truncated_older_than_window']}")
        sc = summary["self_close"]
        print(f"  self-close: mode={sc.get('mode')} considered={sc.get('considered', 0)} "
              f"closable={sc.get('closable', 0)} closed={sc.get('closed', 0)} failed={sc.get('failed', 0)}"
              + (f" not_attempted={sc['not_attempted']}" if sc.get("not_attempted") else "")
              + (f" receipt={sc['receipt']}" if sc.get("receipt") else "")
              + (f" error={sc['error']}" if sc.get("error") else ""))
        for r in oow_digest_refused:
            tag = r["verdict"].upper().replace("_", "-")
            print(f"  OUT-OF-WINDOW DIGEST REFUSED-{tag}: {r['msg_id']} from {r['author']} "
                  f"target={r['target']} -- {r['reason']}")
            print(f"      NOT ROUTED. This trigger now reaches nobody until its target is "
                  f"resolvable; emitting the digest anyway would recurse once per audit cycle.")
        for tgt, stranded in sorted(oow_stranded_by_prior_digest.items()):
            print(f"  OUT-OF-WINDOW STRANDED (pre-fix debris) target={tgt}: "
                  f"{len(stranded)} trigger(s) carry OOW tags from a digest that cannot "
                  f"convert, so re-routing is suppressed: {', '.join(stranded)}")
        for dg in oow_digests:
            state = ("DRY-RUN-WOULD-ROUTE" if dry_run
                     else "ROUTED" if dg["result"].get("posted")
                     else "ROUTE-FAILED")
            print(f"  OUT-OF-WINDOW DIGEST {state} -> {dg['target']}: {dg['count']} trigger(s) "
                  f"{dg['result'].get('msg_id') or ''}".rstrip())
            for mid in dg["msg_ids"]:
                d = next(x for x in oow_details if x["msg_id"] == mid)
                print(f"      {mid} from {d['author']} action={d['action']} "
                      f"severity={d['severity']} age={d['age_h']}h (#{d['channel']})")

    return 0


if __name__ == "__main__":
    sys.exit(main())
