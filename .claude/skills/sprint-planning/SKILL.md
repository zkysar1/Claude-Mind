---
name: sprint-planning
description: "Full sprint-planning exercise over the world + agent queues: runs /backlog-report, gathers the priority dashboard, probes every live agent's selector vantage against standing directives, sweeps hygiene lanes (duplicates, routing, priority mismatches, recurring health, reclaim-routed-work, zombie aspirations), applies every change through canonical scripts with live-state verification and a write ledger, and publishes the plan (decisions board + coordination heads-up + per-agent queues). Use when the user says \"sprint planning\", \"plan the sprint\", \"clean up the backlog and set priorities\", or when the recurring sprint-planning goal fires. User-invocable AND agent-callable."
user-invocable: true
triggers:
  - "/sprint-planning"
  - "sprint planning"
  - "plan the sprint"
tools_used: [Bash, Read, Write, Edit, Skill]
conventions: [aspirations, goal-schemas, goal-selection, coordination, board]
minimum_mode: assistant
revision_id: "skill-bootstrap-sprint-planning-2026-08-10"
previous_revision_id: null
---

# /sprint-planning — Fleet Sprint Planning Exercise

Turns the two report skills into a full planning pass: measure → analyze →
verify → apply → publish. A plan that changes no queue state is a report, not
a plan (asp-353 directive lineage) — but every queue change must survive a
live-state verification first. Formalized 2026-08-10 from a user-directed
sprint session (74-agent ultracode pass, 276 proposed changes, 28 refuted by
adversarial verification — the refutation rate is why Phase 4's verify step
is not optional).

**Hybrid skill**: user-invocable AND agent-callable (the recurring
sprint-planning goal invokes it in standard mode). Requires assistant or
autonomous mode — it writes queue state.

## Sub-commands

```
/sprint-planning            — Standard pass: inline analysis, bounded lanes
/sprint-planning --ultra    — USER-INVOKED ONLY: authorizes a multi-agent
                              Workflow fan-out (per-aspiration analysts +
                              adversarial verifiers). An agent-initiated
                              (recurring-goal) run MUST NOT pass --ultra:
                              Workflow orchestration requires explicit user
                              opt-in, and a recurring firing is not one.
```

## Phase 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Phase 1: Foundation Reports

Start with `bash core/scripts/sprint-facts.sh` (reads only; Bash timeout 600000). Its one sheet holds
step 3's counts, step 4's ledger line, Phase 2 step 2's top picks for every live
agent, L2's routing mismatches with the key's presence count, L4's fiction and
stale ratios, L6's zombie candidates and L7's tier counts. Use those numbers
instead of re-deriving them; a NOT READ line means do that read by hand below.
Every judgment in Phases 2-4 stays yours.

```
1. Invoke Skill(backlog-report) — produces agents/<agent>/BACKLOG.md and the
   structural indexes this skill reuses (score map, blocked map, user goals,
   recurring health, testable hypotheses).

2. Priority dashboard data (do NOT invoke /priority-review here; its
   Phases 3-4 are interactive and this skill's reorder decisions come from
   Phase 3 analysis instead):
   Bash: load-aspirations-compact.sh → Read returned path
   Bash: priority-dashboard.sh build   # Bash timeout 600000
     dash.text: the table, by aggregate score (each row's `score` in
     dash.world/dash.agent); a row's `flagged`: a score-priority mismatch (3+
     consecutive periods, 20 h or more apart); a non-empty dash.failures
     names a failed read: say so under L3, no flag is no finding

3. Snapshot for the ledger: record counts (active aspirations, non-terminal
   goals, selectable goals, blocked, user-routed, overdue recurring) BEFORE
   any write — these are the plan's before/after evidence.

4. Flow ledger: the plan's headline numbers as ONE fixed line, taken before
   any write (g-353-59). N = the sheet's selectable_for_<agent>, else
   dash.ranked_goals (null: no scan, say so):
   Bash: py -3 core/scripts/goal-flow-report.py --ledger --selector-scan <N>
   It prints `FLOW LEDGER 7d (k of 7 daily rows): created .. (.. parked, ..
   committed), completed .. (non-recurring; .. recurring goals ran in the
   week), net flow of committed goals .. against a target of about +20 a
   week, alarm over +100 sustained: <verdict> (parked ideas .., no target);
   open backlog .. committed + .. candidates; selector scan <N>`. Keep it VERBATIM for
   Phase 5 step 2: never retype, round or rebuild it. Created and completed
   are the SUM OF THE RECORDED DAILY WINDOWS (the series
   `goal-flow-report.py --record` appends to on the heartbeat), because the
   live 7d window is censored by eviction and counts completions low. Net
   flow is the change in the committed goals since the recorded row nearest
   a week ago, read off the stock because the stock is never censored. An
   idea is not a commitment, so the parked pile has no target; its change
   stands beside the verdict because goals moved from one pile to the other
   are not progress (2026-11-24: queued -433, parked +409). A line that says
   PARTIAL or NOT READ is published as printed, never filled from the live
   window. Of the five equilibrium metrics the owner approved, the line
   carries the first, net flow against target; detection latency, the
   owner-directive rank test, grooming coverage and the starvation alarm
   join it as their instruments ship.
5. World ledger lines: a number this world tracks for itself, one line each
   (g-370-12172). The hook is optional: no file, no lines.
   Bash: source core/scripts/_paths.sh && { [ ! -f "$WORLD_PATH/scripts/sprint-ledger.sh" ] || bash "$WORLD_PATH/scripts/sprint-ledger.sh"; }
   Keep each line VERBATIM for Phase 5 step 2. A line that says NOT READ is
   published as printed.
```

## Phase 2: Fleet Vantage & Directive Check

The selector's ranking from ONE agent's vantage is not the fleet's. Standing
directives fail silently when scorer terms outvote them (measured: a
class-balance term at -2.24 defeating a directive boost of +1.50 made the
directive's aspiration invisible to 4 of 5 agents while every honor banner
reported it fired).

```
1. Roster: team-state-read.sh --json → agent_status keys = live agents.
   For staleness questions use liveness-check.sh — never conclude a partner
   dormant from last_active alone (check-team-state-before-silent.md).

2. Per-agent vantage probe (bounded — top ~20 each):
   FOR each live agent A:
     Bash: MIND_AGENT=<A> bash core/scripts/goal-selector.sh select --probe
     Record: top goals, and whether any standing-directive lane surfaces.
     (--probe = READ-ONLY: suppresses drain-lane-state, scorer-verdict,
     applications_log, and predicate-cache writes for the probed agent even
     when it is resident on this box — g-115-15747. A probe must never
     fabricate a partner's selector state.)

3. Directive verdict: for each standing directive (strategic-focus entries,
   directive board posts, program-level mandates): is its work EXECUTABLE
   (pending, unblocked, routed to a live agent) and VISIBLE (ranked where an
   obeying agent would pick it)? Three verdicts:
     exhausted   → propose retiring the directive (evidence: zero executable)
     enforced    → nothing to do
     defeated    → the directive is live but structurally loses in the scorer
                   → file/raise the scorer-fix goal; do NOT hand-reorder
                   around it every sprint (the scorer-sovereignty gate's own
                   message: tune the scorer, don't route around it)
   JOINS A VERDICT MUST SURVIVE before it is posted, and every delegate
   brief carries them (a delegate verdict that skipped one was refuted by
   the store, rb-13168): EXECUTABLE =
   status pending AND absent from `goal-selector.sh blocked` AND not a
   recurring goal that is not yet due, so a precondition-held goal is
   neither invisible nor exhausted (guard-6723); a CLOSING SET = the
   aspiration's closing_set joined to archived_census.evicted_ids (a map
   keyed by terminal status: read one id through the Phase 4 id lookup),
   so an id missing from the active read is evicted, not open
   (guard-4024).
```

## Phase 3: Hygiene Lanes (bounded, analysis only — no writes yet)

Each lane emits PROPOSED changes into a working list `{change_id, kind,
target, from, to, evidence}`. Bound every lane (top-K candidates); a sprint
is a pass, not an exhaustive audit — note what was NOT swept (no silent
caps).

```
L1 DUPLICATES: title-similarity over pending goals (bounded ≤30 pairs/run)
   is a TEMPLATE-FAMILY CENSUS, never a closure proposal (guard-6395: it
   flags auto-filer families and misses true twins). A pair becomes a
   closure candidate only after reading BOTH records: same mechanism or
   subject, same origin_signal. For goals auto-filed from an external
   signal, read the SOURCE ARTIFACT of each (the alert, the email, the log
   row): different artifacts are different goals under one title and take
   a different disposition (stale-skip naming each event, or a
   consolidating goal), never "duplicate of <keeper>".
   Proposal shape (true duplicates only): close loser via skip with
   outcome_note naming the keeper + a run stamp (sprint-YYYY-MM-DD).
   Known-twin pairs from prior runs first.

L2 ROUTING: intended_agent not in live roster (dead agents, 'any',
   deployment names) → re-route; role-pin violations (an agent's self.md
   pins, e.g. a no-code pin) → move implementation goals to a capable agent;
   goals locked to one agent that any agent can do → widen to 'either'.
   SOURCE: the per-agent selector outputs (goal-selector.sh select, one per
   MIND_AGENT), never the compact: the compact carries no intended_agent key
   (0 of 4,802 goal rows on 2026-10-16; rb-5542), so a compact scan reads 0 for
   every value. Print the key's presence count beside any count taken from it.

L3 PRIORITY: mismatch-detector flags + directive alignment + severity
   inversions (silent-data-loss defects at LOW, tail-work at HIGH). Metric
   honesty per guard-2829: EXCLUDE single-goal cross-world import wrappers
   from any completion-ratio evidence.
   Read the goal's progress_note before raising a severity on its title: a
   title can overstate the defect (g-353-04 firing 22: "silently drops" was
   a refused duplicate in a test).

L4 RECURRING HEALTH: overdue-by list from Phase 1. A stopped recurring has
   TWO distinct causes needing OPPOSITE fixes (guard-2004): cadence fiction
   (interval smaller than reality → widen, with the overdue evidence) vs
   execution wedge (goal broken → file Unblock, do NOT widen to hide it).
   Classify from the goal record itself (guard-4732, guard-5039): run
   recurring-cadence-gap.sh ONCE (all overdue goals): average gap, fiction
   (gap ÷ interval), stale (hours since ÷ gap), sign and park.
   Never from experience-read, a sparse per-agent archive (guard-4732: pruned
   by archive-sweep; measured 2026-11-09: 8 records across all five agents
   against achievedCount 64, newest 76 days behind lastAchievedAt). A
   delegate brief for this lane names those goal fields as its evidence.
   Before proposing an Unblock for a wedge, run aspirations-query.sh
   --title-contains on the goal id: one may exist already, even completed
   with outcome NOT MET (a delegate's "no Unblock" was wrong that way).
   Before any widen, apply the guard-4035 sign test (declared vs the average
   gap) and rule out what mimics fiction: STARVATION (a goal buried in its
   routed agent's selector shows the starved rate, rb-12375; a rank alone
   does not predict pickup either way, guard-3746, so confirm against the
   fleet's measured closes), the drain lane's admission multiple (a
   streak-break median of 5.5-6.6x declared moves with the interval,
   guard-7369) and candidacy loss (raising interval_hours drops the goal
   from the candidate list until it elapses, guard-3426).

L5 RECLAIM ROUTED WORK (.claude/rules/reclaim-routed-work.md — both axes:
   premise AND rule):
   Q: pending-questions — answer with evidence where possible; an answered
      question is TERMINAL, never batch-close without evidence per question.
      OPEN means a status other than resolved or superseded; superseded rows
      were migrated to goals, so a close proposal against one is moot.
   P: participants:[...user] goals — capability checklist per
      capability-before-user.md; drop the user leg ONLY on a verified agent
      path; NEVER auto-drop on a fuzzy/prose match (under-match; removing
      the human is the irreversible direction). Record user_leg_scope on
      keeps. A token in VALID_USER_LEG_SCOPES is not thereby a valid routing
      reason: read the standing-grant table first (a grant can retire a token
      for a whole class of yes/no decisions).
   B: deferred/blocked — re-derive, don't re-read; a well-written
      defer_reason is not evidence it is still correct.

L6 ZOMBIE ASPIRATIONS: completion_ratio ≥ 0.8 with only blocked/stale
   remainder → route to aspirations-complete-review Phase 7.4 (intent
   satisfaction), or propose retire with goal transplant for genuinely-live
   stragglers. Single-goal wrapper aspirations whose twin is resolved →
   retire.

L7 CANDIDATE TIERS (owner 2026-12-09: tier 1 is the committed work, harshly
   selected, and does not grow; tier 2 is the candidates kept for the near
   term, larger but stable; tier 3 is the shelved ideas, unbounded and easy
   to recreate). `bash core/scripts/groom-tiers.sh` prints the four counts
   (tier 1 committed open, tier 2 kept, tier 3 shelved, never groomed), the
   ledger's verdicts by class over 24 h and 7 d, and
   candidate_tier.tier2_budget (core/config/aspirations.yaml). A tier is a
   groomer's verdict, never an age (guard-7567): no proposal here closes or
   shelves a candidate for being old. Tier 2 over budget → run
   `groom-tiers.sh --list tier2` and propose a fresh verdict for each kept
   candidate it names, as a verdicts file sent with groom-verdict.sh
   --dry-run first (rb-13343). A keep must say what it waits for and why it
   outranks the shelf; the rest are promoted, merged, closed with evidence or
   shelved. Never-groomed count rising while the 24 h verdicts stay under the
   day's parked inflow (goal-flow-report: added.as_candidate) → say so in
   the plan and propose an ordinary bite through run-grooming-bite-kit.
   Record the four counts in the plan so the next sprint reads a trend.
```

**--ultra variant**: when (and only when) the user invoked with `--ultra`,
Phases 2-3 may run as a Workflow: per-aspiration analyst agents + cross-cut
lane agents, then one adversarial verifier per proposed change (schema-forced
verdicts), then synthesis. Keep verifier prompts refutation-framed. Expect
~10% refutation — that is the pass working, not failing.

## Phase 4: Verified Apply

Every proposed change passes a LIVE re-check immediately before its write —
analysis-time state is stale by apply time (measured refutations: targets
changed status mid-analysis).

```
FOR each proposed change (canonical scripts ONLY — never edit stores):
  1. Live re-check: aspirations-query.sh / fresh read of the target.
     NOTE: query projections omit most fields (only asp_id, category,
     goal_id, source, status, title) — a None for an unprojected field is
     NOT evidence; read the update echo or a full dump for field values.
     NOTE: goal id field in query output is `goal_id`. Status, title and
     description sweeps read LIVE goals only, but an id lookup falls
     through (g-115-7310): `--goal-field id <id>` answers an archived
     goal with its row (`disposition=archived`) and a goal evicted from
     a live aspiration with a 6-key tombstone (`disposition=evicted`,
     `terminal_status`, no `status` or title; rb-102121). `[]` is the
     honest unknown, not "never filed" (the census has blind lanes);
     `goal-resolve.py` is the full-store resolver. Never test
     `id in archived_census.evicted_ids`: it is a map keyed by terminal
     status, so that test reads False for every id (measured
     2026-12-20: tombstone for two evicted ids, `[]` for a never-filed
     one). `aspirations-read.sh --archive` lists archived ASPIRATIONS only.
     NOTE: a groom verdict (move-on-touch) can rehome a goal to asp-378
     under the SAME id and leave a superseded stub (outcome_note starts
     "REHOMED"), so `--goal-field id <id> --full` returns TWO rows, live copy
     first since g-115-13308 (older daemons: stub first). Pick by status,
     never rows[0] (rb-13077; 5 false FAILs).
  2. Closure guards: before any skip/expire/retire run
     `bash core/scripts/sprint-closure-guard.sh --action <skip|expire|retire> --goal <id>`
     (repeatable) and write only an ALLOW. It refuses an in-progress,
     terminal, absent or two-live-row target, one named in a live goal's
     blocked_by (guard-1690), and a recurring goal not retired as
     recurring=false + status=expired + outcome_note (guard-1031). Exit 3: unread.
  3. Write via aspirations-update-goal.sh / aspirations-add-goal.sh /
     aspirations-update.sh / agent-aspirations-update.sh. After add-goal,
     re-query the REAL id via --title-contains (never parse ids out of
     echoed descriptions). After routing writes, read back intended_agent.
  4. Ledger EVERY write (OK/FAIL + note) to a JSONL in the session scratch
     dir (agents/<agent>/temp/scratch/<SID>/). Retry lock-contention
     FAILs once; document unresolved FAILs in the plan.
  5. Every closure's outcome_note names where the work lives now, is
     written in the SAME apply step as the status change, and is read back
     from the record: a ledger note is not a store note, and a closure with
     no outcome_note in the store fails this phase (guard-2852: the note,
     not the status field, is the account a later reader believes).
```

## Phase 5: Publish

```
1. PLAN-VS-STORE CONSISTENCY CHECK (BEFORE publishing). Write every goal the
   plan names as a top item, with the fields the plan states for it, to a JSON
   list in the session scratch dir, e.g.
   [{"goal": "g-12-3", "priority": "HIGH", "intended_agent": "alpha"}], and,
   after the delay guard-7724 names (past the cache TTL and one later daemon
   write), run:
   Bash: bash core/scripts/sprint-plan-store-check.sh --plan <that file>
   It re-reads each goal with --full and fails a named field that reads
   otherwise and a live defer_reason (the selector offers a goal whose hold
   passed 120 h, so a pick is judged by its store row; 2 of 15 failed on
   2026-11-24). This is the read of the Phase 4 writes that counts: a stale
   whole-body write can put the pre-write segment back minutes later
   (g-378-13859). Fix or re-plan every line not OK, and report it as FAIL.
   Exit 3: a goal was not read; read it by hand, never as a pass.

2. Decisions board (required outcome of the recurring goal). The post OPENS
   with the FLOW LEDGER line from Phase 1 step 4, verbatim, as its first line
   (the board's subject), then step 5's world ledger lines, if any, then the
   dated plan:
   Bash: printf '%s' "<the FLOW LEDGER line, verbatim>
   <each world ledger line, verbatim>

   Sprint planning YYYY-MM-DD: <tallies + verdicts>

   <D-verdicts, apply tallies, per-agent top 2-3 for ~3 days>" | bash core/scripts/board-post.sh --channel decisions --tags sprint-planning
   # Message TEXT on stdin (first line = subject); no --subject/--text flag and
   # NO JSON payload form — the script's json-body guard REFUSES one
   # (guard-1036/guard-1531; the prior JSON-shaped example here failed rc=1 on
   # 2026-09-11 and cost the run a turn).
   # NOT SWEPT section (required when any lane was skipped): one line per
   # lane. Name its population ONLY by the producing tool's own category
   # keys and total, copied from its output after opening one record of
   # each category (`by_category {a: 62, b: 14}` of `total 76`), never by
   # your own word ("identical", "stale"): the next firing inherits the
   # word, not the evidence (guard-5259, rb-8611).

3. Coordination heads-up when writes touched other agents' lanes or claims:
   what closed, what moved, what each agent should pick up next. Routing
   moves the fleet via intended_agent — a board post alone routes nothing
   (rb-7368); post the heads-up AND make the field writes.

4. Escalate only genuine human decisions: pending-questions entries or
   participants:[user] goals with user_leg_scope, batched into the plan's
   "needs you" list — never a blocking ask.

5. Every ~10th firing (recurring-goal counter): widen into the full
   portfolio-shape briefing. Notify the user about the sprint plan.
   (Check world/forged-skills.yaml for a skill whose triggers match
   "notify the user" and invoke it with a short subject and message. If no
   matching skill is registered, fall back to a `participants: [agent, user]`
   goal via aspirations-add-goal.sh. Never block on notification failure.)

6. User-invoked sessions: optionally publish the plan as an artifact
   (utilitarian treatment; stats band, directive verdicts, what-changed,
   per-agent queues, needs-you list, risks, provenance).
Bash: echo "sprint-planning phase complete"
```

## Phase 6: Self-Review (fresh eyes before signing off)

Re-probe the riskiest write classes from LIVE state (not the ledger, not
memory): closures vs live blocked_by references; recurring shapes on
anything expired; team-state in_flight vs closed set (never close under a
live claim); spot-read patched fields. Fix what the probes falsify, then
re-run the Phase 5.1 consistency check. This phase exists because the
formalizing session's own review caught its plan/store contradiction only
here.

## Scale & Cadence Rules

- Standard mode is BOUNDED: lanes cap their candidate lists, the vantage
  probe reads top-20 per agent, and un-swept remainder is named in the plan.
- The recurring goal (world queue, asp-353 lineage) fires this skill in
  standard mode. Interval management belongs to the recurring goal's fields,
  not this skill.
- A lane skipped for time is named in the plan WITH its count (Phase 5
  step 2 says how) and leads the next firing; a lane skipped twice running
  is itself the finding (reclaim-routed-work.md rule 6). When a worker
  agent runs the pass, its brief carries guard-6395 and the Phase 4 write
  rules, and the caller re-reads every closure from the store (guard-6737).
- Depth escalation (--ultra) is a USER decision per the Workflow opt-in
  policy. When the backlog has visibly drifted (dup candidates > ~50,
  directive defeated, portfolio inversion), SAY SO in the plan and suggest
  the user run `/sprint-planning --ultra`.

## Anti-patterns

- Applying analysis-time conclusions without the live re-check (the measured
  ~10% refutation rate is the cost of skipping it)
- Closing a goal referenced by a live blocked_by, or under a live claim
- Parsing new-goal ids from add-goal's echoed description text
- Treating a query projection's missing field as a field value
- Auto-dropping the user participant on a fuzzy match
- Publishing a plan whose named priorities don't match store state
- Passing --ultra from an agent-initiated run
- A "sprint" that only reports: at least one concrete queue action, or an
  explicit no-change rationale, every firing

## Chaining

- **Called by**: User (`/sprint-planning`), recurring sprint-planning goal
  (standard mode), `/respond` (sprint-planning directive routing)
- **Calls**: `Skill(backlog-report)`; scripts: `load-aspirations-compact.sh`,
  `goal-selector.sh`, `priority-dashboard.sh`, `team-state-read.sh`,
  `liveness-check.sh`, `aspirations-query.sh`, `aspirations-update-goal.sh`,
  `aspirations-add-goal.sh`, `aspirations-update.sh`,
  `agent-aspirations-update.sh`,
  `audit-user-to-agent.sh`, `audit-deferred-defers.sh`,
  `goal-flow-report.py`, `board-post.sh`
- **Modifies**: world + agent aspiration queues (via scripts), pending
  questions, decisions/coordination boards, session-scratch ledger

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call,
not text. When called mid-loop, the terminal action is the Phase 5 board
post (or the ledger-append Bash call when no post was warranted). Never end
with a text summary of the plan.
