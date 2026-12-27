#!/usr/bin/env python3
"""peer_surface.py -- summarize the cross-deployment channel for /prime.

Reads board JSONL on stdin (concatenated output of one or more
`board-read.sh --json` calls) and emits a compact peer summary.

Config arrives via the environment (guard-165: never interpolate shell values
into Python source):
  PEER_SELF_ENV   -- this deployment's ENVIRONMENT_ID (e.g. "ayoai-mind")
  PEER_REGISTRY   -- JSON object {env_id: backend} from core/config/environments/
  PEER_ROSTER     -- comma-separated live local agent names (team-state roster)
  PEER_WINDOW     -- human label for the scan window (e.g. "7d"), display only
  PEER_JSON       -- "1" to emit JSON instead of display lines

See core/config/conventions/cross-deployment-channel.md.

THREE measured traps this file exists to encode (g-115-3927, 2026-07-30):

1. `board-read.sh --json` emits JSONL (one object per line), NOT a JSON array.
   `json.load()` raises "Extra data" on line 2. A naive parse wrapped in
   try/except returns ZERO rows -- a silent false zero that reads as "no peers
   exist", which is the exact belief this surface exists to correct (rb-245).

2. Do NOT filter peer traffic by tag. `cross-deployment` appears on 0 of 139
   inbound posts; a tag query returns empty and reads as "the channel does not
   exist" -- a confident wrong answer about real traffic.

3. "author not in local roster" OVER-counts. Measured over 7d on coordination,
   two non-roster authors (`investigate`, `meta-tiebreaker`) were LOCAL posts
   whose author field captured a fragment of a goal title
   ("Claiming g-115-3007: Investigate: ..."). They are not peers. Rather than
   denylisting them, this module attributes a bare author to a deployment only
   when that same agent name is independently observed in `<agent>@<env-id>`
   form. A peer agent attributes (it also posts as `<agent>@<peer-env>`); `investigate`
   does not, so it is reported separately as unattributed rather than silently
   counted or silently dropped.

A FOURTH THING, ADDED g-115-12070 (2026-10-06): LOCAL PEER COPIES. A `local` peer
is a plain file on THIS box, and peer-board-post exits 0 whether or not anything
ever delivers it: ten posts sat five days in a copy nobody committed. For each
local peer whose world resolves here (PEER_WORLD_<ENV_ID>, or `peer_world_path:`
in the registry, through the poster's own resolver) this reports how many of OUR
posts have not left that copy. See local_copy_report.
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path


def parse_jsonl(stream):
    """Parse concatenated JSONL. Trap 1: this is NOT a JSON array."""
    rows = []
    for line in stream:
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except (ValueError, TypeError):
            continue
    return rows


def split_author(author):
    """`agent@env-id` -> (agent, env-id). Bare -> (agent, None).

    Split on the FIRST '@' only: every registry env-id contains a hyphen, which
    is why '@' is the separator rather than '-' (an `alpha-ayoai-mind` form
    cannot be split back into agent+env unambiguously).
    """
    text = str(author or "")
    if "@" in text:
        agent, _, env = text.partition("@")
        return agent, env or None
    return text, None


def parse_routing_tag(tag):
    """One board ROUTING TAG -> (agent, env-id|None).

    Strips an optional `requires_action_by:` prefix, then defers to
    split_author so the tag rule and the author rule can never disagree about
    where the boundary is.
    """
    text = str(tag or "")
    if text.startswith("requires_action_by:"):
        text = text.split(":", 1)[1]
    return split_author(text)


# The CLOSED set of English routing verbs. A `<prefix>:<name>` tag is an
# ADDRESSING ATTEMPT only when its prefix is one of these; every other prefix is
# structured metadata and must stay silent ().
#
# ENUMERATE THE CLOSED THING, NOT THE OPEN ONE — that is the whole design, and
# the two rejected alternatives both got it backwards. Board tags are free text
# under no schema obligation, so the set of METADATA prefixes is open and grows
# without bound; the set of English words meaning "send this to" is closed and
# ~10 long. guard-2499's tell ("count the DISTINCT shapes the corpus already
# contains") measured 44 distinct metadata prefixes across 1,289 distinct tags —
# its stated threshold for "widening by enumeration cannot work".
#
# MEASURED 2026-08-16 (zeta, uname -r 6.8.0-137-generic), full
# live corpus, 9,898 board posts over 720h on findings+coordination. The prior
# predicate warned on ANY unrecognised colon prefix: 1,860 posts / 3,710 tag
# instances, of which 3,575 were clear false positives — 2.8% precision. Four
# candidates, all keeping 100% recall of the 104 genuine mis-addresses:
#   allowlist metadata prefixes (from:/severity:/affects:/target:/action_type:)
#                                                     -> 222 false firings left
#   goal-id carve-out on the value                    -> 2,626 left
#   value-is-a-known-agent-identity                   -> 0 left, but it breaks
#     `test_no_roster_is_consulted` by construction, and that test pins a
#     DELIBERATE decision (see the docstring below) — an unknown peer name is
#     the case most likely to be mis-addressed, so it must still flag
#   THIS (closed address-verb prefix set)             -> 0 left, 100% precision,
#     and every previously-pinned behaviour unchanged
#
# `from:` needs no special case any more: it is provenance, not an address verb,
# so the verb set subsumes the former `_NON_ROUTING_PREFIXES` denylist. Keeping
# both would put two policies on one decision (communication-clarity rule 5).
#
# `routed` was added by this goal's OWN Q2 recall check, which is the reason to
# run one: of the 3,606 instances this narrowing drops, 27 carry a value that
# names a live agent, and 21 of those sit on a post with no properly-routing tag
# at all. Read verbatim, all but two are ATTRIBUTIVE — `agent:zeta` on a finding
# ABOUT zeta, `lane:alpha` emitted mechanically by blocked-signal-resolution-check,
# `credit:foxtrot`, `cross-agent:echo`. Those are nouns, they were never delivery
# attempts, and admitting them would re-open the metadata set this design closes.
# `routed:` is the exception and it is decided on evidence, not symmetry: both
# live instances (`routed:alpha` msg-20260718-090942-echo-3666, `routed:bravo`
# msg-20260718-093054-echo-3670) are `insight_trigger` posts carrying NO
# `requires_action_by:`, so aspirations-select Phase 2.07 SKIPped them and the
# triggers reached nobody — exactly the defect this helper exists to catch. It is
# also the past participle of `route`, already in the set, so it costs no new
# policy. Net: +2 genuine, +0 false, measured on the same 9,917-post corpus.
_ADDRESS_VERBS = frozenset({
    "to", "cc", "fyi", "for", "fwd", "forward", "forward-to", "route",
    "route-to", "routed", "relay", "relay-to", "notify", "attn",
    "addressed-to", "deliver-to",
})

# The one prefix judged by the shape of its value (2026-12-25). `target:` names the GOAL a post is about, so it
# is metadata and no address verb. A value that is a single bare word is no goal, no pull request and no
# aspiration (each of those carries a digit): it is a name, and `target:<agent>` matches nothing
# (coordination.md). Measured on 30,348 posts (9 to 25 December): 3,389 `target:` values, 3,320 of them goal
# ids, 41 pull requests, 24 empty, 3 "?", 1 "goal unread" and 97 single words, every one an agent's name. 58
# posts addressed somebody this way only, a question to a peer among them, and none was warned.
_TARGET_NAME_RE = re.compile(r"^target:[a-z]+$", re.IGNORECASE)

# The hyphenated attempt. Measured: 3 of the 6 stranded 2026-08-11 relays used
# `relay-to-omni`, which parses to agent `relay-to-omni` and contains no colon,
# so the colon rule alone cannot see it.
_HYPHEN_ROUTING_RE = re.compile(
    r"^(?:relay|forward|fwd|to|cc|fyi|route)-to-(?P<name>[a-z0-9][a-z0-9._-]*)$"
)

# A near-miss of the canonical prefix itself (2026-12-17). Measured on one read
# of 36,450 posts / 121,085 tags (21 days of findings, decisions, coordination):
# 7 tag instances on 6 posts by 3 authors, every one an address that reached
# nobody with no warning. `requires-action-alpha` parses to the bare name
# `requires-action-alpha` and so counted as ROUTED; `requires_action:bravo`
# carries no address verb; `"requires_action_by:bravo"` (a JSON array handed to
# --tags, split on its commas) keeps its quote, so the prefix no longer starts
# the tag. It is matched against the PARSED agent, so none of the 5,662
# canonical instances reaches it, and quotes and brackets are stripped first.
# `(?!by$)`: a nameless `requires_action_by` names nobody, not an agent `by`.
_REQUIRES_NEAR_MISS_RE = re.compile(
    r"^requires?[-_ ]?action(?:[-_ ]?by)?[-_: ]+"
    r"(?P<name>(?!by$)[a-z0-9][a-z0-9._-]*)$",
    re.IGNORECASE,
)


def suspected_routing_tags(tags):
    """Tags that LOOK like an address but route to NOBODY -> [(tag, agent)].

    THE DEFECT THIS NAMES (measured 2026-08-11, six posts over ten days by four
    different agents): `requires_action_by:` is the ONLY prefix parse_routing_tag
    strips, so `forward-to:<agent>@<peer-env>` parses to agent `forward-to:<agent>` and
    matches nothing. Board tags are free-form, so the poster gets NO feedback at
    all — the message looks addressed and reaches no one.

    NO ROSTER IS CONSULTED, deliberately. Requiring a roster would make this
    silently weaker exactly where it matters most — a peer agent this world does
    not enumerate is the case most likely to be mis-addressed. That is why
    `forward-to:nobody-has-ever-heard-of-me` must still flag, and why the
    otherwise-attractive "warn only when the value names a known agent" fix is
    rejected: it scores perfectly on the corpus and is wrong on the case the
    corpus does not contain.

    THE PREFIX, NOT THE VALUE, IS THE DISCRIMINATOR (g-115-6347). The clause
    above once read "a colon SURVIVING parse_routing_tag is already proof that a
    prefix was used and not recognised". That inference is FALSE, and it made
    this helper wrong 97% of the time: an unrecognised prefix is proof of a
    prefix, never proof of an ADDRESS. `severity:enables` and `affects:g-326-292`
    survive the parse and address nobody because they were never addressing
    anyone. So a colon tag is an addressing attempt only when its prefix is in
    `_ADDRESS_VERBS` (see the measurement there: 3,710 firings -> 135, precision
    2.8% -> 100%, recall unchanged at 104/104). `target:` is the one exception:
    with a goal id behind it it is metadata, with one bare word behind it it is
    an address (`_TARGET_NAME_RE`). No roster is asked there either.

    WHAT THE NOISE WAS HIDING, which is the reason this mattered: `for:<agent>`
    routes to nobody and appears 71 times across five agents — the single largest
    genuine mis-address in the corpus, and larger than every previously-known
    form combined (`to:` 13, `forward-to:` 13, `relay-to-` 5, `fyi:` 1). It was
    invisible because it sat under 3,575 false firings. An advisory this noisy
    does not merely get ignored; it conceals its own true positives.

    THE SUPPRESSION CLAUSE IS LOAD-BEARING, and without it this helper would
    cry wolf on correctly-addressed posts. Consumers test tags with `any()`, so
    ONE routing tag is enough: a post carrying both `<agent>` and `to:<agent>@<peer-env>`
    routes fine and must NOT warn. Measured on a live post
    (msg-20260814-163801-bravo-5214, answering a peer's urgent question) which
    carries exactly that pair — reading the broken tag alone would have raised a
    false alarm on a message that was delivered.
    """
    tag_list = [str(t) for t in (tags or [])]
    routed = set()
    suspects = []
    for tag in tag_list:
        agent, _env = parse_routing_tag(tag)
        agent = agent or ""
        near = _REQUIRES_NEAR_MISS_RE.match(agent.strip(" \t\"'[]"))
        if near:
            suspects.append((tag, near.group("name")))
            continue
        if ":" in agent:
            if (agent.split(":", 1)[0].strip().lower() not in _ADDRESS_VERBS
                    and not _TARGET_NAME_RE.match(agent)):
                # Structured metadata (severity:, affects:, target:<goal>, from:, ...).
                # Not an addressing attempt — stay silent, and do NOT add it to
                # `routed` either: its value is not an agent.
                continue
            suspects.append((tag, agent.rsplit(":", 1)[1]))
            continue
        hyphen = _HYPHEN_ROUTING_RE.match(agent)
        if hyphen:
            suspects.append((tag, hyphen.group("name")))
            continue
        # A tag that parses to a bare name is a live address for that name.
        if agent:
            routed.add(agent)
    # BOTH SIDES OF THIS JOIN MUST DRAW FROM THE SAME NAMESPACE (guard-1942).
    # The FLAG path already case-normalises its half — the verb is matched as
    # `.strip().lower()`, so `FOR:zeta` is recognised. The SILENCE path did not,
    # so `for:Zeta` + a rescuing bare `zeta` compared "Zeta" against {"zeta"} and
    # WARNED ON A POST THAT ROUTES FINE. Case-insensitive on one side of a
    # membership test and not the other is a false positive in the one predicate
    # whose entire value is precision — and re-arming FP noise here re-arms the
    # rb-8030 mechanism (the fleet learns to ignore the advisory, and the class it
    # detects goes permanently unseen). Compared lowered; `who` is RETURNED in its
    # original case because callers print the tag verbatim.
    routed_ci = {r.lower() for r in routed}
    return [(tag, who) for tag, who in suspects
            if who and who.lower() not in routed_ci]


# . The tags that give an addressed post a path through insight-trigger-sweep.py
# (its _parse_trigger_msg drops `requires_action_by:` without `action_type:` unless a correction
# intent tag is present). `insight_trigger` is the fresh-eyes-code route to insight-trigger-gate.py,
# which the sweep also drops BY DESIGN, so the author advisory stays silent for it.
_ASK_ACTION_TYPE_PREFIX = "action_type:"
_ASK_REQUIRES_PREFIX = "requires_action_by:"
_ASK_EXEMPT_TAGS = frozenset({"insight_trigger", "correction", "addendum"})


def untyped_ask_target(tags):
    """Who an addressed post names when the sweep will NOT turn it into a goal, else None.

    True exactly when the tags carry `requires_action_by:<x>` and none of `action_type:<y>`,
    `insight_trigger`, `correction`, `addendum`. Pinned against insight-trigger-sweep.py's own
    `_parse_trigger_msg` by test_board_untyped_ask_advisory.py, so the two cannot drift apart."""
    tag_list = [str(t) for t in (tags or [])]   # raw, as the sweep reads them: no strip
    target = None
    for tag in tag_list:
        if tag.startswith(_ASK_ACTION_TYPE_PREFIX) and tag[len(_ASK_ACTION_TYPE_PREFIX):].strip():
            return None
        if tag.startswith(_ASK_REQUIRES_PREFIX) and target is None:
            value = tag[len(_ASK_REQUIRES_PREFIX):].strip()
            target = value or None
    if target is None or set(tag_list) & _ASK_EXEMPT_TAGS:
        return None
    return target


def untyped_ask_message(target):
    """The one advisory line both post paths print (board.py and the daemon's board_write.py)."""
    return (f"post addresses '{target}' with requires_action_by but no action_type: "
            f"insight-trigger-sweep will NOT turn it into a goal for them. Add "
            f"'action_type:<what-you-need>' to the tags if you expect it to be acted on. "
            f"Posting anyway; not blocking.")


# . Board triage reads a post as a review ask only when its type is
# `review-request`: scan() then reaches every other agent when no tag names one, and
# goal_origin() labels a goal filed from it `review_request:`, the one origin that keeps
# the asker off the review (not_by). Typed anything else, a filed goal is a plain
# `board_post:` the asker may take, and under a type triage does not act on (status,
# ready, finding ...) the post reaches no agent unless a tag or its first line names one.
# Measured over 7 days of coordination posts (11,442, 88 typed review-request): 63 more
# opened with one of these phrases under another type, all 63 review asks by hand
# classing. A trigger on the `review-request` TAG was rejected: 9 of the 30 posts it adds
# beyond these are TAKING replies, verdicts or tracking statuses, and the remedy below
# (re-post as review-request) would turn each of them into a false ask. READY for (delta)
# re-read was added after a delta re-read ask typed `ready`, with no tag and no reply-to,
# reached no agent on 2026-12-16; over 11,469 posts it matches that ask alone, and none of
# the 360 merge-queue READY posts.
_REVIEW_ASK_TYPE = "review-request"
_REVIEW_ASK_RE = re.compile(
    r"(?:REVIEW[- ]REQUEST|REVIEW ASK|RE-READ ASK|READ[- ]REQUEST"
    r"|INDEPENDENT (?:PR )?(?:RE-?)?READ REQUEST|READY for review|READ OWED"
    r"|READER READ REQUESTED|RE-?READ REQUEST(?:ED)?|DELTA READ REQUEST"
    r"|RE-?REVIEW[- ]REQUEST|REVIEW RE-?READ REQUEST(?:ED)?"
    r"|READY for (?:delta )?re-?read)", re.I)
# The "<name>[ (<seat>)], HH:MMZ <dash> " opener many posts carry before the ask itself.
_POST_OPENER_RE = re.compile(
    r"^[a-z][a-z0-9_-]{0,31}(?: \([^)]{0,200}\))?,? \d{1,2}:\d{2}Z[,.]?\s*(?:—|-|:)?\s*",
    re.I)


def mistyped_review_ask(msg_type, text):
    """The advisory line both post paths print for a review ask under another --type, else None.

    Fires when the type, stripped and lowered as goal_origin compares it, is not
    `review-request` and the first line of the text opens with a review-ask phrase, at its
    start or after the opener. Pinned against board_triage.goal_origin by
    test_board_mistyped_review_ask.py."""
    shown = str(msg_type or "").strip()
    if shown.lower() == _REVIEW_ASK_TYPE:
        return None
    line = str(text or "").lstrip().split("\n", 1)[0]
    if not _REVIEW_ASK_RE.match(line):
        opener = _POST_OPENER_RE.match(line)
        if not (opener and _REVIEW_ASK_RE.match(line[opener.end():])):
            return None
    return (f"post reads as a review ask but is typed '{shown}'. Board triage reads only "
            f"--type review-request as a review ask: it reaches every other agent when no "
            f"tag names one, and a goal filed from it keeps the asker off the review "
            f"(not_by). Re-post the ask on coordination with --type review-request, and "
            f"keep this post too when another reader keys on its type. Posting anyway; "
            f"not blocking.")


# . A board POST alone reaches no queue. An ask whose author never files a
# carrier goal (one whose origin_signal names this post) is work nobody is accountable
# for: it ages on the board until a sweep notices it, if ever. This is the POST-TIME half
# of the carrier-goal advisory. The DETECTIVE half (board_carrier_scan) was retired
# 2026-12-18 (): it was never wired to any caller or cadence, and the
# post-time gate plus board-triage's dispose already cover the live surfaces — a
# read-only report with no consumer is dead weight (implementation-discipline).
# _carrier_advisory_predicate below is the single source of truth for the ask shape.
#
# MEASURED posture ( outcome 1, coordination board 96h, corpus 5561):
#   asks (board_triage.is_ask) 750; no-carrier 641 = 11.5% of corpus. Of the 260
#   still-no-carrier (no pending goal named in text), 246 (94.6%) are MECHANICAL false
#   positives — the fleet's own post families (status 113, directive 52, ready 38,
#   request 14, reply 10, complete 8, escalation 3, review-request 2, finding 2,
#   heads-up/handoff/update/turn-started 1 each) and posts whose requires_action_by names
#   a goal-holder / role-seat / cross-world peer (a merge/turn/seat op, NOT "file a goal").
#   GENUINE ask-to-file true positives: 14 (0.25%). The advisory therefore fires on the
#   NARROW predicate below (~0.25% fire rate), NOT the broad is_ask set (11.5% — it would
#   bury its own true positives in mechanical noise, the rb-8030 class).
#
# CARRIER, POST TIME: a carrier goal is filed AFTER the post, and its origin_signal names
# THIS POST's msg-id — which does not exist yet at post time. So at post time the only
# carrier evidence available is a routing tag that POINTS AT a goal: `target:<goal>` or
# `requires_action_by:<goal>-holder`. A goal id merely MENTIONED in the text is NOT carrier
# evidence — a genuine ask routinely names the goal it concerns (" outcome 1 still
# needs a decision") without carrying it. The text goal-id is therefore NOT suppressed at
# post time; it is left to the store-level carrier check (board_triage._real_find_goal via
# goal_origin), which is where a later-filed carrier goal becomes visible.
#  (close-review F2): ONE source for the ask-type set — the seven
# actionable types imported from generation_phase_gate.DEFAULT_ACTIONABLE_TYPES, so
# this module can no longer drift from the second copy (F8), PLUS the two shapes
# the founding asks carry ( close review, REJECT):
#   close-review-request — the Review Gate's ask, which  owns and
#     extends (its step 3 names alpha-073, msg-20261217-015342-alpha-073, as the
#     case that must stop printing nothing);
#   status-with-ruling-ask — a `status` post that carries the `ruling-ask` tag or a
#     `requires_action_by:<agent>` tag IS the ask (echo-962, echo-143); a bare
#     status stays mechanical (see _carrier_advisory_predicate).
from generation_phase_gate import DEFAULT_ACTIONABLE_TYPES  # noqa: E402

_CARRIER_ASK_TYPES = frozenset(DEFAULT_ACTIONABLE_TYPES) | {"close-review-request"}
# Types that look like asks to is_ask but are mechanical board artifacts.
_CARRIER_MECHANICAL_TYPES = frozenset({
    "ready", "status", "complete", "finding", "heads-up", "update",
    "turn-started", "handoff", "reply",
})
# A mechanical type becomes an ask when it carries one of these tags ():
# `ruling-ask` is the fleet's own ruling-ask shape; a `requires_action_by:<agent>`
# tag makes the post an addressed demand. A bare mechanical post stays silent.
# (The check itself is _carrier_ask_tag, which also rejects goal-holder / role-seat /
# cross-world targets.)
# Text families the fleet posts mechanically; an ask wrapped in one is not a
# "file a goal" ask. Matched as substrings of the post text.
#  (F4): compared CASE-INSENSITIVELY — the real merge-wedge posts open
# "MERGE-WEDGE ESCALATION" while the exclusion held the lowercase shape, and 2 of
# the 45 shipped-predicate fires were such posts.
_CARRIER_MECHANICAL_TEXT = (
    "MERGE WINDOW CLOSED", "TURN:", "TURN STARTED", "BUILD RESULT",
    "BATCH MERGED RECORD", "KIT BUILT", "KIT WITHDRAWN", "VERDICT:",
    "insight-trigger", "author-notice", "merge-wedge", "merge-integration",
    "HAND-OFF",
)
_TARGET_TAG_PREFIX = "target:"


def _carrier_target_shape(tag):
    """Classify a requires_action_by:<x> target: 'agent' | 'goal-holder' | 'role-seat' | 'cross-world' | 'other'."""
    v = tag.split(":", 1)[1] if ":" in tag else ""
    if v.endswith("-holder"):
        return "goal-holder"
    if "@" in v:
        return "cross-world"
    if v == "dev-sequencer-seat":
        return "role-seat"
    if re.fullmatch(r"[a-z][a-z0-9_-]*", v):
        return "agent"
    return "other"


def _carrier_ask_tag(tag):
    """The ask tag on a post (, close-review F2): exact 'ruling-ask', or a
    'requires_action_by:' tag whose target shape is 'agent'. Anything else (a
    goal-holder / role-seat / cross-world target, a non-ask tag) is NOT an ask marker,
    so a mechanical-type post carrying only those stays mechanical.

    DELIBERATELY STRICT about padding (g-378-19181 F5): ' ruling-ask ' is NOT the ask
    tag — the CALL SITES strip each tag before calling (board.py cmd_post, the daemon
    handler), and that strip is what keeps the two lanes identical. Stripping here too
    would hide a removed call-site strip and let the lanes drift again."""
    low = str(tag or "").lower()
    if low == "ruling-ask":
        return True
    if low.startswith("requires_action_by:"):
        return _carrier_target_shape(tag) == "agent"
    return False


def _carrier_advisory_predicate(msg_type, text, tags, target_goal=None):
    """True when this post is a genuine ask-to-file with no carrier — the narrow predicate.

    Pure function of the post's own fields plus ONE store answer: `target_goal` says
    whether the `target:<goal>` tag's goal EXISTS (g-378-19181, close-review F1 —
    silence must test a GOAL, not a tag shape). A target tag naming a goal that does
    not exist is NOT carrier evidence, so the post still fires; the caller supplies the
    store answer via `_carrier_target_exists` and may pass None (no lookup done) to keep
    the predicate pure — None means "unverified", and an unverified target tag stays a
    carrier signal so the post stays silent. Everything else is post-field-only, so the
    predicate is safe at POST time and identical on both post paths.

    Returns True only for an ask type (the seven actionable types + close-review-request,
    or a mechanical type carrying an ask tag — `ruling-ask` or an agent-addressed
    `requires_action_by:`, g-378-19181 F2), no mechanical text, and no carrier evidence:
    a goal-holder / role-seat / cross-world target, or a `target:<goal>` tag whose goal
    exists. A goal id MENTIONED in the text is NOT suppressed here: a genuine ask
    routinely names the goal it concerns without carrying it, and at post time the
    carrier's origin_signal names this post's not-yet-existing msg-id, so the text id
    cannot prove carrier. That case is the store-level carrier check's (board_triage's
    goal_origin / _real_find_goal). See the MEASURED posture above for why each exclusion
    is load-bearing."""
    t = str(msg_type or "").strip().lower()
    mechanical = t in _CARRIER_MECHANICAL_TYPES
    tag_list = [str(x) for x in (tags or [])]
    if mechanical:
        #  F2: a mechanical type becomes an ask when it carries an ask tag
        # (ruling-ask / agent-addressed requires_action_by) — the shape of the founding
        # status posts echo-962 and echo-143. A bare mechanical post stays silent.
        if not any(_carrier_ask_tag(tag) for tag in tag_list):
            return False
    elif t not in _CARRIER_ASK_TYPES:
        return False
    #  F4: case-insensitive, because the real merge-wedge posts open
    # "MERGE-WEDGE ESCALATION" while the exclusion held the lowercase shape.
    text_low = str(text or "").lower()
    for marker in _CARRIER_MECHANICAL_TEXT:
        if marker.lower() in text_low:
            return False
    for tag in tag_list:
        # Strict about padding ( F5): the call sites strip; the predicate
        # does not, so a removed call-site strip reddens the divergence test.
        low = str(tag).lower()
        if low.startswith("requires_action_by:"):
            if _carrier_target_shape(tag) != "agent":
                return False
        elif low.startswith(_TARGET_TAG_PREFIX):
            #  F1: target:<goal> is carrier evidence ONLY when the goal
            # exists. Proven absent (target_goal False) is NOT carrier evidence —
            # fall through so the post fires. Unverified (None, no lookup ran) stays
            # a carrier signal (silent), so the predicate keeps its pure-function
            # contract when no store probe ran.
            if target_goal is not False:
                return False
    return True


def _carrier_target_exists(goal_id):
    """Does goal `goal_id` exist in ANY status? Best-effort store probe for the
    post-time predicate (g-378-19181 F1 — silence must test a GOAL, not a tag shape).

    True when the goal resolves live or archived; False when the resolver PROVES the
    id absent (disposition 'unknown' — no record and no eviction-census tombstone);
    None (unresolved: resolver unreachable, bad id, or any error) keeps the target tag
    a carrier signal so the post stays silent — the fail-open direction: the advisory
    only fires when the store PROVES the goal is absent.

    Loads goal-resolve.py by path (the close-review-queue.py pattern) and calls its
    resolve() IN PROCESS with the world path from _paths, so no shell wrapper and no
    WORLD_PATH env dependency; one archive refresh per call is the cost.

    Id-format guard: goal-resolve.py's resolve() does NOT validate the id format (the
    CLI main does, returning disposition 'invalid-id'). A non-goal-shaped value (e.g.
    'not-a-goal-id') would otherwise resolve to disposition 'unknown' and be PROVEN
    absent, which is wrong — the value was never a goal id. Return None (unverified)
    so the tag stays a carrier signal and the post stays silent."""
    # Guard: only probe ids that match the goal-id grammar. A non-goal-shaped value
    # is not "proven absent" — it is "not a goal id", so return None (unverified).
    from goal_id_patterns import GOAL_ID_ANCHORED as GOAL_ID_RE
    if not GOAL_ID_RE.match(str(goal_id or "")):
        return None
    import importlib.util
    from pathlib import Path as _P
    script = _P(__file__).resolve().parent / "goal-resolve.py"
    try:
        spec = importlib.util.spec_from_file_location("goal_resolve", script)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["goal_resolve"] = mod
        spec.loader.exec_module(mod)
        from _paths import WORLD_DIR
        r = mod.resolve(goal_id, WORLD_DIR)
    except Exception:
        return None
    disp = str((r or {}).get("disposition") or "")
    if disp in ("live", "archived"):
        return True
    if disp == "unknown":
        return False
    return None


def carrier_target_carrier_evidence(tags):
    """Resolve a post's `target:<goal>` tag against the goal store: True when the tag
    names an EXISTING goal (carrier evidence — silent), False when it names a goal that
    does not exist (NOT carrier evidence — the advisory fires, g-378-19181 F1), None
    when there is no target tag or the store could not answer (stay silent, pure
    predicate keeps its contract). One store probe per post, only when a target tag is
    present."""
    for tag in (tags or []):
        low = str(tag or "").strip().lower()
        if low.startswith(_TARGET_TAG_PREFIX):
            gid = str(tag).strip()[len(_TARGET_TAG_PREFIX):]
            return _carrier_target_exists(gid)
    return None


def carrier_goal_advisory(msg_type, text, tags, intended_agent=None):
    """The one advisory line both post paths print for an ask with no carrier, else None.

    Fail-open at the CALL SITE (both paths wrap this in try/except); this function
    raises nothing on well-formed input. Mirrors mistyped_review_ask /
    untyped_ask_message so the two post lanes cannot drift.

    g-378-19181 (F1): a `target:<goal>` tag is carrier evidence only when the goal
    EXISTS — `carrier_target_carrier_evidence` resolves the tag against the store
    (one probe, only when a target tag is present); a tag naming a goal that does not
    exist is not carrier evidence and the advisory fires. g-378-19181 (F6): the remedy
    names the filing command and the intended_agent field (the poster's own agent name
    is the default addressee), and no longer suggests adding requires_action_by when a
    goal exists — that tag does NOT silence this advisory (only an existing target:
    goal does)."""
    target_goal = carrier_target_carrier_evidence(tags)
    if not _carrier_advisory_predicate(msg_type, text, tags, target_goal=target_goal):
        return None
    agent = str(intended_agent or "").strip()
    tag_hint = (f" --tags 'target:<goal>' where <goal> is an EXISTING goal id"
                if agent else "")
    return (f"post is an ask but names NO carrier goal: a board post alone reaches no "
            f"queue, so this work is unaccounted for until a sweep notices it. File a "
            f"goal addressed to one agent: bash core/scripts/aspirations-add-goal.sh "
            f"<asp-id>{' ' + agent if agent else ''} with the post id in its "
            f"origin_signal, or add the tag 'target:<existing-goal>'"
            f"{tag_hint}. Posting anyway; not blocking.")


def routing_tag_targets_agent(tag, agent_name, self_env):
    """Does one board tag route work to `agent_name` on THIS deployment?

    Accepts BOTH addressing forms, which is the whole point (g-115-4188):
      bare       -- `zeta`, `requires_action_by:zeta`
      qualified  -- `zeta@ayoai-mind`, `requires_action_by:zeta@ayoai-mind`

    The qualified form is what cross-deployment-channel.md RECOMMENDS for a
    collision-set agent (a name declared by more than one deployment's roster),
    and insight-trigger-sweep.py's refusal path actively tells posters to write
    it. The consumers this replaced tested `f"requires_action_by:{agent}" in
    tags` (or `parsed != agent`) -- exact string equality, which the qualified
    form fails. So bare was LOUDLY REFUSED upstream while qualified was
    SILENTLY DROPPED downstream: a pincer, in which qualifying posts to satisfy
    the sweep converts a visible failure into an invisible one.

    NOT A PATTERN MATCH (guard-2860). The comparison is component-wise equality
    on a parsed (agent, env) pair -- never a prefix, glob, or startswith. A
    `split("@")[0] == agent_name` shortcut would admit `zeta@<peer-env>`, i.e. a
    PEER DEPLOYMENT's same-named agent, as if it were the local one. The
    cardinality of what this newly admits is therefore a property of the CODE
    (exactly the self-env-qualified form) and not of whatever is on disk.

    UNRESOLVABLE self_env FAILS OPEN, AND DELIBERATELY DIVERGES FROM THE SWEEP
    (guard-1562 -- name what each direction newly admits or refuses).
    insight-trigger-sweep.py REFUSES an explicit @env target when
    ENVIRONMENT_ID is unresolvable, which is right for the sweep: its action is
    FILING A GOAL, so a wrong route is a durable cross-deployment mutation, and
    its refusal is recoverable because it names the post. The consumers here
    print an advisory / decide whether to surface work to their own agent. A
    false positive is one dismissible line; a false negative is a silent
    lane-skip of a directive aimed at this agent -- the guard-1310 incident
    class. Different action, different fail-safe direction. Do NOT "align" the
    two by copying the sweep's posture.
    """
    agent, env = parse_routing_tag(tag)
    if agent != agent_name:
        return False
    if env is None:
        return True          # bare -> unchanged behavior (353 of 360 live tags)
    if not self_env:
        # FALSY, not `is None` (fresh-eyes on this file's own first cut). Both
        # live callers pass _paths.ENVIRONMENT_ID, whose trailing `or None`
        # normalizes falsy to None -- so `is None` was correct for them and the
        # gap was LATENT, never live. But the contract above is "unresolvable
        # fails OPEN", and a caller writing the natural
        # os.environ.get("ENVIRONMENT_ID", "") would hand us "" and get
        # fail-CLOSED: every qualified tag silently dropped, the exact defect
        # this function exists to fix, in the opposite direction and invisible.
        return True
    return env == self_env   # @self-env is me; @peer-env is not


def classify(rows, self_env, registry, roster):
    """Partition board rows into confirmed-peer / attributed / unattributed."""
    peer_envs = {e for e in registry if e != self_env}
    roster = set(roster)

    # Pass 1: agents independently observed in explicit <agent>@<env> form.
    # This is the evidence that lets a bare author be attributed in pass 2.
    marked = {}  # agent -> env
    for row in rows:
        agent, env = split_author(row.get("author"))
        if env and env in peer_envs:
            marked[agent] = env

    confirmed = 0            # explicit @env-id form
    attributed = 0           # bare, but the agent posts under @env-id elsewhere
    unattributed = {}        # bare, non-roster, no @-form evidence -> NOT counted
    unregistered_envs = {}   # marked with an env-id ABSENT from the registry
    by_env = {}
    by_channel = {}

    for row in rows:
        agent, env = split_author(row.get("author"))
        if env and env in peer_envs:
            confirmed += 1
        elif env is None and agent not in roster and agent in marked:
            env = marked[agent]
            attributed += 1
        else:
            if env is None and agent and agent not in roster:
                unattributed[agent] = unattributed.get(agent, 0) + 1
            elif env and env != self_env:
                # An env-id we do not have registered. Do NOT count it as peer
                # traffic -- we cannot vouch for a deployment we have no record
                # of -- but NEVER drop it silently either. This is the highest-
                # signal event this surface can observe (a deployment nobody
                # registered is posting here), and the first draft discarded it
                # with zero trace: not counted, not reported, indistinguishable
                # from no traffic at all. That is the same silent-zero class the
                # module docstring exists to prevent, so it must not reappear as
                # the handling of an UNKNOWN peer. (guard-1616: account for what
                # an aggregate excluded.)
                unregistered_envs[env] = unregistered_envs.get(env, 0) + 1
            continue
        by_env[env] = by_env.get(env, 0) + 1
        channel = str(row.get("channel") or "?")
        by_channel[channel] = by_channel.get(channel, 0) + 1

    return {
        "inbound_total": confirmed + attributed,
        "confirmed": confirmed,
        "attributed": attributed,
        "by_env": by_env,
        "by_channel": by_channel,
        "unattributed": unattributed,
        "unregistered_envs": unregistered_envs,
    }


# A post of ours still held back in a local peer copy after this long has not left this box.
# 24h sits far above the push cadence of a peer that runs from the copy (iteration-push.sh:
# every 5 commits or 20 minutes) and above the few hours a naive timestamp can be off by
# (), so it fires on a stalled copy and not on one that is merely between pushes.
LOCAL_COPY_HELD_HOURS = 24


def _report(peer, world, status, detail="", **extra):
    rep = {"peer": peer, "world": str(world), "status": status, "ref": None,
           "checked": 0, "held": [], "unreadable": 0, "detail": detail}
    rep.update(extra)
    return rep


def _git(world, *args):
    """git inside `world` -> (returncode, stdout). A timeout RAISES: a probe that did not
    finish must surface as an error, never read as a clean copy."""
    proc = subprocess.run(["git", "-C", str(world), *args], capture_output=True, timeout=10)
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def local_copy_report(peer, world, self_env, now, min_age_hours=LOCAL_COPY_HELD_HOURS):
    """Which of OUR posts are still held back in this box's copy of a local peer's world?

    WHY (g-115-12070, guard-7610). peer-board-post writes a `local` peer as a plain file on
    THIS box and exits 0, which reads as "delivered". When that copy is a git checkout that
    nothing commits or pushes, every post sits there for good: ten sat five days. Nothing said
    so, because the scheduled caller discards the tool's output and keeps only the exit code.

    WHAT THIS MEASURES is delivery, not the peer's health. A line of ours is HELD when it is in
    the working copy but not in the branch's upstream (HEAD when none is set), so a post
    committed here but never pushed counts and a pushed one does not. Quiet is not dead: a peer
    stopped overnight leaves a valid mailbox, and "the copy's last commit is old" would not
    detect this anyway, since any pull makes it fresh (4 hours old on a copy whose last peer
    write was five days back). A held line older than `min_age_hours` is a fact whatever caused it.

    Only lines stamped with OUR origin_env count, and only in git-TRACKED board files. An
    untracked copy has no commit path, so "not delivered" cannot be inferred; that is reported
    as not checkable, never as clean (guard-1947). Timestamps are naive local time, so an age
    can be off by the writer's UTC offset (g-115-12131); 24h is chosen to dwarf that.

    status: ok | held | not-tracked | not-a-git-checkout | no-board | error
    """
    if not self_env:
        return _report(peer, world, "error",
                       "this deployment's environment id is unknown, so its posts cannot be recognised")
    if not (Path(world) / "board").is_dir():
        return _report(peer, world, "no-board", "it has no board/ directory")
    rc, _ = _git(world, "rev-parse", "--is-inside-work-tree")
    if rc != 0:
        return _report(peer, world, "not-a-git-checkout",
                       "it is not a git checkout, so delivery cannot be inferred")
    rc, listing = _git(world, "ls-files", "--", "board/*.jsonl")
    if rc != 0:
        return _report(peer, world, "error", "git ls-files exited %d" % rc)
    tracked = [ln for ln in listing.splitlines() if ln.strip()]
    if not tracked:
        return _report(peer, world, "not-tracked",
                       "its board files are not tracked by git, so delivery cannot be inferred")
    # Prefer the branch's upstream: a post committed here but never pushed has not left either.
    rc, _ = _git(world, "rev-parse", "--verify", "-q", "@{u}")
    ref, label = ("@{u}", "upstream") if rc == 0 else ("HEAD", "HEAD")
    # ONE diff for every board file: on Windows each git call costs ~80 ms, and a per-file
    # loop over 11 files added 1.1 s to every session start on a box with a pointer set.
    rc, diff = _git(world, "diff", "--no-color", "--no-ext-diff", "-U0", ref, "--", "board/*.jsonl")
    if rc not in (0, 1):
        return _report(peer, world, "error", "git diff exited %d" % rc)
    held, unreadable = [], 0
    for line in diff.splitlines():
        if not line.startswith("+") or line.startswith("+++") or not line[1:].strip():
            continue
        try:
            rec = json.loads(line[1:])
        except ValueError:
            unreadable += 1
            continue
        if not isinstance(rec, dict) or rec.get("origin_env") != self_env:
            continue
        try:
            stamped = datetime.strptime(str(rec.get("timestamp")), "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            unreadable += 1
            continue
        age = (now - stamped).total_seconds() / 3600.0
        if age >= min_age_hours:
            held.append({"id": rec.get("id"), "channel": rec.get("channel") or "?",
                         "timestamp": rec.get("timestamp"), "age_hours": round(age, 1)})
    return _report(peer, world, "held" if held else "ok", ref=label, checked=len(tracked),
                   held=held, unreadable=unreadable)


def check_local_copies(registry, self_env, now=None):
    """One report per `local` peer whose world resolves on THIS box; nothing for the rest.

    Silent for a peer with no pointer here, which is the common case: most boxes host no peer.
    Anything else that goes wrong is REPORTED, never swallowed. /prime treats this surface as
    observability, so a failure here must degrade to a visible line and never take the lines
    above it down (the module's fail-open contract; a bare except that returned nothing would
    read as "no stranded posts", the false zero this file exists to prevent).
    """
    now = now or datetime.now()
    try:
        # Lazy: peer_world_path is THE resolver the poster writes through, so this looks
        # at exactly the copy a post would have gone into.
        import peer_board_post
    except Exception as exc:  # noqa: BLE001
        return [_report("*", "", "error", "could not load the poster's path resolver (%s: %s)"
                        % (type(exc).__name__, str(exc)[:80]))]
    reports = []
    for peer in sorted(e for e in registry if e != self_env and registry.get(e) == "local"):
        world = ""
        try:
            # A regex, not a YAML parser: the choice peer-surface.sh makes for the registry's
            # other fields, so /prime never needs a YAML dependency.
            try:
                text = (peer_board_post.ENV_REGISTRY / ("%s.yaml" % peer)).read_text(encoding="utf-8")
            except OSError:
                text = ""
            m = re.search(r"^peer_world_path:[ \t]*(.+)$", text, re.MULTILINE)
            declared = m.group(1).split("#", 1)[0].strip().strip("'\"") if m else ""
            world = peer_board_post.peer_world_path(peer, {"peer_world_path": declared})
            if world is None:
                continue
            reports.append(local_copy_report(peer, world, self_env, now))
        except (Exception, SystemExit) as exc:  # noqa: BLE001 -- fail open, but visibly
            reports.append(_report(peer, world or "", "error",
                                   "%s: %s" % (type(exc).__name__, str(exc)[:80])))
    return reports


def main():
    self_env = os.environ.get("PEER_SELF_ENV", "").strip()
    try:
        registry = json.loads(os.environ.get("PEER_REGISTRY") or "{}")
    except (ValueError, TypeError):
        registry = {}
    roster = [a for a in (os.environ.get("PEER_ROSTER") or "").split(",") if a.strip()]
    roster = [a.strip() for a in roster]
    window = os.environ.get("PEER_WINDOW", "").strip() or "window"

    result = classify(parse_jsonl(sys.stdin), self_env, registry, roster)
    peers = sorted(e for e in registry if e != self_env)
    result["peers"] = peers
    result["self_env"] = self_env
    result["self_backend"] = registry.get(self_env)
    result["registry"] = registry
    result["local_copies"] = check_local_copies(registry, self_env)

    if os.environ.get("PEER_JSON") == "1":
        print(json.dumps(result, sort_keys=True))
        return 0

    if not peers:
        # No registry read (or a single-entry registry): say so plainly rather
        # than printing "0 peers", which reads as a measurement of isolation.
        print("Peers: registry unreadable or self-only — "
              "see core/config/conventions/cross-deployment-channel.md")
        return 0

    peer_desc = ", ".join("%s:%s" % (e, registry.get(e) or "?") for e in peers)
    self_desc = "%s:%s" % (self_env or "?", registry.get(self_env) or "?")
    print("Peers: %d registered (%s) | self=%s" % (len(peers), peer_desc, self_desc))

    if result["inbound_total"]:
        ranked = sorted(result["by_env"].items(), key=lambda kv: -kv[1])
        if len(ranked) == 1:
            envs = ranked[0][0]
        else:
            envs = ", ".join("%s %d" % (e, n) for e, n in ranked)
        chans = ", ".join(
            "%s %d" % (c, n)
            for c, n in sorted(result["by_channel"].items(), key=lambda kv: -kv[1])
        )
        print("Inbound (%s): %d posts from %s [%s]"
              % (window, result["inbound_total"], envs, chans))
    else:
        # Absence of recent traffic is NOT absence of a channel. Say which.
        print("Inbound (%s): none — channel is live but quiet this window" % window)

    if result["unregistered_envs"]:
        # Loud on purpose, and placed ABOVE the excluded-author footnote: an
        # unknown deployment posting here is more interesting than any count on
        # the line above it.
        detail = ", ".join(
            "%s x%d" % (e, n)
            for e, n in sorted(result["unregistered_envs"].items(), key=lambda kv: -kv[1])
        )
        print("  /!\\ %d post(s) from UNREGISTERED deployment(s): %s"
              % (sum(result["unregistered_envs"].values()), detail))
        print("      Not counted above (cannot vouch for an unregistered peer). "
              "If real, add to core/config/environments/.")

    if result["unattributed"]:
        top = sorted(result["unattributed"].items(), key=lambda kv: -kv[1])[:3]
        print("  (excluded %d non-roster author(s) with no deployment marker: %s)"
              % (len(result["unattributed"]),
                 ", ".join("%s x%d" % (a, n) for a, n in top)))

    # Local peer copies: shown only for a peer whose world resolves on this box, so an
    # ordinary box prints nothing here. A copy that checks out clean still gets one line,
    # as a positive control: no line at all would be indistinguishable from a check that
    # never ran (guard-1947).
    for rep in result["local_copies"]:
        peer, where = rep["peer"], rep["world"]
        extra = " [%d changed line(s) unreadable]" % rep["unreadable"] if rep["unreadable"] else ""
        if rep["status"] == "held":
            held = sorted(rep["held"], key=lambda h: -h["age_hours"])
            hours = int(held[0]["age_hours"])
            age = "%dd %dh" % (hours // 24, hours % 24) if hours >= 24 else "%dh" % hours
            ids = ", ".join(str(h["id"]) for h in held[:3]) + (" ..." if len(held) > 3 else "")
            print("  /!\\ %s: this box's copy of its world (%s) holds %d post(s) of ours that "
                  "have not left it, oldest %s: %s%s" % (peer, where, len(held), age, ids, extra))
            print("      A local copy delivers only when it is committed and pushed, or the peer "
                  "runs from it. Read them back on the peer's own board; if that copy is idle, "
                  "remove the pointer to it (PEER_WORLD_%s, or peer_world_path in "
                  "core/config/environments/%s.yaml)." % (peer.upper().replace("-", "_"), peer))
        elif rep["status"] == "ok":
            print("  %s: local copy at %s holds none of our posts back past %dh "
                  "(%d board file(s) checked against %s)%s"
                  % (peer, where, LOCAL_COPY_HELD_HOURS, rep["checked"], rep["ref"], extra))
        elif rep["status"] == "error":
            print("  %s: local copy check failed (%s)" % (peer, rep["detail"]))
        else:
            print("  %s: local copy at %s: delivery not checked (%s)" % (peer, where, rep["detail"]))

    print("Cross via core/scripts/peer-board-post.sh "
          "(convention: core/config/conventions/cross-deployment-channel.md)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
