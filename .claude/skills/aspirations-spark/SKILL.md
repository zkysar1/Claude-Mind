---
name: aspirations-spark
description: "Runs the Spark Check (Phase 6) and Immediate Learning (Phase 6.5) of the aspirations loop: adaptive spark questions, all sq-XXX handlers (including sq-012 self-purpose update), aspiration-level spark, and immediate capture of reasoning-bank entries, guardrails, and forge awareness. Use whenever a goal completes — this is the recursive self-improvement mechanism that captures learning in-flight instead of deferring to /reflect. Internal sub-skill of /aspirations."
user-invocable: false
parent-skill: aspirations
triggers:
  - "run_spark_check()"
  - "run_aspiration_spark()"
conventions: [aspirations, spark-questions, reasoning-guardrails, experience]
minimum_mode: autonomous
revision_id: "skill-bootstrap-aspirations-spark-e160b8"
previous_revision_id: null
---

# Spark Check (Micro-Evolution) and Immediate Learning

Invoked after every goal completion as Phase 6 (spark check) and Phase 6.5 (immediate learning) of the aspirations loop. The spark check is the recursive self-improvement mechanism. Phase 6.5 captures reasoning bank entries, guardrails, and forge awareness immediately during execution rather than waiting for /reflect.

## Abbreviation Policy

Mandatory writes: `core/config/obligation-schema.yaml` → `obligations.spark` (none:
spark is discretionary), and skipping is permitted when `outcome_class == routine`.
When skipping, `Bash: obligation-abbreviate.sh --obligation spark --condition routine --outcome-class routine`
and write its one line into the NARRATIVE daily journal (`.md`, NEVER `journal.jsonl`:
the 2026-07-16 incident). Exit 3 = not allowed: run the spark check.

---

## Handoff Goal Protocol (Item 3)

A goal that Phase 6.5 or an sq-XXX handler files for ANOTHER agent to pick up is
titled `Apply: {what the target agent must do}` and carries `handoff_to: <agent>`
and a `participants` list that reaches it (`[agent]`, `[agent, user]` or
`[<name>]`); the endpoints stamp the rest. Fields, scoring, boot surfacing and
aging: `core/config/conventions/goal-schemas.md` § Cross-Agent Handoff Fields.

## Inputs

- `source`: Queue origin (`"world"` or `"agent"`) — pass `--source {source}` to all `aspirations-*.sh` calls

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

**Step 0.5: Record this spark firing (g-115-1203)** so Phase -0.5c.2 skips a 2nd
fire (fail-open), and open the replay: `Bash: bash core/scripts/spark-open.sh <goal_id>`
runs spark-fire-record.sh (spark-fire-dedup.py record), then the replay's open
below. `goal_id`: the sentinel's goal_id arg, else the current loop goal. None
(a manual run): skip.

## Phase 6.5: Immediate Learning (reasoning bank + guardrails + pattern outcomes)

If this goal's outcome produced a clear, reusable reasoning insight or
a safety lesson, capture it NOW — don't wait for /reflect.
This is for lessons learned during EXECUTION, not hypothesis resolution
(which /reflect handles separately).

SKIP: goal outcome was routine/expected with no new insight.
Exception: the Operational Gotcha Auto-Detection block always runs (it uses
structural keyword signals, not agent judgment about novelty).
Exception: the Worker Spark Replay block below always runs. Its input is
OTHER sessions' observations, so THIS goal's outcome says nothing about
whether there is learning to capture — a reducer closing a routine goal is
exactly when a worker's backlog would be silently dropped.

### Worker Spark Replay (g-306-176) — runs FIRST, and runs unconditionally

A WORKER Body skips every reducer-only phase, so this phase never executes on
the worker path and six learning lanes are structurally unreachable there
(rb-creation, guardrail-extraction, gotcha-detection, forge-skill,
pattern-outcome, experience-file-loading). Workers therefore APPEND their
observations to the `spark_capture` WM slot during their Phase 3.5, and
`body-merge.merge_wm` carries the slot into the reducer's WM at
generalize-down. This block is where that captured learning finally reaches the
handlers below.

```
Step 0.5 ran this; with no goal_id, run it here:
Bash: bash core/scripts/spark-capture-batch.sh open --closing-goal <closing-goal-id>
`empty:` (the common case on a single-Body agent: dormant until a 2nd Body forks):
    the script wrote the empty-branch provenance record (g-306-251, guard-2352:
    "worker-spark-replay: checked, 0 observations"). Continue to Phase 6.5 below.
`batch:`: Read core/config/spark-worker-replay-digest.md and run its ELSE branch
    over the batch file: the SAME handlers below per entry (with the sq-013 relay
    filing), then `spark-capture-batch.sh drain`.
rc 2 = slot unreadable (no record written); rc 3 = record refused, nothing to drain.
rc 4 = only the fire record failed (see its line): go on.
```

Do NOT skip the drain, and never `wm-clear.sh` the slot: the digest says why
(the slot survives consolidate's reset, so this block is the only thing that drains it).

PLACEMENT CHECK (before creating ANY guardrail or rb entry below): if the
prescriptive rule's `applies_to` is `domain` — i.e., it names a brand, a
product, a specific external service, or domain-specific infrastructure —
the rule belongs in a `world/conventions/*.md` file or as a `domain`-scoped
guardrail entry, NOT in a core `.claude/rules/*.md` file. Core rules and
core conventions must remain domain-agnostic per
`.claude/rules/domain-free-examples.md`. Pick `applies_to` honestly: if in
doubt between framework and domain, pick domain.

```
    IF goal outcome revealed a reusable reasoning pattern (heuristic, procedure,
       diagnostic, or causal insight) that would help with FUTURE similar goals:

        # Dedup, at all 4 sites below: ONE call runs the two-axis check (guard-6927:
        # a subject query misses mechanism-indexed entries) through read-only retrieves,
        # and reports MALFUNCTION, never "no hits", for a bad reply (exit 3; guard-3707).
        # A category read is not the check (guard-2255). Read the top hit's FULL rule
        # (guard-1421); before the write, `py -3 core/scripts/store_dupe_warn.py --store
        # <store> < draft.json` prints the add-time near-dup advisory (read its text, not
        # its rc; guard-4090). Strengthening is the expected outcome, credited equally.
        Bash: lesson-dedup-probe.sh --subject "<the lesson, one line>" --mechanism "<how it fails / the surface it acts on>" --goal {goal.id}
        IF proposed entry semantically overlaps with an existing entry:
            Strengthen existing: Bash: reasoning-bank-increment.sh {entry.id} utilization.times_helpful
            Log: "Phase 6.5: Strengthened existing {entry.id} instead of creating duplicate"
            SKIP creation
        IF proposed entry contradicts an existing entry:
            Create the new entry first (supersedes old).
            Retire old: Bash: reasoning-bank-update-field.sh {entry.id} status retired

        Create the entry with reasoning-bank-add.sh: Read core/config/spark-lesson-digest.md § reasoning-bank and follow it.

    IF goal outcome revealed a safety hazard, a mistake to avoid, or a
       precondition that MUST be checked in future similar work:

        # Duplicate/contradiction check before creating guardrail
        Bash: lesson-dedup-probe.sh --subject "<the lesson, one line>" --mechanism "<how it fails>" --goal {goal.id}
        IF proposed guardrail semantically overlaps with an existing guardrail:
            Strengthen existing: Bash: guardrails-increment.sh {guard.id} utilization.times_active
            Log: "Phase 6.5: Strengthened existing {guard.id} instead of creating duplicate"
            SKIP creation
        IF proposed guardrail contradicts an existing guardrail:
            Create the new guardrail first (supersedes old).
            Retire old: Bash: guardrails-update-field.sh {guard.id} status retired

        Create the guardrail with guardrails-add.sh: Read core/config/spark-lesson-digest.md § guardrail and follow it.

    # ── Operational Gotcha Auto-Detection (MANDATORY) ──────────────────
    # Structural trigger: if execution involved debugging/fixing an error,
    # the resolution pattern MUST be encoded. Not optional agent judgment.
    # Uses keyword scan on execution context (same pattern as Step 8.5).
    #
    # Signal detection (scan goal outcome summary + execution trace):
    #   error_then_fix: (error|exception|traceback|failed|refused|permission denied|not found)
    #                   AND (fixed by|resolved by|workaround|solution|the fix|root cause|turned out)
    #   explicit_gotcha: (must use|always use|never use|don't forget|gotcha|caveat|pitfall|footgun)
    #   environment_issue: (environment|env var|export|path|config|permission|port|firewall)
    #                      AND (issue|problem|wrong|missing|incorrect|unexpected)
    #
    IF any gotcha signal detected in execution context:
        # Determine store: prescriptive ("always/never/must") → guardrail; diagnostic → reasoning bank
        IF lesson matches prescriptive pattern (always|never|must|do not):
            Bash: lesson-dedup-probe.sh --subject "<the gotcha, one line>" --mechanism "<how it fails>" --goal {goal.id}
            IF semantic overlap with existing:
                Bash: guardrails-increment.sh {guard.id} utilization.times_active
                Log: "OPS GOTCHA: Strengthened existing {guard.id}"
            ELIF no semantic overlap:
                Create it with guardrails-add.sh: Read core/config/spark-lesson-digest.md § gotcha guardrail and follow it.
        ELSE:
            Bash: lesson-dedup-probe.sh --subject "<the gotcha, one line>" --mechanism "<how it fails>" --goal {goal.id}
            IF no semantic overlap with existing:
                Create it with reasoning-bank-add.sh: Read core/config/spark-lesson-digest.md § gotcha reasoning-bank and follow it.
            ELIF semantic overlap found:
                Bash: reasoning-bank-increment.sh {entry.id} utilization.times_helpful
                Log: "OPS GOTCHA: Strengthened existing {entry.id}"

    # Forge awareness: detect recurring manual procedures that should be skills
    IF goal execution required a manual multi-step procedure that was repeated
       across goals, OR that would clearly benefit FUTURE goals as a discoverable
       skill (entry point) rather than inline code:
        Bash: echo '{"find":"<procedure name + steps>"}' | bash core/scripts/skill-gap-record.sh
        # Judge identity (guard-3177) from those matches; the script writes.
        IF gap already exists for this procedure:
            Bash: echo '{"gap_id":"<gap-NNN>","encounter":{"date":"<YYYY-MM-DD>","goal_id":"<goal-id>","context":"<one line>"},"reason":"<goal-id>"}' | bash core/scripts/skill-gap-record.sh
        ELSE:
            Bash: echo '{"procedure_name":"<name>","description":"<what it does>","estimated_value":"<low|medium|high>","type":"<utility|analytical>","encounter":{"date":"<YYYY-MM-DD>","goal_id":"<goal-id>","context":"<one line>"},"reason":"<goal-id>"}' | bash core/scripts/skill-gap-record.sh
            # `type` is REQUIRED at registration (g-115-3131); the script refuses
            # a value outside core/config/skill-gaps.yaml gap_types. Classify:
            #   utility    = mechanizes an ALREADY-DERIVED procedure — deterministic
            #                steps, known inputs->outputs (API calls, data formatting,
            #                retrieval/orchestration workflows). Gates at CALIBRATE.
            #   analytical = the OUTPUT depends on domain-mature judgment (pattern
            #                recognition, evaluation, deriving semantics). Gates at
            #                EXPLOIT — the higher bar, so choose it deliberately.
            # When genuinely unsure, write `utility` and say why in the description:
            # that IS the default, so recording it explicitly costs nothing and keeps
            # the gate's input meaningful rather than absent.
        # Act on the printed `verdict`, then run the forge criteria check:
        Read core/config/spark-forge-digest.md and follow it.

    # -- Pattern-Outcome Recording (wire retrieved-and-applied signatures, g-115-1442) --
    # Record VALUE, not presence (rb-1554): a retrieved pattern you did NOT apply records nothing.
    # Rationale (WHY this block, and why an absent or foreign manifest is skipped):
    # core/config/rationale/aspirations-spark-phase-notes.md § Pattern-Outcome Recording
    #
    # SKIP entirely IF outcome_class == routine (no deliberation
    # worth judging). Otherwise:
    Bash: goal-retrieval-manifest.sh --goal-id {goal.id}   → r
    IF r.state != "ok" OR r.sig_ids is empty: SKIP this block   # absent / unreadable / other-goal / no patterns
    retrieved_sigs = r.sig_ids
    # On a diagnostic goal with no tied retrieval, retrieve BEFORE diagnosing (rb-10745, g-115-8751).
    FOR EACH sig_id in retrieved_sigs that you APPLIED to shape this execution
        (the Step 4 Memory Deliberation ACTIVE set -- NOT merely retrieved):
        # guard-575: a meta-pattern (one that predicts a prediction-error class,
        # e.g. sig-003) is recorded via hypothesis resolution in
        # reflect-on-outcome, NOT here -- skip those to avoid double-counting.
        IF sig_id names a meta-pattern: continue
        Judge against the ACTUAL outcome of this goal:
          - the signature's expected_outcome / lesson HELD here -> CONFIRMED
          - reality diverged / the lesson was wrong here        -> CORRECTED
        Bash: pattern-signatures-record-outcome.sh {sig_id} {CONFIRMED|CORRECTED}
        Log: "Pattern outcome: {sig_id} {verdict} from {goal.id}"
```

---

## Spark Check (Micro-Evolution)

Run after EVERY goal completion. This is the recursive self-improvement mechanism.

### Program-Alignment Response (boost_generative_sparks consumer)

Consumes the flag that aspirations-select's Program-alignment probe sets after three
misaligned verdicts in a row; without it that signal is dead. One call reads the flag
and, when set, clears it (compare-and-set, so it fires once):

```
Bash: boost-sparks-consume.sh
IF it prints "BOOST: consumed": read core/config/spark-handlers/program-alignment-boost.md and follow it
IF it exits 1: log its stderr line and go on; the flag stays for the next spark
```

### Goal-Level Spark

### Routine Spark Mode

When `outcome_class == "routine_spark"`, evaluate creative + hypothesis questions.
This keeps the hypothesis pipeline alive AND surfaces non-obvious insights from
routine work. Never skip it.

```
IF outcome_class == "routine_spark":
    routine_categories = (
        "hypothesis_generation",       # sq-009 — testable predictions
        "forward_prediction",          # sq-011 — what would break/change
        "experiential_hypothesis",     # sq-c09 — player perspective
        "first_principles",            # sq-016 — inherited assumptions
        "transfer",                    # sq-003 — cross-domain transfer
        "surprise",                    # sq-004 — did the outcome surprise us
        "self_evolution"               # sq-012 — does this outcome change my core purpose?
    )
    # id, category, text of the active ones. Exit 1 (unknown name, unreadable store): log its
    # stderr, call it without --category, keep the rows in the list. Same for the R2 read below.
    Bash: spark-questions-read.sh --active --brief --category <routine_categories, comma-joined>
    creative_routine_questions = result
    Log: "▸ Routine spark: evaluating {len(creative_routine_questions)} creative+hypothesis questions"
    For each question in creative_routine_questions:
        Ask the question about the just-completed goal
        If spark generated:
            Execute the spark action (hypothesis creation via the sq-009 handler,
            or first-principles via sq-016's, or transfer insight log;
            Read the handler file from Question handlers first)

    # ── Phase R2: Signal-escalated work discovery ──
    # If any creative spark fired, the recurring goal's output was interesting enough
    # to warrant checking whether it suggests new aspirations or actionable work.
    # Also check for strategic scan signals in working memory — these enrich the
    # spark evaluation even for seemingly routine outcomes.
    Bash: wm-read.sh strategic_scan_signals --json
    has_scan_signals = (result is not null and result != "null" and len(result) > 0)

    IF any_spark_fired OR has_scan_signals:
        # Escalate to generative sparks that were skipped by the routine filter
        # sq-007 (new aspiration?) and sq-013 (actionable work?)
        Bash: spark-questions-read.sh --active --brief --category aspiration_generation,work_discovery
        generative_questions = result
        Log: "▸ Routine spark ESCALATION: evaluating {len(generative_questions)} generative questions"
        For each question in generative_questions:
            Ask the question about the just-completed goal
            (include scan signal context from working memory if available)
            If spark generated:
                Execute the spark action (sq-007 handler creates aspiration,
                sq-013 handler creates goals or aspiration;
                Read its file from Question handlers first)
    # ONE spark-questions-increment.sh write for every question asked or fired above;
    # if any spark fired, --log also writes the routine_spark evolution-log row
    Bash: spark-record.sh --goal {goal.id} --asked <every id asked> --fired <ids that sparked> --no-answers [--log '<what changed, no apostrophe>']

    RETURN  # Skip full spark evaluation and Phase 6.5
```

### Adaptive Spark Questions
Read active spark questions via script instead of using hardcoded spark questions.
1. `bash core/scripts/spark-questions-read.sh --active --brief` → active questions (id, category, text)
2. Ask each active question about the just-completed goal
3. After the last one, the one `spark-record.sh` call below writes the counters (yield_rate recomputed) and the goal's `spark_answers`

Every `evolution_rules.review_interval_sessions` sessions, run `spark-review-plan.sh`:
- Retire each id in its `retire` list
- Fill `open_slots` from `candidates`, highest category need first
- Log the change via `echo '{"date":"<today>","event":"spark","details":"spark-question review: retired {id} (yield_rate {rate}); promoted {candidate-id}"}' | bash core/scripts/evolution-log-append.sh`

```
Bash: spark-questions-read.sh --active --brief
# ALL active spark questions evaluated for deep outcomes.
# No question count gating — full treatment regardless of outcome tier.
Log: "▸ Spark: evaluating ALL {len(result)} questions (outcome: {outcome_class})"
For each question in result:
    Ask the question about the just-completed goal
    If spark generated:
        Execute the spark action (add source, create article, log gap, etc.),
        reading its handler file first (Question handlers, below)
# ONE spark-questions-increment.sh write (yield_rate recomputed), then this goal's
# spark_answers on the experience record Phase 4.25 wrote, kept only if stamped in
# this iteration; the script finds the floor (why: rationale). Fail-open.
Bash: spark-record.sh --goal {goal.id} --asked <every id asked> --fired <ids that sparked> [--log '<what changed, no apostrophe>']
Log its line; `answers=not-kept (...)` says why the answers were not kept.
If any spark fired, pass --log: it writes the spark evolution-log row (`log=failed (...)`: not written).
```

#### Question handlers: read only the ones whose question fired

Each question's handler lives in its own file. When a question fires, Read its file before executing its spark action; do not read the handler of a question that did not fire. A question with no row here has no handler file: do what its question text asks.

| Question | Handler | File |
|---|---|---|
| sq-009, sq-c09 | Hypothesis generation | `core/config/spark-handlers/sq-009.md` |
| sq-012 | Self-evolution | `core/config/spark-handlers/sq-012.md` |
| sq-c05 | Data acquisition | `core/config/spark-handlers/sq-c05.md` |
| sq-014, sq-c04 | Memory curation | `core/config/spark-handlers/sq-014.md` |
| sq-013 | Work discovery | `core/config/spark-handlers/sq-013.md` |
| sq-019 | Integration path coverage | `core/config/spark-handlers/sq-019.md` |
| sq-007 | Aspiration generation | `core/config/spark-handlers/sq-007.md` |
| sq-015 | Meta-improvement | `core/config/spark-handlers/sq-015.md` |
| sq-018 | Verify-learning maintenance | `core/config/spark-handlers/sq-018.md` |
| sq-016 | First principles | `core/config/spark-handlers/sq-016.md` |
| sq-c08 | Failure stepping-stone | `core/config/spark-handlers/sq-c08.md` |

### Aspiration-Level Spark (when entire aspiration completes)
`run_aspiration_spark()`: Read `core/config/spark-aspiration-level.md` and follow it.

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
