<!-- /tree maintain: read by .claude/skills/tree/SKILL.md only when it runs /tree maintain, /tree maintain --backlog or /tree maintain --stop-mode. Moved here verbatim from the skill (LLM-reduction item 68, 2026-12-18) so a load for another sub-command does not carry it. Sub-commands named below (distill, split-overcap, reparent) are the same-named files beside this one; `/tree add` step 3 is in the skill. -->

## Sub-Command: /tree maintain

Full batch maintenance — performs ALL tree growth operations. This is the same behavior
as the former `/tree-growth` skill.

### Operations (in order)

> **Retrieval-locality contract — K_max=40 (user directive 2026-07-14,
> supersedes the K=4 half of g-306-13 / board decision
> msg-20260619-075228-bravo-086; see decisions-board amendment of
> 2026-07-14).** DECOMPOSE and REGROUP remain STRUCTURAL, not line-count
> (outcome 3 — the `decompose_threshold` line trigger is retired). The
> original K=4 bound (Zhong et al., PRL 134:237402, 2025: recall saturates
> at `K_max^(D_retrieval-1)` leaves under a retrieval entry point) modeled
> hierarchical-descent retrieval; this deployment's `retrieve.sh`
> flat-scores nodes, the fleet never actioned a count-based regroup in
> practice (observed max fan-out 26 vs the 4-cap), and wide-shallow shapes
> shorten file paths (Windows MAXPATH). K_max and the derived leaf cap live
> in `core/config/tree.yaml` (single source of truth — tree.py derives
> `K_max^(D_retrieval-1)`; do NOT hardcode either number here). With
> K_max=40 the count trigger is effectively dormant: regroup/decompose fire
> on **semantic incoherence** (a hub whose children span unrelated topics),
> judged opportunistically when maintain is already touching the subtree.
> Both operations introduce intermediate category nodes and REPARENT
> existing children under them (moving nodes, preserving content + history)
> — they do NOT split `.md` sections. CAUTION when reparenting: git-tracked
> framework files (e.g. `.claude/rules/path-resolution.md`) hardcode some
> node paths — `tree-inbound-ref-fix.py` repairs tree-node bodies only;
> grep `.claude/` for any moved path.

Scan once: `Bash: tree-read.sh --maintain-plan --mode <standard|backlog|stop>`: the mode's
`caps`, the config `limits` and each op's list, cut to 10 rows (`counts`: full length; all
rows: the op's `--*-candidates`). A key printed `null` beside `<key>_error` (exit 2) is a
failed scan, never "no candidates".

#### 1. DECOMPOSE — Restore retrieval locality (subtree leaf overflow)

**Trigger** (STRUCTURAL): a non-root node whose retrieval subtree holds more
than the leaf cap (`K_max^(D_retrieval-1)`, derived from config) leaves. Reported by
`tree-read.sh --decompose-candidates` with `reason: leaf_overflow`,
`recommended_action: decompose`, plus `subtree_leaves` / `depth` / `child_count`.

**Steps**:
1. The plan's `decompose`.
2. For each candidate (largest `subtree_leaves` first), restore the derived leaf-cap bound
   by introducing intermediate category nodes that partition the children into
   <=K_max balanced semantic groups:
   a. Read the node and its children to find the natural clustering.
   a.5. COHERENCE GATE (rb-94: triage by coherence, not size). Before
        clustering, judge whether the node's content coheres as ONE document
        (catalog with catalog-wide governance, single-source analysis, thesis,
        design spec with shared components, living list) or contains multiple
        INDEPENDENT topics. If COHERENT, do NOT decompose — set
        `bash core/scripts/tree-update.sh --set <key> decompose_exempt true`
        and SKIP to the next candidate (the node is permanently exempted from
        decompose candidacy; this is the durable fix for the long-form
        false-positive churn rb-94 diagnosed). Only continue to b. when the
        node is genuinely INCOHERENT. Default to COHERENT when ambiguous —
        fragmenting a coherent doc is worse than leaving a large coherent one.
   b. Choose <=K_max kebab-case intermediate category names.
   c. Create the intermediate nodes as children of `<key>` (add-child), then
      REPARENT the existing children under the appropriate category via
      `bash core/scripts/tree-update.sh` reparent ops. Use `--encoding-source
      tree-maintain-decompose` so the L1 pick log (S9) attributes the new
      intermediates to structural maintenance, not agent-judgment SPROUTs.
   c2. **Move the files, repairing inbound cross-refs (g-115-1830)**: put this
      candidate's reparent `file_moves` in one JSON array and move them with ONE
      command, never mv (why, exit codes: `/tree reparent`):
      `echo '[{"old":"world/...","new":"world/..."}, ...]' | bash core/scripts/world-move.sh --reason "decompose <key>" --goal <goal-id> --apply`.
      It repoints other nodes' backtick refs to the old paths (g-115-1419);
      surface its REPOINTED line in the maintenance log.
   d. **Depth guard / grandfather**: skip any reparent that would push a child
      past `D_max` (20). If the subtree is already deep (grandfathered
      depth-5..8) and cannot be regrouped without exceeding the ceiling, LEAVE
      it — report-only, do not force-migrate. For a node that is intentionally
      broad by design (not just deep), record a durable `maintain_exempt`
      `["decompose"]` judgment so it stops re-surfacing every sweep — see the
      Durable exemption note (d2) under REGROUP below.
   e. Propagate confidence upward (`propagate` op).
   f. Append to `tree_growth_log`: `{op: DECOMPOSE, node, intermediates, date, reason: leaf_overflow}`
   Cap: process up to `config.max_decompose_per_invocation` candidates (default
   50, largest first — single source of truth core/config/tree.yaml).

#### 1.5. REGROUP — Cap fan-out at K_max (formerly REDISTRIBUTE)

**Trigger** (STRUCTURAL): an interior node with more than `K_max` (40, per core/config/tree.yaml) children.
Reported by `tree-read.sh --redistribute-candidates` with `reason: k_overflow`,
`recommended_action: regroup`, plus `child_count` / `children` / `depth`.

**Steps**:
1. The plan's `redistribute`.
2. For each candidate (largest `child_count` first):
   a. Cluster the >K_max children into <=K_max semantic groups (balanced
      regrouping on overflow).
   b. Create one intermediate category node per group as a child of `<key>`.
   c. REPARENT each existing child under its group's intermediate node
      (`tree-update.sh` reparent ops — moves nodes, preserves content/history).
   c2. **Move the files, repairing inbound cross-refs (g-115-1830)**: put this
      candidate's reparent `file_moves` in one JSON array and move them with ONE
      command, never mv (why, exit codes: `/tree reparent`):
      `echo '[{"old":"world/...","new":"world/..."}, ...]' | bash core/scripts/world-move.sh --reason "regroup <key>" --goal <goal-id> --apply`.
      It repoints other nodes' backtick refs to the old paths (g-115-1419);
      surface its REPOINTED line in the maintenance log. (This is the
      systemic auto-fix for the exact breakage the g-115-398 regroup hit — 8
      inbound refs across 7 nodes, then fixed by hand.)
   d. **Depth guard / grandfather**: skip reparents that would exceed `D_max`
      (20); leave grandfathered deep subtrees in place rather than force-migrate.
   d2. **Durable exemption (coherence judgment, g-115-1648)**: if a candidate is
      intentionally wide — a coherent interior hub (overview, chronological
      build/research log) or a grandfathered taxonomy cut that would be
      FRAGMENTED by a regroup — record that one-time judgment so it stops
      re-surfacing every sweep instead of re-deciding "leave it" each pass:
      `bash core/scripts/tree-update.sh --set <key> maintain_exempt '["redistribute"]'`.
      `get_redistribute_candidates` then skips it (skip_reason:
      `redistribute_exempt`). Use sparingly — exemption is a durable assertion
      that the node's width is correct by design, NOT a way to silence backlog.
      To later re-include the node, set `maintain_exempt '[]'`. Symmetric
      `"decompose"` exemption applies to the DECOMPOSE step above.
   e. Replace the parent body with a brief routing summary; propagate.
   f. Log to tree_growth_log: `{op: REGROUP, node, groups, date, reason: k_overflow}`
   Cap: process up to `config.max_redistribute_per_invocation` candidates (default 5).

#### 1.75. DISTILL — Concentrate low-utility nodes to actionable kernel

**Trigger**: leaf node where:
- `utility_ratio < distill_utility_threshold` (0.3) AND `retrieval_count >= distill_min_retrievals` (5)
- OR: `line_count > distill_line_threshold` (50) AND `utility_ratio < distill_line_utility_threshold` (0.5)
- OR: READ-CAP arms — `est_tokens >= distill_token_ratio * distill_token_cap`
  (0.8 × 25000). These split on whether the node is append-grown:
  `trigger == oversized_append_grown` (>= `distill_refresh_min_sections` dated
  sections) and `trigger == oversized_not_append_grown` (fewer). BOTH are
  returned by `--distill-candidates`; only the FIRST is a distill. See step 2.a0.

Thresholds from `core/config/tree.yaml` `pruning` section.

**Steps**:
1. The plan's `distill`.

   OWNERSHIP (g-115-4077) — each READ-CAP row also carries `owned_by`: the id of
   the goal already tracking that node, or `null`. Read it BEFORE treating this
   list as new work — cite that goal rather than re-censusing (sig-229).
   It ANNOTATES, it does NOT SUPPRESS: an owned row still appears and still takes
   the routing below. `null` is weak evidence, not proof — the join fails open.
   OWNER STRENGTH (g-115-10095, guard-6849) — the row also carries `owner_match`
   (`title` | `description`) and `owner_open` (bool). "Cite that goal" licenses a
   skip ONLY when `owner_match == "title"` AND `owner_open` is true AND the
   owner's title names that node's size (fold, split, carve, over-cap, read cap,
   distill): read it with `aspirations-query.sh --goal-field id <owner> --full`.
   A description-only match, a sweep or census goal, or a terminal owner is NOT an
   owner — route the row as unowned and name the false owner in the run record.
   Both fields `null` beside a non-null `owned_by` means strength unknown: do the
   lookup. Even a real owner is a PLAN, not evidence the work is under way
   (rb-12846): an OPEN, UNCLAIMED, executable carve plan for an over-cap row is
   carried out inside the pass (sha1 backup, verbatim split, tree-split-verify
   before and after install) and its evidence appended to the owner —
   `owned_by_open_goal_annotated_not_recensused` is no accepted skip reason for it.
   # Rationale (WHY annotate rather than filter, why `null` is weak, and the
   # two-census incident): core/config/rationale/distill-owned-by-annotation.md
2. For each candidate (in list order, up to `max_distill_per_invocation`):
   a0. ACTION ROUTING (g-115-4058) — read the candidate's `recommended_action`
      FIRST, before the coherence gate. This list is NOT all distills:
        - `recommended_action: regroup` (`trigger == oversized_not_append_grown`)
          -> do NOT invoke `/tree distill`, and do NOT route to REGROUP (§1.5) —
          that arm is DORMANT BY DESIGN and cannot fire on them. Route to the
          SPLIT-OVERCAP PATH FORK (§ split-overcap step 0) and SKIP to the next
          candidate.
        - `recommended_action: distill` -> proceed to 2.a below.

      Before taking the fork, CHECK est_tokens. This arm's trigger is PROACTIVE
      and splitting an under-cap node is a net harm (guard-2006 / rb-5894):
        - est_tokens >= 28369        -> over cap for certain: take the FORK below.
        - est_tokens <  25000        -> readable in one Read: the arm's "too big to
          Read" premise is FALSE for it. Do NOT do structural surgery — fall
          through to the 2.a coherence gate and let it distill on merit or mark
          `maintain_exempt`.
        - 25000 <= est_tokens < 28369 -> UNKNOWN, not over. Re-measure with a real
          tokenizer, or treat as under (conservative for a destructive-shaped op).

      THE FORK IS THE ROUTE — do not shorten this to "call split-overcap". Its
      step 0 is load-bearing: BOUNDARIES ARE INPUT, NEVER INFERRED. Enumerate the
      node's `##` headings with RANGED Reads (offset/limit — the cap hides them
      from a full Read), then branch:
        - a natural partition key exists (## sections per agent / per component)
          -> `/tree split-overcap <key> --boundaries "..."`
        - NO natural partition key, OR cross-cutting content sits NESTED inside
          one partition -> that is a DISTILL, not a split: `/tree distill`, STOP.
      A leaf with 0 children normally takes this second branch.
      # Rationale (WHY the regroup arm is dormant, WHY the floor is 28369, WHY
      # the fork may not be shortened): core/config/rationale/tree-distill-routing.md
   a. COHERENCE GATE (rb-94 / guard-896): body-read the candidate FIRST. If it
      coheres as one tight document flagged purely by low retrieval (niche, not
      bloated), set `maintain_exempt` to include "distill" and SKIP — do NOT
      distill (low util = under-instrumented, not bloat; the g-115-1534 over-flag
      class). The `/tree distill` sub-command enforces the same gate at step 1.5,
      and get_distill_candidates then skips the node's utility triggers durably.
      EXCEPTION: a candidate with `trigger == oversized_append_grown` (crit3) is
      NOT exempt from the COHERENCE gate — it is still too big to Read. But do
      NOT read that as "the rollup fires": crit3 takes the SHAPE FORK (§ distill
      step 1.6) first, and the rollup is non-destructive ONLY for shape (a), an
      append-grown series. For a CATALOG it deletes foundational sections that
      later ones reference, unrecoverably (guard-2109 / rb-6055). Route via 2.b
      and let the fork decide; never pre-commit to the rollup here.
   b. Otherwise invoke `/tree distill <key>`.
3. Log to tree_growth_log

Note: DISTILL candidates require utility data from Phase 4.26. New nodes with zero
retrievals are not eligible. This operation only fires after sufficient sessions
of utility tracking have accumulated signal.

#### 2. SPLIT — Decompose overloaded nodes

**Trigger**: `node.article_count > config.split_threshold` (currently 3)

**Steps**:
1. The plan's `split` (`growth_state: ready_to_split`)
2. Depth guard: abort if `parent.depth + 1 > D_max` (20)
3. Read all articles, cluster into 2-4 groups
4. Create child nodes (compute paths from parent `file` field)
5. Ensure `min_articles_per_child` (2) is met
6. Convert parent to interior, register children
7. Verify parent `child_count <= K_max` (40, per core/config/tree.yaml)
8. Log to tree_growth_log

#### 3. SPROUT — Add a new node for unmapped content

**Trigger**: `unmapped_categories` has entries

**Steps**:
1. The plan's `sprout`
2. Find best parent at any depth
3. Depth guard: abort if `parent.depth + 1 > D_max` (20)
4. Compute child file path from parent's `file` field
5. Create node, register via `tree-update.sh --add-child --encoding-source tree-maintain-sprout` (the --encoding-source flag attributes the new node to the SPROUT path in `meta/l1-pick-log.jsonl` — S9; pass --encoding-reason "<why this L1>" to enrich the entry), level+confidence as `/tree add` step 3
6. Log to tree_growth_log. K_max is soft limit.

#### 4. MERGE — Absorb sparse nodes into siblings

**Trigger**: `node.article_count <= merge_threshold` (1) AND no children, not `growing`

**Steps**:
1. The plan's `shrink` holds MERGE, PRUNE, RETIRE and the interior review, body-read gate
   applied (`--shrink-candidates --include-skipped`: why one was left). Act only on rows whose
   `verdict` is the op. For each `merge` row, move its articles to the most similar sibling.
2. Remove the node from the index (`tree-update.sh --remove-child <parent> <key>`), repoint inbound
   refs (`echo '[{"old":"world/<topic file>","new":"world/<sibling file>"}]' | py -3
   core/scripts/tree-inbound-ref-fix.py --apply`), then retire the topic file, never rm:
   `bash core/scripts/world-delete.sh world/<topic file> --successor world/<sibling file> --reason
   "merge <key> into <sibling>" --goal <goal-id> --apply`. Exit 2 lists the blocks the sibling lacks
   (an archive keeps bytes, not recall: guard-7756): fold each into the sibling and re-run.
   `--allow-uncontained "<why>"` only for lines dropped on purpose: say where they live or what
   superseded them. Exit 6 (fleet gate): leave the file; never blank it into a stub.
3. Log to tree_growth_log

#### 5. PRUNE — Remove empty dead-end nodes

**Trigger**: a `prune` row MERGE did not absorb: `article_count == 0`, childless, not L1, not
`growing`, body under `prune_stub_line_threshold` (10) non-blank lines (front matter excluded).

> **`article_count == 0` is NOT an emptiness signal** (it counts attached articles, not body; g-115-1534): prune only `prune` rows, never a `content_bearing` skip.

**Steps**:
1. Remove from `_tree.yaml` (`tree-update.sh --remove-child <parent> <key>`).
2. Move the file to the archive with ONE command (a copy left the original behind,
   unindexed; exit codes: `/tree reparent`):
   `echo '[{"old":"world/<node file>","new":"world/knowledge/archive/<key>-pruned-<date>.md"}]' | bash core/scripts/world-move.sh --reason "prune <key>" --goal <goal-id> --apply`.
   Log to tree_growth_log.

#### 5.5. RETIRE — Remove never-consulted dead nodes

**Trigger**: a `retire` row: never-retrieved leaf, not L1, not `growing`, stub body, 5+ sessions
old (`retire_sessions_unused`; `session_count` minus front-matter `last_update_trigger.session`,
an unknown age never qualifies).

**Steps**:
1. A row with `verdict: review` (`reason: retrieval_indexing_gap`) holds real content — do
   NOT retire. Flag in tree_growth_log: `{op: REVIEW, node, date, reason:
   "content-bearing but never retrieved — retrieval-indexing gap"}` and move on.
2. Remove node: `bash core/scripts/tree-update.sh --remove-child <parent> <key>`
3. Move its file to the archive with ONE command (a copy left the original behind,
   unindexed; exit codes: `/tree reparent`):
   `echo '[{"old":"world/<node file>","new":"world/knowledge/archive/{key}-retired-{date}.md"}]' | bash core/scripts/world-move.sh --reason "retire {key}: never retrieved in N sessions" --goal <goal-id> --apply`
4. Log to tree_growth_log: `{op: RETIRE, node, date, reason: "never retrieved in N sessions"}`

**Interior node review**: each `review` row (ALL children have `utility_ratio < 0.3`):
- Flag in tree_growth_log: `{op: REVIEW, node, date, reason: "all children low utility"}`
- Do NOT auto-retire interior nodes — the agent assesses whether the branch is dead or underutilized

#### 6. Compress

For any modified nodes, update topic file summaries.
Target compression ratio by depth: `compression_ratio = 10 * 1.5^(depth - 2)`

#### 7. Propagate parents

For any modified node, recursively propagate changes upward via:
```
bash core/scripts/tree-propagate.sh <node-key>
```
Then update parent .md files (capability map tables, summaries).

#### 8. Validate

```
validation=$(bash core/scripts/tree-read.sh --validate)
```
If validation fails: log errors, attempt auto-repair for common issues.

#### 9. Record Maintenance

Always invoked — records that `/tree maintain` ran to completion. Writes
`maintenance.last_maintain_at` so callers (aspirations precheck, reports,
consolidation audits) have a verifiable cadence signal. Cleared state
(`last_backlog_clear_at`) is auto-computed by tree.py from post-run debt
vs `tree_debt_check.debt_threshold` — the caller does not pass it.

**Instrumentation (required)**: As you perform actions in steps 1–5.5,
maintain an in-memory counter dict tracking what you actioned and what you
reasoned-past. Shape:

```
{
  "mode": "standard" | "backlog",
  "started_at": "<ISO timestamp captured at step 1 start>",
  "decompose":    {"actioned": N, "skipped_by_reason": {"coherent_concept": N, ...}, "children_created": N},
  "distill":      {"actioned": N, "skipped_by_reason": {"still_useful": N, ...}, "bytes_removed": N},
  "redistribute": {"actioned": N, "skipped_by_reason": {...}},
  "split":        {"actioned": N, "skipped_by_reason": {...}},
  "sprout":       {"actioned": N},
  "merge":        {"actioned": N, "skipped_by_reason": {...}},
  "prune":        {"actioned": N},
  "retire":       {"actioned": N, "skipped_by_reason": {...}}
}
```

`skipped_by_reason` keys are free-form strings chosen by the LLM
(e.g. `coherent_concept`, `still_useful`, `risk_of_fragmenting`). Use
concise, reusable reasons so aggregates stay readable. Python-side pre-filter
skip counts are computed automatically by tree.py (`has_children`, `no_file`,
`depth_at_dmax`, `file_not_found`, `read_error`, `below_line_threshold`,
`insufficient_retrievals`, `utility_above_threshold`) — do NOT include those
in your LLM-reported dict.

Pipe the counter dict as stdin JSON with `--with-run-record`. Wrapping the
JSON in a HEREDOC keeps special characters safe in bash:

```
bash core/scripts/tree-update.sh --record-maintenance --with-run-record <<'EOF'
{"mode":"standard","started_at":"...","decompose":{...},"distill":{...},...}
EOF
```

The script appends a full run record to `world/tree-maintenance-log.jsonl`
(merging pre-filter skip counts + llm-reported counts + post-run debt) AND
writes the `maintenance` cadence block as today.

Running without `--with-run-record` is still supported (legacy callers) and
skips the JSONL append. New maintain invocations should always include it.

`_tree.yaml.maintenance.last_maintain_at` is the SINGLE source of truth for
tree-maintenance cadence. Callers (Phase 8.8) read it via `tree-read.sh
--maintenance`. Do NOT add a working-memory mirror — the dual-source pattern
introduces divergence risk across crash boundaries with no compensating benefit.
The JSONL log is instrumentation, not an alternate cadence source.

### Completion Criteria (maintain only)

1. All DECOMPOSE candidates processed (or cap reached with remainder logged)
2. All REDISTRIBUTE candidates processed (or cap reached)
3. All SPLIT, SPROUT, MERGE, PRUNE operations evaluated AND executed where triggered
4. Validation passes
5. Tree node count changed if DECOMPOSE or SPLIT candidates existed
6. `maintenance.last_maintain_at` updated via `tree-update.sh --record-maintenance`

**Failure states** (do NOT mark goal completed):
- Candidates identified but not acted on
- "Will decompose later" / "next cycle" deferral
- Report-only output with no file mutations

### /tree maintain --backlog

Backlog cleanup mode for trees with accumulated structural debt.
Same operations as `/tree maintain` but with elevated caps. Standard caps live
in `core/config/tree.yaml` (single source of truth). Backlog mode multiplies
each standard cap by 1.5 (ceil), bounded by the corresponding `modifiable.max`
ceiling in `tree.yaml`:

- DECOMPOSE: `min(ceil(max_decompose_per_invocation * 1.5),
  modifiable.max_decompose_per_invocation.max)`
- REDISTRIBUTE: `min(ceil(max_redistribute_per_invocation * 1.5),
  modifiable.max_redistribute_per_invocation.max)`
- DISTILL: `min(ceil(max_distill_per_invocation * 1.5),
  modifiable.max_distill_per_invocation.max)`

Other differences from standard mode:
- Processes ALL candidates regardless of `growth_state` field value
  (standard mode requires `growth_state: ready_to_decompose` or checks threshold;
  backlog mode checks threshold directly for every leaf node)
- Processes candidates largest-first (DECOMPOSE by `subtree_leaves`, REGROUP by `child_count`)

**When to use**: Auto-invoked by aspirations loop Phase 8.7 and by
consolidation Step 6 when
`total > tree_debt_check.debt_threshold * 3`, `total` = the ACTIONABLE
tree-debt from `Bash: tree-read.sh --debt` (g-115-5421: bare low_utility
excluded; it still feeds the steps below but never this predicate).
Can also be run manually after deploying threshold changes.

**Steps**:
1. `Bash: tree-read.sh --maintain-plan --mode backlog`: its `caps` are the elevated caps.
2. Process DECOMPOSE candidates (up to elevated cap, largest first) —
   same steps as standard DECOMPOSE.
3. Process REDISTRIBUTE candidates (up to elevated cap, largest first) —
   same steps as standard REDISTRIBUTE.
4. Process DISTILL candidates (up to elevated cap, largest first).
5. Run SPLIT, SPROUT, MERGE, PRUNE, RETIRE with normal caps.
6. Log: "BACKLOG CLEANUP: {decomposed} decompositions, {redistributed} redistributions, {distilled} distillations, {total_new_nodes} new nodes created"
7. `Bash: tree-read.sh --validate` — verify structural integrity after bulk changes.
8. Record maintenance with `--backlog-mode --with-run-record`. Pipe the
    instrumentation counter dict (same schema as standard step 9, with
    `"mode":"backlog"`) on stdin. tree.py auto-computes whether backlog drained
    below `tree_debt_check.debt_threshold` and sets `last_backlog_clear_at`
    accordingly, AND appends a run record to `world/tree-maintenance-log.jsonl`.
    ```
    bash core/scripts/tree-update.sh --record-maintenance --backlog-mode --with-run-record <<'EOF'
    {"mode":"backlog","started_at":"...","decompose":{...},"distill":{...},...}
    EOF
    ```
    (Same single-source-of-truth rule as standard step 9 — no WM mirror.
    The JSONL log is instrumentation for drain-rate diagnostics.)

After backlog cleanup, subsequent `/tree maintain` calls use standard caps.

### /tree maintain --stop-mode

Stop-mode maintenance for session-end consolidation. Same operations as standard
`/tree maintain` but with a small fixed budget from `core/config/tree.yaml`
`stop_mode_caps` section. Designed to drain ~20% of standing structural debt per
/stop invocation while keeping /stop under 3 minutes wall-clock.

The three-tier cap relationship: standard 50 / backlog 75 / stop 5. Read
`stop_mode_caps` in `tree.yaml` for the full ratio across all op types.

Caps (from `stop_mode_caps` in `core/config/tree.yaml`):
- DECOMPOSE: `stop_mode_caps.max_decompose_per_invocation` (default 5)
- REDISTRIBUTE: `stop_mode_caps.max_redistribute_per_invocation` (default 1)
- DISTILL: `stop_mode_caps.max_distill_per_invocation` (default 2)
- SPLIT: `stop_mode_caps.max_split_per_invocation` (default 1)
- SPROUT: `stop_mode_caps.max_sprout_per_invocation` (default 0 — do NOT create new debt during /stop)
- MERGE: `stop_mode_caps.max_merge_per_invocation` (default 1)
- PRUNE: `stop_mode_caps.max_prune_per_invocation` (default 1)
- RETIRE: `stop_mode_caps.max_retire_per_invocation` (default 1)

Other behavior identical to standard mode (processes candidates largest-first).

**When to use**: Invoked from `core/config/consolidation-housekeeping.md` Step 6
when stop_mode is active. NOT auto-elevated to backlog mode (the whole point is
small budget, not big drain). NEVER invoked from a normal iteration close — that
path uses standard or backlog caps based on the debt threshold.

**Why this exists** (Magic Wand #4 — see `core/config/modes/autonomous.md`
"Stop-mode does work"): pre-2026-05-08, stop_mode skipped /tree maintain
entirely under tight context, leaving decompose candidates to accumulate for
weeks. The fix isn't "skip more to save time" — it's "do a small budget per
stop so the queue drains over many stops." Sibling principle: pending-questions
sweep (Lane B), structural-progress productivity axis (Lane D #1).

**Steps**:
1. `Bash: tree-read.sh --maintain-plan --mode stop`: its `caps` are `stop_mode_caps`.
2. Process DECOMPOSE candidates (up to stop cap, largest first).
3. Process REDISTRIBUTE candidates (up to stop cap, largest first).
4. Process DISTILL candidates (up to stop cap, largest first).
5. Run SPLIT, MERGE, PRUNE, RETIRE with stop caps. SKIP SPROUT (cap=0 means
   no new node creation during /stop — bias toward draining, not adding).
6. Record maintenance with `--stop-mode --with-run-record`. Pipe the
   instrumentation counter dict (same schema as standard, with `"mode":"stop"`)
   on stdin. Sets `maintenance.last_stop_mode_at` for cadence visibility.
   ```
   bash core/scripts/tree-update.sh --record-maintenance --stop-mode --with-run-record <<'EOF'
   {"mode":"stop","started_at":"...","decompose":{...},"distill":{...},...}
   EOF
   ```
   The JSONL log entry at `world/tree-maintenance-log.jsonl` records `mode: "stop"`
   and the per-op `actioned` counts. The Lane D #1 productivity-gate structural
   axis reads these entries to credit /stop-time drain as legitimate work.
