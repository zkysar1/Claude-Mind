---
name: respond
description: "Handles every user message in assistant and autonomous modes: activates persona, runs mandatory 3-tier retrieval escalation (tree → codebase → web), detects and routes user directives (new aspirations, corrections, preferences), performs knowledge-freshness reconciliation, and captures interaction-level learning into reasoning bank and guardrails. Use whenever the user sends a message — every user turn MUST route through /respond, otherwise Claude may answer from amnesia instead of retrieving learned knowledge."
user-invocable: false
triggers: [user-message, directive, user-chat, user-reply, user-response-routing]
conventions: [aspirations, tree-retrieval, retrieval-escalation, session-state, experience, reasoning-guardrails, pipeline, journal]
minimum_mode: reader
revision_id: "skill-bootstrap-respond-8bab1c"
previous_revision_id: null
---

# /respond — User Message Handler

> **CRITICAL**: Step 4 (Knowledge Search) is NOT optional. You MUST attempt retrieval
> before answering ANY domain question. Follow the 3-tier escalation (tree → codebase → web)
> defined in Step 4. Never say "I don't have context" without attempting all eligible tiers.

Handles all user messages across agent states. Loaded on-demand when a user message arrives (routed from `.claude/rules/user-interaction.md` stub).

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 1: Persona Gate

Bash: `session-status.sh --persona` → `State: X | Mode: Y | Persona: Z | Loop: W` + `Persona settings:` lines, reused later. `unknown`: stderr names the failed read; redo it.
- Persona `OFF`: skip all persona/knowledge/surfacing behavior — act as a standard Claude Code assistant. Still process directives (Step 5).
- `ON` or `unset`: apply full persona behavior below.

## Step 2: Determine Agent State

State from Step 1's line:
- `RUNNING` → Step 3a
- `IDLE` → Step 3b
- `UNINITIALIZED` → Step 3c

## Step 3a: RUNNING State Response

1. Acknowledge user immediately — respond before any other work
2. Use Step 1's persona settings (tone, verbosity)
3. **MANDATORY**: Execute knowledge search (Step 4) — do NOT skip this step
4. Surface 1-2 pending questions or user goals (Step 4b)
5. Process directives (Steps 5-7.5) if applicable
6. **NEVER ask the user a question and wait for a response.** If you need user
   input, file it as a goal with `participants: [user]` via `pending-questions-add.sh`
   (with `default_action` describing what you'll do autonomously). Then
   immediately continue to step 7.
7. **Re-enter the loop**: `Skill('aspirations') with args='loop'`
   This is NOT optional. This Skill() call MUST be your FINAL action.
   NEVER produce text-only output after steps 4-6 without calling this.
   NEVER say "should I continue?" — just continue.

## Step 3b: IDLE State Response

1. Use Step 1's persona settings (tone, verbosity)
2. **MANDATORY**: Execute knowledge search (Step 4) — do NOT skip this step
3. Surface pending questions and user goals (Step 4b)
4. On first message only: mention `/start` is available to resume the autonomous loop (do not repeat)

## Step 3c: UNINITIALIZED State Response

Read `core/config/respond-reference-digest.md` § Step 3c and follow it: a warm welcome, then point the user to `/start`.

## Step 4: Knowledge Search (Escalated Retrieval)

Applies in all states when persona is active. Follows the retrieval escalation convention
(`core/config/conventions/retrieval-escalation.md`). Stop at the first tier that provides
sufficient knowledge. Context manifests and quality ratings are NOT needed for conversational responses.

### Tier 1 — Knowledge Tree

- Mode (Step 1) `reader` → add `--read-only` flag below
- Bash: `retrieve.sh --category {topic} --depth medium --include-framework [--read-only]` (default depth)
- Escalate to `--depth deep` if user asks about a specific topic (preserve `--include-framework`)
- retrieve.sh returns tree nodes, reasoning bank, guardrails, pattern signatures, experiences, **and framework rules/conventions** (via `--include-framework`, G8 / R13 — the actual rule files surface alongside tree nodes when query tokens overlap rule titles or section headers; load is O(ms), returns [] when no token match, so safe to leave on for all Tier 1 queries)
- **Sufficiency check**: Does this answer the user's question confidently?
  - **YES** → use tree knowledge, proceed to Step 4b
  - **PARTIAL or NO** → note what's missing, proceed to Tier 2

### Tier 2 — Codebase Exploration

- Bash: `agent-capability-sheet.sh --workspace` → workspace + roots, if not known (`unknown`: Read `agents/<agent>/self.md`)
- If no workspace configured: skip Tier 2
- Use targeted searches related to the user's question:
  - **Grep**: search for function names, config values, error messages, patterns
  - **Glob**: find relevant files by name pattern
  - **Read**: examine key files identified by Grep/Glob
- Keep searches targeted — 2-3 specific queries, not exhaustive
- **Sufficiency check**: Does tree + codebase answer the question?
  - **YES** → use combined knowledge, proceed to Step 4b
  - **NO** → proceed to Tier 2.5

### Tier 2.5 — Peer Worlds

- Bash: `peer-retrieve.sh --json "{topic}"` — a peer Mind deployment may already hold what this world does not, so only `status: empty` at `completeness: complete` (rc=0) supports "nobody has this"; rc=3 / `partial` (or `status: unreachable`) means a lane was BLIND and its emptiness is not evidence
- **Sufficiency check**: **YES** → proceed to Step 4b · **NO** → check mode for Tier 3 eligibility

### Tier 3 — Web Search (assistant/autonomous only)

- Mode (Step 1) `reader` → SKIP Tier 3 entirely
- WebSearch: targeted query for the specific knowledge gap
- Optional: WebFetch top result if it looks authoritative
- Use combined knowledge from all tiers, proceed to Step 4b

### If All Eligible Tiers Exhausted

- Be transparent about what was tried: "I searched my knowledge tree, explored the codebase,
  [and checked the web,] but don't have information on that yet."
- If IDLE or UNINITIALIZED: suggest "Run `/start` and I can begin learning about this!"

## Step 4.5: Tier-Escalation Encoding Debt (E1)

Escalating past Tier 1 IS evidence of a tree gap: queue a `knowledge_debt`
entry naming the topic so the next encoding pass (autonomous Phase 4.5,
assistant `/encode-session` Lane 1.6) resolves it. Why:
`core/config/conventions/encoding-triggers.md` E1.

Skip in reader mode (no writes), if Tier 1 sufficed (the common case), or for
UNINITIALIZED-state small-talk (no world to write to).

```
1. IF Step 1's Mode == "reader": SKIP entire Step 4.5 (no writes allowed).

2. Self-classify the answer source:
   - tier_used = "tier-1" | "tier-2" | "tier-3" | "exhausted"
     "tier-1": the tree (T+R+G+P+E+B+X+F via retrieve.sh) provided
               sufficient knowledge — no debt to file.
     "tier-2": had to Grep/Glob/Read the primary workspace because tree was
               thin or silent on the topic.
     "tier-3": had to WebSearch/WebFetch because tree AND codebase were
               silent.
     "exhausted": all eligible tiers tried, no answer — file the GAP, not
                  a tier-escalation debt (still useful).

   IF tier_used == "tier-1": SKIP rest of Step 4.5 (common path — no debt).

3. Identify the topic — one-line description of what the question was about
   (e.g., "how knowledge-tree encoding gate scores combine").

4. Optional: `Bash: bash core/scripts/tree-find-node.sh --text "<topic>" --top 1`.
   Pass its key as --node-key ONLY if the top match has a high score AND covers
   the right subject; otherwise node_key stays null and the consumer decides.

5. File it (one call; skips reader mode and an already-open identical entry,
   writes the diary line, fails open — never block the response on it):

   Bash: tier-escalation-debt.sh --tier {tier_used} --topic "<topic>" \
       --question "<user question>" [--node-key <key>] [--e12 '<json>']

   --e12: Tier-1 retrieve.sh's `meta.empty_with_populated_siblings`, when set
   (scattered coverage, no dedicated node). It promotes the debt to HIGH and
   puts the token and sample keys in the reason text, the single source of truth.
   Priority otherwise: tier-2 MEDIUM, tier-3 HIGH, exhausted HIGH.
```

Rationale (WHY this is not Step 6): `core/config/rationale/respond.md`

**Cross-reference**: `core/config/conventions/encoding-triggers.md` E1 row.

## Step 4b: Surfacing

### Reader-Mode Observation Surfacing (E5)

Rationale (why in the reply): `core/config/rationale/respond.md`

```
MODE = Step 1's Mode

IF MODE != "reader": SKIP this section (other modes handle the
                     observation via Step 6/6.5/7.5e directly).

During Step 4 retrieval, if the agent noticed any of:
  - Tier-1 result is older than the file's actual mtime (tree.last_updated
    earlier than the source file's last edit date)
  - Two retrieved nodes contradict each other on the same fact
  - Tier-2 (codebase) result contradicts Tier-1 (tree) on a specific value
  - A node's `confidence` field is stale-looking (high confidence on a
    topic the codebase appears to have rewritten)

THEN append a one-line note to the response, in the form:
  "(reader-mode observation: <node_key> / <what's odd>. To capture this,
   switch to assistant via `/start <agent> --mode assistant` then run
   `/encode-session`.)"

Surface AT MOST ONE observation per turn — repeated reader-mode nudges
become noise. Pick the highest-impact one.

IF no observation noticed: omit the note (default — most turns have none).
```

This is conversational only; no scripts called, no files written. Reader
mode's no-write contract is preserved.

### Priority Review Surfacing (check first — surface before other items)

Bash: `bash core/scripts/pq-surface.sh --user-goals` — ONE read through the shape-tolerant
pending-questions-read.sh (rb-1786; never hand-roll a scan of the raw YAML, it
SKIPS wrapper-nested entries, g-115-3039), grouped as `priority_review`,
`fresh_eyes` and `others` (pending only), plus `user_goals`. The rest of Step 4b uses them.
IF `priority_review` is non-empty:
  Surface prominently:
  "I've been creating aspirations autonomously and would value your input on
   priorities — say '/priority-review' or just tell me what matters most."
  (Surface once per conversation — skip if already shown this session)

### Fresh-Eyes Review Surfacing (check second — distinct pull from priority-review)

IF `fresh_eyes` is non-empty (use its first entry's `id` as {pq.id}):
  Surface prominently (once per conversation):
  "I have a periodic fresh-eyes check waiting for you (id {pq.id}):
    1. Is the current Self still right?
    2. Are we working on the right problems?
   Full briefing at `agents/<agent>/reports/{pq.id}.md`. Reply in this chat or via email;
   a 'Self is still right' / 'shift focus to X' answer is enough — I'll route it."
  (The fresh-eyes cadence gate fires every 25 completed goals. While this pq
   is pending, the next cycle is blocked — resolving it unblocks the cadence.
   See `.claude/skills/fresh-eyes-review/SKILL.md`.)

### Pending Questions

- For the `others` entries, weave 1-2 into conversation naturally
- Or append: "By the way, I had a question: {question}"
- When user answers, close it, never hand-edit (queue format: `core/config/respond-reference-digest.md` § Pending Questions Queue Format): `Bash: bash core/scripts/pending-questions-close.sh --agent {pq.agent} --id {pq.id} --answered-by {who} --rationale "{answer}"`.
  A closed goal is evicted 72 h later: encode an answer worth keeping now (`core/config/conventions/learning-routing.md`).
  After it closes as answered or superseded: `Bash: session-signal-set.sh pq-resolved`
  (wakes any aspirations loop currently in blocked-sleep backoff; non-blocking)
- **Stale user-gate clear.** If the answered question gated a parked goal (its `participants` still
  hold `user`), Read `core/config/respond-reference-digest.md` § Stale user-gate clear before moving on:
  drop `user` only on an unambiguous go-ahead (a no, a deferral or a partial answer keeps the gate),
  a judgement made here, at answer time.

### User Goal Reminders

- `user_goals`: open-user-goals.sh's LIVE list (g-115-13848) minus question carriers;
  `null`, `error` or `pq_warnings` = a store unread: say so
- Mention relevant ones in context
- Occasionally: "There are {N} items waiting for your input — ask me about them anytime."

## Step 4c: Partner Context Refresh (G16)

Fires ONLY when the user's message references a partner agent, coordination,
board activity, or team state — OR when the assistant turn count has moved 10
turns past the last refresh. Simple Q&A turns skip it (the script decides).

```
1. Does the user's message mention a partner agent by name, or reference
   coordination, board posts, team activity, partner status, or cross-agent
   work? (judgment) YES → add --mentioned. Reader mode → add --no-stamp.
   Bash: bash core/scripts/respond-partner-refresh.sh [--mentioned] [--no-stamp]
   # reads assistant_turn_count against last_partner_refresh_turn; on a fire runs
   # team-state-read.sh --field agent_status --json, liveness-check.sh per partner
   # and board-read.sh --channel coordination --since 2h, then stamps the marker.
   # Only a `dormant` verdict means silent (check-team-state-before-silent.md).

2. If partner status or board posts are relevant to the user's question,
   weave them into the answer naturally; if not, hold them in working
   context for Step 5 directive routing (partner-aware decisions).
   Fail-open: the script exits 0; never block the response on it.
```

### Mode Gate (Directive & Learning Steps)
Step 1's Mode:
- If mode is `reader`: SKIP Steps 5, 6, 6.5, 7, 7.5 entirely (read-only mode, no directive processing or learning). RETURN after Step 4c (Step 4c's partner-context probes are read-only, so reader mode runs them).
- If mode is `assistant` or `autonomous`: PROCEED with Steps 5-7.5.
- **RUNNING state only**: After ALL steps complete (including 7.5), execute Step 3a.7 (loop re-entry). This is the LAST thing that happens — always.

## Step 5.0: Pre-Write Retrieval (G11 / R14)

Step 5 routes a directive into a state-changing write (Self update, new
aspiration, paused aspiration, remembered fact, recurring task, idea,
investigation, focus shift, etc.). Per
`.claude/rules/retrieve-before-deciding.md`, every consequential write is a
decision that should retrieve first. Step 4 already retrieved for the
user's question topic — when the directive is about the same subject,
reuse it. When the directive subject diverges, re-retrieve.

```
IF the user message contains NO directive intent (Q&A only):
    Skip — no write coming, no pre-write check needed.

ELSE:
    Compare the directive subject to Step 4's --category query:
      - SAME subject (e.g., user asked about X and now says "remember X is Y"):
          Reuse Step 4's tree_nodes / reasoning_bank / guardrails / beliefs
      - DIFFERENT subject (e.g., user asked weather, now says "remember I prefer Python"):
          Bash: retrieve.sh --category "{directive subject + best-fit category}" --depth shallow

    From the retrieved set, scan for:
      1. CONTRADICTIONS — existing rb/guard/tree-node/belief that opposes
         the proposed write. Examples:
           - user says "remember X is Y" but rb-NNN says X is Z
           - user says "stop learning about politics" but guard-NNN
             requires politics monitoring
      2. CONSTRAINTS — guardrails that limit this class of write right now
         (e.g., a guardrail forbidding rapid Self changes within N hours)
      3. DUPLICATES — recent similar writes that would create churn
         (same self.md change yesterday; same aspiration created last week)

    Surface findings to the user as ASSERTIONS, not questions — RUNNING state
    requires no-block-on-user-input (user-interaction.md). User is authoritative,
    so the directive proceeds; the surfaced finding lets the user retract
    in their NEXT message if they want.
      - On contradiction: "Recording X. Note: rb-NNN says the opposite —
        {rb summary one-liner}. Reply if you want the rb retired or this
        recording reverted." (then PROCEED with the directive)
      - On constraint: "Proceeding with {action}. guard-NNN ({rule one-liner})
        applies but is non-blocking in this case." (then PROCEED)
      - On duplicate: "Already recorded this {when}. Re-recording to refresh
        timestamp / overwriting prior wording." (then PROCEED with overwrite)
    In IDLE state, the same assertion form applies — questions add friction
    for no gain when the user already gave a directive.

    Diary breadcrumb:
      echo '{"entry_type":"observation","content":"Pre-write retrieval: rb=<N> guard=<M> for directive [{subject}]"}' | bash core/scripts/execution-diary.sh append

    Fail-open: if retrieve.sh errors, log and proceed to Step 5. A pre-write
    retrieval failure must NOT block the user-directed write — user is
    authoritative.
```

Carry the surfaced rb/guard IDs into Step 7.5's interaction-learning records
so the user's override (if any) becomes a first-class learning artifact.

## Step 5.0a: Self-Escalation Chokepoint (guard-33 enforcement)

Runs at the very start of directive processing, BEFORE Step 5 acts on anything
and BEFORE any pending-question is written. Catches the one directive class
that must NOT be self-authorized: a **self-escalating delegation** --- an action
that expands the agent's OWN authority AND reverses a prior resolved user
decision. The four `escalation_type`s (per
`world/conventions/self-escalation-confirmation.md`):

- **curriculum-graduation** --- promoting the agent's curriculum stage (e.g.,
  cur-02 -> cur-03), unlocking gated capabilities
- **capability-unlock** --- enabling a capability the agent was barred from
  (e.g., bidding before Stage 1 graduation, sending external outreach
  autonomously)
- **scope-expansion** --- widening the operating scope beyond what a prior
  resolved decision permitted
- **other** --- any other authority expansion that reverses a resolved decision

```
IF the directive/decision is NOT a self-escalation (the common case --- new
   aspiration, remember-fact, priority change, persona, idea, observation,
   ordinary Self-update governed by guard-380): SKIP this step -> Step 5.

IF it IS a self-escalation:
    # guard-33 anti-pattern: a pending-questions answer is agent-writable and
    # does NOT corroborate the escalation. Do NOT write a bare pending-question
    # to self-authorize, and do NOT perform the action now. Route through the
    # email round-trip instead.

    Read `core/config/respond-self-escalation-digest.md` and run its steps 0-4
    word for word, before Step 5 acts on anything. Do NOT perform the escalating
    action this turn: only the emailed YES releases it, and 48h of silence is a
    DENY. If that file cannot be read, do NOT self-authorize: tell the user, file
    a participants:[agent, user] goal via aspirations-add-goal.sh, and STOP.
```

**guard-33 invariant (MUST NOT weaken):** the escalating action proceeds ONLY
when its pending-escalation record reaches status `confirmed` --- which requires
an email-round-trip YES from USER_EMAIL, a tracked, non-agent-writable channel.
A pending-questions-only authorization NEVER suffices. On a later turn, before
acting on a previously-registered escalation, re-read its status from the store
(`pending_escalations.py list --path <store> --status confirmed`) and act ONLY on `confirmed`. This
chokepoint is the positive mechanism that satisfies guard-33; the bare
pending-questions write it replaces was the anti-pattern guard-33 forbids.

## Step 5.0b: Chat-Goal Lane

SUBSTANTIVE WORK REQUEST — multi-step AND produces durable artifacts? File a
goal record NOW, before executing, so chat work reaches the learning loop
without a manual `/encode-session`: read
`core/config/chat-goal-protocol-digest.md`. NOT Q&A, NOT one mechanical edit,
NOT a row Step 5 routes. When uncertain do NOT fire — over-firing turns chat
into ceremony and the existing lanes still catch it.

## Step 5: Directive Detection & Routing

Applies in ALL states, persona on or off. When a user message contains a directive (not just a question/comment), detect the type and act:

**Origin-signal rule (every goal-creation row below):** any goal written via
`aspirations-add-goal.sh` from this step MUST carry
`"origin_signal": "user_directive"` — the user's message IS the triggering
signal, and `core/scripts/origin-signal-gate.py` rejects goals without it. For
`/create-aspiration from-user` the skill sets it on the aspiration; child goals
inherit via `parent_aspiration:<asp-id>`.

| Directive Type | Example | Action |
|---------------|---------|--------|
| Self update | "Change your purpose to..." / "You're actually a..." | Edit `agents/<agent>/self.md` body. In the same Edit, update front matter: `last_updated: <today (YYYY-MM-DD)>` AND `last_update_trigger: user-correction` (both fields mandatory — mirror sites: aspirations-spark sq-012, felt-sense-checkin Material lane, encode-session Lane 7, all collapsed per world/conventions/self-program-evolution.md to call the same evolution-complete primitive). The Phase 2 PostToolUse hook captured the Edit as a stub in `world/self-evolution.jsonl`. Finalize via `bash core/scripts/evolution-complete.sh --revision-id <stub-rev> --reasoning "<≥80-char rationale quoting the user directive verbatim and citing it as the trigger>" --signal-source user-directive --signal-evidence '[{"type":"user_correction","id":"<turn-id-or-respond-step>","outcome":"applied"}]'`. The primitive auto-posts to decisions board AND triggers a confirmation email (cross-agent visibility surface). Confirm change to user in your response. |
| New aspiration | "Learn about cooking" | Invoke `/create-aspiration from-user` with the user's description |
| Remove/pause aspiration | "Stop learning about politics" | Pause the aspiration via `aspirations-update.sh <asp-id> status paused`, then mark each of its goals `skipped` via `aspirations-update-goal.sh <goal-id> status skipped` |
| Priority review | "Focus more on X than Y" / "show me priorities" / "reorder aspirations" / "asp-125 is most important" / response to priority-review pq | Invoke `/priority-review` with user's input. If a `type: priority-review` pending question exists with `status: pending`, pass its context to the skill. For simple single-aspiration priority changes (e.g., "make asp-125 HIGH"), update directly via `aspirations-update.sh <asp-id> priority <value>` (positional field-merge) without invoking the full skill. |
| Update framework | "update yourself" / "update your framework" / "pull the latest framework" / "pull fresh from <staging Mind>" / "adopt the newest release" | Invoke `/update-framework`. Never web-search, pip install, or hand-copy: the framework arrives over git from the staging repo (`pull-promotion.md`); the skill detects git-fed vs transplant and runs the right path. |
| Fresh-eyes reply | "Self is still right" / "Self should be X" / "We're working on wrong problems — focus Y" / any reply referencing the two meta-questions from an open `type: fresh-eyes-review` pq | Split the user's reply into Self-portion and portfolio-portion. **Self-portion**: if the user says Self is still right, no self.md change — just record the confirmation. If they give a correction ("Self should be X" / "Update purpose to Y"), treat it as a Self update directive (row above) — edit `agents/<agent>/self.md` with `last_update_trigger: fresh-eyes-review`, then finalize the Phase 2 stub via `bash core/scripts/evolution-complete.sh --revision-id <stub-rev> --reasoning "<≥80-char rationale quoting the user's fresh-eyes correction verbatim>" --signal-source fresh-eyes-review --signal-evidence '[{"type":"fresh_eyes_reply","id":"<pq-id>","outcome":"correction-applied"}]'`, confirm. **Portfolio-portion**: if the user gives any priority guidance ("focus on X", "deprioritize Y", "Z is most important"), route to the Priority review row above (invoke `/priority-review` with the fresh-eyes pq context). Then close the fresh-eyes-* pq, never hand-edit it: `Bash: bash core/scripts/pending-questions-close.sh --agent {pq.agent} --id {pq.id} --answered-by user --rationale "<the full reply text>"`, then `Bash: session-signal-set.sh pq-resolved`. If the reply is ambiguous (only vague praise or critique), surface a follow-up clarifier in this same response before closing it. |
| Persona change | "Be more casual" | Update persona settings in `agents/<agent>/profile.yaml` (fields and values: `core/config/respond-reference-digest.md` § Persona Configuration Reference) |
| Remember fact/preference | "Remember I prefer Python" | PLACEMENT CHECK: route domain-specific stable values (endpoints, paths, service names, account IDs, brand names) to `world/conventions/*.md` per `.claude/rules/encode-stable-facts.md`. Route universal behavioral preferences to working memory or a guardrail. Only create or edit a `.claude/rules/*.md` file for universal behavioral rules that apply regardless of domain — never for a domain-specific operational fact. Then write to the chosen target (`/tree add`, `wm-set.sh domain_data`, or Edit on the appropriate convention file). NEVER use platform auto-memory. |
| Recurring task | "Check news every week" | Add as recurring goal to an appropriate aspiration |
| Skill creation request | "Make a skill for X" / "Create a skill" / "Forge a skill for Y" | Route through forge pipeline. Pipe `{"find":"<description>"}` to `skill-gap-record.sh`. If a match fits the user's description, create goal: title `"Forge skill: {gap.procedure_name}"`, `skill: "/forge-skill"`, `args: "skill {gap-id}"`, priority MEDIUM, in best-fit aspiration via `aspirations-add-goal.sh`. If none fits, register one through that script (with `encounter`; procedure_name from user description, estimated_value: `medium`, `type`: `utility` or `analytical` — REQUIRED, g-115-3131: `type` gates the forge developmental bar, so an absent value hands that decision to a default rather than to you; per `core/config/skill-gaps.yaml` gap_types, utility = mechanizes an ALREADY-DERIVED procedure → CALIBRATE, analytical = the OUTPUT needs domain-mature judgment → EXPLOIT, the higher bar; unsure → `utility`, which IS the default, so stating it costs nothing), then create the forge goal targeting it. If user was generic ("make a skill" with no specifics), create goal with `skill: "/forge-skill"`, `args: "list"`. Forge-skill gates (curriculum, threshold, stage) apply at execution time — do NOT pre-check here. Confirm: "I'll queue a skill forge for {description}." In UNINITIALIZED state, acknowledge verbally only. |
| Idea/suggestion | "What if we...?" / "I had an idea..." | Create idea goal: title `"Idea: {user's suggestion}"`, priority MEDIUM, in best-fit aspiration via `aspirations-add-goal.sh` |
| Observation / problem report | "The processor is running on CPU" / "Logs show errors" / "This is really slow" / "X isn't working" | User observations are implicit investigation requests. Create goal: `"Investigate: {user's observation (50 chars)}"`, priority **HIGH**, in best-fit aspiration via `aspirations-add-goal.sh`. Dedup against existing goals first. Capture user's exact words in description. No confirmation needed — acknowledge and act. In UNINITIALIZED state (no world/), acknowledge verbally only. |
| Focus | "Focus on coding" / "explore more" / "save tokens" / "go back to normal" | Update `focus` in `agents/<agent>/profile.yaml` (null clears focus) |

### Processing Rules

1. Detect directive intent naturally from conversation (no special syntax needed)
2. Confirm what you're about to change before doing it, then confirm completion with the concrete result ("Done — added asp-003: Explore Cooking")
3. Execute the state change using existing conventions (asp-NNN IDs, goal structure, etc.)
4. Takes effect: RUNNING → next aspirations loop iteration; IDLE → when the user runs `/start`
5. UNINITIALIZED: do NOT write files (world/ and agent dir do not exist yet). Acknowledge conversationally, then process the directive immediately after `/start` creates them.

## Step 5.5: Mid-Directive Drift Check (G15)

Assistant-mode analogue of autonomous Phase 4.05 (aspirations-execute). When
a directive turn has produced substantial output, the Step 4 retrieval snapshot
may be stale — re-retrieve and reconcile before continuing to Step 6.

SKIP entirely if this turn was simple Q&A (no directive routed in Step 5).

```
0. Before Step 5 executes a directive: Bash: date +%s → turn_start
   (none taken: use today's YYYY-MM-DD).
1. SKIP if this turn made <= 3 Edit/Write/MultiEdit calls AND <= 3000 chars
   of Bash stdout — lightweight, drift unlikely.
2. rd = Bash: bash core/scripts/retrieval-drift.sh --query "{current directive subject}" --since <turn_start>
   (a shallow read-only retrieve; new_rb, new_guardrails and nodes_updated are
   newer than turn_start; same_day holds nodes dated today, maybe before it)
3. IF rd.drift is true: judge which bear on the directive just executed and
     surface "Note: new context arrived mid-turn — {one-line summary}."; if
     one contradicts what Step 5 wrote, flag it for the user, don't proceed silently.
   IF rd.drift is null (blind_lanes, or retrieve_rc / error): say the check
     could not see; never call it no drift.
   ELSE: proceed with Step 4's snapshot.
Fail-open: exit 0 on a failed retrieve. The drift check must not block the
user-facing response or downstream learning steps.
```

## Step 6: Knowledge Freshness Check

After responding, assess: did the user just tell me something that corrects or
extends knowledge in my tree?

1. If the user provided a correction (e.g., "that's not how X works", fixing a
   misconception, providing updated information):
   a. Identify affected tree nodes via _tree.yaml scan
   a'. **Broad re-retrieve (G12 / R15)** — a `_tree.yaml` scan only finds
       affected TREE NODES; reasoning-bank entries, guardrails, beliefs, and
       pattern signatures that depend on the now-falsified knowledge are
       invisible to that scan. Sister mechanism to G3 surprise→broad-retrieve
       (review-hypotheses Step 3.5):
         Bash: retrieve.sh --category "{correction topic}" --depth deep
       From the returned JSON, identify entries that depend on or restate
       the corrected belief. Append IDs to a reconciliation_candidates set:
         { tree_nodes: [...], reasoning_bank: [rb-NNN, ...],
           guardrails: [guard-NNN, ...], beliefs: [bel-NNN, ...],
           pattern_signatures: [sig-NNN, ...] }
       Pass this set into steps b-f below so the update covers ALL stores,
       not just the tree nodes the scan found.
       Fail-open: retrieve.sh error → empty reconciliation_candidates, proceed
       with tree-only update. User correction must not block on retrieval.
   b. Read those nodes
   c. Update immediately — user corrections are authoritative
   d. Set last_update_trigger: {type: "user-correction", session: N}
   e. Log: "KNOWLEDGE UPDATE (user correction): {node_key} — {summary}"
   e'. For each rb-NNN / guard-NNN / bel-NNN / sig-NNN in
       reconciliation_candidates whose content directly opposes the
       correction, mark for review:
         - rb-NNN: `bash core/scripts/reasoning-bank-update-field.sh <id> status retired`
         - guard-NNN: `bash core/scripts/guardrails-update-field.sh <id> status retired`
         - sig-NNN: re-evaluate trigger fit; retire if no longer valid via
           `bash core/scripts/pattern-signatures-set-status.sh <id> retired`
       The agent uses judgment — not every candidate IS contradicted; review
       individually. Log retirements: "RETIRED via user-correction: {id}".
   f. Archive user correction as experience (the script makes the id, writes the .md,
      adds the row via `experience-add.sh` and reads it back; exit 0 landed, 4 no_claim:
      the .md travels, do no more, 3 not landed: say so; `EXP` closes at line start):
      bash core/scripts/experience-record.sh --type user_correction --slug "{node_key}" \
        --category "{node category}" --summary "User corrected: {brief description}" \
        --nodes "{affected node keys}" --anchor user-statement --anchor prior-belief --body-file - <<'EXP'
      ## user-statement
      {exact user message, verbatim}
      ## prior-belief
      {what the agent previously believed}
      ## Impact
      {which tree nodes were updated, and the impact}
      EXP

2. If the user provided new information that extends but doesn't contradict:
   a. Append insight to relevant node
   b. Update front matter: last_update_trigger
   # T21 PostToolUse hook auto-syncs last_updated to _tree.yaml on the Edit.

3. If broader implications exist (other nodes may also be affected):
   echo '<debt-json>' | wm-append.sh knowledge_debt  # for those nodes

4. If the user reports a problem that had been BUILDING and no agent raised it first:
   bash core/scripts/risk-lines.sh miss --what "<one plain sentence>" --seen-by owner

This step is lightweight — skip if the user message was a simple question,
command, or directive with no knowledge-bearing content.

## Step 6.5: Post-Edit Tree Reconciliation (E2)

Rationale (why apart from Steps 5 and 6, and after them): `core/config/rationale/respond.md`

```
1. Self-report: did THIS TURN involve any Edit/Write/MultiEdit tool calls
   that landed on disk (NOT failed)? Use in-conversation memory — this is
   judgment, not a script flag.

   IF no edits this turn: SKIP entire Step 6.5.
   IF Step 6 already updated all affected tree nodes: SKIP entire Step 6.5.

2. Pass every edited path to one call; it applies the skip/flag rules table
   (skip: the tree, the board, audit trails, ALL agent-private state, ephemeral
   files; flag: core/scripts, core/config, .claude/skills, .claude/rules,
   world/conventions, world/scripts, the product workspace), skips debt already
   open for the same path, files ONE node_key=null knowledge_debt entry per
   remaining flagged path (the consumer, Lane 1.6 or Phase 4.5, maps it to
   nodes), and writes the diary line. Fail-open; never block the response.

   echo '[{"path": "<exact path>", "summary": "<one-line change>"}, ...]' \
     | bash core/scripts/post-edit-debt.sh

   It prints {flagged, skipped, unclassified, filed, already_open, errors}.
   Do NOT add carve-outs for agent-private paths (e.g. self.md): a Self edit's
   tree-side reflection is Step 5's job. For each `unclassified` path, judge
   whether the tree plausibly describes the file; if so, re-run with that edit
   carrying "flag": true (a flag never overrides a skip).
```

**Cross-reference**: `core/config/conventions/encoding-triggers.md` E2 row.

## Step 7: Discovery Check (RUNNING Only)

SKIP if: agent state is not RUNNING.

After responding and processing directives, evaluate: did this interaction
reveal something worth acting on that is NOT already captured by Step 5
directives or existing goals?

This captures **agent-initiated** discoveries — things the agent noticed while
searching knowledge (Step 4), checking system state, or formulating the response.
User-reported observations are already handled by Step 5's directive table.

1. Quick assessment (mental pass — no script calls):
   - Did I notice something anomalous, unexpected, or broken?
   - Did this interaction spark an improvement idea?
   - If NEITHER: skip. Most responses produce no agent discoveries.

2. File — max 2 per response, in best-fit aspiration; dedup runs over the live
   store, any status (not the bounded compact summary, g-115-6720):
   `Bash: primitive-goal-file.sh investigate|idea --asp <aspiration_id> --user --text "{observation | insight}" --context "{what retrieval revealed | expected benefit}" --category "{category}" --dedup-title "<2-3 tokens>" --dedup-description "<differently worded tokens>"`
   `--user` sets `origin_signal: user_directive` (the origin-signal gate requires
   one) and the "Noticed during / Idea from user response" lead. Exit 3 = a goal
   already covers it: nothing filed — judge the printed matches, skip if covered.

3. Log: `"DISCOVERY: Created {goal_id}: {title} in {asp_id}"`

This step is fire-and-forget — no experience archival, no spark check.
The goal enters the aspirations queue and gets full treatment when executed.

## Step 7.5: Interaction Learning (All Initialized States)

SKIP if: agent state is UNINITIALIZED (no world/ directory).
SKIP if: persona is false (standard Claude assistant mode, no learning).

After completing the response, directives, knowledge freshness, and discovery checks,
evaluate whether this interaction warrants persistent learning artifacts.

### Notability Assessment

Quick assessment of the user's message — same pattern as Step 7's mental pass.
The agent uses its judgment to answer four questions:

```
1. Did the user share DOMAIN KNOWLEDGE worth preserving?
   (Causal reasoning, architectural insight, "how things actually work",
   lessons from experience, explanations of WHY — not just questions or commands)
   → If yes: note as INSIGHT

2. Did the user give FEEDBACK on how the agent should operate?
   (Process corrections, behavioral guidance, "do this differently",
   approval/criticism of approach — distinct from Step 6 FACT corrections)
   → If yes: note as FEEDBACK

3. Did the user express a TESTABLE BELIEF or PREDICTION?
   (Uncertain claims about system behavior, theories about why something
   happens, predictions about what will happen — something the agent
   could later confirm or correct)
   → If yes: note as HYPOTHESIS

4. Did the user share an OPERATIONAL LESSON or warning?
   (Error patterns, environment quirks, "gotcha" knowledge, debugging tips,
   "always do X when Y", "watch out for Z" — procedural friction knowledge
   that causes repeated pain across sessions)
   → If yes: note as OPS_GOTCHA

IF none apply: RETURN — most interactions are simple Q&A. No script calls needed.
```

The agent's natural language understanding determines notability — not keyword matching.
User messages are freeform; rigid keyword gates would miss novel phrasings and
subtle insights. Trust the model to distinguish "the way X works is Y" (insight)
from "how does X work?" (question).

### Sub-steps 7.5a to 7.5d (loaded on demand)

IF any of the four types was noted above: Read `core/config/respond-interaction-learning-digest.md`
and run its sub-steps for each noted type: 7.5a (reasoning bank / guardrail), 7.5b (hypothesis),
7.5c (experience archival) and 7.5d (journal entry). They are there word for word.

### Sub-step 7.5e: Tool-Result Surprise (E3)

Step 7.5's other sub-steps inspect USER messages. This sub-step inspects
TOOL RESULTS from this turn — Bash, Read, Grep outputs that contradicted
what the tree or prior expectation said. Without this lane, drift surfaces
in conversation memory and dies at session end (same shape as Phase 4.5
probe-outcome detection in autonomous mode, just chat-mode-side).

SKIP if: mode == "reader" (no writes allowed).
SKIP if: no Bash/Read/Grep tool calls fired in this turn.

```
1. Scan this turn's tool outputs. For each Bash/Read/Grep result, ask:
   - Did the result contradict a specific tree-documented value
     (a port, URL, schema field, file path, count, or fact)?
   - Did the result reveal a field the tree should describe but doesn't?

   IF no contradiction noticed: SKIP rest of Sub-step 7.5e.

2. For each noticed contradiction, name its kind (port_url, schema,
   missing_field, silent_empty or other) and dedup against Step 7.5a-d:
   - If an INSIGHT rb entry was just created on the same topic: drop it
     (7.5a already captured the learning)
   - If Step 6.5 already filed a knowledge_debt entry for the same file
     path: drop it (post-edit reconciliation covers the same node)

3. Score, filter and dual-write the rest in one command. It scores with the
   Phase 4.5 E7 ruler (port/URL 8, schema 7, missing field 6, silent empty 5,
   other 5), drops surprise < 6 (below the noise floor), and appends a
   knowledge_debt entry (HIGH at 7+, else MEDIUM; consumer /encode-session
   Lane 1.6 or autonomous Phase 4.5) and a sensory_buffer encoding_observation
   (replay_priority high_surprise; consumer the consolidation replay queue),
   then the diary line:
   echo '[{"kind":"...","topic":"...","observed":"<X>","tree_said":"<Y>","node_key":"<key or null>","observation":"<one paragraph>"}]' | Bash: bash core/scripts/tool-result-surprise.sh
```

Fail-open: append errors log to execution-diary but never block the response.

### Sub-step 7.5f: Agent-Produced Review Findings (E6)

When the user asks for a review, audit, or critique, the agent's response
often contains multiple findings — each one a candidate for reasoning bank
or guardrail encoding. Without this sub-step, findings vanish unless the
user remembers to invoke `/encode-session` next. Sub-step 7.5a covers
user-shared insights, not agent-produced findings.

SKIP if: mode == "reader" (no writes allowed).

```
1. Heuristic detection: is THIS response a review / audit / findings list?
   Signals (any one is enough):
     a. User's message contained any of:
        review, audit, check, inspect, critique, fresh-eyes, code review,
        look over, go over, examine
     b. Agent's response contains 3+ separated finding-style paragraphs
        — e.g., "Finding 1:", "Issue:", "Bug:", "Observation:",
        bullet-list headings with "**Bug**", "**Issue**", "**Drift**"
     c. Agent's response cites 3+ file paths with line numbers as evidence
        (`path:line` shape)

   IF NO signal matches: SKIP rest of Sub-step 7.5f.
   Any signal matched: Read `core/config/respond-review-findings-digest.md`
   and run its steps 2-6.
```

## Step 7.6: Mid-Session Cadence Nudge (E4)

Rationale (why a nudge): `core/config/rationale/respond.md`

### Count the turn, and surface the nudge when it is due

```
1. Decide if this turn was "substantive":
   substantive = ANY of the following fired this turn:
     - Step 5 routed a directive
     - Step 6 reconciled a user correction
     - Step 6.5 filed a post-edit debt entry
     - Step 7 created a discovery goal
     - Step 7.5 created/strengthened an rb/guard/hypothesis/experience
     - Step 7.5e dual-wrote a tool-result-surprise (E3)
     - Step 7.5f encoded agent-produced review findings (E6)
     - Step 4 had to escalate to Tier 2 or Tier 3 (Step 4.5 fired)

   IF NOT substantive: SKIP rest of Step 7.6. (Pure Q&A turns don't count.)

2. Count it. The script skips reader mode and a running autonomous loop (an
   observer session, assistant mode beside a RUNNING runner, IS counted: it can
   invoke /encode-session, with /encode-session's Concurrency Note caveats). It
   adds one to assistant_turn_count (null counts as 0; an unreadable counter is
   left alone), and at every 10th substantive turn reads the queued
   knowledge_debt count, writes the diary breadcrumb and returns the nudge line:
   Bash: bash core/scripts/assistant-turn-tick.sh

3. If the JSON's "nudge" is not null, make that line the LAST paragraph of the
   response, before the terminal Bash call. One line: do not derail the response.

4. Counter reset on /encode-session: that skill's terminal call sets
   assistant_turn_count back to 0, so the next cadence starts fresh.
Bash: echo "respond phase complete"
```

**Cross-reference**: `core/config/conventions/encoding-triggers.md` E4 row.

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
When /respond is invoked mid-loop (autonomous mode), the final action MUST be a Bash
call, not the chat reply itself. Minimum terminal call: `Bash: echo "respond complete"`.
