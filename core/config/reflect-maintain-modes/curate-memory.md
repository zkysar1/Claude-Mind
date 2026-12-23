# /reflect-maintain — Mode: Curate Memory (--curate-memory)

Moved verbatim out of `.claude/skills/reflect-maintain/SKILL.md` (LLM-reduction item 55), so an
invocation loads only the mode it runs. The skill's `## Mode:` heading for this mode points here;
the other mode lives in `curate-aspirations.md`. The Chaining Map and Return Protocol stay in the skill.

This sub-skill implements Mode 5 of `/reflect` plus the Active Forgetting & Knowledge Maintenance system. It is invoked by the parent `/reflect` router when `--curate-memory` is specified, or during `--full-cycle` as a light sweep scoped to categories touched in the session. It retires stale/low-utilization strategies, guardrails, reasoning bank entries, and pattern signatures, and implements hippocampal-inspired active forgetting.

Triggered by: spark question sq-c03/sq-c04, `--full-cycle` light sweep, or `stale_strategy` evolution trigger.

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 1: Gather Candidates

Scope: If triggered by spark/stale_strategy, scope to that category only. If triggered by `--full-cycle`, scope to categories touched this session.

### 1a: Stale Strategies
```
Bash: strategies.sh list --json   # rc 2 = store unreadable or failed the parse control (guard-2750): no count
For each id in `stale` (active, last_reinforced > 30 days, times_applied 0):
  add to candidates with reason "unused for 30+ days"
# `undecided` ids have a field the parse could not read: read them, never count them fresh.
# While counter_live is false no times_applied has ever moved, so a 0 cannot separate dead
# guidance from unrecorded use (guard-841): never retire on times_applied alone.
```

### 1b-1e: Guardrails, Reasoning Bank, Pattern Signatures, Experiences
```
Bash: experience-archive.sh  # sweep stale experiences to archive first
Bash: curation-candidates.sh [--scope <cat1,cat2>]  # the scope rule above
```
Read-only. It reads each whole active store (a retirement sweep must see every entry, never a
retrieve.sh top-K: g-115-3570) and prints one JSON block per kind:

- **`guardrails`, `rb`:** `candidates` are the dead entries, `_curation_predicate.is_dead_entry` at
  guard-707's bar: `times_helpful + times_cited + times_inferred_helpful == 0` AND
  `retrieval_count >= 200` AND `age_days >= 60`, on the live sidecar counters (guard-841, not bare v1
  `utilization_score`: rb-2165, g-115-1605). guard-707's hard keeps from
  `bulk-retire-dead-entries.py` (a live doc citation, an open review window) are applied: those
  entries come back under `kept` with `keep_reasons`, and stay. `wm_scan` adds the every-20-goals
  scan's counts.
- **`signatures`:** `reasons` names what fired: `contradicted` (accuracy < 0.30 over >= 10
  outcomes), `noise` (retrieved >= 10 times, < 2 outcomes), `stale` (no outcomes, >= 10 sessions
  since `created_session`).
- **`experiences`** (`experience-read.sh --least-retrieved 10`): `unused` ids (older than 30 days,
  never retrieved; the sweep archives them) and `tree_node_flags`, related tree nodes not updated in
  30 days: curation candidates for a MERGE into the parent during `/tree maintain`, never a
  retirement (`tree_nodes_unread`: no readable `last_updated`).

Exit 2: a block carries `error`: a reader failed, a probed field is in no record (rb-245: fix the
field path in the script, never override), or the citation scan failed its controls. That kind
was NOT read: it is not zero candidates, so retire nothing from it; the other blocks stand. Decide
each `candidates` row in Step 2.

If no candidates found: log "No retirement candidates found", return empty result.

## Step 2: Evaluate (Agent Judgment — NOT Automatic)

For each candidate:
1. Read full content of the artifact
2. Assess:
   - Is there a better replacement already in the knowledge base?
   - Has the domain context changed since this was created?
   - Would removing this leave a gap in our reasoning capabilities?
3. Decision: **RETIRE** | **KEEP** | **REVISE** (flag for update, don't retire)

IMPORTANT: Retirement is never automatic. The agent must reason about each candidate.

### Step 2.5: Decision Rule Auto-Promotion to Guardrails

Promote mature Decision Rules to guardrails (criteria: `core/config/conventions/decision-rules.md`).

```
Bash: bash core/scripts/decision-rule-promote.sh --plan
    # One row per eligible rule: <id>, the node's counts, the rule. Drop any rule
    # too vague to act on (decision-rules.md "Bad rules"), then promote the rest:
Bash: bash core/scripts/decision-rule-promote.sh --apply --ids <id>,<id>
    # Adds each guardrail and marks its rule [promoted: guard-NNN]. Exit 3 = a row
    # was refused (rule left unmarked); 5 = a guardrail landed unmarked (it says which).
```

### Step 2.55: Decision Rule Active Forgetting (E8)

Tree-node Decision Rules with `applied: 0` (or no `applied:` suffix) that
have aged past `decision_rule_retire_days` (default 60) are candidates for
retirement. The counter is maintained by aspirations-execute Phase 4.04
(E8): if a rule has never been cited as informing execution after 60 days
of being present, it's dead weight and should be removed so retrieval
surfaces fewer noisy rules. That holds only while the counter is live: its
only writer is agent self-report, so an absent `applied:` suffix means
UNMEASURED, not unused. The gate below measures whether it is live.

```
Bash: bash core/scripts/decision-rules-coverage.sh
    # LIVENESS GATE (g-115-10119), fail CLOSED: one read-only JSON line. Go on ONLY if it
    # carries `"verdict": "GO"`. On "SKIP", an error or no line at all, retire NOTHING: log
    # "DECISION RULE RETIREMENT SKIPPED: <reason>" and end this step. Never swap the verdict
    # for a census of your own. Rationale (WHY these conditions and this floor):
    # core/config/rationale/decision-rule-retirement-gate.md
Bash: tree-read.sh --leaves
For each leaf:
    Read node .md, parse `## Decision Rules` section
    For each rule (its "- " line and the lines indented under it):
        Parse the `— applied: N (YYYY-MM-DD)` suffix if present, on any of its lines
        applied_count = N (default 0 if suffix absent)
        last_applied = date from suffix (default null)
        Parse the `— source: g-NNN-NN` field
        # source goal carries creation timing; derive rule age from the
        # source goal's completed date (aspirations-read.sh --id <gid>)
        # OR from node.last_updated as a fallback

        IF applied_count == 0 AND rule_age_days > 60:
            Mark for retirement (decision-rule-retire.sh below archives the rule, then removes it)
            Log: "DECISION RULE RETIRED (never applied): {rule_text[:80]}... in {node.key}"

After scanning all leaves, retire each node's dead rules with ONE command per
node, never an Edit. Give it each rule's first line (its "- " line); the lines
indented under it go with it. The command appends each rule, exactly as it
stands, to the node's `.archive/<key>.retired-rules.md`, lands that copy in the
store, and only then removes the rules, so no retired rule is lost (guard-7756):

    printf '%s\n' "<each rule's first line>" ... | bash core/scripts/decision-rule-retire.sh \
        --node-path <node file> --reason "never applied, <N> days" --source reflect-maintain

Exit 2 = a line is not the first line of a rule in one of that node's Decision
Rules sections; nothing was written, so re-read the node and pass only the "- " lines.
Exit 5 = it stopped part way and nothing is lost: the message says whether the
rules are still in the node, in the archive, or both; run it again later. Keep
Step 2.5 (auto-promotion) and Step 2.55 (active-forgetting) symmetric — they
read the same rules but trigger opposite actions based on the `applied` counter.

Fail-open: if the source-goal lookup fails for a rule, default to
node.last_updated as the age proxy. Never retire a rule whose age cannot
be determined at all (treat unknown age as fresh).
```

### Step 2.6: Tree Node Utility Curation

Identify tree nodes for DISTILL or RETIRE based on accumulated utility signals.

```
Bash: tree-read.sh --distill-candidates
IF candidates exist:
    Report: "{N} tree nodes eligible for DISTILL"
    For each candidate:
        Add to curation_result as: {type: "tree_node", key, utility_ratio, action: "DISTILL"}

Bash: tree-read.sh --leaves
For each leaf with retrieval_count == 0:
    Bash: aspirations-read.sh --meta → session_count
    IF node has existed for retire_sessions_unused (5) sessions:
        Add to curation_result as: {type: "tree_node", key, action: "RETIRE", reason: "never retrieved"}

# Actual DISTILL/RETIRE execution happens via /tree maintain (session-end consolidation Step 6).
# This step identifies candidates and reports them.
```

### Step 2.7: Tree-Node Cluster Archival (D2 — g-303-29)

LLM-reviewed, cluster-aware archival of stale LEAF nodes — the tree-node-specific
lane of this fire (design: relevance-aware cluster-resurgence refresh, rb-2338).
Engine: `core/scripts/tree-archive.sh`. **NATURAL-GATED DORMANT**: when
`tree_archival.archives_per_pass == 0` (the default), this lane scans + LLM-reviews +
applies keep/refresh ONLY — it applies ZERO `archive` verdicts. Raising the cap
activates destructive archival. Interior nodes are NEVER archived; default-to-keep
under uncertainty (verify-before-assuming applied to deletion). Single-writer for
`last_relevant_at` + `node_type:archived` (guard-155/rb-254).

```
Bash: bash core/scripts/tree-archive.sh scan
Parse JSON: candidates[], dormant, candidate_count.
IF candidate_count == 0: skip this lane (no output).
# Scoping (mirrors the fire's discipline): on a spark/stale_strategy or --full-cycle
# trigger, restrict to candidates whose category was touched this session (pass
# `scan --scope <comma-keys>`); the weekly recurring full-tree pass runs unscoped.
FOR EACH candidate in candidates:
    IF candidate.refresh_eligible:
        # A cluster member was retrieved within the lookback window → project
        # resurgence. Refresh the whole cluster (non-destructive), skip archival.
        Bash: bash core/scripts/tree-archive.sh apply {candidate.key} refresh
        Report: "tree-archival: refreshed cluster of {candidate.key} (resurgence)"
        CONTINUE
    # Per-candidate LLM review (design §3). Read the node body + cluster context
    # (tree-read.sh the node; the scan JSON already carries cluster + members'
    # last_retrieved). Decide exactly ONE verdict: keep | refresh | archive |
    # decompose-first. DEFAULT TO KEEP under uncertainty — archival is
    # high-blast-radius and the bytes are the team's persistent memory.
    IF verdict in (keep, refresh, decompose-first):
        Bash: bash core/scripts/tree-archive.sh apply {candidate.key} {verdict} --reason "{one-sentence evidence}"
    ELIF verdict == archive:
        IF dormant:
            # Natural gate: report the recommendation but do NOT archive.
            Report: "tree-archival: would archive {candidate.key} (dormant — archives_per_pass=0; not applied)"
        ELSE:
            Bash: bash core/scripts/tree-archive.sh apply {candidate.key} archive --reason "{one-sentence evidence}"
            Report: "tree-archival: archived {candidate.key} (reversible: tree-archive.sh restore {candidate.key})"
    Add to curation_result: {type: "tree_node_archival", key: candidate.key, decision: verdict}
```

## Step 3: Execute Retirements

For each RETIRE decision:
1. Set `status: retired`
2. Set `retirement_date: {today}`
3. Set `retirement_reason: "{brief explanation}"`
4. If strategy: append summary to `meta/strategy-archive.yaml` retired section
5. Log retirement event via `evolution-log-append.sh`:
   ```bash
   echo '{"date":"<today>","event":"memory_curation","details":"retired {type} {id}: {reason}"}' | bash core/scripts/evolution-log-append.sh || echo "rc=$?"
   ```

## Step 4: Journal Entry + Return Result

Log curation activity to journal. Return:
```yaml
curation_result:
  candidates_found: {N}
  retired: {N}
  kept: {N}
  flagged_for_revision: {N}
  details: [{artifact_id, decision, reason}]
```

---

## Active Forgetting & Knowledge Maintenance (Hippocampal)

Enhanced decay model inspired by hippocampal memory consolidation and active forgetting.
Reference: `core/config/memory-pipeline.yaml` for full configuration.

### Decay Model

```
retention = e^(-days_since_reinforcement / (lambda * importance * type_decay))

Where:
  days_since_reinforcement = days since last RETRIEVAL or last UPDATE (whichever is more recent)
  lambda = 30 (base half-life in days, from core/config/memory-pipeline.yaml)
  importance = encoding_score from memory pipeline (0.15 - 1.0)
  type_decay factors (from core/config/memory-pipeline.yaml):
    validated_strategy: 3.0   # Strategies with strong evidence decay slowest
    strategy: 2.0
    pattern: 1.5
    violation: 1.0
    analysis: 0.7
    refuted: 0.3              # Refuted strategies decay fastest
```

### Retrieval Strengthening

When any skill reads a knowledge article during active use (not just indexing):
```
retrieve.py updates the node's INDEX entry (_tree.yaml), not its front matter:
  retrieval_count += 1
  last_retrieved = today
This resets days_since_reinforcement to 0 — the hippocampal "retrieval practice" effect.
Frequently-used knowledge persists; unused knowledge decays.
```

### Active Pruning — SUPERSEDED by Step 2.7

The per-leaf "retention < 0.4 → archive or deprecate" sketch that stood here (headed
"run during /aspirations evolve") is RETIRED. Step 2.7 (`tree-archive.sh`, D2 / rb-2338)
is the ONLY tree-leaf pruning engine: 180d past effective relevance (`last_retrieved`,
`last_relevant_at`, `last_updated`), cluster-resurgence refresh, default-to-keep, and
dormant while `tree_archival.archives_per_pass == 0`. The two disagree: measured
2026-09-16 (bravo, `uname -r` 6.8.0-139-generic), the sketch put 54
of 1203 leaves below 0.4 — no leaf carries `importance` or `encoding_score`, so it
reduces to e^(-days/30) — while `tree-archive.sh scan` returned 0 candidates.
Read the reinforcement fields from `tree-read.sh --leaves` or `--node`: `--summary`
(0 of 1617 nodes) and node front matter (0 of 1203 leaves) carry no `last_retrieved`,
so a retention computed from either reads every leaf as never retrieved and flags
844 of 1203 (70.2%).

### Interference Detection

When new knowledge contradicts existing knowledge:
```
1. Flag both articles as "interfering" in YAML front matter:
   interference_with: ["path/to/contradicting-article.md"]
2. During next /replay session, prioritize resolving the interference
3. Resolution: one article strengthened (evidence wins), other weakened or accommodation triggered
4. Log schema operation to agents/<agent>/developmental-stage.yaml:
   type: "accommodation" if framework changes, "assimilation" if framework holds
```

### Reconsolidation on Retrieval

```
When an article is retrieved for use in a hypothesis (during evaluation):
  Set reconsolidation_window: true in article front matter
  During that session, any new evidence about the article's topic
  can UPDATE the article directly (not just append) — beliefs become temporarily labile
  After session end (consolidation pass): reset reconsolidation_window: false
  This is how strategies get updated with new evidence rather than accumulating stale content
```

Keep `meta/meta-knowledge/_index.yaml` `count` and `entries` in step with the articles in `meta/meta-knowledge/` when a cycle adds or retires one.
