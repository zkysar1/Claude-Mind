# Rationale — aspirations-consolidate Step 8.9 (Release Held Claims)

Moved word for word from `.claude/skills/aspirations-consolidate/SKILL.md`
Step 8.9, where each section is now a short imperative and a pointer here.
The steps, commands and branches stay inline in the skill.

## Both queues

```text
BOTH QUEUES, AND THE SOURCE IS THREADED (g-306-258, from fresh-eyes-code F2
msg-20260807-060726-zeta-5173). This step was world-only in two independent
ways, either sufficient alone to strand a claim: it discarded the agent rows
at the FOR EACH, and it passed no --source so the wrapper's `world` default
applied. Both were CORRECT BY CONSTRUCTION until g-306-238 taught claim() to
accept &source=agent — agent-queue goals carried no claims before that, so a
world-only predicate was complete. The gate's correct operation is what made
the gap invisible (guard-1802 shape, arriving through a SCHEMA change, which
is why no predicate diff would have surfaced it).

WHY THIS IS THE WORST SITE TO HAVE MISSED: it is the SESSION-END sweep, and
its whole job is to stop claims outliving the session. The goals it could not
see are g-001-01..g-001-10, the recurring cadence — exactly the population
g-306-249's rationale names as the reason a release capability must exist. An
agent that stops while holding one left it stranded across sessions while
this step logged success. Note the mid-session net does NOT cover this:
stranded-claim-sweep.py runs at orchestrator Phase -0.5c.1 on loop RE-ENTRY,
and a session that is ending has no next re-entry. (That sweep is already
source-correct — /v1/aspirations/query reads BOTH queues and tags each row
with `source`, which is the same property the enumeration below relies on.)

THIS WIDENING ENLARGED g-306-194's BLAST RADIUS — that goal is now CLOSED
and its guard is the block immediately below, so the "do not fix it inline
here" instruction this comment used to carry is RETIRED rather than merely
stale. Kept as history because the reasoning still binds the next editor:
the widening made this step reach agent-queue claims too, and under the
Mind/Body split a worker Body runs as the same agent name against the same
synced agent queue, so a second live holder is a real configuration and not
a hypothetical. The over-release is aggravated by g-306-260 (release()
never resets status, so a wrongly-released in-progress goal is unclaimed
AND unselectable until someone flips it) — which is why the guard below
errs toward SKIPPING rather than toward releasing.
```

## Foreign-SID guard

```text
Release ONLY claims held by THIS session. The query keys on the AGENT NAME
alone, and under the Mind/Body split a worker Body runs as the same agent
name against the same synced queues — so "another live instance of me" is a
standing configuration, not an edge case. Measured 2026-08-07: this query
returned 53 rows for alpha while a worker Body on another box held ~40 of
them. Releasing those is a silent cross-box theft, aggravated by g-306-260
(release() never resets status, so the victim is left unclaimed AND
unselectable — the over-release does not self-heal).
```

## Why == my SID

```text
THE GUARD IS `== MY SID`, NEVER `!= running-session-id`, and that is
load-bearing: running-session-id is BOX-LOCAL, so the `!=` form is ALSO true
of a genuine live peer and causes the very defect it targets. Skipping every
not-mine claim needs no liveness inference at all and cannot fail in the
dangerous direction — a stale claim left behind is collected by
stranded-claim-sweep.py at the next session's Phase -0.5c.1, which OWNS the
foreign-SID decision and its 120m grace, whereas a wrongly-released peer
claim is destroyed with nothing to restore it. Do NOT "improve" this into a
liveness test here; that would be a second, competing foreign-SID policy.
```

## Second read

```text
A SECOND READ IS REQUIRED — the query cannot answer this (measured
2026-08-07). aspirations-query.sh projects exactly
{goal_id, asp_id, source, status, title, category} and omits BOTH
claimed_by and claimed_by_sid. That omission is deliberate ("the query
endpoint omits both — query is identity info only",
stranded-claim-sweep._read_goal_claim_fields), so the guard is not a filter
over the rows below; it needs the active aggregate, which carries every
field. One read per SOURCE, not one per GOAL: the sweep pays N aggregate
walks because it inspects a handful of goals, while this step runs over
every claim the agent holds.
```

## Per-goal release post

```text
WHY STEP 8.9 POSTS NOTHING. aspirations-release.sh posts the release itself
when it removes a claim (g-306-794): typed release, tagged with the goal id,
"Releasing <id>" first, under this session's header, so
goal-pickup-coordination-check.py pairs it with this session's claim. A post
here would be a second one. It covers both queues, because a claim is
announced for both (the g-306-254 open decision: drop private-queue release
posts only together with the private-queue claim posts).

WHY A PER-GOAL, TYPED POST AT ALL. The old single post — "Session ending:
released all held claims", --type status, no tags — matched none of
_released_ids' three legs. Every claim it released stayed unpaired, and
because a post existed, a reader checking "did we announce?" saw yes.
core/scripts/tests/test_release_board_post.py binds the wrapper's post to
the real consumer.
```
