---
name: prime
description: "Primes the agent's active context by loading accumulated knowledge: self.md identity, world/program.md shared purpose, a bounded 100%-coverage guardrail index (expanded in full on demand), a bounded recency slice of the reasoning bank, category-specific tree nodes (top in-progress and HIGH-priority pending goal categories), recent coordination-board messages, and cross-agent musings. Use whenever a session starts in any mode, when /boot hands off to the aspirations loop, or when switching agents — without priming, the agent answers domain questions from amnesia. Internal sub-skill."
user-invocable: false
triggers:
  - "/prime"
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
  known_pitfalls: []
  reconsolidation_trigger: "After 10 invocations with declining success rate, trigger skill review"
conventions: [tree-retrieval, reasoning-guardrails, pattern-signatures]
minimum_mode: internal
revision_id: "skill-bootstrap-prime-eaa5b6"
previous_revision_id: null
---

# /prime — Context Priming Engine

Loads the agent's accumulated knowledge into active context so that conversations
and goal execution start with domain awareness rather than amnesia.

**Internal skill**: called by boot (RUNNING state) and session start protocol (any mode).
Not user-invocable — users enter persona to prime automatically.

**Key design**: Boot loads the MAP (indexes, summaries). Prime loads the TERRITORY
(actual tree node content, reasoning bank entries, guardrail details). Together they
give the agent full domain awareness.

## Sub-commands

```
/prime                    — Auto-detect context and prime broadly
/prime --category <cat>   — Prime a single category at deep depth
```

## Phase 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Phase 0.5: Agent Mode Detection

```
# Capture the state check's output FIRST so the IF clause below
# unambiguously refers to it (G3, 2026-05-20). The validate-paths.sh
# call between this and the IF emits multi-line "L3 PATH VALIDATOR"
# text — without naming the variable, a future editor could misread
# the IF as checking validate-paths' output.
Bash: state=$(bash core/scripts/session-state-get.sh); echo "state=$state"
# The trailing echo (H1, 2026-05-20) makes the captured value visible to the
# LLM in the Bash tool's stdout. Without it, the assignment writes to a bash
# subshell variable that dies when bash exits — zero stdout — and the IF
# clause below has no value to compare. Sibling skills use bare `var=$(cmd)`
# as pseudocode convention; /prime's NO_AGENT branch is critical enough to
# warrant explicit echo.

# L3 PATH DEFENSE (g-115-35) — verify local-paths.conf points at paths that
# exist and are writable BEFORE any tree/meta read or write. Fail-open:
# prints WARN on mismatch but never blocks loop entry. Enforcement belongs
# to L1 (write-time hook) and L2 (permission gate).
Bash: validate-paths.sh

# LANE-PIN REVIEW SURFACE (g-115-5901) — sibling of the L3 defense above: a
# fail-open startup advisory that prints and never blocks. A lane pin is a
# durable USER-DIRECTED restriction on this agent's entire work surface; its
# `review_by` column says when a human should LOOK at it again, not when it
# stops binding. Past that date this prints "still enforced — confirm or
# retire" and keeps printing every startup until a human edits the registry row.
#
# The pin is NOT weakened by a lapsed date and the claim gate never consults
# this — a hard expiry would silently hand the agent back a surface the user
# deliberately took away. Before this existed the `expires` column was parsed
# into a field NO caller anywhere in the tree ever read, so a pin could sit
# unexamined forever and the dead field terminated the audit that would have
# found it. Silent when no pin covers this agent, or when none is past due.
Bash: lane-pin-review.sh

IF state == "NO_AGENT":
  → World-only priming mode. Skip all agent-specific steps.
  → Bash: world-cat.sh program.md  # The Program — shared purpose
  → Bash: world-cat.sh knowledge/tree/_tree.yaml  # collective knowledge overview
  → Bash: guardrail-manifest.sh (shared safety rules — id manifest, 100%
    coverage; same budget + expansion rules as Phase 2 item 3)
  → Bash: reasoning-bank-read.sh --recent (shared lessons — bounded; see Phase 2 item 4)
  → Display:
    ═══ WORLD PRIME (no agent) ═══
    PROGRAM: [contents of world/program.md]
    KNOWLEDGE: [tree summary]
    GUARDRAILS: [count] active
    REASONING: [count] active
    ════════════════════════════════
  → Output: "Primed in world-only mode. No agent identity active."
  → DONE (skip all remaining phases)
```

## Phase 1: Detect Context & Build Category List

```
1. Reuse the `state` variable captured in Phase 0.5 (G3, 2026-05-20 —
   was a duplicate `session-state-get.sh` call; the value cannot change
   between Phase 0.5 and here, so re-reading was wasted work):
   - UNINITIALIZED: output "Nothing to prime — run /start first." → STOP
   - IDLE or RUNNING: PROCEED

2. IF --category <cat> argument provided:
     Set categories = [{name: <cat>, depth: "deep"}]
     SKIP to Phase 2

3. Read agents/<agent>/self.md → extract domain identity (for display in Phase 4)
   IF missing: self_summary = "Not configured"

4. Bash: prime-categories.sh --state {state} --json
   → categories = result.categories ({name, depth}), in tier order. Tier 1
     (medium): profile focus, then in-progress goal categories. Tier 2
     (shallow): HIGH pending goal and active hypothesis categories. Highest
     tier wins; caps: IDLE 3 medium, RUNNING 3 medium + 2 shallow. Reads the
     FULL compact, not the bounded summary. Show result.warnings in Phase 4.
```

## Phase 2: Load Domain-Agnostic Stores (Always)

Self, the Program, and beliefs are small and load unconditionally. The two JSONL
stores — guardrails and the reasoning bank — are not: each loads to an explicit
token budget below, as a bounded index plus on-demand expansion, never in full.

```
1. Read agents/<agent>/self.md → full content
   Display:
   ═══ SELF ══════════════════════════════════════
   {agents/<agent>/self.md body content after YAML front matter}

2. Bash: world-cat.sh program.md  # full content (if non-empty)
   IF non-empty:
     Display:
     ═══ THE PROGRAM ════════════════════════════════
     {world/program.md content}
   IF empty or missing: skip silently

# Rationale (WHY bounded, and why not a ranked slice): core/config/rationale/prime-store-load-budget.md

3. Guardrails — bounded INDEX, then expand on demand. Budget ~40k tokens.
   `--active` is not an option: it is larger than the whole context window.
   - Bash: guardrail-manifest.sh → ids grouped by category, covering 100% of
     active guardrails, prefixed (since 2026-08-20, g-115-6965) by every
     severity=CRITICAL rule IN FULL, inside the budget. It replaced
     `--summary`, which remains correct for callers that want the truncated text.
   - The id rollup carries NO truncated rule text, so guard-1421 holds by
     construction: nothing is half-shown (CRITICAL entries arrive whole).
   - Before acting inside a guardrail's trigger zone, expand it IN FULL:
     `guardrails-read.sh --id guard-NNN`, or `--category <cat>` for a whole lane.
   - The always-load core is identified by the explicit `severity` marker —
     NEVER by a utilization count (guard-841 / rb-1824: times_active is
     cumulative, so passive always-on rails read healthy-HIGH and a count
     threshold would drop exactly the wrong entries). Canonical case: UPPER
     (g-115-3573). The manifest REALIZES the tier (g-115-6965): every
     severity=CRITICAL rule rides above the rollup whole (15 of 4,198
     active, 2026-08-20; the fetch degrades fail-open to the plain
     manifest). Severity stays ADDITIVE, never a selector — the id manifest
     remains the 100%-coverage floor; never substitute a ranked slice.
   - The admission rule for the CRITICAL always-load tier (both clauses: the
     harm outlives the loop, AND the trigger zone is not self-announcing) is
     `core/config/rationale/prime-store-load-budget.md` → "The CRITICAL
     admission rule". Read it before rating any guardrail's severity; do not
     re-derive a bar per rater.

4. Reasoning bank — bounded recency index; relevance arrives in Phase 3.
   Budget ~9k tokens. Neither `--active` nor `--universal` is an option:
   `--universal` is 79% of the store, so it was never a budget.
   - Bash: reasoning-bank-read.sh --recent → **10 entries, 42 KB (~12k tokens)**,
     full bodies (re-measured 2026-08-11; history in the rationale file above).
     `--recent N` widens it (verified 3→3, 25→25). A mistyped flag is now
     REFUSED loudly at exit 2 (g-115-4428, fixed 2026-08-20 — formerly
     swallowed rc=0), and a BOUNDED-LOAD stderr warning fires past 8192 B/entry.
   - Category-relevant entries load in Phase 3 via
     `retrieve.sh --category {cat} --depth {tier_depth}` (DEPTH_LIMITS:
     shallow 15 / medium 30 / deep 50) — the existing budgeted path.
   - Expand on demand: `--id`, `--tag`, `--category`.
   - This does NOT preserve the old universal-set guarantee (every framework/any
     lesson present at prime time); that guarantee was unbuyable at ~2.7M tokens.
     Cross-domain lessons now arrive via the recency window plus Phase 3
     category retrieval. See `memory-pipeline.yaml` → `reasoning_bank_routing`.
   - `--universal --summary` does NOT compose: `--universal` wins silently and
     returns the full ~2.7M-token load, not an index (verified 2026-07-27).

4.5. Bash: bash core/scripts/commons-primer.sh show  # this env's commons primer, first 10 goals here only

5. (beliefs.yaml retired, g-395-10 — skip)

5.4. Bash: `[ -f agents/<agent>/session/recovery-notice ] && cat agents/<agent>/session/recovery-notice && rm -f agents/<agent>/session/recovery-notice || true`
   → Crashed-runner auto-recovery notice written by `recovery-gate.sh` on
     SessionStart when ALL of: state=RUNNING, heartbeat stale, runner PID dead,
     no stop-requested, no active background job. The gate cleared session
     state to IDLE and recorded the cause; surface that cause in the PRIMED
     output (Phase 4) so the user knows what happened, then delete the file
     so subsequent /prime calls don't re-surface it.
   IF file missing: skip silently. (Stash captured contents for Phase 4.)

5.45. Bash: team-state-sync-blockers.sh
   → Drift guard for critical_blockers snapshot. Reads each
     critical_blockers[].goal_id and removes entries whose goal status
     (resolved across world + agent, live + archive aspiration files) is
     one of {completed, archived, skipped, expired}. Idempotent. Prevents
     both agents from inheriting a stale blocker list on prime and spinning
     up false "waiting on user" narratives.
     Fail-open: missing team-state.yaml skips silently.

5.5. Bash: team-state-read.sh --json
   → Live cross-agent snapshot. Stash partner.in_flight (goal_id, title,
     claimed_at, phase) and partner.last_active for Phase 4 display.
     The board claims (step 6 below) are the audit trail; this is the
     live snapshot — see coordination.md "Single source of truth".
   IF file missing: skip silently

5.55. Bash: bash core/scripts/mirror-health.sh
   → Own-cloud mirror-wedge visibility (g-115-2549, display-only). Exit 0
     (healthy): stash nothing. Exit 1 (WEDGED, or PULL-FAILING g-115-11323):
     stash the printed file list and surface a warning line in Phase 4
     output — this box serves stale world reads for those files until
     repaired (a wedge: /reconcile-owncloud-conflicts; the watchdog
     MirrorWedgeProbe files it; /prime only displays). Exit 2 (unknown —
     sweep not running / not own-cloud): stash the one-line reason, display
     at most one dim note. Advisory: never block priming on any exit code.

5.5a. Bash: bash core/scripts/prime-signal-lines.sh
   → E11 + step 9 in one read (run it here; Phase 4 prints its lines verbatim).
     Cross-agent pending encodings: the coordination channel's `encoding` posts
     of the last 30m by other agents, each marked read (`--mark-read`, g-304-03),
     one "{author} → {node_key} ({N}m ago)" line each (node_key = the post's
     first tag, the convention for its target node). Also the Boredom line (step 9).
     Time window matches T23's coordination check (30m) — pending after
     that is staler than the deferral logic considers and shouldn't
     block prime. Phase 4 displays these so a fresh session knows not
     to immediately encode the same target.
   IF empty: stash pending_encodings = []. Phase 4 omits the section.

5.5b. Bash: bash core/scripts/prime-pending-triggers.sh
   → Findings-channel insight_triggers (posts tagged `requires_action_by:<agent>`
     + `action_type:<verb>`) past the 1h grace window and not yet converted to
     goals: the "what will fire next sweep tick" view (the recurring sweep
     g-115-754 converts them at 6h cadence). It runs the sweep with --dry-run
     (never writes) and prints only `pending`: sorted by severity (invalidates >
     constrains > enables > informs), top 3, each {author, target, action,
     severity, msg_id, age_h}, with pending_count.
     Stash for Phase 4: pending_triggers = its `pending`.
   IF empty, `skipped` or `error`: stash pending_triggers = []. Phase 4 omits the section.

6. Bash: bash core/scripts/prime-board-lines.sh
   → Steps 7, 8 and 10 folded in: the script makes, in this order,
     `board-read.sh --channel coordination --since 2h --json --mark-read`,
     `board-read.sh --channel general --since 24h --tag forge --mark-read`,
     `board-read.sh --channel reasoning --since 24h --json --mark-read`,
     `insights-read.sh --count` and `insights-read.sh --newest 5 --brief`, and
     prints up to four blocks: Coordination (2h) (one line per post, typed posts
     as "{author} is working on {goal_id}" and the like), Forge (24h), Recent
     musings (last 10) and Recent insights. A block with nothing in it is not
     printed; a read that failed prints "<section>: not read (<reason>)", never
     an empty block or a zero. It marks the displayed coordination, forge and
     reasoning posts read (g-304-03) and never marks an insight processed.
     Read-always, write-voluntary: board.md "Casual Reasoning Channel".
     Stash for Phase 4: its output.

9. (read in 5.5a) Boredom: the anti-drift counters mutated in aspirations loop
   Phase 4.1 (`core/config/aspirations-loop-digest.md` §Signal Mutation Blocks A/C):
   routine_streaks[goal_id] auto-flips outcome_class=deep at 5;
   signals.routine_streak_global auto-flips at `recurring.routine_streak_global_ceiling`
   (core/config/aspirations.yaml, 5). The script reads the on-disk `signals`
   sub-slot (not `session_signals`) and counted_goals_this_session (the list;
   goals_completed_this_session is an int counter).
   IF wm-read returns "null" (no prior loop_state — IDLE session, fresh start, or
   first iteration): stash all zeros. Phase 4 will omit the Boredom line.

11. Bash: peer-surface.sh
    → THIS WORLD IS NOT ALONE. Peer deployments are registered in
      `core/config/environments/*.yaml`, and a peer can post to this world's
      board continuously (one has since 2026-06-02). Every other
      store /prime loads describes this world only, so without this read the
      PRIMED summary is a complete-looking picture of a world the agent has no
      reason to believe has neighbours — and an agent that primes into a
      solitary world never thinks to cross (g-115-3927).
    Emits 2-4 lines: peer count + each peer's storage backend, inbound volume
      over 7d broken down by deployment and channel, and the pointer to
      `peer-board-post.sh` + `core/config/conventions/cross-deployment-channel.md`.
    Cost ~1.5s warm (two bounded board reads). FAIL-OPEN by contract — it exits
      0 on every error path and never gates loop entry.
    Use the emitted lines VERBATIM — do NOT re-derive these counts inline. The
      script exists because all three ways to get this wrong return a plausible
      number instead of an error: `board-read.sh --json` emits JSONL and not an
      array (a `json.load` returns zero rows, which reads as "no peers"); the
      `cross-deployment` tag has ZERO installed base, so filtering by it reports
      an empty channel over real traffic; and "author not in the local roster"
      over-counts, because some local posts carry a goal-title fragment in the
      author field. See `core/scripts/peer_surface.py` for the measurements.
    Stash for Phase 4: peer_lines = the script's stdout lines.
    IF the script emits nothing at all: Phase 4 omits the block.
```

## Phase 3: Load Category-Specific Knowledge

For each category from Phase 1 (in tier order, respecting budget):

```
1. Bash: session-mode-get.sh → if "reader", add --read-only flag below
   Bash: retrieve.sh --category {cat} --depth {tier_depth} [--read-only]
   → Returns JSON with: tree_nodes, reasoning_bank, guardrails,
     pattern_signatures, experiences, beliefs, experiential_index

   Counters move only in autonomous mode, only for a retrieval with a goal
   (--goal, or a reducer's live in-flight goal). These loads pass none: on a
   worker Body, or with nothing in flight, nothing counts (read_only).

2. From the result, extract and display:
   - Tree nodes loaded (count + capability levels)
   - Pattern signatures matched (count)
   - Experiences matched (count)

3. IF no categories were identified (empty list):
   Output: "No category-specific context to load."
   (Domain-agnostic stores from Phase 2 are still loaded)
```

## Phase 4: Output Priming Summary

```
═══ PRIMED ════════════════════════════════════
{IF recovery-notice was present in step 5.4, render this line FIRST inside the
 PRIMED block (above Self) so the user sees crash recovery before anything else):
"⚠ Recovered: {recovery-notice contents (one line)}"}
Self: {one-line Self summary from agents/<agent>/self.md}
Program: {one-line summary from world/program.md, or "not set"}
Focus: {focus directive from agents/<agent>/profile.yaml, or "none set"}
State: {IDLE | RUNNING}
Domains loaded:
  - {category}: {N} nodes at {depth}, capability: {level}
  - {category}: {N} nodes at {depth}, capability: {level}
Guardrails: {count} active
Reasoning: {count} entries
Patterns: {count} signatures
Beliefs: {count} active
{Boredom line from step 5.5a, verbatim; the script omits it on a clean streak state}
Partner ({partner-name}): {if in_flight: "in_flight {goal_id} '{title[:40]}' phase={phase} ({Nm/h} ago)" else: "no in_flight"} | last_active {Nm/h ago}
{Peers block (step 11) — render peer_lines VERBATIM, one per line, unindented.
 OMIT the block ONLY when step 11 emitted nothing at all. Do NOT omit it on a
 quiet window: the script deliberately prints "channel is live but quiet this
 window" rather than a zero, because a suppressed line and an absent channel
 are indistinguishable to the reader — and that ambiguity is the whole defect
 this block exists to close. Sits directly under Partner by design: Partner is
 the local fleet, Peers is the same question asked across deployments.
 Typical shape:
   "Peers: 3 registered (acme-mind:local, local:local, widget-mind:local) | self=my-mind:own-cloud"
   "Inbound (7d): 34 posts from acme-mind [coordination 17, findings 17]"
   "Cross via core/scripts/peer-board-post.sh (convention: core/config/conventions/cross-deployment-channel.md)"}
{Pending encodings block from step 5.5a, verbatim (omitted when empty).
 E11: signals that a partner recently posted encoding intent. Treat as a
 soft hint to avoid encoding to the same node this iteration — T23's own
 coordination check at write-time is the hard gate.}
{Pending insight triggers (cross-agent) — OMIT block when pending_triggers is empty.
 Otherwise render:
   "Pending insight triggers (cross-agent, next sweep tick):"
   one line per entry (top 3, severity-sorted):
     "  {author} → {target} {action} [{severity}] ({age_h}h ago, {msg_id})"
 Recurring goal g-115-754 (1h cadence) converts these on the next tick.
 Display is informational — agent need not act preemptively.}
{Step 6's "Recent musings (cross-agent, 24h)" and "Recent insights" blocks (or
 their "not read" lines), verbatim. Prime never flips processed=true here.}
═══════════════════════════════════════════════

IF IDLE state:
  "Context loaded. Ask me anything about {comma-separated domain list}."

IF RUNNING state:
  (no additional output — boot continues to next step)

IF no world/ data exists (fresh install, no aspirations):
  "Primed with empty state. Run /start to begin building knowledge."
Bash: echo "prime phase documented"
```

## Invocation Rules

- Does NOT require a session snapshot — reads data stores directly via scripts
- Does NOT modify agent-state, working-memory, handoff, or any state files
- When called from boot: runs after Step 2.5 (snapshot exists for navigation)
- For auto-continuation, boot passes `--category {goal_category}`

## Chaining

- **Called by**: `/boot` (Step 2.7 full, Step 8.5 continuation), session start protocol (reader/assistant modes)
- **Calls**: `retrieve.sh`, `guardrails-read.sh`, `reasoning-bank-read.sh`, `aspirations-read.sh` (read-only), `pipeline-read.sh` (read-only), `wm-read.sh` (loop_state observability — read-only), `prime-board-lines.sh` (board reads; `insights-read.sh` read-only, never marks processed)
- **Does NOT call**: `/boot`, `/aspirations`, `/respond`, or any other skill
- **Does NOT modify**: agent-state, working-memory, handoff, or any state files

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is the last `retrieve.sh` or `prime-board-lines.sh` call. When /prime
is called from boot during RUNNING state, never end with a text summary — control
returns to boot which then hands off to /aspirations.
