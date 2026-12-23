# /reflect-maintain — Mode: Curate Aspirations (--curate-aspirations)

Moved verbatim out of `.claude/skills/reflect-maintain/SKILL.md` (LLM-reduction item 55), so an
invocation loads only the mode it runs. The skill's `## Mode:` heading for this mode points here;
the other mode lives in `curate-memory.md`. The Chaining Map and Return Protocol stay in the skill.

This sub-skill implements backlog grooming for the aspiration system. It is invoked
by the parent `/reflect` router when `--curate-aspirations` is specified, or during
`--full-cycle` as step 1.75. It detects stuck goals whose evidence has already
converged and closes, re-scopes, or unblocks them.

**Why this exists**: Aspirations get stuck on operational blockers (infrastructure
sessions, external compute, user input) while evidence converges elsewhere — sibling
goals complete, hypotheses resolve, knowledge tree fills in. Without grooming, these
aspirations sit blocked indefinitely until manual intervention.

Triggered by: `--full-cycle` step 1.75, or direct invocation `--curate-aspirations`.

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 1: Gather Candidates

```
Bash: groom-candidates.sh scan
# Loads pending,blocked with --full (the compact file omits goals, and the default
# projection omits claimed_by/claimed_by_sid, guard-1424), skips recurring goals,
# and lists each goal meeting a criterion, oldest last_touch first, with its
# ownership verdict (felt-sense-ownership.classify):
#   1a stuck: started but never completed (achievedCount == 0 always holds here,
#      since recurring goals are skipped) AND stale by guard-5111's exact predicate:
#      last_touch = max(last_modified, defer_reason_set_at, started,
#      release_negatives[].at | released_at) older than 14d, no defer_reason, no
#      claim, no verification.preconditions, no blocked_by (g-378-18521: a goal
#      held by a stored wait is not stale). Measured 2026-09-23: 280 started of
#      3063, 91 stale; the oldest 5 gave 1 SKIP and 4 KEEP.
#   1b stale blockers: every blocked_by dependency completed or skipped
#   1c expired deferral: deferred_until has passed
#   1d mature aspiration (50%+ done), goal started but lagging
#   1e? orphaned deferral: defer_reason names infrastructure (blocked/unavailable/
#      down). YOU check whether a decisions_locked entry from this session still
#      backs it; only an unbacked one is a candidate.
```

If no candidates found: log "No grooming candidates found", return empty result. STOP.

## Step 2: Evidence Cross-Reference (Agent Judgment)

For each candidate, evaluate whether existing evidence already covers the goal:

```
1. Read goal.verification.outcomes — what would "done" look like?

2. Cross-reference against accumulated evidence:

   a. Experience archive:
      Bash: experience-read.sh --category {goal.category}
      Do any experiences demonstrate the goal's expected outcomes?

   b. Knowledge tree:
      Bash: retrieve.sh --category {goal.category} --depth shallow
      Does the tree already contain the answers this goal would produce?

   c. Sibling goal outcomes:
      Review completed/skipped goals in the SAME aspiration.
      Did a sibling goal already produce this goal's expected outputs?
      (e.g., a live test completed that covers the same data as a benchmark goal)

   d. Pipeline hypotheses:
      Are there resolved hypotheses whose outcomes render this goal moot?
      (e.g., hypothesis confirmed that makes the goal's premise false)

3. Decision — one of:

   COMPLETE — evidence shows ALL verification.outcomes already satisfied.
             Cite specific evidence: experience IDs, tree node keys, sibling goal IDs.

   SKIP    — goal's thesis falsified or rendered moot by other outcomes.
             Cite the falsifying evidence.

   SCOPE-DOWN — partial evidence exists. Revise goal description to cover
                only the remaining gap. Cite what's already covered.

   UNBLOCK — all blocked_by dependencies are resolved. Clear blocked_by,
             leave goal as pending for normal execution.
             Also for orphaned deferrals (reason 1e): clear deferred_until
             and defer_reason (set to null). Log: "UNBLOCKED: {goal.id} —
             deferral reason orphaned, no supporting decision"

   KEEP    — still needed, no existing evidence covers the outcomes.
             No action taken.
```

**IMPORTANT**: Grooming is never automatic. The agent MUST reason about each
candidate and cite specific evidence for every COMPLETE or SKIP decision.
A goal that "feels done" is not done — the evidence must be traceable.

## Step 3: Execute Decisions

### Multi-Agent Safety Pre-Check (claimed_by + claimed_by_sid guard)

Before executing ANY status mutation (COMPLETE / SKIP / SCOPE-DOWN / UNBLOCK),
read `claimed_by` **and `claimed_by_sid`** from the candidate goal and
short-circuit unless BOTH identify this session:

1. **Read `claimed_by` first** (it's already in the goal record from Step 1's
   load). If `claimed_by` is set AND `claimed_by != $MIND_AGENT`, the goal is
   partner work — SKIP this candidate entirely. Do NOT execute COMPLETE, SKIP,
   SCOPE-DOWN, or UNBLOCK. Log the skip reason ("partner-claimed") in the
   grooming_result.details so the audit trail shows what was deferred.
2. **Only mutate** when `claimed_by` is null OR
   (`claimed_by == $MIND_AGENT` **AND** `claimed_by_sid == $MIND_SID`).
   The agent NAME is not ownership: under the Mind/Body split one agent runs
   several sessions, so `claimed_by == $MIND_AGENT` is true for a LIVE peer
   instance of yourself and the name test authorizes mutating its running
   execution. Measured on the same 32 records from two sessions minutes apart:
   the reducer saw foreign=13/13, the holding worker Body saw foreign=0/17 —
   identical records, opposite verdict, decided only by which session asked
   (g-115-5147, 2026-08-07).
3. **Absent `claimed_by_sid` fails CLOSED (skip), and an empty `$MIND_SID`
   fails CLOSED too** — never fall back to the name test on an unresolvable
   identity. A `claimed_by` with no `claimed_by_sid` is a legacy claim and is
   indistinguishable from a live peer-Body claim from outside that session;
   the errors are asymmetric (skipping costs a deferred groom, mutating races
   a running execution — guard-487). Measured at fix time: 15 of 32
   in-progress goals (47%) carried no `claimed_by_sid`, so this clause
   withholds a large share of the population — which is why rule 5 is
   mandatory rather than nice-to-have.
4. The check is per-goal — a single grooming pass can mutate goals I own
   while skipping partner-held ones.
5. **Report a per-reason skip tally on every pass**, even when every counter
   is zero: `N candidates — M mutated, F skipped (foreign sid), A skipped
   (absent sid), P skipped (partner)`. A phase that mutates nothing and says
   nothing is indistinguishable from a phase with nothing to do (guard-1760 /
   rb-245), and a safety fix that silently disables the phase it protects is
   not a safety fix.

Step 1's goal load MUST pass `--full`. The six-key default projection omits
both `claimed_by` and `claimed_by_sid`, which makes every clause above read
"null → safe to mutate" on every row, silently (guard-1424 / guard-2467).

Same multi-agent safety class as `felt-sense-checkin` Phase 2 (g-115-687,
2026-05-13). Sister skill audited a parallel race surface: even though
reflect-maintain scans `pending|blocked` (not `in-progress`), a partner that
CLAIMED a pending goal but hasn't yet flipped status to in-progress can race
a COMPLETE write. The `claimed_by` field is set at claim time (before
status flip), so this guard catches the race window. Origin: g-115-685
zeta investigation + g-115-687 sibling-scan audit. See
`.claude/rules/check-team-state-before-silent.md` for the team-state probe
pattern that complements per-goal claimed_by.

```
# Pass every COMPLETE / SKIP / SCOPE-DOWN / UNBLOCK decision in ONE call (KEEP: none).
# It re-reads each goal live and re-applies the pre-check above through
# felt-sense-ownership.classify (claimed_by != "$MIND_AGENT" -> partner; empty
# $MIND_SID or no claimed_by_sid -> absent sid; claimed_by_sid != "$MIND_SID" ->
# foreign sid), writes only a mutable goal (complete/skip: status; scope-down:
# description; unblock: blocked_by "[]", and with orphaned_deferral (1e) also
# deferred_until and defer_reason null), appends each aspiration_grooming event,
# completes any touched aspiration with no recurring goal whose goals are all
# completed or skipped, and prints the MANDATORY per-reason tally (rule 5).
Bash: echo '[{"goal_id":"<id>","source":"<world|agent>","decision":"complete|skip|scope-down|unblock",
        "reason":"<why>","evidence":"<refs>","description":"<scope-down only>",
        "orphaned_deferral":<true for a 1e unblock>}]' | groom-candidates.sh apply
Output its line: "{n} candidates — {m} mutated, {f} skipped (foreign sid), {a} skipped (absent sid), {p} skipped (partner)"

After all decisions executed:
  # Knowledge reconciliation (M.11-12 pattern)
  For each COMPLETE or SKIP decision:
    Check knowledge tree nodes referenced by the goal's category
    IF any nodes contain "TBD" entries or stale status values:
      Edit the node to resolve TBDs and correct stale data
      Update last_update_trigger front matter
```

## Step 4: Journal + Return Result

Log grooming activity to journal via `journal-merge.sh` (append key_events).

Return:
```yaml
grooming_result:
  candidates_found: {N}
  completed: {N}
  skipped: {N}
  scoped_down: {N}
  unblocked: {N}
  kept: {N}
  aspirations_closed: [{asp_id, ...}]
  details:
    - goal_id: {id}
      decision: {COMPLETE|SKIP|SCOPE-DOWN|UNBLOCK|KEEP}
      reason: "{explanation}"
      evidence_refs: ["{experience_id}", "{tree_node_key}", "{sibling_goal_id}"]
Bash: echo "reflect-maintain phase documented"
```
