---
name: fresh-eyes-review
description: "Periodic local self-audit (cadence: every 25 goals). Assembles a portfolio-direction briefing (Self snapshot, aspiration portfolio, evolution signals, partner activity), writes it to agents/{agent}/temp/ (a staging file drained to the knowledge tree), and posts a one-line summary to the coordination board. No email push, no user-approval gate — the user reviews changes via git log and tracked signals at their own pace. Use whenever the user wants to force a portfolio review on demand (/fresh-eyes-review), or the precheck cadence triggers automatically (--cadence). Distinct from sq-012 (post-goal, narrow) and /priority-review (user-pull, ranking-only)."
user-invocable: true
triggers:
  - "/fresh-eyes-review"
  - "fresh eyes review"
  - "step back review"
tools_used: [Bash, Read, Write, Edit, Skill]
companion_scripts: [core/scripts/fresh-eyes-cadence-check.sh, core/scripts/team-belief-write.sh, core/scripts/fresh-eyes-series-n.sh]
conventions: [aspirations, session-state, working-memory]
minimum_mode: assistant
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
revision_id: "skill-bootstrap-fresh-eyes-review-b305df"
previous_revision_id: null
---

# /fresh-eyes-review — Periodic Portfolio-Direction Self-Audit

Every 25 completed goals (or on user demand), step back and produce a
portfolio-direction briefing. The ritual runs autonomously, writes the
briefing to `agents/<agent>/temp/` (a staging file drained to the knowledge
tree), and posts a one-line summary to the coordination board. No email push,
no user-approval gate.

The user reviews changes via git log and tracked signals at their own pace.
This follows the same pattern as Self evolution (guard-380, 2026-04-22):
the agent acts, the user reviews retroactively and reverts if they disagree.

## Sub-commands

```
/fresh-eyes-review                 — User-forced review, bypasses cadence gate
/fresh-eyes-review --cadence       — Check cadence; run only if gate passes
                                     (agent-invoked path from precheck)
```

## Step 0: Load Conventions

`Bash: load-conventions.sh` with each name from the `conventions:` front
matter. Read only the paths returned. If output is empty, all conventions
already loaded — proceed.

## Phase 1: Cadence Gate

```
IF invoked with --cadence:
    Bash: core/scripts/fresh-eyes-cadence-check.sh
    IF exit 1: Output "Fresh-eyes: cadence not crossed — noop." → DONE (return)
    IF exit 0: proceed
ELSE (user-invoked, no --cadence flag):
    Proceed directly — user override.
```

The cadence script enforces the 25-goal threshold. User invocation
bypasses it. Never read it after the briefing is staged: that re-stamps
the slot (WHY: core/config/rationale/fresh-eyes-cadence-gate-single-read.md).

## Phase 2: Briefing Assembly (read-only)

Read the inputs. Cache each result so Phase 3 can synthesize without
re-reading.

```
# 2.0 PRIOR SERIES — read this FIRST, before any instrument (g-335-420, 2026-07-29)
# directive-lane-compliance is the accumulated memory of every prior review: each
# agent's PM-First rule-1a series, the measurement recipe, and the Decision Rules
# that prior reviewers recorded so their successors would not re-derive them.
# Rule 1a REQUIRES a series with >=3 points — a single reading cannot distinguish
# "under the floor and correcting" from "under the floor and stuck", and those
# call for opposite responses.
# ⚠ `tree-read.sh --node` RETURNS METADATA ONLY — summary, child_count,
# retrieval_count, poignancy. NO BODY, at any depth. Running it and reading its
# output IS NOT reading the series: this step is satisfiable exactly as written
# while leaving you with no prior series at all (`guard-3312`, which has caught
# FOUR consecutive passes — including two that followed the instruction). A
# guardrail cannot outvote the instrument it guards (guard-1984), so the paths
# are named HERE.
#
# Read the FILES, in this order. `world/` is external and bare Bash path args are
# NOT hook-rewritten (path-resolution.md), so $WORLD_PATH must be resolved INSIDE
# EACH INVOCATION — shell state does NOT persist between Bash calls, and a
# `source _paths.sh` on its own line leaves $WORLD_PATH EMPTY in the next one,
# delivering nothing. It can also read rc=0 when piped (guard-1150) — judge by
# the OUTPUT, never the exit status.
  # (a) YOUR OWN SERIES ROW — two levels down, and the ONLY place the readings live.
  #     ⚠ NO FLEET-WIDE "TOP" OR "TAIL": the shards diverged and get restructured
  #     without announcement, so DERIVE N AS THE MAX over the three shapes the probe
  #     below reads. Exclude forward-reference headings ("Handoff to N=k") CASE-
  #     INSENSITIVELY (`-vi`) — they name an entry that does not exist yet
  #     (guard-2653, guard-1922, guard-3487). Dated per-shard readings:
  #     `world/readings/fresh-eyes-shard-readings.md` — APPEND THERE, never here (this
  #     file is over its injection ceiling; g-115-6690).
  #     The probe is a script (`core/scripts/fresh-eyes-series-n.sh`); never inline it
  #     here (g-115-10980). Write your row's index BOLD (`| **N=k`) and re-run it after
  #     the write: it must return your N (guard-4614). Re-run it as the last step before
  #     you write your row or heading (Phase 5.6) and use THAT max+1 (g-115-8055). A failed
  #     authoritative read means no N this pass, never a mirror fallback. Why each branch
  #     is load-bearing:
  #     core/config/rationale/fresh-eyes-series-index-probe.md.
  Bash: bash core/scripts/fresh-eyes-series-n.sh --prior
  #     ⚠ POSITIVE-CONTROL WHATEVER THIS PROBE RETURNS (guard-2421) against a shard
  #     whose N you have confirmed FROM THE ROWS — and NOT against the shard-index table.
  #     It prints the prior point under N. A row or heading that only names a child
  #     node is a pointer: read that node (backend-cat.sh cat) before you re-derive.
  # (b) The parent's Decision Rules + measurement recipe (load-bearing — see 2.2b
  #     SOURCE below). Rules sit in two child files: grep headers and rule starts,
  #     sed the ranges you need; do NOT Read whole.
  Bash: source core/scripts/_paths.sh && grep -nE '^(##|[0-9]+\. \*)' "$WORLD_PATH"/knowledge/tree/system/directive-lane-compliance{.md,/*rules-*.md}
  # (c) OPTIONAL index only: tree-read.sh --node directive-lane-compliance. Useful
  #     for child_count / confidence. Never a substitute for (a).
  → **N COMES FROM (a)'s MAX SECTION HEADING, NEVER FROM THE CADENCE GOAL COUNT.**
    (Said "TOP HEADING" until 2026-08-12 — correct only for a newest-first shard;
    see the divergence measurement in (a) above.) The
    cadence diff (`current - last`, typically ~25-30) is NOT the series index and
    the two are never close. Both N=57 and N=65 drafted entire briefings numbered
    with the diff (32 and 27, against true 57 and 65).
  → **RE-DERIVE THE PRIOR POINT'S Phase 5.5 INPUTS from (a) before scoring your
    own** (Decision Rule 11). This is the half that bites hardest: at N=65 the
    prior fire had scored drift 0.45 → `act_later`, and this pass — four hours
    later on the same box, after EVERY measured window had fallen — first scored
    drift 0.35 → `no_change`. A wrong INDEX is embarrassing; a wrong VERDICT is
    the actual cost, and only the prior point's numbers expose it.
  → carry these into Phase 3. Append this pass's point to the series table in
    (a) at Phase 5.6 rather than leaving it only in the temp/ briefing. A completion
    health in that point is the one `consolidation-health.sh` prints, never
    `program-portfolio.sh`'s: that one is over other rows.

# WHY 2.0 EXISTS AND WHY IT IS FIRST: a series node read only at encode time
# catches a re-derivation AFTER its full cost is already paid. Retrieval must
# precede synthesis (.claude/rules/retrieve-before-deciding.md). Rationale:
# core/config/rationale/fresh-eyes-series-index-probe.md

# 2.1 Self — current identity
Read agents/<agent>/self.md
  → capture body content (after YAML front matter) and last_updated

# 2.2 Aspiration portfolio — active work snapshot
Bash: program-portfolio.sh --json; program-portfolio.sh --source agent --json
  # world queue, then this agent's; rc 2 = that queue's portfolio UNMEASURED
Per active aspiration take id, title, priority, ratio and top_goals as printed.
Completion comes from `progress`, never a count of `goals[]`, which holds only
non-terminal goals here: asp-335 read 0/122 from it against 989/1106 from
`progress`, and the derived `completion_health` read 0.0000 (guard-3410).

# 2.2b STANDING USER DIRECTIVE — read BEFORE assessing alignment (g-115-3136)
# The Phase 3 "are we working on the right problems" verdict is an assessment
# of the work mix against what SHOULD be worked on. The agent's own gate (e.g.
# self.md's PM-First Gate) is only half that standard: a standing user
# directive in team-state OUTRANKS it, and an internal gate can pass cleanly
# while the mix violates the directive — because the gate does not know the
# directive exists. That is a vacuous pass, not sanction.
# Enforced by guard-1428. WHY: core/config/rationale/fresh-eyes-review-signal-history.md § 2.2b
Bash: team-state-read.sh --field strategic_focus --json
  → IF non-null: capture primary, rationale, set_by, set_at, acknowledged_by
  → call this strategic_focus
  → for every aspiration id named in primary, note its live completion ratio
    from the 2.2 snapshot. An aspiration BELOW 1.0 means the directive is
    still LIVE for that lane; at 1.0 it has drained and self-retired.
  → Phase 3 MUST weigh the mix against this directive BEFORE any internal
    gate, and MUST state the comparison explicitly — including when the mix
    complies. "The internal gate passed" is NOT a verdict on its own.
  → MEASURING the mix — one read-only call (the precheck's always-run lane runs
    the same script every iteration):
    Bash: bash core/scripts/directive-mix-check.sh   # default 168h window; --window-hours N
    It reads the FULL store of both queues through aspirations-query.sh, never the
    compact (which holds no completed goal at all, g-115-3622). It is the one place
    to count one-off closes by `completed_at`, NOT `completed_date` (guard-3690), and
    recurring closes by `lastAchievedAt` (a recurring goal never reaches
    `status: completed`). State
    `closes_total`, `excluded_no_stamp`, `on_directive_pct` and the
    `focus_eligible`/`focus_blocked` denominator; an unreadable input exits nonzero
    with no zero printed (rb-245, sig-54).
  → RULE 16 (g-115-4865): when the parent's Decision Rule 16 (guard-2424)
    substitution measurement runs, compute it through
    `world/scripts/directive-lane-share.py` and report BOTH splits it prints
    (aspiration id AND work_class; the BARE call prints both), and STATE
    EXPLICITLY which population the verdict is scored over. Why:
    core/config/rationale/fresh-eyes-review-signal-history.md § 2.2b Rule 16.
  → IF null/absent: no standing directive; the internal gate is the standard.
    Say so explicitly rather than silently omitting the check.

# 2.3 Self-evolution signals in pending-questions
# The old sq-012/tags filter matched nothing fleet-wide (retired protocol; guard-1922,
# guard-1419). WHY: core/config/rationale/fresh-eyes-review-signal-history.md § 2.3
Bash: pq-signal-classify.sh --agent "$MIND_AGENT"
  → It reads pending-questions-read.sh and board-read.sh --channel decisions --since
    30d (the `self.md` Decision Authority surface: decisions already executed), drops
    records outside the window and questions whose `status` is closed (a consumed
    signal is not change-pressure, g-115-2486), and counts `type: scope-decision` or
    text naming `agents/<agent>/self.md` as a pq_signal even when a product repo
    occasioned it (23 false P=0 readings came from reading it the other way:
    guard-5433). Exit 2 = a source was unreadable: record no zero.
  → `judge` passed those tests without a signal: give each a verdict on its text. A
    DECISION ABOUT THIS AGENT'S OWN purpose, role, lane or scope is a pq_signal;
    filter on consumption, never on subject matter. `rejected` names every dropped
    record with its reason; `fields_seen` re-probes the schema each run.
  → call these pq_signals
  → EXPECT ZERO and say so explicitly (2.3b and 2.6b are the primary sq-012 surfaces
    since 2026-04-22), but cite `rejected` and your `judge` verdicts before a zero.

# 2.3b Self-evolution signals on the findings board (g-115-1214)
# Pending questions are not the only self-evolution surface. A self-drift
# or self_evolution finding posted to world/board/findings — by a partner
# agent, or by this agent's own strategic-scan / fresh-eyes-followup — is
# ALSO a self-evolution signal that Phase 2.3 above never read (rb-1279).
# --unread-only (g-115-2486): count only UNACTIONED signals; a signal marked read
# via `board.py mark-read` drops out of the count.
# WHY: core/config/rationale/fresh-eyes-review-signal-history.md § 2.3b
  → **RUN THE BASELINE FIRST — do not hand-apply (a-pre) and (a0) (guard-399).**
```
Bash: board-read.sh --channel findings --since 30d --unread-only --json \
        | py -3 core/scripts/board-signal-classify.py --agent "$MIND_AGENT" --with-text
```
    It applies (a-pre)'s regex verbatim and (a0)'s tag arithmetic through
    `peer_surface.routing_tag_targets_agent`, and returns `receipts_dropped`,
    `excluded_other_agents_signal`, `untagged`, `directed` and
    `subject_test_required`. It does NOT decide the SUBJECT TEST — only reading a
    post answers whose self it is evidence about — so `subject_test_required` is
    the population that owes you a verdict, one per name. `board_signals_upper_bound`
    is the count if EVERY verdict came back "about me": an upper bound, never the
    value to paste into the Phase 5.5 envelope. `untagged` still falls to (a1)/(b).
    `texts` holds the author and the WHOLE text of every `untagged` and
    `subject_test_required` post: read each post there, not in a second board
    read. The classifier reads the body from `text`. The record shape and the
    `--since 30d` window, with their measurements: the rationale
    (core/config/rationale/fresh-eyes-board-signal-attribution.md) § "Moved
    from Phase 2.3b (2026-12-22)" and § "The `--since 30d` window".
    `input_bytes` (what the read returned) sits beside `total`. **`input_bytes: 0`
    IS NOT A QUIET BOARD:** a failed read leaves 0 there (its error prints above),
    and so does a window with no unread finding, so report zero signals from it
    only when the read printed no error. A non-zero `input_bytes` with `total: 0`
    means the read's output was not JSONL.
  → filter to findings WHERE ('self_evolution' in tags OR 'self-drift' in tags)
    AND directed at this agent. **EVALUATE THE TESTS IN THIS ORDER — an
    explicit agent ROUTING TAG outranks a loose prose mention** (the same
    precedence `aspirations-select` Phase 2.07 states for directives). Taking
    (a)'s prose disjunct before (b)'s exclusion is what inflates the count:
    ⚠ **DIRECTION IS ONE-SIGNED FOR EVERY FILTER BELOW, WHICH IS WHY NO MISS HERE
    IS HARMLESS:** every post that escapes any of them INFLATES
    `self_evolution_signals_count`, which Phase 5.5 reads as change-pressure, so
    each failure pushes toward a false `act_later` and never toward a missed one.
    Five near-misses in this step have shared that sign (guard-2019, the
    guard-1877 tag-form family, guard-6056).
      (a-pre) **CADENCE-RECEIPT EXCLUSION — runs FIRST, before any tag or author
           test, and applies REGARDLESS of author:** drop a finding whose text
           opens with this ritual's own post shape (`Fresh-eyes …`, `sq-012
           TENTATIVE`, a `N=<k>` line, or a correction to one). The classifier
           applies it (`receipts_dropped`). Predicate, history and why it sits
           above (a0): rationale § "Moved from Phase 2.3b (2026-12-22)";
           measurements: § "Measured evidence for the (a-pre) receipt filter".
      (a0) tags carry ANY agent name → that tag DECIDES. MIND_AGENT among them
           → directed. Another agent's name and not MIND_AGENT → it is THAT
           agent's own signal → EXCLUDE, and do not consult the text at all.
           **MATCH ALL THREE TAG FORMS — bare (`alpha`), `agent:<name>`, and
           @env-QUALIFIED (`<name>@<env-id>`)** — the classifier calls
           `peer_surface.routing_tag_targets_agent` (g-115-4188);
           `<name>@<other env-id>` is a peer deployment's agent, never this one
           (guard-2860). Why: rationale § "Moved from Phase 2.3b (2026-12-22)".
           **SUBJECT TEST — (a0) ESTABLISHES DIRECTEDNESS, NOT AUTHORSHIP, so ask
           WHOSE SELF THE POST IS ABOUT before counting it (guard-6056).** A tag
           says who should READ a post, never whose identity it is EVIDENCE about.
           So when the tag test returns `directed`, read the post in `texts` and
           apply ONE more test: if `author != MIND_AGENT` **AND** the SUBJECT is
           the AUTHOR'S OWN self — its `self.md`, its goal/purpose/lane, its
           fresh-eyes verdict, or an answer/resolution notice about a belief held
           ABOUT THE AUTHOR — it is
           the AUTHOR'S signal whoever it is routed to → **EXCLUDE**. A post
           genuinely ABOUT this agent still counts, however it is tagged.
           **The test lives INSIDE (a0): do NOT move (a0) below (b) or make it
           fall through** — (a0)'s precedence is load-bearing (guard-1877) and (b)
           is reachable only for untagged posts, so that trade swaps this defect
           for the one guard-1877 was written against.
           Two of its fixtures share a tag SHAPE and have OPPOSITE verdicts, so no
           tag-count rule can work: rationale § "The subject test and its three
           fixtures".
      (a1) no agent tag, and the finding's SUBJECT (read it in `texts`) is this
           agent (a claim ABOUT it — not merely a row in a cross-agent comparison
           table, and not an @-broadcast mention) → directed.
      (b) the finding carries no agent tag (applies to all) AND is genuinely
          agent-agnostic — i.e. about the framework / all agents, NOT the
          author's own self. EXCLUDE a PARTNER-authored self-signal:
          author != MIND_AGENT AND the text names the AUTHOR'S OWN
          goal/purpose (e.g. "<author> - recorded for cross-signal review",
          or an sq-012 tentative on the author's OWN goal). A partner's own
          untagged sq-012-about-themselves is about the AUTHOR, not this
          reviewer — it is not a self-evolution signal for THIS agent.
          (An untagged self-signal authored by THIS agent — author ==
          MIND_AGENT, e.g. this agent's own strategic-scan / fresh-eyes
          followup — still counts, per line 91.)
          A partner's ritual-shaped post (`Fresh-eyes <n>-><n>`, `sq-012 TENTATIVE`,
          a `N=<k>` series-point line) never reaches (b): (a-pre) drops it for
          every author first. History: rationale § "Moved from Phase 2.3b
          (2026-12-22)".
  # ⚠ THE ORDER IS LOAD-BEARING (guard-1877 order, g-115-2922 authorship): the
  # regression traces are in rationale § "Moved from Phase 2.3b (2026-12-22)"
  # and § "Why the ORDER is explicit (guard-1877)".
  → call these board_signals
  → surface board_signals to Phase 3 "Recent self-evolution signals" bullets
    so the briefing names the unread finding(s), not just pending-questions

# 2.4 Evolution engine output — dev stage, gap analysis, novelty pressure
# The dev STAGE is NOT in evolution-log.jsonl (schema: {date, event, details}),
# and a correct read is still ambiguous, so classify it (guard-4759). WHY:
# core/config/rationale/fresh-eyes-review-signal-history.md § 2.4
Bash: bash core/scripts/fresh-eyes-briefing-reads.sh   # Bash timeout 600000
  # 2.4-2.6b in order, one block each, verbatim. A FAILED block is that input
  # UNMEASURED, never empty; go on. A block in a file: Read the file whole.
# block: curriculum-evaluate.sh
  → capture current_stage (+ stage_name / all_passed / terminal_stage / next_stage).
    Branch on SHAPE per the cadence-battery contract: terminal_stage:true with
    all_passed:true and gates:[] is the CORRECT end state, not a pending
    promotion — and stage_name/next_stage are emitted only on the non-terminal
    branch, so their absence there is correct too (g-115-2513).
# block: evolution-log.jsonl (its last 5 lines)
  → parse recent entries for `event` + `details` (the fields that exist).
    `event` values seen live: strategic_scan, gap_analysis. Gap-analysis and
    interestingness are event VALUES carrying prose in `details`, never keys
    (measured 2026-08-31: gap_analysis as a KEY is 0 of 7090). Read the prose.
  → carry ONE disposition to Phase 3 — absence alone cannot distinguish
    "measured, nothing there" from "never measured", and the two have opposite
    responses (ignore vs. repair the read):
    dev_stage_signal = "measured:<summary>" | "measured:none" (a real negative)
                     | "unmeasured:<why>"   (zero signal, and a repair lead)

# 2.5 Strategic-scan portfolio health — category concentration, uncovered Self priorities
# block: wm-read.sh portfolio_health_signal
  → capture any recent signal (category_concentration, uncovered_priorities)

# 2.6 Partner activity — the other half of the team
# block: team-state-read.sh --json | bash core/scripts/partner-snapshot.sh --detail
  → capture each partner block and the 5 newest completions (rc 3: UNMEASURED,
    say so). An age is not a liveness verdict: that is liveness-check.sh's.

# 2.6b CONSUMER — partner beliefs ABOUT this agent (g-306-28, Theory-of-Mind; BRD Gap 9; OpenToM 2402.06044)
# Each agent is the SOLE writer of agent_status.<self>.beliefs, so a partner's
# sublist holds what THAT partner believes — including beliefs directed at THIS
# agent. A fresh-eyes self-audit treats those external perspectives as
# confidence- AND staleness-weighted HYPOTHESES about this agent's identity /
# drift — NEVER as ground truth, and never substituting a partner's self.md or
# aspirations for an observed belief. Canonical signal: bravo's "cross-domain
# stretch" belief about alpha, which the 2026-06-18 briefing otherwise saw only
# from alpha's OWN prior review — the team's external read was invisible until
# this step.
# block: partner-beliefs.sh
  belief_signals = its signals: every partner belief `about` this agent, printed WHOLE,
  weight = confidence x (1.0 if observed within 14 days else 0.5), highest first.
  # ANSWERED test (guard-5863): answered_by is a post of ours, after the belief's
  # last_observed, tagged with its holder or replying to the holder's post, on ANY
  # channel (g-115-4405) -- a DURABLE ANSWERING RECORD, never the reviewer's own
  # judgment (N=125 meta-rule (f)). An answered belief is discharged: without this
  # filter it re-counts every fire until its holder's next review, one-signed toward
  # a false act_later. answered_check "unread" means the board was not read: then
  # no belief counts as answered OR as unanswered.
  → **READ EACH BELIEF TO FULL LENGTH BEFORE CLASSIFYING IT.** A partner belief
    states the OBSERVATION first and its QUALIFYING INTERPRETATION last, so a
    fixed-width display slice reliably shows a drift claim and cuts the clause
    retracting it. This is `guard-1421`'s rule ("a truncated entry is UNREAD — do
    not tune the slice") on a third store, with `guard-2043`'s mechanism (what you
    cut is what matters, because qualifiers accumulate at the END).
    Measured case (every qualifier past char 245): core/config/rationale/
    fresh-eyes-review-signal-history.md § 2.6b measured case.
  → **The stake is arithmetic, not presentation.** This classification becomes
    `confirming_signal_fraction` below, so a truncated read is laundered into a
    number the Phase 5.5 helper cannot audit. Measured here on one unchanged
    signal set: 0.5 → `act_later`; 0.75 and 1.0 → `no_change`. Note the DIRECTION
    — a belief's head states what CHANGED (that is why the partner wrote it), so
    truncation is biased toward reading change-pressure the author explicitly
    disclaimed: always toward a false `act_later`, the same direction as the Phase
    2.3b receipt leak above. When a belief carries no explicit disclaimer, say the
    classification is a judgment and report the fraction BOTH ways.
  → surface belief_signals to Phase 3 "Recent self-evolution signals" as
    "<partner> believes (conf {confidence}, {staleness_days}d old): {claim}"
  → these are WEIGHTED hypotheses, NOT verdicts: a low-confidence or stale
    belief is a soft nudge. Do NOT auto-edit Self from them; they raise the
    Phase 5.5 self_evolution_signals_count so a fresh, high-confidence, or
    clustered external signal can tip the self-assess toward act_now/act_later.

# 2.6c WRITER — record ONE belief about the primary partner observed (g-306-28, Theory-of-Mind)
# The 25-goal fresh-eyes cadence IS the "real decision point, not every tick":
# this fires once per review. Pick the SINGLE most salient partner observation
# from the 2.6 activity read (e.g. a partner working notably outside its nominal
# lane, an unusually high/low completion count, a stalled live_phase) and record
# a calibrated single-observation belief (confidence ~0.5). team-belief-write.sh
# SUPERSEDES the prior belief about that partner (one-per-partner, hard cap 10 —
# no unbounded growth) and is lock-safe via the daemon. Skip SILENTLY if no
# partner observation rises above noise this window — a belief must be grounded
# in observed activity, NEVER fabricated to satisfy the step (communication-clarity
# rule 6).
IF a salient partner observation exists in the 2.6 activity read:
  Bash: team-belief-write.sh --about <partner> \
        --belief "<one-line observed claim, grounded in current_focus / completions / live_phase>" \
        --confidence 0.5 \
        [--domain "<partner.current_focus from the 2.6 read>"]
  → confirm stdout "Updated agent_status.<self>.beliefs"
  # --domain (g-306-29) is the OPTIONAL structured focus-domain this belief
  # asserts the partner is working in — pass the partner's observed
  # current_focus value VERBATIM when the belief is genuinely about WHICH
  # DOMAIN the partner is working (the common case). It makes the belief
  # contradiction-checkable: aspirations-precheck Phase 0-pre.0a later compares
  # the partner's FRESH current_focus against this recorded domain and, on a
  # sustained mismatch, forces a belief revision. OMIT --domain when the
  # observation is not domain-shaped (e.g. an unusually high/low completion
  # count, a stalled live_phase) — those beliefs stay free-form and the
  # contradiction detector conservatively skips them.

# 2.7 Goal-count context — how much work backs this review
# This run's Phase 1 fire line in context? Take current/last/diff from it; else:
Bash: fresh-eyes-cadence-check.sh --verbose
  → current goals-completed count, last-fire count, diff
```

## Phase 3: Synthesis

Build the briefing text (plain Markdown, no external links) with sections:

```markdown
# Fresh-eyes review — {today ISO date}

{One paragraph: N goals completed since last review (or "first review").
Where the portfolio has moved. Which aspirations finished. What the
agent's been working on most. Two sentences, not five.}

## Self snapshot (informational)

Self evolves autonomously via sq-012 (post-notification per guard-380). Shown
here so you can revert via direct edit or `/respond` if you disagree — no
answer needed. The autonomous evolution path will not be gated on your
response to this section.

{{SELF_BODY}}

Recent self-evolution signals (FYI):
- {Evidence-backed bullet — e.g., "sq-012 flagged 'core purpose may
  be narrowing' in pq-NNN (2026-04-NN)."}
- {Phase 2.4 `dev_stage_signal`, rendered in full and NEVER omitted — an absent
  bullet cannot distinguish "no signal this window" from "never measured".}
- {Partner-belief bullet from Phase 2.6b belief_signals, if any — e.g.,
  "bravo believes (conf 0.5, 4d old): alpha may be on a cross-domain stretch."
  State it as a weighted external hypothesis, not a verdict.}

## Are we working on the right problems?

Active aspirations ({N} total):
| ID | Title | Priority | Progress |
|----|-------|----------|----------|
| asp-NNN | {title} | HIGH/MED/LOW | N/M goals |

Observations:
- {Category concentration finding — e.g., "70% of recent goals in
  infrastructure; 0 in primary-domain despite Self emphasis."}
- {Completion-health finding — e.g., "3 aspirations above 80%
  completion; 2 below 20% for >5 sessions."}
- {Partner signal — e.g., "<partner-agent> created 4 review goals this
  window; <this-agent> executed 3."}

Candidate portfolio rebalances (if any):
- {Priority shift proposal with rationale}

## Portfolio assessment

Are we working on the right problems — is the portfolio still aligned with
the Self?

{Agent's own assessment based on Phase 5.5 decision: act_now / act_later /
no_change, with rationale. No user response requested.}
```

All observations must follow `.claude/rules/communication-clarity.md` rule 6:
state what the evidence shows, do not hedge. If evidence is ambiguous, say
"the evidence shows X but does not show Y."

## Phase 4: Stage Briefing to temp/

Write the briefing, `{{SELF_BODY}}` line kept, under
`agents/<agent>/temp/scratch/<SID>/`. The call swaps in self.md whole, writes
the printed path, `temp/fresh-eyes-{YYYY-MM-DDTHH-MM-SS}.md`: a staging artifact.
Phase 5.6 encodes its findings and Phase 8 archives it to `temp/drained/`, so it
never enters the `/drain-temp` queue as already-encoded slush (g-115-1838,
`core/config/conventions/temp-store.md`). HH-MM-SS keeps same-day fires apart.

```
Bash: bash core/scripts/fresh-eyes-finish.sh stage --config-block fresh_eyes_review --compose <file>
Exit 2 (nothing written): its reason names a fault in <file> or the call; correct it, run once more.
Exit 3, or 2 again: report the reason, stop the fire.
```

Leave scratch files in place (housekeeping collects them) and
never `rm` a variable path such as `rm -- $S/$f`: the dangerous-rm dialog
freezes an unattended session (guard-956, rb-13103).

## Phase 5.5: Self-Assess Decision

Classify the review outcome via the deterministic helper and act on it.
No escalation to the user — the agent decides and proceeds autonomously.

Extract signals from the Phase 3 briefing synthesis (scored 0..1 unless
noted) and pass to the helper:

```
# Build signals JSON from Phase 3 briefing content
SIGNALS_JSON='{
  "portfolio_drift_score":          {0..1 — degree the portfolio has drifted from Self emphasis since last review},
  "self_evolution_signals_count":   {int — count of recent self-evolution indicators in last 30d = len(pq_signals from Phase 2.3) + len(board_signals from Phase 2.3b, g-115-1214) + len(belief_signals from Phase 2.6b, g-306-28). A partner's belief ABOUT this agent is an external self-evolution signal even when pending-questions.yaml AND the findings board are both empty},
  "confirming_signal_fraction":     {0..1 — = confirming_beliefs / self_evolution_signals_count; superseded in preference by the count above. A belief_signal (Phase 2.6b) is CONFIRMING if STALE (staleness_days > 14) OR **ANSWERED** (`answered_by` non-null and dated after `last_observed`; guard-5863) OR AFFIRMING (its claim matches this agent's current Self focus + active-aspiration lane); DIVERGENT only when FRESH AND UNANSWERED AND suggesting drift/contradiction. pq_signals + board_signals are genuine change-indicators, NEVER confirming. Emit 0.0 only when self_evolution_signals_count == 0. Why an affirming partner-belief is STABILITY and not change-pressure, and why the ANSWERED disjunct's absence here cost three fires: core/config/rationale/fresh-eyes-signals-json-fields.md},
  "confirming_signal_count":        {int — PREFERRED over the fraction (g-115-9566). The confirming NUMERATOR itself, before you divide. It makes the `>= 2` bar an exact integer comparison, so no verdict turns on typed decimal precision. You computed the fraction from two counts, so you have it — emit it},
  "explicit_user_directive":        {true|false — outstanding /respond about purpose or portfolio},
  "signal_actionable_score":        {0..1 — how clearly the signals map to a specific Self edit}
}'
Bash: echo "$SIGNALS_JSON" | bash core/scripts/self-assess-and-decide.sh --review-type fresh-eyes-review --target self
  # --target: it reads self.md's age itself; UNREAD in the rationale says it could not
  → capture decision, rationale, recommended_action from JSON output
```

**COMPUTE `P = len(pq_signals) + len(board_signals)` BEFORE YOU READ THE BELIEFS,
AND SAY WHAT IT WAS** (guard-3390): `P >= 2` forces `act_later` before a belief
is read, so never report a belief's classification as having decided it. Read a
belief to full length when you will ACT on its content (guard-1421/2043). Sweeping
an axis: neutralize all three sufficient axes first and report the FLIP POINT
(guard-3295). Boundaries and the printed `net`: the rationale below.

# Rationale (WHY three sufficient axes, the P>=2 derivation, the rounding band,
# and the per-box replications): core/config/rationale/fresh-eyes-self-assess-axes.md

Branch on decision:

- **`act_now`** — apply the Self edit inline via the existing autonomous
  edit path (Edit tool on `agents/<agent>/self.md`). The Phase 2 hooks
  (`evolution-prepare.sh` → `evolution-record.sh`) write a stub;
  invoke `bash core/scripts/evolution-complete.sh --latest-stub
  agent_self --reasoning "<≥80-char rationale citing fresh-eyes briefing
  signals + Phase 3 evidence>" --signal-source fresh-eyes-review
  --signal-evidence '[{"type":"fresh-eyes-review","id":"<briefing-id>"}]'` to
  finalize (a material change exits 6 without one evidence element). The
  finalize itself posts the decisions-board entry and, for a material Self
  edit, emails the owner (`guard-380`): never hand-post (`guard-4140`).
- **`act_later`** — file an Idea goal under `asp-115` (the recurring
  infrastructure aspiration that catches cross-system follow-ups):
  `bash core/scripts/aspirations-add-goal.sh asp-115` with stdin
  `{"title":"Idea: <one-line summary>","priority":"MEDIUM",
  "category":"self-evolution",
  "origin_signal":"idea:fresh-eyes-followup",
  "description":"<copy briefing observations + recommended_action>"}`.
- **`no_change`** — silent no-op. Phase 8 cadence stamp still fires so
  counter resets to next window.

**Whatever the branch, then do what `program.do` says** (`program.verdict`: refocus, look or hold;
`core/config/conventions/risk-lines.md` "What a review does").

ALWAYS log the decision to `agents/<agent>/journal` (one-line tagged
`fresh-eyes-decision`) and append a single board post to the `reasoning`
channel summarizing decision + `program.verdict` + rationale. The audit trail is the
guardrail's evidence path. **Post the board line AFTER Phase 5.6's
write-time N re-probe has allocated N, carrying the N the row actually got —
or carry no N.** The Phase-2 probe's max+1 is PROVISIONAL until written
(g-115-8055; the collision it came from: `core/config/rationale/fresh-eyes-series-index-probe.md`). Before a user-forced pass, `board-read.sh --channel reasoning --since
30m` for a sibling's fresh-eyes line — same box, same cadence stamp,
identical inputs.

## Phase 5.6: Encode Non-Routed Observations

Phase 5.5 routes at most ONE finding to a durable home (a Self edit via
`act_now`, or an Idea goal via `act_later`). Every OTHER observation in the
Phase 3 briefing — category-distribution evidence, completion-health
patterns, partner-activity signals, self-evolution-signal aggregations,
candidate-rebalance rationale — otherwise lands ONLY in the transient `temp/`
staging file, which is invisible to `/prime` and `retrieve.sh` and is drained
away over time. This step encodes the observations that have no other durable
home, so the briefing's knowledge survives after the staging file is drained.
Modeled on
`/felt-sense-checkin` Phase 1.

**No-double-encode**: skip the single observation Phase 5.5 already routed
(the `act_now` Self-edit target, or the `act_later` goal's
`recommended_action`). The journal/board decision entries carry the decision
label, not the observations — they are not duplicates.

For each REMAINING briefing observation, classify per
`core/config/conventions/learning-routing.md` and route to ONE store. When in
doubt, drop — the asymmetry favors dropping (over-encoding inflates retrieval
cost forever; under-encoding loses one signal once):

- **tree** — a compressed durable fact (category-distribution ratio,
  completion-health pattern, cross-agent work dynamic). **Novelty gate
  (mandatory — fresh-eyes fires every 25 goals; un-gated `/tree add` floods
  the tree):** before adding, check whether a node already covers this
  observation (`tree-read.sh --node {candidate-key}`, or a `retrieve.sh`
  lookup). If one exists and this is only a refreshed measurement, `/tree
  edit` it (update body + `last_updated` + `last_update_trigger:
  fresh-eyes-review`) instead of adding a duplicate. Use `/tree add {parent}
  {key} {summary}` ONLY for a genuinely novel finding.
- **reasoning_bank** — a recurring diagnostic / ABC pattern.
  `reasoning-bank-add.sh` with summary + ABC chain + `applies_to`
  (`framework` for multi-agent / portfolio patterns, else `any`).
- **guardrails** — a prescriptive rule with a trigger condition.
  `guardrails-add.sh` with rule + trigger_condition.
- **drop** — already captured, too thin, or a one-cycle anomaly.

**CITE ONLY A RECEIPT YOU CAPTURED, AND VERIFY A BOARD ID ACROSS ALL CHANNELS
(g-115-4405).** If an encoded observation needs a board pointer, post FIRST and
cite the id `board-post.sh` printed on stdout, never one recalled from context;
Phase 8's post is the LAST tool call, so with no captured receipt cite the goal
id or the tree node. Before concluding any `msg-…` is fabricated, run
`py -3 core/scripts/board-citation-check.py` (add `--exit-on-hits` for gate use):
it resolves against ALL channels and classifies non-resolving ones as `dangling`
or a schema `example`. A PEER deployment's post will not resolve here and is
EXPECTED (`core/config/conventions/cross-deployment-channel.md`). Why:
`core/config/rationale/fresh-eyes-review-signal-history.md` § Phase 5.6.

The encoding writes are self-evidencing (the new/edited tree, reasoning-bank,
and guardrail records); no separate log line is required. Do NOT add a
terminal action here — Phase 8's finish call remains the skill's final tool
call.

## Phase 8: Record the Tick

```
Bash: bash core/scripts/fresh-eyes-finish.sh finish --config-block fresh_eyes_review --briefing <the Phase 4 path> --summary "Fresh-eyes review completed. Decision: {decision from Phase 5.5}."
```

The read-back waits 60 s for each drifted node, so give the call a 600000 ms timeout.
The script runs four steps in order, one `<step>:` line each, and no failure
skips a later step: (1) the LOAD-BEARING stamp, `fresh-eyes-record-tick.sh
last_fresh_eyes_review`, which the cadence gate reads (g-240-60: a stamp lost
behind a failed post re-fires the gate every iteration); (2) `encode-readback.sh`
over the tree nodes this session encoded (g-115-8029); (3) the briefing moved to
`temp/drained/`; (4) the summary posted to the general board tagged
`fresh-eyes-review`, best-effort, which is also the cadence gate's proof the
review ran (g-115-6065). Exit 0 all landed; 1 the stamp failed (retry
`fresh-eyes-record-tick.sh last_fresh_eyes_review` alone); 3 a node is DRIFTED (guard-4778): the post names it, so do not report it
as encoded, and repair it (rb-9443); 4 the read-back was unverified: say so. A
failed post or archive is on its line and never changes the code.

The call is the terminal action — per Return Protocol requirements, the skill
does NOT end with text output.

## Chaining

- **Called by**: User (`/fresh-eyes-review`), `/aspirations-precheck`
  Phase 0.5e (`/fresh-eyes-review --cadence`)
- **Calls**: `fresh-eyes-cadence-check.sh`, `fresh-eyes-briefing-reads.sh`, `program-portfolio.sh`,
  `wm-read.sh`, `wm-set.sh`, `team-state-read.sh`, `team-belief-write.sh`
  (Phase 2.6c writer), `self-assess-and-decide.sh`, `journal-add.sh`,
  `fresh-eyes-finish.sh`, `board-post.sh`, `/tree add`, `/tree edit`, `tree-read.sh`,
  `reasoning-bank-add.sh`, `guardrails-add.sh` (Phase 5.6 encoding)
- **Reads**: `agents/<agent>/self.md`, `pending-questions-read.sh`,
  `<meta>/evolution-log.jsonl`, world aspirations compact,
  `agents/<agent>/session/working-memory.yaml`,
  `world/team-state.yaml` `agent_status.<partner>.beliefs` (Phase 2.6b consumer)
- **Modifies**: `agents/<agent>/temp/drained/fresh-eyes-*.md` (briefing, archived
  there at Phase 8 after value extraction — never enters the drain queue),
  `agents/<agent>/session/working-memory.yaml` (update last_fresh_eyes_review slot),
  `agents/<agent>/journal.jsonl` (append), board `general` channel (best-effort),
  `world/team-state.yaml` `agent_status.<self>.beliefs` (Phase 2.6c writer, supersede-or-cap),
  `world/knowledge/tree/` (Phase 5.6 new/edited nodes),
  `world/reasoning-bank.jsonl` (Phase 5.6 appends),
  `world/guardrails.jsonl` (Phase 5.6 appends)
- **Does NOT modify**: `agents/<agent>/self.md` (unless Phase 5.5 returns act_now),
  aspiration priorities, pending-questions. No email is sent.
- **Relationship to sq-012, strategic-scan, evolve and `/priority-review`**
  (it replaces none of them): `core/config/rationale/fresh-eyes-review-signal-history.md`
  § Relationship to Existing Mechanisms.

## Restricted Operations

This skill writes one live datastore, partner-belief entries in
`world/team-state.yaml`, and only through `team-belief-write.sh` (Phase 2.6c):
never edit that file directly, and write only this agent's own sublist
(`agent_status.<self>.beliefs`). The full write boundary:
`core/config/rationale/fresh-eyes-review-signal-history.md` § Restricted Operations.

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call,
not text. The terminal action is the Phase 8 `fresh-eyes-finish.sh finish` call.
Never end this skill with a text summary of the briefing — the briefing
is in the archive, the agent's job is to record the tick and return control.
