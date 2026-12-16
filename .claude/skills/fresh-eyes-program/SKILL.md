---
name: fresh-eyes-program
description: "Periodic local self-audit of world/program.md — fires when the every-100-goals precheck cadence trips, or on user demand (/fresh-eyes-program). Assembles a briefing (The Program body, both agents' Self summaries, cross-agent aspiration portfolio, recent completions, drift signals), writes it to agents/{agent}/temp/ (a staging file drained to the knowledge tree), and posts a one-line summary to the coordination board. No email push, no user-approval gate — the user reviews changes via git log and tracked signals at their own pace. Sibling to /fresh-eyes-review (per-agent Self, 25 goals). Closes the 'program.md has no systematic evolution path' gap."
user-invocable: true
triggers:
  - "/fresh-eyes-program"
  - "fresh eyes program"
  - "program review"
  - "shared purpose review"
tools_used: [Bash, Read, Write, Edit, Skill]
companion_scripts: [core/scripts/fresh-eyes-cadence-check.sh, core/scripts/fresh-eyes-record-tick.sh]
conventions: [aspirations, session-state, working-memory]
minimum_mode: assistant
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
revision_id: "skill-bootstrap-fresh-eyes-program-e01d9e"
previous_revision_id: null
---

# /fresh-eyes-program — Periodic Shared-Purpose Self-Audit

Every 100 completed goals (or on user demand), step back and produce a
shared-purpose briefing examining two questions:

1. **Is The Program still the right shared purpose for this world?**
2. **Do both agents' Selfs still serve The Program, or are they drifting?**

The ritual runs autonomously, writes the briefing to `agents/<agent>/temp/`,
and posts a one-line summary to the coordination board. No email push, no
user-approval gate. The user reviews changes via git log and tracked signals
at their own pace.

## Sibling Relationship

Sibling to `/fresh-eyes-review`. Both rituals share infrastructure
(`fresh-eyes-cadence-check.sh`, `fresh-eyes-record-tick.sh`) but target
different scopes:

| Ritual | Scope | Cadence | WM slot |
|---|---|---|---|
| `/fresh-eyes-review` | Per-agent Self + portfolio | 25 goals | `last_fresh_eyes_review` |
| `/fresh-eyes-program` | World shared purpose + team alignment | 100 goals | `last_fresh_eyes_program_review` |

## Sub-commands

```
/fresh-eyes-program                 — User-forced review, bypasses cadence gate
/fresh-eyes-program --cadence       — Check cadence; run only if gate passes
                                      (agent-invoked path from precheck)
```

## Step 0: Load Conventions

`Bash: load-conventions.sh` with each name from the `conventions:` front
matter. Read only the paths returned. If output is empty, all conventions
already loaded — proceed.

## Phase 1: Cadence Gate

```
IF invoked with --cadence:
    # Run this ALONE, in its own Bash call. Do NOT batch it with the 1.1 claim
    # below (see "Never batch the gate with the claim").
    Bash: core/scripts/fresh-eyes-cadence-check.sh --config-block fresh_eyes_program
    # Read the OUTPUT TEXT, not just the exit code: the gate prints its verdict
    # ("noop (…)" vs a fire line) on stdout, and a trailing pipe (| tail, | head)
    # replaces the gate's rc with the pipe's (guard-1150). A "noop" line means
    # DONE regardless of what rc you observed.
    IF noop / exit 1: Output "Fresh-eyes-program: cadence not crossed — noop." → DONE (return)
                      Do NOT run 1.1. A non-running agent must never hold the claim.
    IF exit 0: proceed
ELSE (user-invoked, no --cadence flag):
    Proceed directly — user override.

# 1.1 CLAIM the shared ritual (g-115-3218, 2026-07-28) — the FIRST action once
# committed to running, on BOTH paths above (a user-invoked pass is just as
# much a duplicate risk to a sibling as a cadence-invoked one).
# PRECONDITION: the gate above did NOT noop. This line is conditional, not
# unconditional — reaching it means this agent is about to run the ritual.
Bash: bash core/scripts/fresh-eyes-record-tick.sh last_fresh_eyes_program_review --claim
```

**Never batch the gate with the claim.** They must be separate Bash calls, in
this order, with the gate's verdict read before the claim runs. Batching inverts
the mechanism: the claim writes unconditionally, so an agent the gate just
SUPPRESSED still stamps `__inflight_claim` — overwriting the claim of the sibling
who is actually mid-flight. Nothing clears that field on the real runner's Phase-8
stamp, so the stomped claim survives to its 30m TTL carrying the wrong
`claimed_by` and a later `claimed_at`, silently extending the suppression window
on every noop. The corruption is invisible: suppression still *works* (a third
agent sees *a* claim), so the only symptom is a wrong name in shared state.

Observed 2026-07-28T10:18 (zeta): gate printed `noop (… bravo claimed this shared
ritual 4.6m ago and is still mid-flight …)` and the batched claim overwrote
bravo's live claim in the same call. Bravo's claim was reconstructed by hand from
the gate's own "4.6m ago" and restored.

Same shape as `guard-1061` (run `aspirations-claim.sh` ALONE and verify success
before post-claim setup) and `guard-1007` (read a gate's stdout verdict, do not
trust rc) — a verdict-bearing call and the action it governs never share a Bash
invocation.

The cadence script enforces the 100-goal threshold. User invocation
bypasses it.

**Why the claim, and why it must be FIRST.** This is a SHARED-resource ritual:
one time series, reviewed on behalf of the whole fleet. The cadence gate reads
the shared stamp at ritual START, but that stamp is only written at ritual END
(Phase 8) — so two agents entering this window together both read the same
pre-fire value, both pass, and both run the entire review. Measured: 4 duplicate
rituals across ~34 fires made AFTER the team gate landed (2026-06-15, 06-19, and
BOTH slots on 07-19; gaps 2m48s–9m52s). The claim is visible to a sibling's gate
immediately, so it noops instead of re-deriving the same briefing. Run it as
early as possible — the residual race is exactly the span between the gate
passing and this line. Best-effort: a WARN degrades duplicate suppression but
never blocks the ritual, the call is a no-op for non-team-aware slots, and the
claim expires after 30m so a ritual that dies here cannot lock the fleet out.

## Phase 2: Briefing Assembly (read-only)

Read the inputs. Cache each result so Phase 3 can synthesize without
re-reading.

```
# 2.0 PRIOR SERIES — read this FIRST, before any instrument (g-115-3527, 2026-07-28)
# program-alignment-health is the accumulated memory of every prior program
# review: the verdict streak (the node publishes "78% no_change (29 of 37)" — but
# ⚠ DO NOT RE-STAMP THAT FIGURE WITH TODAY'S DATE. It is stamped **2026-07-30** in
# the node and it is NOT re-derivable there: the node retains only THREE dated
# "### " assessment sections (its own fold discipline GCs the older rows), so
# neither 29 nor 37 can be recomputed, and the node separately names a 37th pass
# dated 2026-08-22 — a denominator of 37 cannot be true on both dates. Quote it as
# "78% (29 of 37), as measured 2026-07-30, not re-derivable from the node" or not
# at all. Measured and resolved CONFIRMED at hypothesis
# 2026-08-08_sibling-rituals-unpinned-series; this very line previously read
# "as of 2026-08-22" because I carried the stale denominator forward under a fresh
# date in the same session that resolved the hypothesis predicting it), the
# Decision Rules, the two attested Program edits, and the extraction caveats
# that prior reviewers recorded so their successors would not re-derive a
# finding already investigated and closed.
# ⚠ `tree-read.sh --node` RETURNS METADATA ONLY — summary, child_count,
# retrieval_count, poignancy. NO BODY, at any depth. Running it and reading its
# output IS NOT reading the series: this step was satisfiable exactly as written
# while leaving you with no prior series at all. That is `guard-3312`; its general
# form is `guard-2046` (a step naming BOTH a command AND a capture list is an
# UNVERIFIED PAIRING — nothing checks the command can produce the named content,
# and the mismatch is silent because the call still exits rc=0).
#
# THIS NODE IS A LEAF, AND THAT DOES NOT EXEMPT IT. guard-3312 originally
# exonerated the sibling rituals on the grounds that their nodes are leaves. That
# covers only the SHARDING half of the defect (readings living in child files);
# the metadata-only half is universal and depth-independent, and is sufficient
# ALONE. Measured here 2026-08-11: a leaf node, 93,953 bytes, and `--node`
# returns none of it. Do not re-derive the leaf exemption.
# UPDATE 2026-10-24 (g-115-398): this node is NO LONGER a leaf. Its Decision Rules,
# dated passes, HANDOFF and Rollup ledger moved VERBATIM to five children, so the
# SHARDING half of the defect now applies here too, and (b) below reads the children.
#
# Read the FILE. `world/` is external and bare Bash path args are NOT
# hook-rewritten (path-resolution.md), so $WORLD_PATH must be resolved INSIDE
# EACH INVOCATION — shell state does not persist between Bash calls, and a
# `source _paths.sh` on its own line leaves it EMPTY in the next one.
  # (a) THE LAST THREE PASSES — picked by the DATE in each `### ` heading, from the
  #     NEWEST assessment-history part. They are NOT in the parent's front matter:
  #     this step read the `detail` / `detail_prior` / `detail_prior_2` keys until
  #     2026-11-22, and those keys no longer exist (measured that day: the parent's
  #     trigger holds only an August prior_source chain, which the old
  #     `sed -n '1,60p'` printed with rc=0). The dated pass sections moved VERBATIM
  #     to the children `program-alignment-health-assessment-history-<letter>`
  #     (2026-10-24, g-115-398). New passes go at the TOP of the newest part, which
  #     is newest-first, and a pass can also sit in a CHILD NOTE of that part (the
  #     85th pass did, 2026-11-21). So: list the parts, print the newest part's
  #     first three `### ` sections, then list that part's children and read any
  #     pass filed there. Each call recomputes the newest part (shell state does
  #     not persist between calls).
  Bash: source core/scripts/_paths.sh && ls -l "$WORLD_PATH/knowledge/tree/system/program-alignment-health/"program-alignment-health-assessment-history-*.md
  Bash: source core/scripts/_paths.sh && N=$(ls "$WORLD_PATH/knowledge/tree/system/program-alignment-health/"program-alignment-health-assessment-history-*.md | sort | tail -1) && echo "newest part: $N" && awk '/^### /{n++} n>=1 && n<=3' "$N"
  Bash: source core/scripts/_paths.sh && N=$(ls "$WORLD_PATH/knowledge/tree/system/program-alignment-health/"program-alignment-health-assessment-history-*.md | sort | tail -1) && bash core/scripts/tree-read.sh --children "$(basename "$N" .md)" | grep '"file"'
  # (b) EVERY DECISION RULE THE BLOCK CONTAINS — DR1 through the highest-numbered
  #     one you find, whatever that number is TODAY. Header-anchored, never
  #     line-numbered: the block moves as the file grows AND the rules ACCRETE.
  #     ⚠ DO NOT STOP AT A COUNT THIS COMMENT NAMES. This line read "ALL 9
  #     DECISION RULES … DR9 is the highest shorthand used anywhere in the node"
  #     until 2026-08-22, by which point DR10, DR11, DR12 had landed and the pass
  #     reading it was adding DR13 — so a reviewer obeying it literally would have
  #     dropped the four rules the series had most recently learned, including the
  #     one about this exact failure. The commands below emit every rule;
  #     the only thing that can truncate them is a reader who trusts a stale number.
  #     SPLIT 2026-10-24 (g-115-398): the rules are NO LONGER in the parent. They live
  #     VERBATIM in its two children, DR1-DR17 and DR18-DR30 (about 26 KB each; new
  #     rules DR31+ go at the END of the newest child). The awk that stood here prints
  #     only a navigation note against the parent now, with rc=0. LIST the children
  #     first, so a third one is read instead of skipped, then cat ONE FILE PER CALL:
  #     both together are about 52 KB in a single call.
  Bash: source core/scripts/_paths.sh && ls -l "$WORLD_PATH/knowledge/tree/system/program-alignment-health/"program-alignment-health-decision-rules-*.md
  Bash: source core/scripts/_paths.sh && cat "$WORLD_PATH/knowledge/tree/system/program-alignment-health/program-alignment-health-decision-rules-1-17.md"
  Bash: source core/scripts/_paths.sh && cat "$WORLD_PATH/knowledge/tree/system/program-alignment-health/program-alignment-health-decision-rules-18-30.md"
  # (c) OPTIONAL index only: tree-read.sh --node program-alignment-health. Useful
  #     for retrieval_count / poignancy. NEVER a substitute for (a) or (b).
  → ⚠ DO NOT take "the last 2-3 assessments" BY FILE POSITION alone. Measured
    2026-08-11: the dated `### ` sections of the old single file were NOT
    date-sorted — file order ran 08-11, 08-10, 08-08, 08-09, so neither "first 3"
    nor "last 3" returned the three most recent — and part B still ends with a
    09-17 pass after its 09-04 one. Parts C onward are newest-first, but a pass
    filed as a child note sits outside the part's own text, which is why (a)
    picks the three by the date in each heading.
  → capture from (a)+(b): the last 3 passes, EVERY Decision Rule the block
    contains (see the count warning above), and every paragraph containing
    "Corrected" / "caveat" / "RETRACTED" / "already filed"
  → carry these into Phase 3. Before writing ANY finding, check it against
    them: a signal the series has already investigated and closed is NOT a
    new finding, however fresh the instrument reading looks.
  → also note who fired last and at what counter. If a sibling agent ran
    within ~50 goals, THIS pass is a duplicate-cadence CONFIRMING pass —
    record it as a confirming measurement, not an independent assessment.
    WHY a duplicate can still reach you (corrected 2026-07-28, g-115-3218):
    NOT because "per-agent WM slots do not see each other's fires" — that
    note predates g-115-1388 and is STALE. The gate IS team-aware:
    fresh-eyes-cadence-check.py `team_stamp_value()` reads
    world/team-state.yaml `shared_cadences.<slot>` (written by
    fresh-eyes-record-tick.sh on every fire) and noops while the team's last
    fire is within cadence, so a sibling fire you can SEE is already
    suppressed. What survives is narrower and purely temporal: the gate READS
    that stamp when the ritual STARTS and the stamp is WRITTEN when it ENDS,
    with no write in between — so agents who enter that multi-minute window
    together all read the same pre-fire value and all pass. A duplicate here
    means you overlapped, not that the mechanism is missing.
  → Decision Rule 1 is the one most often needed: `no_change` is the BASE RATE,
    not a weak pass. Do not read an empty-handed Phase 3 as a reason to hunt
    harder for an edit.

# WHY 2.0 EXISTS AND WHY IT IS FIRST. The node used to be reachable only at
# Phase 5.6, where the encoding novelty-gate forces it — i.e. AFTER the briefing
# was already synthesized. That ordering guarantees each reviewer re-derives
# from scratch, and lets a recorded finding catch the re-run only at encode
# time, once a redundant section is already written. Measured (2026-07-27,
# alpha, counter 7210): with no node to read, a full Phase-2 evidence pass was
# spent re-deriving a workspace-path defect ALREADY filed as g-115-3220
# (foxtrot, 07-26) and cross-referenced inside g-115-3489 — which the same
# reviewer had filed itself at 11:49 the SAME DAY. The draft goal was discarded
# at the dedup probe, after the cost was already paid. In the same session the
# same reviewer ran /fresh-eyes-tree, whose Phase 2.0 early read stopped a
# re-litigation of a question settled across four prior passes. Same reviewer,
# same session, both rituals — the discriminating variable was whether the
# series node was read BEFORE the evidence pass or after it.

# 2.1 The Program — the world's shared purpose
Bash: world-cat.sh program.md
  → capture full body content
  → compute program_length_lines (roughly — stability proxy; short program = abstract)

# 2.2 Self of this agent — current identity
Read agents/<agent>/self.md
  → capture body content (after YAML front matter) and last_updated
  → compute days_since_self_updated = (today - last_updated).days

# 2.3 Self of partner agent(s) — cross-agent alignment check
Bash: team-state-read.sh --json
  → capture list of agents in agent_status
FOR EACH partner_agent in agent_status.keys() where partner_agent != <current agent>:
    Read <partner_agent>/self.md (if exists)
      → capture body content + last_updated
      → compute days_since_partner_self_updated

# 2.4 Cross-agent aspiration portfolio — the world queue
Bash: load-aspirations-compact.sh
IF path returned: Read it
Extract for each active aspiration:
  - id, title, priority, source (created_by)
  - completion: `progress.completed_goals` / `progress.total_goals` — the
    ASPIRATION-LEVEL fields, NEVER a tally of the record's `goals[]` array
    (guard-3410, and guard-2046's unverified-pairing shape: this step names a
    command AND a capture list, and nothing checks the command can produce the
    list). `goals[]` is an ACTIVITY projection, not the population, so tallying
    it understates the ratio ~50pp and ALWAYS in the direction that forces
    `act_later` at Phase 5.5.
    ⚠ THE LOADER OFTEN HANDS YOU THE *SUMMARY*, WHERE THE PROJECTION IS EMPTIER
    STILL. Measured 2026-09-18 (bravo): `load-aspirations-compact.sh`
    returned `aspirations-compact-summary.json` (196,418 B), whose records carry
    a `goals_omitted` flag — the array is elided, so a tally found "1 active
    aspiration with goals" and yielded `completion_health = 0.000` against a true
    **0.741** sitting one field away in `progress`. That is a 74pp understatement
    against guard-3410's 55.3pp for the full `aspirations-compact.json`
    (1,533,985 B), and 0.000 is not an implausible number for the helper to see.
    Do NOT discriminate on which file you got: read `progress` either way — it is
    present in BOTH and is projection-agnostic, which is the whole point.
  - category
Compute:
  - category_distribution (fraction of active goals per category)
  - aspiration_source_distribution (how many created by each agent vs user)
  - completion_histogram (fraction of aspirations at <20%, 20-80%, >80% complete)

# 2.5 Recent cross-agent completions — what the team has actually done
Bash: team-state-read.sh --json (reuse cached result from 2.3)
  → capture recent_completions (last 20 entries across both agents)
  → group by completed_by agent; summarize key_finding themes

# 2.6 Drift signals — sq-012 history and program-vs-self divergence
# RETIRED SURFACE — kept as a read but expect 0, and do NOT treat 0 as evidence
# of no drift (g-001-268). sq-012's pending-question PRE-APPROVAL path was removed
# by guard-380 on 2026-04-22 in favour of post-notification, and aspirations-spark
# says so explicitly: "No pending-question pre-approval path ... Pre-approval is no
# longer written here." So nothing writes an sq-012 pending-question any more and
# this read is structurally zero. It is retained only because a HUMAN or another
# skill may still file one by hand; the load-bearing drift surface is 2.6b below.
Bash: pending-questions-read.sh --all-agents   # this agent's and every partner's questions
  → capture entries where id starts with 'sq-012' OR tags include 'self_evolution'
    AND created within last 60 days (longer window than fresh-eyes-review since
    program cadence is 4x longer)

# 2.6b Drift signals on the findings board (g-115-1258 — sibling of g-115-1214)
# Pending questions (2.6) are not the only drift surface. A program- or
# self-drift finding posted to world/board/findings — by either agent's
# strategic-scan, fresh-eyes-followup, or cross-agent review — is ALSO a drift
# signal 2.6 never reads. Same omission rb-1279 caught for fresh-eyes-review
# (self_evolution_signals_count=0 while a self-drift finding sat unread);
# fresh-eyes-review closed it in Phase 2.3b — this is the program-scope sibling.
# --unread-only (g-115-2490, parity with g-115-2486's fresh-eyes-review fix):
# count only UNACTIONED drift signals. A signal ACTIONED via `board.py mark-read`
# (consumed into concrete work, or retired with a resolution note) drops out so
# it stops re-counting as net-divergent residue every review within the 60d
# window. Orthogonal to the deliberate no-agent-scoping below (SCOPE note):
# --unread-only filters by the REVIEWING agent's read-state, NOT by who the
# signal is about — program-wide drift is still read program-wide, it just stops
# counting once the reviewing agent has actioned (marked-read) it.
# CHANNEL + TAGS CORRECTED 2026-07-30 (g-001-268). The prior form read
# `--channel findings` filtering tags {program_drift, program-drift,
# self_evolution, self-drift} and returned ZERO across 108 unread findings while
# a portfolio divergence was plainly measurable. Cause was a triple mismatch, not
# an absence of drift:
#   (a) the live writer is self-drift-gate.py, which posts `--channel coordination
#       --tags self-drift-gate` (verified in that script, not inferred) — so the
#       reader had both the wrong CHANNEL and the wrong TAG;
#   (b) the findings board's actual drift vocabulary in use is `program-alignment`
#       (30 posts) — none of the four filtered tags appear at all;
#   (c) Phase 2.6's pending-questions path (above) was retired by guard-380 on
#       2026-04-22, so it can only ever return 0.
# Read BOTH channels and match the tags that are actually written. Adding a tag
# to this filter without confirming a WRITER emits it recreates the same zero.
Bash: board-read.sh --channel coordination --since 60d --unread-only --json
Bash: board-read.sh --channel findings --since 60d --unread-only --json
  → filter to findings WHERE tags intersect
    {'self-drift-gate',      # self-drift-gate.py, coordination channel — the live writer
     'program-alignment',    # the tag fresh-eyes-program itself posts under
     'program_drift', 'program-drift', 'self_evolution', 'self-drift'}
    The first two are the ones with confirmed writers; the last four are kept for
    forward-compatibility and currently match nothing.
  → call these board_signals
  → SCOPE (diverges deliberately from guard-493 AND fresh-eyes-review 2.3b):
    do NOT add --author $MIND_AGENT and do NOT restrict to "directed at this
    agent". guard-493 mandates per-agent scoping ONLY for board-reads feeding a
    PER-AGENT gate (commit-block, blocker filter) where a partner finding would
    false-block THIS agent. Phase 5.5 here is a PROGRAM-level gate
    (self-assess-and-decide --review-type fresh-eyes-program weighs
    partner_alignment_score) — cross-agent drift findings are SIGNAL, not noise.
    Capture findings naming EITHER agent OR the shared purpose. A future
    "add --author" edit would blind the program review to partner drift.
  → window matches 2.6 (60d; program cadence is 4x the per-agent cadence)
  → surface board_signals to Phase 3 "Observations from recent team work"
    (program-side) and "Alignment observations" (self-drift side)

# 2.7 Goal-count context — how much work backs this review
Bash: core/scripts/fresh-eyes-cadence-check.sh --config-block fresh_eyes_program --verbose
  → capture current goals-completed count, last-fire count, diff
```

## Phase 3: Synthesis

Build the briefing text (plain Markdown, no external links) with sections:

```markdown
# Fresh-eyes PROGRAM review — {today ISO date}

{One paragraph: N goals completed since last program review (or "first
program review"). How The Program has or hasn't changed. What both agents
have been working on across this window. Two or three sentences.}

## Is The Program still the right shared purpose?

Current Program (world/program.md, {program_length_lines} lines, stable since
`git log -1 --format=%ad world/program.md`):

> {world/program.md body, full text — inline, no link}

Observations from recent team work:
- {Evidence-backed bullet — e.g., "85% of active goals sit in category X;
  The Program emphasizes X and Y equally but Y has received 12% of effort."}
- {Evidence-backed bullet — e.g., "Alpha completed 47 code goals; Bravo
  completed 58 PM goals; team ratio matches The Program's Team Model."}
- {Evidence-backed bullet — e.g., "Strategic-scan flagged 'is this serving
  The Program?' 8 times this window — pattern: {theme}."}

Candidate Program refinements (if any):
{Inline diff preview of what might change in world/program.md. None if
the evidence is neutral — say so.}

## Do both agents' Selfs still serve The Program?

**<current agent>'s Self** (last updated {N} days ago):
> {agents/<agent>/self.md body, summarized to 3 sentences}

**<partner>'s Self** (last updated {M} days ago):
> {<partner>/self.md body, summarized to 3 sentences}

Alignment observations:
- {Evidence-backed bullet — e.g., "<agent>'s Self says 'primary driver: X';
  X received 60% of <agent>'s goal budget this window. Aligned."}
- {Evidence-backed bullet — e.g., "<partner>'s Self lists 'audit production
  quality' as first principle; 0 production audits fired this window."}
- {Evidence-backed bullet — e.g., "Neither Self references the team model
  explicitly; The Program defines it. Consider whether Self should cite
  its role in the Team Model."}

Candidate Self refinements (if any):
- {Per-agent proposal with rationale. None if the evidence is neutral —
  say so. Self changes route through sq-012 / guard-380, not this ritual —
  this briefing only flags candidates for the user to consider.}

## Assessment

1. Is The Program still the right shared purpose for this world, or does
   it need to refine (or narrow, or broaden)?
2. Do both agents' Selfs still serve The Program, or is one drifting
   away from shared purpose?

{Agent's own assessment based on Phase 5.5 decision: act_now / act_later /
no_change, with rationale. No user response requested.}
```

All observations must follow `.claude/rules/communication-clarity.md` rule 6:
state what the evidence shows, do not hedge. If evidence is ambiguous, say
"the evidence shows X but does not show Y."

## Phase 4: Stage Briefing to temp/

Write the briefing body to
`agents/<agent>/temp/fresh-eyes-program-{YYYY-MM-DDTHH-MM-SS}.md` as a staging
artifact — its durable findings are encoded to the knowledge tree by Phase 5.6,
after which Phase 8 Step 1.5 archives the file to `temp/drained/` (it never enters
the `/drain-temp` queue as already-encoded slush — g-115-1838; see
`core/config/conventions/temp-store.md`). Timestamp includes HH-MM-SS so multiple
same-day invocations (cadence fire + user-forced review) do not collide.

```
Bash: mkdir -p agents/<agent>/temp
Write the briefing body (from Phase 3) to agents/<agent>/temp/fresh-eyes-program-{today-isotime}.md
  (where {today-isotime} = `date +%Y-%m-%dT%H-%M-%S` — colons replaced with
   hyphens for Windows filesystem compatibility)
```

## Phase 5.5: Self-Assess Decision

Classify the review outcome via the deterministic helper and act on it.
No escalation to the user — the agent decides and proceeds autonomously.

For fresh-eyes-program, an `act_now` decision applies the `world/program.md`
edit inline and it finalizes IMMEDIATELY (status=final), then posts a
`program-change` entry to the `decisions` board for POST-HOC partner review —
the guard-380 "notify after, revert if wrong" model. Partners read the
decisions-board post during `/prime` Phase 2 and revert via git if they
disagree. NOTE: the cross-agent *pre-ack* flow documented in
world/conventions/self-program-evolution.md Phase 6 (propose → partners
ack/reject → finalize) is **DESIGNED BUT NOT IMPLEMENTED** (g-115-1619 verified
2026-06-23: `program-change-propose.py` + `program-ack-sweep.py` were never
built). Do NOT assume an `act_now` Program edit sits in `awaiting_acks` — it is
live the moment `evolution-complete.sh` finalizes it. The LLM applies the Edit;
`evolution-complete.py` finalizes ONLY — it does NOT auto-post. The LLM then
posts the `program-change` entry to the decisions board itself (verified live
2026-07-10, g-115-1904: FINALIZED output carried no board post).

Extract signals from the Phase 3 briefing synthesis (scored 0..1 unless
noted) and pass to the helper. Note `partner_alignment_score` is REQUIRED
for fresh-eyes-program — derived from comparing per-agent Self emphases
and recent goal portfolios:

```
# Build signals JSON from Phase 3 briefing content
SIGNALS_JSON='{
  "portfolio_drift_score":          {0..1 — degree cross-agent portfolio has drifted from Program emphasis since last review},
  "completion_health":              {0..1 — average completion ratio across active aspirations (both agents)},
  "self_evolution_signals_count":   {int — Program-related drift indicators across both agents = sq-012/self_evolution pending-questions hits citing purpose (2.6) + len(board_signals) from the findings board (2.6b). A program/self-drift finding on the board counts even when pending-questions is empty (rb-1279 — the count silently 0 on 2026-05-24)},
  "confirming_signal_fraction":     {0..1 — fraction of the counted self_evolution signals that are CONFIRMING (non-divergent FOR THE PROGRAM), so the act_later gate fires on NET Program-divergent signal not gross volume. This PULLS the (1 - confirming_signal_fraction) discount that self-assess-and-decide.sh already applies (lines 50/159) but that fresh-eyes-program was leaving at the 0.0 default (= every signal treated as divergent). Compute = confirming / self_evolution_signals_count, where a board_signal (2.6b) is CONFIRMING when it is a PER-AGENT-SELF signal (out-of-scope for a Program review — per-agent Self routes via sq-012/guard-380, NOT The Program), OR stale, OR it AFFIRMS a current Program facet (an agent Self that still maps cleanly to a Program facet is stability evidence, not change-pressure); DIVERGENT only when a signal is a genuine PROGRAM-drift/purpose indicator that is FRESH AND suggests The Program ITSELF needs change. pq_signals citing purpose-drift are genuine change-indicators (never confirming). Emit 0.0 only when self_evolution_signals_count == 0. WHY (g-115-2892, zeta 2026-07-22): fresh-eyes-program returned act_later solely on self_evolution_signals_count=5 when ALL 5 board signals were WEAK per-agent-SELF signals explicitly 'recorded for cross-signal review, NOT acted on' — ZERO Program-drift, partner_alignment 0.85, program.md fresh 2026-07-16 — a false-positive treadmill re-filing a follow-up Idea every review. This is the Program-review twin of the g-115-1742 fresh-eyes-review confirming_signal_fraction fix (an affirming/out-of-scope external signal is stability, not drift)},
  "confirming_signal_count":        {int — OPTIONAL and PREFERRED over the fraction (g-115-9566). The confirming NUMERATOR itself, before you divide it by self_evolution_signals_count. It makes the `>= 2` bar an exact integer comparison instead of a float product whose verdict could turn on typed decimal precision; absent it the helper recovers the numerator from the fraction by half-up rounding. You computed the fraction from two counts, so emit the count too},
  "self_last_updated_days":         {int — days since world/program.md last_updated},
  "partner_alignment_score":        {0..1 — cross-agent agreement on Program emphasis; LOW = misalignment},
  "explicit_user_directive":        {true|false — outstanding /respond about The Program or shared purpose},
  "signal_actionable_score":        {0..1 — how clearly the signals map to a specific Program edit}
}'
Bash: echo "$SIGNALS_JSON" | bash core/scripts/self-assess-and-decide.sh --review-type fresh-eyes-program
  → capture decision, rationale, recommended_action from JSON output
```

Branch on decision:

- **`act_now`** — apply the Program edit inline via Edit on
  `world/program.md`. The Phase 2 hooks
  (`evolution-prepare.sh` → `evolution-record.sh`) capture as a
  program-evolution stub; invoke `bash
  core/scripts/evolution-complete.sh --revision-id <stub-rev> --reasoning
  "<≥80-char rationale citing fresh-eyes-program briefing signals + Phase
  3 evidence>" --signal-source fresh-eyes-program` to finalize. For
  material classification, `evolution-complete.py` finalizes the edit
  immediately and posts a `program-change` entry to the `decisions` board
  for post-hoc partner review (guard-380 model). The D2 cross-agent pre-ack
  flow (`program-change-propose.py` → `awaiting_acks` → `program-ack-sweep.py`)
  is **NOT IMPLEMENTED** (g-115-1619) — the edit is live on finalize, not
  pending ack.
- **`act_later`** — file an Idea goal:
  `bash core/scripts/aspirations-add-goal.sh asp-115` with stdin
  `{"title":"Idea: Program refinement - <one-line>",
  "priority":"MEDIUM","origin_signal":"idea:fresh-eyes-program-followup",
  "description":"<copy briefing observations + recommended_action>"}`.
- **`no_change`** — silent no-op. Phase 8 cadence stamp still fires.

**Then act on `program`, the second half of the answer, whatever the branch above was.** The branches edit a
text or file one idea; `program.verdict` says whether something the Program depends on is in trouble, which the
helper reads itself from the risk list. Do what `program.do` says now, before Phase 5.6: `refocus` (the answer to
each line in trouble comes before other work), `look` (the list cannot vouch for the plan: repair it), `hold`
(nothing). How: `core/config/conventions/risk-lines.md` "What a review does".

An edit of the Program in this pass changes what the list was checked against: re-read the lines of the part you
edited and run `bash core/scripts/risk-lines.sh derived` again.

ALWAYS log the decision to `agents/<agent>/journal` (one-line tagged
`fresh-eyes-program-decision`) and post to the `reasoning` board summarizing
decision + `program.verdict` + rationale. The audit trail is the guardrail's evidence path.

## Phase 5.6: Encode Non-Routed Observations

Phase 5.5 routes at most ONE finding to a durable home (a Program edit via
`act_now`, or an Idea goal via `act_later`). Every OTHER observation in the
Phase 3 briefing — program-vs-portfolio alignment ratios, team-model coverage
evidence, cross-agent drift patterns, Self-vs-Program divergence signals —
otherwise lands ONLY in the transient `temp/` staging file, which is invisible
to `/prime` and `retrieve.sh` and is drained away over time. This step encodes
the observations that have no other durable home, so the briefing's knowledge
survives after the staging file is drained. Modeled on `/felt-sense-checkin` Phase 1.

**No-double-encode**: skip the single observation Phase 5.5 already routed
(the `act_now` Program-edit target, or the `act_later` goal's
`recommended_action`). The journal/board decision entries carry the decision
label, not the observations — they are not duplicates. Per-agent Self
refinements stay out of scope here (they route through sq-012 / guard-380,
per Phase 3) — do NOT encode Self-change proposals.

For each REMAINING briefing observation, classify per
`core/config/conventions/learning-routing.md` and route to ONE store. When in
doubt, drop — the asymmetry favors dropping:

- **tree** — a compressed durable fact (program-alignment ratio, team-model
  coverage metric, cross-agent work dynamic). **The standing target is
  `program-alignment-health`** under the `system` L1 — this ritual's series
  node, sibling in shape to `/fresh-eyes-tree`'s `l1-taxonomy-health`
  (g-115-3527). Default to `/tree edit`: add this pass as a new `### ` section at
  the TOP of the newest assessment-history part (the parent's `## Assessment
  history` navigation note names that part and says when to open the next one;
  the parent itself no longer takes pass sections), refresh the parent's
  `## Verified Values` only where a value changed, and set
  `last_update_trigger.source` to ONE line naming this pass (fresh-eyes-program,
  the date, the verdict): a multi-paragraph source is what grows front matter
  past the Read cap. **Novelty gate
  (mandatory — preserves a time series instead of flooding):** a genuinely
  novel finding that does NOT belong in the series (a distinct durable fact
  with its own retrieval identity) may take `/tree add {parent} {key}
  {summary}`, but check first with `tree-read.sh --node {candidate-key}` or a
  `retrieve.sh` lookup. A refreshed measurement is an edit, never an add.
- **reasoning_bank** — a recurring drift / alignment diagnostic.
  `reasoning-bank-add.sh` with summary + ABC chain + `applies_to`
  (`framework` for multi-agent / program-alignment patterns, else `any`).
- **guardrails** — a prescriptive rule with a trigger condition.
  `guardrails-add.sh` with rule + trigger_condition.
- **drop** — already captured, too thin, or a one-cycle anomaly.

The encoding writes are self-evidencing; no separate log line is required. Do
NOT add a terminal action here — Phase 8's board-post remains the skill's
final tool call.

## Phase 8: Record the Tick

Update the WM slot so the cadence gate stops firing until 100 more goals
have completed.

**Critical invariant**: the stamp write is LOAD-BEARING. The cadence gate
reads `last_fresh_eyes_program_review` to decide whether to fire again. If
this step silently fails, the gate re-fires every iteration. Same
failure-mode lesson as fresh-eyes-review (see its Phase 8 rationale — the
g-240-60 incident applies here too).

### Step 1: Record the stamp (LOAD-BEARING — never skip)

```
Bash: bash core/scripts/fresh-eyes-record-tick.sh last_fresh_eyes_program_review
```

The positional slot-name arg (required, no default) routes the tick to this
ritual's slot. The wrapper reads the current completed-goals
count via `fresh-eyes-cadence-check.sh --print-current` (slot-agnostic),
writes the slot atomically, and verifies the slot is non-null after the
write (fails exit 1 on silent write failure). One script call, one failure
mode — no chaining.

### Step 1.5: Archive the briefing out of the drain queue (g-115-1838)

The briefing's durable value is fully extracted by now (Phase 5.5 routed one
finding; Phase 5.6 encoded the rest), so the staging `.md` is a pure archival
record. Move it into `temp/drained/` so it never inflates the precheck
temp-pressure metric as already-encoded slush (`/drain-temp` would only DISCARD
it). Placing this AFTER Phase 5.6 keeps the interruption case no worse than
before: if the skill dies before this step, the briefing stays in `temp/` for
the next drain, exactly as today.

```
Bash: mkdir -p agents/<agent>/temp/drained && mv agents/<agent>/temp/fresh-eyes-program-{the-Phase-4-isotime}.md agents/<agent>/temp/drained/ 2>/dev/null || true
```

Use the exact filename written in Phase 4. This is a bookkeeping move, NOT the
terminal action — Step 2's board-post remains the skill's final tool call.

### Step 2: Post to board (best-effort, must not block)

```
Bash: echo "Fresh-eyes PROGRAM review completed; briefing archived. Decision: {decision from Phase 5.5}." | bash core/scripts/board-post.sh --channel general --type status --tags fresh-eyes-program || true
```

The `|| true` ensures board-post failure (board file locked, quota
issue, etc.) does NOT propagate back through the skill and does NOT
affect the already-completed stamp write. Keep `--tags fresh-eyes-program`
exactly: this post is also the proof the review ran. After 6h the cadence gate
treats a stamp with no such post and no staged briefing as not a firing, so the
review runs again (g-115-6065).

The board-post is the terminal action — per Return Protocol requirements,
the skill does NOT end with text output.

## Chaining

- **Called by**: User (`/fresh-eyes-program`), `/aspirations-precheck`
  Phase 0.5e.5 (`/fresh-eyes-program --cadence`)
- **Calls**: `fresh-eyes-cadence-check.sh --config-block fresh_eyes_program`,
  `load-aspirations-compact.sh`,
  `wm-read.sh`, `wm-set.sh`, `team-state-read.sh`, `board-read.sh`, `world-cat.sh`,
  `self-assess-and-decide.sh`, `fresh-eyes-record-tick.sh
  last_fresh_eyes_program_review`, `board-post.sh`, `journal-add.sh`,
  `/tree add`, `/tree edit`, `tree-read.sh`, `reasoning-bank-add.sh`,
  `guardrails-add.sh` (Phase 5.6 encoding)
- **Reads**: `world/program.md`, `agents/<agent>/self.md`, `<partner>/self.md`
  (for each partner agent in team-state), `pending-questions-read.sh`,
  `world/board/findings` (drift signals, Phase 2.6b),
  world aspirations compact, `agents/<agent>/session/working-memory.yaml`
- **Modifies**: `agents/<agent>/temp/fresh-eyes-program-*.md` (new staging file),
  `agents/<agent>/session/working-memory.yaml` (update last_fresh_eyes_program_review slot),
  `agents/<agent>/journal.jsonl` (append), board `general` channel (best-effort),
  `world/knowledge/tree/` (Phase 5.6 new/edited nodes),
  `world/reasoning-bank.jsonl` (Phase 5.6 appends),
  `world/guardrails.jsonl` (Phase 5.6 appends)
- **Does NOT modify**: `world/program.md` (unless Phase 5.5 returns act_now),
  `agents/<agent>/self.md`, `<partner>/self.md`, aspiration priorities,
  pending-questions. No email is sent.

## Relationship to Existing Mechanisms

| Mechanism | Scope | Trigger | User-facing? |
|-----------|-------|---------|--------------|
| `sq-012` | Per-agent single-outcome self-purpose check | Post-goal | Only for material changes |
| `aspirations-strategic-scan` S3b | Portfolio category coverage | Autonomous cadence (5 goals / 4h) | No |
| `aspirations-evolve` | Portfolio gap + dev-stage tuning | Autonomous cadence (15 goals / 12h) | No |
| `/priority-review` | Portfolio ranking | User pull | Yes, but pull-only |
| `/fresh-eyes-review` | **Per-agent Self + portfolio** | **25 goals cadence** | **No — local audit** |
| `/fresh-eyes-program` | **World shared purpose + team alignment** | **100 goals cadence** | **No — local audit** |

Fresh-eyes-program is the periodic self-audit at the world-purpose scope.
It does NOT replace any of the above. sq-012 catches per-goal purpose
drift, fresh-eyes-review catches per-agent Self drift every 25 goals,
strategic-scan watches category concentration autonomously, evolution runs
gap analysis, priority-review is the user's anytime portfolio pull.
Fresh-eyes-program is the less-frequent "step back and examine the shared
purpose" that the per-agent rituals never surface because their scope is
Self, not Program. The user reviews all changes via git log and tracked
signals.

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call,
not text. The terminal action is the Phase 8 Step 2 board-post Bash call.
Never end this skill with a text summary of the briefing — the briefing
is in the archive, the agent's job is to record the tick and return control.
