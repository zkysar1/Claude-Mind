# Create-Aspiration From-Self Phases Digest

Referenced from `.claude/skills/create-aspiration/SKILL.md` → "Mode: from-self".
Loaded on demand — never in the hot path. Only the `from-self` mode (with or
without `--plan`) runs these phases; `from-user` and the `from-followup`
fast path never read this file.

Moved word for word from the skill on 2026-12-18 (LLM-reduction item 96), so
every `from-followup` and `from-user` call reads about 21 KB less. Phase names
are unchanged: `Phase A.0` (consolidation gate), `Phase A.0b` (domain-phase and
demand gate, the `domain-calendar` slot calling `generation_phase_gate.py`),
`Phase A.evidence`, then Phases A, A.5, B, C, D, D.5 and E.

Five-phase autonomous generation (Phases A-D + A.5 stepping stones):

```
Phase A.0 — Consolidation gate (hard block, from-self only):
    # One coded gate over the consolidation_health slot (written each iteration;
    # thresholds: core/config/aspirations.yaml consolidation_health.gates.from_self).
    # A missing slot passes (fail open); an unreadable one is exit 2, never a pass.
    # The script logs consolidation_gate_fired / consolidation_gate_override itself.
    # From-user paths (/respond) never reach this branch, so they are exempt.
    Bash: gate = consolidation-health.sh --gate from-self [--override "<justification>"]
      (--override only when --override-consolidation-gate "<justification>" was passed)
    exit 0, verdict pass: continue.
    exit 0, verdict override: Log "▸ Consolidation gate overridden: {justification}";
      proceed to Phase A.evidence.
    exit 2: create nothing this pass; report gate.error.
    exit 1 (refuse): create nothing. Log to stderr:
      "▸ CONSOLIDATION GATE: refusing from-self aspiration creation
       (active_count={N}, avg_completion={X:.2%}, {gate.thresholds}).
       Drain the existing tail before adding new work. Override by
       passing --override-consolidation-gate '<justification>', or
       request this work via /respond (from-user path is exempt)."
      Bash: aspirations-add-goal.sh --source world ... (HIGH-priority Unblock goal
        titled "Unblock: drain tail to close aspiration — {asp-id}" in
        gate.unblock_target; when it is null, the most completion-ready stale aspiration)
      # The caller observes no new aspiration; next iteration's precheck Phase
      # 0.5.0a zombie scan routes to aspirations-complete-review.
      RETURN {created: 0, gate: "consolidation", action: "routed_to_unblock"}

Phase A.0b — Domain-phase + demand gate (from-self only; the `domain-calendar` hook slot):

    # Sibling of the consolidation gate above. That one asks "is the portfolio
    # too fragmented to add work?"; this one asks "is this the right KIND of
    # work RIGHT NOW, and is there unanswered demand I should consume first?"
    # Both are supply-side brakes on from-self creation; user-directed
    # (from-user) paths do not route through here.
    #
    # ONE component, called — never transcribed (guard-2676). The same module
    # backs /generate-domain-goals Phase 0.5 + Phase 4.6, so the two generation
    # lanes cannot drift apart in what they consider phase-valid.

    # (a) DEMAND FIRST — consuming demand outranks inventing supply.
    Bash: bash core/scripts/board-read.sh --channel coordination --since 168h --json \
            | py -3 core/scripts/generation_phase_gate.py demand-check --author "$MIND_AGENT" --json
    IF exit 1 (unconsumed actionable demand outstanding):
        Log: "▸ DEMAND GATE: refusing from-self aspiration creation — N
              unconsumed actionable board post(s) addressed here. Route those
              first (the JSON's `outstanding` names them)."
        RETURN {created: 0, gate: "demand", action: "routed_to_board"}

    # (b) PHASE VALIDITY — per candidate, at the point of composition.
    FOR EACH candidate aspiration in the pool:
        Bash: py -3 core/scripts/generation_phase_gate.py phase-check \
                --category "<candidate category>" --json
        IF exit 1: DROP the candidate (or re-aim it at a category valid in the
          current phase when the motivation still holds). The gate logs every
          verdict itself: write no gate-log.sh call here, it would count twice.

    # FAIL-OPEN, both halves. A world with no world/conventions/domain-calendar.md
    # gets exit 0 everywhere and this phase is a no-op — the slot is opt-in and
    # absence means "this domain has no phase model", never "refuse".

Phase A.evidence — Evidence-citation requirement (from-self only, governs ALL phases A-D):

    **Mandatory rule for every candidate aspiration generated in Phases A,
    A.5, B, C, D below.** Before adding a candidate to the pool, write
    one sentence of the form:

        "The user will see value from this because <specific evidence>."

    `<specific evidence>` must reference ONE of:
      - A named file, test, metric, or deploy artifact that is currently
        broken, stale, or under-performing (cite the path)
      - A specific coordination or findings board post (cite the post id)
      - A specific pending-question (cite the pq-NNN id)
      - A specific user statement from the last 30 days of journal entries
        (cite the journal entry or session id)
      - A specific resolved hypothesis whose outcome implies follow-up
        work (cite the h-YYYY-MM-DD-slug id)
      - A specific low-confidence tree node with recent retrieval hits
        (cite the node path)

    **Category labels are NOT evidence.** A candidate whose evidence reduces
    to "the category 'research' has low coverage" or "Self mentions code
    quality, so test coverage" is REJECTED at this phase. The B2.5
    idle-playbook used exactly that pattern and produced session after
    session of make-work; this gate prevents the same failure mode at the
    aspiration level.

    If you cannot write a specific evidence sentence for a candidate,
    DROP the candidate. An empty pool at the end of Phase D is the
    EXPECTED outcome on a mature portfolio — Step 6 and downstream handlers
    act on an empty result by going quiet (all-blocked B6.5/B7). Do NOT
    backfill with generic candidates to avoid returning empty; that IS the
    failure mode.

    **A blocker is not a gap.** "X is human-blocked / awaiting approval /
    until access is restored, so build Y meanwhile" is REJECTED here: a
    blocked lane is a reason to wait for the unblock, not to manufacture
    adjacent work (measured 2026-09-02: eleven such aspirations in six days
    on one deployment). An `Unblock:` aspiration that targets the blocker
    itself is the opposite case and is fine.

    Every surviving candidate carries its evidence sentence forward as the
    aspiration's `motivation` field AND as a structured `supply_evidence`
    object that the daemon's **aspiration-supply gate** verifies at write
    time (`core/scripts/gates/aspiration_supply.py`; refusal =
    `aspiration_supply_blocked`). It fires for every self-generated origin
    and for any "replace completed …" motivation regardless of origin:

        "supply_evidence": {
          "gap": "<what is MISSING, concretely — the file, node, capability or
                   user-visible outcome that does not exist yet>",
          "needle": "<what the user can do or see once this lands>",
          "needle_by": "<YYYY-MM-DD — when the user needs it by>",
          "checked": ["<asp-/g- id you read>", "<tree node key or file path>",
                      "<msg-/rb-/guard-/hypothesis id>"]
        }

    `checked` is the retrieval-first proof: ≥2 entries MUST resolve to things
    that EXIST (aspiration/goal ids in the store, tree node keys, files under
    the governed roots, board/reasoning-bank/guardrail/hypothesis ids).
    Category labels and URLs are not referents. `needle_by` is the calendar
    moment the user needs this by — if you cannot name one, the idle path is
    the answer, not a filing. The gate refuses (g-357-87) a gap that names the
    QUEUE ("no active aspiration for X", "the agent identity lacks X", "needs
    a refresh"), an undated or past needle, a candidate whose distinctive
    tokens are ≥40% contained in ANY existing aspiration (ACTIVE → file goals
    under it; archived → only when cited in `checked` AND `gap` names what it
    delivered and what is still missing), and a third self-generated
    aspiration per agent per day (then the generator returns empty).
    Thresholds: `core/config/aspirations.yaml` → `idle_supply`; check
    catalog: `core/config/conventions/aspirations.md`.

    When a child goal of this aspiration reaches `aspirations-add-goal.sh`,
    set `origin_signal` to `parent_aspiration:<parent-asp-id>` so the
    origin-signal gate (core/scripts/origin-signal-gate.py) accepts it —
    the parent aspiration's evidence transitively licenses its goals.

Phase A — Purpose scan:
    "What does Self need that isn't covered by current aspirations?"
    Read Self carefully. Consider:
      - What capabilities does Self imply the agent should have?
      - What ongoing activities does Self suggest?
      - What would a person with this purpose naturally prioritize?
    Generate aspirations that advance Self's mission.

    # Meta-strategy aspiration heuristics
    Bash: meta-read.sh aspiration-generation-strategy.yaml
    # Apply agent-learned generation preferences:
    # - preferred_scope_ratio: learned balance of sprint/project/initiative
    # - category_saturation: categories already well-covered
    # - generation_heuristics: learned rules for aspiration generation
    # - stepping_stone_preferences: whether to use stepping stones, K value
    # - interestingness_criteria: weights for novelty/learnability/worthwhileness/diversity
    # - domain_class_targets: per-class portfolio steering (asp-244 E1, g-001-196).
    #   For each candidate aspiration whose primary domain class can be inferred,
    #   invoke the bash-enforced gate (replaces prior LLM-advisory pseudocode —
    #   rb-616 / rb-428 family: recurring portfolio decisions drift when left to
    #   per-cycle judgment; bash gate makes the threshold math the SSOT):
    Bash: bash core/scripts/domain-class-gate.sh check --candidate-class <class>
    #   The gate emits structured JSON. Consume per the `action` field:
    #     - "warn": current_ratio has reached/exceeded the class's max. Candidate
    #       may still be added, but justification MUST be logged. The gate
    #       returns log_payload pre-filled with {date, event, class, current_ratio,
    #       max, reason: null}; fill the `reason` field with a one-line
    #       justification, then:
    Bash: bash core/scripts/domain-class-gate.sh log --payload '<payload-with-reason>'
    #     - "bias": class is below min. Surface preferentially in Phases A-D
    #       (additive, not exclusive — other classes still eligible). The gate
    #       also returns `bias_below_classes`: a list of every under-min class
    #       across the portfolio. Bias extends to candidates in any of them, not
    #       just the queried class.
    #     - "none": no gating — proceed normally.
    #   Fail-open: missing strategy / broken learning-ratio / YAML errors all
    #   return action="none" with `fail_open_reason` populated. The gate's job
    #   is to catch portfolio drift, not block aspiration generation when its
    #   dependencies break.

    # Constraint awareness
    Bash: wm-read.sh active_constraints --json && Bash: wm-read.sh known_blockers --json
    If active constraints or unresolved blockers exist:
      - Avoid generating goals that require blocked resources/skills
      - Prefer goals executable with currently available infrastructure
      - If constraint_context was passed from evolve: strictly exclude avoid_skills

    # Interestingness criteria (OMNI-EPIC-inspired, Stage 1: generation-time)
    # When generating candidates in ALL phases (A-D), explicitly consider:
    #   NOVELTY:        How different is this from what we've done before?
    #   LEARNABILITY:   Is this within reach given current capabilities?
    #                   (not so easy it's trivial, not so hard it'll fail)
    #   WORTHWHILENESS: Does this advance Self's purpose in a meaningful way?
    #   DIVERSITY:      Does this explore a different category/approach than recent work?
    # These criteria shape generation — the post-generation filter (Step 5) evaluates them.

Phase A.5 — Stepping-stone retrieval (OMNI-EPIC-inspired):
    # Key insight from OMNI-EPIC (arXiv 2405.15568): nearby completed work
    # is the best creative substrate for generating novel directions.
    # Retrieve similar archived aspirations as "stepping stones" — not to
    # repeat them, but to riff off them.

    Bash: aspirations-read.sh --stepping-stones --limit 5
    # Returns: K=5 most recently completed aspirations with their:
    #   - title, motivation, scope, tags
    #   - goal titles + statuses + categories (what was attempted)
    #   - completion counts (what was learned)

    # Partial archive visibility (OMNI-EPIC: showing everything constrains
    # creativity). The script returns only K aspirations, not the full archive.
    # The LLM sees enough context to build on, but not so much that it constrains.

    IF stepping stones returned (archive is non-empty):
      For each stepping stone, ask:
        "What ADJACENT direction does this completed work suggest?
         What variation, extension, or contrast would be novel and learnable?
         What follow-up question does this work raise that wasn't answered?
         What in this completed work is fragile or could break under edge cases?
         What assumptions were made that haven't been validated?"

      Generate stepping-stone candidates from these reflections.
      # These candidates join the pool alongside Phases A-D candidates.
      # They are additive, NOT replacements for introspective scanning.

    IF archive is empty (new agent, no completed aspirations yet):
      SKIP — no stepping stones available. Phases A-D provide sufficient generation.

Phase B — Data acquisition scan:
    Bash: world-cat.sh knowledge/tree/_tree.yaml  # node summaries + entity_index
    For each node: does it reference data sources, systems, APIs,
    environments, or files that the agent hasn't directly accessed?
    "What data do I KNOW ABOUT in my knowledge tree that would be
    great to actually obtain and analyze?"
    Example: a node documenting API access to production data
    → the agent should aspire to access and catalog that data.
    Generate aspirations for high-value data acquisition.

Phase C — Capability gap scan:
    What does Self need to DO that the agent can't yet?
    What skills/knowledge are missing to serve Self's purpose?
    What domains are mentioned in Self but have no tree nodes?
    Generate aspirations for capability building.

Phase D — Pain scan:
    "What is broken, blocked, or degraded right now?"
    Bash: wm-read.sh known_blockers --json
    Bash: journal-read.sh --recent 3        → recent failures, skipped goals
    Read agents/<agent>/experiential-index.yaml       → categories with declining accuracy

    For each pain signal found:
    - Unresolved blockers → blocker_resolution goals
    - Repeated skill failures → diagnosis goals
    - Declining category accuracy → research or diagnosis goals
    - Stale/contradicted knowledge → cleanup goals

    If pain requires resolution:
      Apply Capability Check Before User Routing (.claude/rules/capability-before-user.md):
      check skill registry, forged skills, companion scripts, provisionability,
      and domain convention (world/conventions/capability-routing.md) before
      assigning participants. ONLY genuinely human-only actions get
      participants: [user]. If BOTH agent and human work needed: [agent, user].
    Notify the user about the urgent pain.
    (Check world/forged-skills.yaml for a skill whose triggers match
    "notify the user" and invoke it with a short subject ("Urgent pain: <one-line>")
    and message (the pain signals and proposed goals). If no matching skill is
    registered, fall back to a `participants: [agent, user]` goal via
    aspirations-add-goal.sh. Don't just queue silently. Never block on
    notification failure.)

    Pain-driven aspirations default to priority: HIGH (they're blocking real work).
    Skip if no pain signals found — not every session has problems.
```

**Phase D.5 — Consolidation scan** ("What existing work could be made excellent?"):
```
    Bash: rows = consolidation-health.sh --per-aspiration   (exit 1: skip this phase, say why)
    IF rows.skip: skip (every active aspiration is very new or nearly done).
    FOR EACH row with band "deepen" (0.50 < completion_ratio < 1.0):
        "What remaining goals need attention? What quality gaps exist?
         What would make this aspiration's outcomes robust and durable?
         What was done hastily that deserves a careful second pass?"
    FOR EACH row with band "stuck" (completion_ratio < 0.30, sessions_active > 2):
        "Is this aspiration stuck? What's blocking progress?
         Should goals be rescoped, dependencies resolved, or approach changed?"
    Generate consolidation-focused candidates for existing aspirations.
    These are ALTERNATIVES to new aspirations — prefer strengthening what
    exists over starting something new.
```

```
Phase E — World observation ("What has the world shown me?"):
    # Unlike Phases A-D which ask "what does Self need?" (introspective, exhaustible),
    # Phase E asks "what has the world TOLD me that I haven't acted on?" (observational,
    # inexhaustible). Self is finite. The world is not. This phase reads dynamic state
    # that refreshes every iteration — it can never run dry.

    # E1: Strategic scan signals (if available in working memory)
    Bash: wm-read.sh strategic_scan_signals --json
    IF strategic_scan_signals is not null and len > 0:
        For each signal, generate aspiration candidates that ADDRESS the signal:
          - regression → investigation + fix aspiration
          - anomaly → research + understanding aspiration
          - stale_knowledge → refresh + deepening aspiration
          - thin_knowledge → exploration aspiration
          - unexplored_territory → discovery aspiration
          - uncovered_priorities → purpose-advancing aspiration
          - cross_pollination → transfer learning aspiration

    # E2: Recent experience themes (cross-goal pattern detection)
    # Look for themes across the last N goal executions — not just one goal.
    Bash: experience-read.sh --recent 10
    recent_experiences = parse result
    IF recent_experiences:
        Cluster by category/theme. Ask: "What theme is emerging from
        recent work that deserves its own aspiration? What question
        keeps coming up? What concern keeps appearing across goals?"
        Generate aspiration candidates from emerging themes.

    # E3: Caller-provided scan context (from strategic scan medium signals)
    IF scan_context was passed by caller:
        For each signal in scan_context:
            Generate aspiration candidates directly from signal data.
            These are higher-confidence candidates (already triaged as MEDIUM severity).

    # E4: Curiosity-driven generation (intrinsic motivation)
    # This is pure intrinsic motivation — not reactive to problems, not derived
    # from gaps, just genuine intellectual curiosity about the domain.
    Read agents/<agent>/self.md
    Ask: "Given Self and everything I now know, what am I genuinely
          CURIOUS about? What would be fascinating to explore?
          What counterintuitive hypothesis would I love to test?
          What adjacent domain might illuminate mine?"
    Generate 1-2 curiosity-driven aspiration candidates.
    Tag these as source: "curiosity" for tracking.
```

Combine results from all seven phases (A, A.5, B, C, D, D.5, E). Deduplicate and prioritize.
