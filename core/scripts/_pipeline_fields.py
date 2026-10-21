"""Pipeline-store known-field allowlist + the WARN arm for unknown keys ().

WHY WARN AND NOT REFUSE — the choice is measured, not a fallback.
Census 2026-09-01 (echo, cc-03) over the full live corpus, read through
`pipeline-read.sh --stage <each>`, 1,844 deduped records:

    distinct keys                                            363
    writer's known set (REQUIRED_FIELDS | DEFAULT_FIELDS)      15
    unknown / caller-supplied pass-through                    348

The 15 writer fields are present on 100.0% of records and the set of
100%-present keys is EXACTLY the writer set — that equality is the control
proving the census read what it claims to.

The 348 unknown keys were banded by EVIDENCE, not judgement:

    A  written by framework code (quoted literal in core/scripts | mind_api/src)
       101 keys, 19,802 record-key occurrences — includes `resolves_by` (87.4%
       of records), `claim` (86.3%), `measurement_channel` (72.8%),
       `outcome_date` (69.3%), `archived_date` (59.7%), `reflected_date`
       (56.8%), `replay_metadata` (41.6%).
    B  prescribed by a SKILL.md / rule / config but written by no code
       35 keys, 1,889 occurrences — `source_validation` (19.1%),
       `context_consulted` (15.3%), `context_quality` (15.0%).
    C  neither code nor doc references it — the genuine caller-drift set
       212 keys, 1,323 occurrences; 111 of them (52%) appear on exactly ONE
       record.

A HARD REFUSAL WOULD BREAK THE STORE ON DAY ONE. Bands A and B are 136 keys
across 21,691 record-key occurrences that the framework's own code and its own
pseudocode actively write — refusing them would fail the archive, resolve,
reflect and replay paths immediately. The goal that commissioned this census
said so in advance ("DO NOT SHIP A HARD REFUSAL FIRST ... a warn-and-log arm is
a legitimate outcome if the population is large or live callers depend on
pass-through"); both conditions hold, so warn is the CHOICE the measurement
supports, not a retreat from refusing.

WHAT THE WARN ARM IS ACTUALLY FOR, and it is narrower and more useful than
"unknown keys exist": band C is dominated by SPELLING DRIFT of concepts the
store already has. Measured in the same pass —

    premortem 304 (C) / pre_mortem 50 (B) / adversarial_premortem 13 (C)
      / adversarial_pre_mortem 4 (C) / notes_premortem 1 (C)
    reflected_date 1048 (A) / reflected_at 13 (C) / reflected_on 13 (C)
    falsifier 57 (B) / falsifiers 5 / falsification_criteria 32 (C)
      / falsification_criterion 1 / falsifiable_criteria 1

One concept, five spellings, none of them queryable together. That is the cost
being paid today, and it is what a warning surfaces at write time — before the
sixth spelling lands — where a corpus audit only finds it years later.

THE ALLOWLIST AGES, DELIBERATELY (guard-1969). It is a snapshot of what was
legitimate on 2026-09-01. A NEW legitimate field will warn once; that warning is
the prompt to add it here with a source-writer citation, exactly as
GUARD_KNOWN_FIELDS in mind_api/src/store_registry.py works — which is the
sibling mechanism g-115-5965 said to LOCATE AND COPY rather than invent. Do not
silence a warning by widening this set without checking which band the key
belongs to; the banding recipe is in core/config/pipeline-known-fields.json,
which also records the band-C population at generation time so drift is
trendable.

SINGLE SOURCE OF TRUTH: this module is imported by BOTH writers —
mind_api/src/world/pipeline_write.py and core/scripts/pipeline.py. guard-2323
requires a core/scripts fix to be ported to its mind_api twin in the same
change; sharing the constant makes that parity structural instead of a
discipline anyone has to remember.
"""
from __future__ import annotations

import re
import sys
from typing import Any, Dict, List, Optional

PIPELINE_KNOWN_FIELDS = frozenset((
    "abc_chain",
    "actual",
    "actual_outcome",
    "agent",
    "amendment",
    "applies_to",
    "archived_date",
    "archived_reason",
    "author",
    "baseline",
    "basis",
    "box",
    "calibration",
    "category",
    "caveat",
    "claim",
    "confidence",
    "confounder",
    "consumer",
    "context",
    "context_consulted",
    "context_gaps_identified",
    "context_manifest",
    "context_quality",
    "correction",
    "created_at",
    "created_by",
    "depends_on",
    "depth",
    "derived_from",
    "description",
    "direction",
    "discovered_at",
    "discovered_by",
    "discriminating",
    "domain_class",
    "dual_classification",
    "encoding_score",
    "evidence",
    "evidence_for",
    "evidence_note",
    "evidence_override",
    "evidence_summary",
    "expected_outcome",
    "experience_ref",
    "falsification",
    "falsifier",
    "filed_by",
    # : stamped by knowledge-edit-apply.py when a member forgets a hypothesis,
    # and read by knowledge_projection.is_forgotten (the exposure cut).
    "forgotten_at",
    "formed",
    "formed_at",
    "formed_date",
    "goal_id",
    "high_surprise",
    "horizon",
    "hypothesis",
    "hypothesis_id",
    "id",
    "last_reviewed",
    "learning",
    "lesson",
    "links",
    "measurement",
    "measurement_baseline",
    "measurement_channel",
    "measurement_gap_detail",
    "measurement_gap_subtype",
    "measurement_pending",
    "measurement_pending_set_at",
    "mechanism",
    "mitigations",
    "node_verdict",  # : resolver's judgement of the tested node (review-hypotheses Step 4.1)
    "note",
    "notes",
    "origin",
    "origin_goal",
    "origin_signal",
    "our_hypothesis",
    "outcome",
    "outcome_date",
    "outcome_detail",
    "outcome_lesson",
    "outcome_note",
    "outcome_summary",
    "position",
    "pre_mortem",
    "preconditions",
    "prediction",
    "predicts",
    "process_quality",
    "process_score",
    "progress_note",
    "question",
    "rationale",
    "reasoning",
    "reconciliation_candidates",
    "reflected",
    "reflected_by",
    "reflected_date",
    "reflected_on",
    "reflection",
    "reflection_id",
    "reflection_note",
    "related",
    "related_goals",
    "replay_metadata",
    "resolution",
    "resolution_criteria",
    "resolution_date_actual",
    "resolution_evidence",
    "resolution_goal",
    "resolution_method",
    "resolution_note",
    "resolution_signal",
    "resolution_source",
    "resolution_summary",
    "resolved",
    "resolved_at",
    "resolved_by",
    "resolved_by_goal",
    "resolved_date",
    "resolved_goal",
    "resolved_in_goal",
    "resolved_via",
    "resolver",
    "resolves_by",
    "resolves_no_earlier_than",
    "resolves_when",
    #  u7a: stamped by knowledge-edit-apply.py when a member's undo begins, and read
    # by coordination_merge._merge_pipeline_record to order that undo against a stale copy.
    "restored_at",
    "result",
    "settling_signal",
    "sibling",
    "slug",
    "source",
    "source_agent",
    "source_data",
    "source_goal",
    "source_goals",
    "source_hypothesis",
    "source_reflection_id",
    "source_step",
    "source_validation",
    "spark_question",
    "stage",
    "statement",
    "status",
    "strategy",
    "surprise",
    "surprise_level",
    "tags",
    "test",
    "tests_node",  # : tree node whose claim the hypothesis tests (aspirations-spark Step 1)
    "title",
    "type",
    "verification",
))

def warn_unknown_fields(rec: Dict[str, Any], *, source: str = "pipeline") -> Optional[set]:
    """WARN (never raise) on keys outside the measured allowlist.

    Returns the unknown set (or None when clean) so a caller or a test can
    assert on it without parsing stderr. Emits at most ONE line per record.
    Deliberately does no file I/O: this runs on every pipeline write, and a
    validator that can fail on a full disk is worse than the drift it reports.
    """
    unknown = set(rec.keys()) - PIPELINE_KNOWN_FIELDS
    if not unknown:
        return None
    print(
        f"[pipeline-unknown-field] {source}: record {rec.get('id')!r} carries "
        f"{len(unknown)} field(s) outside the measured allowlist: {sorted(unknown)}. "
        f"NOT refused — the record is stored verbatim (g-115-5965: 136 of 348 "
        f"caller-supplied keys are legitimately written by framework code or "
        f"pseudocode, so refusing is not available). Check for a SPELLING DRIFT "
        f"of an existing field before adding it to PIPELINE_KNOWN_FIELDS in "
        f"core/scripts/_pipeline_fields.py with a source-writer citation.",
        file=sys.stderr,
    )
    return unknown


# ---------------------------------------------------------------------------
# measurement_channel VIABILITY check () — the warn arm
# ---------------------------------------------------------------------------
# The formation gate (_validate_formation_quality, both writers) asks
# "is a channel DECLARED". This asks the next question, "could this query
# RUN RIGHT NOW against data that already exists", at the warn level: a
# full runnability probe is not generally possible (the goal says so), so
# the check is a phrasing screen over the channel string.
#
# WHY WARN AND NOT REFUSE — the same census argument as warn_unknown_fields
# above. measurement_channel is free text with measured real-world shapes
# far wider than a pattern list ("TWO channels, and the verdict is which
# one reports FIRST..." is a legitimate, working channel string). A hard
# refusal on a phrasing heuristic would refuse channels the corpus shows
# are fine; the warn surfaces the contingency so the FORMER can re-scope
# before the record ages into an UNRESOLVABLE expiry (guard-5684's
# "unmeasured expiry and unmeasurable one are indistinguishable" defect).
#
# The three families below are each measured on real records of THIS
# store (world/pipeline-archive.jsonl, read via pipeline-read.sh):
#   F1 contingency phrasing — the goal's 3 of 4 UNRESOLVABLE-with-channel
#      specimens: a source that exists only after other work lands.
#      'AyoaiWebAnalytics ... post- window >=14d'
#      (2026-08-23_direct-bucket-is-mostly-genuinely-direct, EXPIRED),
#      'After deploy + analytics-fetch wiring: ...' (goal narrative),
#      '... claimed_by field on a goal not yet claimed ...' (goal narrative,
#      matched on 'not yet'), and the zeta addendum's
#      'on the first of the 17 to cold-start' shape is NOT family 1 (that
#      is an arrival-rate problem, deliberately out of scope here).
#   F2 event-race phrasing — rb-9418's generalization, channel-scoped:
#      the criterion depends on which of two things happens FIRST, so a
#      quiet window resolves to nothing.
#      'TWO channels, and the verdict is which one reports FIRST. (1) CI:
#      ... (2) PRODUCTION: ...' (2026-08-19_userdata-ceiling-test-catches-
#      next-growth-before-prod, UNRESOLVABLE).
#   F3 machine-local path — guard-1672's measured clause: a channel under
#      agents/<agent>/{temp,sessions}/ is readable by its author only and
#      unresolvable by every other agent forever.
#
# Deliberately NO file I/O: this runs on every formation write, and a
# check that can fail on a full disk is worse than the drift it reports
# (same posture as warn_unknown_fields). "A path under a dir that does not
# exist" (the goal's fourth marker) is therefore NOT tested here — the
# store-free form of that clause is F3's fixed prefix.

#: F1 — the channel names a source that will exist only after future work.
#: Left side is the future-conditional, right side (same clause) is the
#: future-work verb/noun. Kept deliberately narrow: each pattern was
#: checked against the valid-channel fixtures in
#: core/scripts/tests/test_pipeline_channel_contingency_warn.py before
#: being widened.
_CONTINGENCY_PATTERNS = (
    re.compile(r"\b(?:after|once|when|pending|awaiting)\s+(?:"
               r"the\s+)?[a-z0-9_.-]+\s+(?:"
               r"ships?|deploys?|landed?|is\s+wired|wired|completes?|"
               r"is\s+done|goes\s+live|becomes\s+available)\b", re.I),
    re.compile(r"\b(?:after\s+|post[- ])(?:deploy|ship|launch|rollout)\b", re.I),
    re.compile(r"\bpost[- ]g-\d{3}-\d+\b", re.I),
    re.compile(r"\b(?:before|until)\s+(?:the\s+)?[a-z0-9_.-]+\s+"
               r"(?:ships?|deploys?|lands?|is\s+wired)\b", re.I),
    re.compile(r"\bnot\s+yet\s+(?:claimed|deployed|wired|available|existing)\b", re.I),
    re.compile(r"\b(?:only\s+)?if\s+(?:the\s+)?[a-z0-9_.-]+\s+(?:path\s+)?(?:runs?|fires?|executes?)\b", re.I),
)

#: F2 — the channel's verdict is a race between events, not a state.
_EVENT_RACE_PATTERNS = (
    re.compile(r"\bwhich(?:er)?\b[^(]{0,80}\bfirst\b", re.I | re.S),
    re.compile(r"\braces?\b[^(]{0,80}\b(?:fires?|reports?|arrives?)\b", re.I),
)

#: F3 — machine-local path no other agent can read (guard-1672).
_AGENT_LOCAL_PATH = re.compile(
    r"\bagents/[A-Za-z0-9_-]+/(?:temp|sessions)\b")


def check_measurement_channel_contingency(
    rec: Dict[str, Any], *, source: str = "pipeline",
) -> Optional[List[str]]:
    """WARN (never raise) when a short-horizon active record's
    measurement_channel reads as contingent on future work.

    Same scope as the formation gate's presence check (short horizon,
    active stage, channel string present) — it is the viability half of
    that check, not a new gate. Returns the list of fired families
    (empty list or None = clean) so a caller or a test can assert on
    them without parsing stderr. Emits at most ONE line per record.
    The record is stored verbatim either way.

    Families: see the comments on _CONTINGENCY_PATTERNS /
    _EVENT_RACE_PATTERNS / _AGENT_LOCAL_PATH above.
    """
    if rec.get("horizon", "") != "short" or rec.get("stage", "") != "active":
        return None
    channel = (
        rec.get("measurement_channel")
        or rec.get("verification_channel")
        or rec.get("resolution_source")
        or ""
    )
    if not isinstance(channel, str) or len(channel.strip()) < 5:
        return None  # the presence gate owns the missing/short case
    fired = []
    if any(p.search(channel) for p in _CONTINGENCY_PATTERNS):
        fired.append("contingent-on-future-work")
    if any(p.search(channel) for p in _EVENT_RACE_PATTERNS):
        fired.append("event-race")
    if _AGENT_LOCAL_PATH.search(channel):
        fired.append("agent-local-path")
    if not fired:
        return None
    print(
        f"[pipeline-channel-viability] {source}: record {rec.get('id')!r} "
        f"measurement_channel looks {', '.join(fired)}: {channel[:120]!r}. "
        f"NOT refused — the record is stored (g-115-5618: a phrasing screen "
        f"warns, it does not gate). Re-scope the channel to a source that "
        f"exists NOW, or pre-register what a quiet window resolves to "
        f"(rb-9418), or the record will expire UNRESOLVABLE by construction "
        f"(guard-5684).",
        file=sys.stderr,
    )
    return fired
