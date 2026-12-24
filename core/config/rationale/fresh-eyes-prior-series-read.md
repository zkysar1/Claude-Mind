# Rationale: fresh-eyes Phase 2.0 prior-series read (program and tree)

Referenced from `.claude/skills/fresh-eyes-program/SKILL.md` and
`.claude/skills/fresh-eyes-tree/SKILL.md`, Phase 2.0 (and the tree's 2.0b).

Since LLM-reduction inventory item 325 (2026-12-20) both steps are one call,
`bash core/scripts/fresh-eyes-series-read.sh --ritual program|tree`. The script
does the file listing, the date sort, the rules reads, the retraction grep and
the lost-window subtraction that the steps used to spell out as commands. The
incident histories that explained each of those commands are kept here, moved
verbatim from the two SKILL.md files at origin/main 7f992e82, so the reasons a
command was shaped the way it was survive the change. Read them before
changing what the script reads or how it picks passes:

- why the read is a FILE read and never `tree-read.sh --node` (guard-3312, guard-2046);
- why passes are picked by the DATE in each `### ` heading, never by file position;
- why every rules child is listed and read, and no rule count is trusted;
- why the tree's assessment child is oldest-first and the program's parts newest-first;
- why 2.0b is a join of the stamp and the newest entry, and why "counter NNNN"
  headings are unusable for it (Rule 13);
- why a duplicate-cadence pass can still happen when the gate is team-aware;
- why 2.0 runs FIRST, before any instrument;
- why a recorded retraction is not settled because it says so.

The quoted text below still names the hand commands it was written beside. Read
those as the script's reads: the script reads the same files.

## /fresh-eyes-program Phase 2.0, as it stood before item 325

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
```

## /fresh-eyes-tree Phase 2.0 and 2.0b, as they stood before item 325

```
# 2.0 PRIOR SERIES — read this FIRST, before any instrument (g-335-315, 2026-07-27)
# The l1-taxonomy-health node is the accumulated memory of every prior review:
# the verdict streak, the Decision Rules, and — critically — the RETRACTIONS
# that prior reviewers recorded so their successors would not re-derive a
# finding already investigated and closed.
#
# ⚠ THIS STEP WAS UNREACHABLE AS WRITTEN — TWO INDEPENDENT DEFECTS, EITHER
# SUFFICIENT ALONE (measured 2026-08-11, alpha, Linux 6.8.0-136-generic).
# (1) `tree-read.sh --node` RETURNS METADATA ONLY — key/file/summary/depth/
# confidence — at every depth. It NEVER returns the body, so "capture ALL
# Decision Rules" and "every paragraph containing RETRACTED" were satisfiable
# in full while delivering none of it. The step did not fail; it returned a
# rich-looking summary, which is why it survived. (guard-3312 — which named
# this class for the sibling /fresh-eyes-review and explicitly exonerated the
# other rituals as leaf nodes. That exoneration is FALSE, and this block is
# the correction.)
# (2) EVEN WITH A BODY, THE PARENT IS THE WRONG FILE FOR HALF THE CAPTURE.
# The per-review assessment entries moved OUT to a depth-4 child on 2026-08-01
# (the parent's own summary says so verbatim: "Per-review assessment entries
# live in the -assessments child"). The parent kept the Decision Rules. So the
# two halves of this capture now live in two different files, and this step
# named only one of them for ten months' worth of passes.
# (a) THE ASSESSMENT ENTRIES — the depth-4 child, read DIRECTLY.
#     ⚠ ORDERING IS OLDEST-FIRST: entries are APPENDED, so the newest is at the
#     BOTTOM. This is the OPPOSITE of /fresh-eyes-review's directive-lane-series-
#     <agent>.md, which is newest-FIRST. Do not carry a read direction across the
#     two rituals — `head` here returns 2026-07-31 entries and they look current.
#     ONE self-contained call: shell state does NOT persist between Bash calls,
#     so a $VAR assigned in a previous Bash: line is empty here. Re-source, and
#     compute the start line inside the same invocation.
Bash: source core/scripts/_paths.sh && \
  F="$WORLD_PATH/knowledge/tree/system/tree-taxonomy-review-mechanism/l1-taxonomy-health/l1-taxonomy-health-assessments.md" && \
  L=$(grep -n '^### ' "$F" | tail -3 | head -1 | cut -d: -f1) && \
  sed -n "${L},\$p" "$F"

# (b) THE DECISION RULES + RETRACTIONS — the parent node file, read DIRECTLY.
#     105 lines / ~45KB and it reads WHOLE (its own summary tracks this at 77.5%
#     of the Read cap). If a future split pushes it over, grep the headings first
#     rather than truncating blind. The `world/` prefix IS resolved for Read
#     (path-resolution.md) — unlike a bare `world/` arg to Bash, which is not.
Read world/knowledge/tree/system/tree-taxonomy-review-mechanism/l1-taxonomy-health.md

# (c) OPTIONAL — the tree-read call this step used to make is still useful as a
#     one-line index (it names the child files and the current verdict streak in
#     its summary), but it is NOT the prior-series read and must not stand in for
#     (a) or (b).
Bash: bash core/scripts/tree-read.sh --node l1-taxonomy-health

  → capture from (a): the last 2-3 assessment entries IN FULL
  → capture from (b): ALL Decision Rules, and every
    paragraph containing "RETRACTED" / "recorded so the next reviewer" /
    "does not re-run" / "FALSIFIED"
  → **THE COUNTER COMES FROM (a)'s LAST HEADING, NEVER FROM THE CADENCE GOAL
    COUNT.** The headings are `### YYYY-MM-DD -- world-count NNNN`; that
    world-count is what the next entry's diff is measured against.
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

# 2.0b LOST-WINDOW JOIN (Decision Rule 18, g-115-4196 lineage; added 2026-08-07).
# MANDATORY, and it is a JOIN — neither store answers it alone. The cadence
# STAMP gates the next fire; the assessment ENTRY carries the value. They are
# written in separate steps (the Phase 6 finish call vs Phase 5.5), so a pass can advance
# the clock without producing the artifact, and BOTH readings stay
# self-consistent: read -assessments alone and you compute your diff from the
# last ENTRY; read the stamp alone and you compute from the last FIRE. The gap
# exists only in the comparison.
#
# Measured 2026-08-07 (echo, world-count 8488): the stamp read
# {2026-08-06T07:39:02, world_goals_count_at_last_fire: 8285, fired_by: foxtrot}
# while the newest entry anywhere in the series was 2026-08-04 / 8082 — a
# 203-world-goal window with NO series record. Confirmed real, not an instrument
# failure, by a tree-wide search for a misfiled entry (none) plus a positive
# control that returned the known 08-04 entry.
#
# The command is named here rather than left as a requirement: Phase 2.0's own
# tree-read cannot answer this, and a step the mandated tool cannot satisfy is
# silently disobeyed by every compliant reader (guard-2466).
Bash: bash core/scripts/team-state-read.sh --field shared_cadences.last_fresh_eyes_tree_review --json
  → stamp_count = world_goals_count_at_last_fire ; stamp_by = fired_by
  → entry_count = the world-count in the NEWEST `### ` heading of
    l1-taxonomy-health-assessments (headings carry it since 2026-08-01;
    pre-08-01 headings say "counter NNNN" and are agent-relative — Rule 13 —
    so treat those as unusable for this join rather than comparing them)
  → IF (stamp_count - entry_count) >= cadence (200): a prior pass FIRED and left
    no entry. Say so in THIS pass's entry, naming stamp_by, both numbers, and the
    window size. Do NOT infer WHY, and do NOT read a partner's empty temp/ as
    evidence — it is a per-agent read-through cache that is not materialized on
    your box (guard-980, check-team-state-before-silent.md). Report the artifact
    gap; never a partner's conduct.
  → ELSE: the series is continuous; note the diff and continue.

# WHY 2.0 EXISTS AND WHY IT IS FIRST. This node used to be read only at Phase
# 5.5, where the encoding novelty-gate forces it — i.e. AFTER the briefing was
# already synthesized. That ordering guarantees each reviewer re-derives from
# scratch and lets a recorded retraction catch the re-run only at encode time,
# once a false section is already written. Measured: the 2026-07-26 pass
# investigated the "tree_growth_log is a dead writer" signal, established that
# the log's contract is L1-ops-only (so zero entries since inception is
# CORRECT), and wrote "recorded so the next reviewer does not re-run it." The
# 2026-07-27 pass re-ran it anyway and wrote a full "the input is dead"
# section, catching it only at the Phase 5.5 novelty gate. The note was neither
# missing nor unclear — it was merely read too late. Same class as this node's
# own Decision Rule 8 (a lesson sitting in two stores that did not reach the
# moment of use). Retrieval must precede synthesis, not follow it —
# .claude/rules/retrieve-before-deciding.md.
#
# ⚠ THE 07-26 RETRACTION WAS ITSELF WRONG, AND IS RETRACTED (g-115-3210,
# 2026-07-29). Its two load-bearing claims are both false on inspection: the
# log held EIGHT entries, not zero, and every one is `op: DECOMPOSE` — which
# is not an L1 op, so "the contract is L1-ops-only" cannot explain the rows
# that are actually in the file. What was true is narrower: the only SCRIPT
# writers were l1-domain-add.py / l1-domain-rename.py (L1_ADD / L1_RENAME),
# while DECOMPOSE was an honor-system instruction repeated at 9 sites in
# tree/SKILL.md and enforced at none. So the 07-27 reviewer's "the input is
# dead" was the CLOSER read, and the novelty gate suppressed it in favour of
# a wrong retraction.
#
# Keep the ordering lesson above — it is sound and independent. But note what
# it cost here: a retraction is read as settled, so it is exactly the kind of
# note that stops the next reader from checking. This one survived two passes
# unexamined because it arrived pre-labelled as the answer. When a recorded
# retraction is the reason you are NOT investigating, spend the one command
# that would falsify it (here: print the log and look at its `op` values).
#
# STATUS NOW: the batch/reparent/remove-child write paths append via
# core/scripts/_growth_log.py (SSOT, called from BOTH tree.py and the daemon's
# tree_write.py). Rows written from 2026-07-29 onward carry a `reason` naming
# the writer. The 2026-04-04 → 2026-07-29 window is deliberately NOT
# backfilled: it is a real gap and later reviews should see it as one.
```

## Moved from Phase 2.0 (g-393-45): why the series is read first

The explanations that sat inline in Phase 2.0 of the skill, word for word.

```text
# directive-lane-compliance is the accumulated memory of every prior review: each
# agent's PM-First rule-1a series, the measurement recipe, and the Decision Rules
# that prior reviewers recorded so their successors would not re-derive them.
# Rule 1a REQUIRES a series with >=3 points — a single reading cannot distinguish
# "under the floor and correcting" from "under the floor and stuck", and those
# call for opposite responses.
```

```text
# output IS NOT reading the series: this step is satisfiable exactly as written
# while leaving you with no prior series at all (`guard-3312`, which has caught
# FOUR consecutive passes — including two that followed the instruction). A
# guardrail cannot outvote the instrument it guards (guard-1984), so the paths
# are named HERE.
```

```text
    (Said "TOP HEADING" until 2026-08-12 — correct only for a newest-first shard;
    see the divergence measurement in (a) above.) The
    cadence diff (`current - last`, typically ~25-30) is NOT the series index and
    the two are never close. Both N=57 and N=65 drafted entire briefings numbered
    with the diff (32 and 27, against true 57 and 65).
```

```text
own** (Decision Rule 11). This is the half that bites hardest: at N=65 the
    prior fire had scored drift 0.45 → `act_later`, and this pass — four hours
    later on the same box, after EVERY measured window had fallen — first scored
    drift 0.35 → `no_change`. A wrong INDEX is embarrassing; a wrong VERDICT is
    the actual cost, and only the prior point's numbers expose it.
```

```text
# WHY 2.0 EXISTS AND WHY IT IS FIRST: a series node read only at encode time
# catches a re-derivation AFTER its full cost is already paid. Retrieval must
# precede synthesis (.claude/rules/retrieve-before-deciding.md). Rationale:
# core/config/rationale/fresh-eyes-series-index-probe.md
```
