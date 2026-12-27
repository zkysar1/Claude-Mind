---
name: tree
description: "Knowledge-tree operations entry point dispatching to sub-commands: read (node content), find (search), add (new node), edit (existing node), set (field update), decompose (split large node), split-overcap (verbatim split of a node too big to Read — MUST use for crit3/oversized nodes, never hand-split), distill (summarize), maintain (rebalance), stats (counts & health), validate (schema check). Use whenever the agent needs to read, modify, reorganize, or audit the world knowledge tree — the user says \"add a node about X\", \"update the Y node\", \"reorganize this category\", a Read of a tree node truncates, or reflection/encoding produces a tree write. Canonical entry point; never edit _tree.yaml or node .md files directly."
type: system
user-invocable: false
triggers: [knowledge-tree, tree-maintain, tree-decompose, tree-distill, tree-split, tree-split-overcap, over-cap-node, tree-node, tree-read, tree-add, tree-edit, tree-validate]
reads:
  - world/knowledge/tree/_tree.yaml
  - core/config/memory-pipeline.yaml
  - core/config/tree.yaml
writes:
  - world/knowledge/tree/_tree.yaml
  - world/knowledge/tree/**/*.md
  - world/knowledge/archive/*.md
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
  known_pitfalls: []
  reconsolidation_trigger: "After 10 invocations with declining success rate, trigger skill review"
conventions: [tree-retrieval]
minimum_mode: reader
revision_id: "skill-bootstrap-tree-cd036b"
previous_revision_id: null
---

# /tree — Knowledge Tree Operations

System skill (NOT user-invocable) that provides all knowledge tree operations as
discoverable sub-commands. Replaces the former `/tree-growth` skill and extends it
with granular read/write operations that any skill can call.

Supports recursive knowledge tree at arbitrary depth up to D_max=20.

## Mode Gate for Write Operations
For sub-commands: add, edit, set, decompose, split-overcap, distill, maintain, reparent
Bash: `session-mode-get.sh`
- If mode is `reader`: output "Tree write operations require assistant mode. Run `/start --mode assistant` to enable." STOP.
- If mode is `assistant` or `autonomous`: PROCEED.
Read-only sub-commands (read, find, stats, validate) work in all modes.

## Sub-Commands

```
/tree read <key>                    — Read node content + _tree.yaml metadata
/tree find <query>                  — Find best-matching nodes (wraps tree-find-node.sh)
/tree add <parent> <key> <summary>  — Create a new child node (atomic: _tree.yaml + .md)
/tree edit <key>                    — Read node for editing, update _tree.yaml after
/tree set <key> <field> <value>     — Update _tree.yaml metadata field
/tree decompose <key>               — Break a large node into children
/tree split-overcap <key> --boundaries "..." — Verbatim split of a node too big to Read
/tree distill <key>                 — Extract actionable kernel, archive narrative
/tree maintain                      — Full batch maintenance (DECOMPOSE, REDISTRIBUTE, DISTILL, SPLIT, SPROUT, MERGE, PRUNE, RETIRE)
/tree reparent <node> <new-parent>   — Move node (and subtree) to a new parent
/tree rename <node> <new-key>       — Change a node key; its files then move with world-move
/tree stats                         — Tree health overview
/tree validate                      — Consistency check
```

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Sub-Command: /tree read <key>

Read a node's content and metadata.

```
# Get metadata from _tree.yaml
node=$(bash core/scripts/tree-read.sh --node <key>)
# Returns: {key, summary, file, depth, node_type, capability_level, confidence, article_count, child_count, children, growth_state}

# Read the .md file
Read {node.file}

# Return both metadata and content
```

## Sub-Command: /tree find <query>

Find best-matching nodes by semantic text search.

```
results=$(bash core/scripts/tree-find-node.sh --text "<query>" --top 3)
# Returns: [{key, score, file, depth, summary, node_type}, ...]
# Use --leaf-only to restrict to leaf nodes
# Use --top N to limit results (default 3)
```

## Sub-Command: /tree add <parent> <key> <summary>

Atomic node creation, one command: `tree-add-child-node.sh` registers the child
under its parent in `_tree.yaml` (add-child + propagate, so the dedup and
child-limit gates run), reads the registration back, writes the `.md` with its
front matter (topic, `last_updated`, `poignancy`, `last_update_trigger` with the
full `$MIND_SID`, which tree-edit-since.py compares exactly; g-335-546), and
lists it in the parent's `## Children`. It derives the child's path from the
parent and picks the level: EXPLORE 0.30, or CALIBRATE 0.55 with `--verified`
(rationale/tree-node-initial-level.md). The judgment left to you is the summary,
the content and the poignancy.

```
# poignancy (g-306-26, BRD Gap 1a / Generative Agents 2304.03442): 1-3 routine ·
#   4-6 useful · 7-8 pivotal · 9-10 mission-altering — how durable + impactful
#   for FUTURE retrieval. Set at creation; the g-306-08 retrieve blend reads it.
# --verified: only when checked this session against a primary source, a
#   measurement or the code. --reason "<short why>" goes to the trigger source
#   and the L1 pick log. Content: markdown, NO front matter, on stdin.
bash core/scripts/tree-add-child-node.sh --parent <parent> --key <key> \
  --summary "<summary>" --poignancy <1-10> [--verified] [--reason "<why>"] <<'EOF'
<content>
EOF
# Exit 0 done (JSON: file, level, store, pointer) · 1 refused, nothing written
#   (e.g. a sibling covers the topic, or the key exists) · 3 registered but not
#   written: run the same command again, it resumes at the body.
```

## Sub-Command: /tree edit <key>

Read a node for editing, then perform the SEMANTIC re-evaluation that
Layer A cannot do mechanically.

Three-layer consistency model:
- **Layer A** (`tree-sync-check.sh` PostToolUse hook → `tree-front-matter-sync.py`)
  auto-fixes mechanical fields on EVERY tree-node Edit/Write, regardless of
  whether `/tree edit` was the entry point: front-matter `last_updated`,
  `last_update_trigger.session`, `last_update_trigger.source` (filled from
  in-flight goal if missing), and `_tree.yaml.<key>.last_updated`.
- **Layer B** (this Step 4) handles semantic fields that need LLM judgment:
  `_tree.yaml.summary`, front-matter `topic`, `last_update_trigger.type`.
- **Layer C** (`guard-503`) reminds direct-Edit callers (those who skip
  `/tree edit`) to run the semantic walk anyway when the body change was
  material.

```
# 1. Get node metadata
node=$(bash core/scripts/tree-read.sh --node <key>)

# 2. Read the .md file for editing
Read {node.file}

# 3. (Caller makes edits via Edit tool)
#    Layer A's PostToolUse hook fires automatically here, mutating
#    last_updated + trigger.session + trigger.source. Do NOT manually
#    re-stamp those fields — the hook owns them.

# 4. Layer B: SEMANTIC re-evaluation. Walk these three questions before
#    declaring the edit complete. Each is LLM-judgment that no script can
#    replace. Skip any question whose answer is genuinely "no change" —
#    but answer all three.

#    Q1 — TOPIC DRIFT
#      Re-read the body's H1 and the first paragraph.
#      Does front-matter `topic` still describe the same thing?
#      If body's scope shifted (e.g., was about "X retry logic", now covers
#      "X retry + Y fallback"), Edit the .md file's front-matter topic line
#      to match. Layer A will not touch topic.

#    Q2 — SUMMARY DRIFT
#      Read the current _tree.yaml summary:
#        bash core/scripts/tree-read.sh --node <key>
#      The `summary` field is what `retrieve.sh` shows in previews and
#      what the agent matches against during retrieval. If body added,
#      removed, or replaced a major topic, the summary likely no longer
#      describes the gist. Decision rule: would a future reader retrieving
#      by this summary be misled about what they'll find? If yes, refresh:
#        bash core/scripts/tree-update.sh --set <key> summary "<new one-line>"
#      Keep summaries dense and specific — they drive retrieval ranking.

#    Q3 — EDIT CATEGORIZATION
#      Set front-matter `last_update_trigger.type`. Layer A leaves this
#      blank because it cannot infer WHAT KIND of edit you made.
#      Common values:
#        - knowledge_reconciliation — corrected facts based on new evidence
#        - direct_correction       — typo, polish, formatting
#        - decompose               — split sections out into children
#        - distill                 — extracted kernel, archived narrative
#        - tree_growth             — added new content to a growing area
#        - audit_followup          — encoded an audit finding
#      This field drives session_artifacts_count.py — getting it right
#      matters for the productivity gate (maintenance vs real encoding).
#      Edit the .md file's front-matter to add/update the type line.

# 5. Propagate if confidence changed
bash core/scripts/tree-propagate.sh <key>
```

## Sub-Command: /tree set <key> <field> <value>

Update a single `_tree.yaml` metadata field.

```
bash core/scripts/tree-update.sh --set <key> <field> <value>
```

Fields that record a durable judgment (`maintain_exempt`, `decompose_exempt`, `saturated_topics`, which
blocks goal FILING on those topics): read `core/config/tree-modes/reference.md` before setting one.

## Sub-Command: /tree decompose <key>

The procedure lives in `core/config/tree-modes/decompose.md`, read only when decompose runs (LLM-reduction
item 414). After Step 0 and the mode gate, Read that file and follow it as if it stood here.

## Sub-Command: /tree distill <key>

The procedure lives in `core/config/tree-modes/distill.md`, read only when distill runs, directly or from
`/tree maintain` (LLM-reduction item 414). After Step 0 and the mode gate, Read that file and follow it as if it
stood here.

## Sub-Command: /tree split-overcap <key> --boundaries "{##-heading}|{##-heading}|..."

The procedure lives in `core/config/tree-modes/split-overcap.md`, read only when split-overcap runs, directly
or from distill or `/tree maintain` (LLM-reduction item 414). After Step 0 and the mode gate, Read that file and
follow it as if it stood here.

## Sub-Command: /tree maintain

Full batch maintenance: performs ALL tree growth operations (DECOMPOSE, REDISTRIBUTE, DISTILL, SPLIT,
SPROUT, MERGE, PRUNE, RETIRE). Two variants run the same operations with other caps:
`/tree maintain --backlog` (elevated caps, largest first) and `/tree maintain --stop-mode` (small caps
at /stop).

The procedure for all three lives in `core/config/tree-modes/maintain.md`, read only when maintain runs,
so a load for another sub-command does not carry it (LLM-reduction item 68). After Step 0 and the mode
gate, Read that file and follow it as if it stood here. Its references to other sub-commands
(distill, split-overcap, reparent) mean the files of those names beside it; `/tree add` step 3 means that
section of this file.

## Sub-Command: /tree reparent <node> <new-parent>

The procedure lives in `core/config/tree-modes/reparent.md`, read only when reparent runs (LLM-reduction item
414). After Step 0 and the mode gate, Read that file and follow it as if it stood here.

## Sub-Command: /tree rename <node> <new-key>

The procedure lives in `core/config/tree-modes/rename.md`, read only when rename runs (LLM-reduction item
414). After Step 0, Read that file and follow it as if it stood here.

## Sub-Command: /tree stats

Return tree health overview.

```
stats=$(bash core/scripts/tree-read.sh --stats)
# Returns: {total_nodes, by_depth, interior_count, leaf_count, ...}

Output:
  ## Tree Health
  - Total nodes: {stats.total_nodes}
  - By depth: {stats.by_depth}
  - Interior: {stats.interior_count}, Leaf: {stats.leaf_count}
  - Nodes ready to split: {list}
  - Nodes at risk of merge: {list}
  - Unmapped categories: {count}
```

## Sub-Command: /tree validate

Run consistency check.

```
validation=$(bash core/scripts/tree-read.sh --validate)
# Returns: {valid: true/false, errors: [...], warnings: [...]}

IF validation.valid:
  Bash: echo "Tree validation PASSED"
ELSE:
  Bash: echo "Tree validation FAILED: {errors}"
  Attempt auto-repair for: mismatched child_count, broken parent refs
```

## Constraints

- `K_max` (40, per core/config/tree.yaml): soft limit at all levels (can exceed when justified, log reason)
- `D_max` (20): hard limit — never create nodes beyond depth 20
- Never prune L1 domain nodes
- `tree_growth_log` is written BY THE SCRIPTS, not by hand (g-115-3210). The
  write paths append DECOMPOSE (batch: interior-flip + add-child), PRUNE
  (remove-child), REPARENT, RENAME (with a PRUNE row for the old key), L1_ADD
  and L1_RENAME. Ordinary child-add is
  deliberately NOT logged — it would bury the structural signal the log exists
  to carry. Do not hand-append rows; if an op you think belongs is missing,
  add it to `core/scripts/_growth_log.py` so BOTH the CLI and the daemon get
  it. (This line previously read "Always append ... for every structural
  change" — an instruction nothing enforced, which is why the log froze for
  3.7 months.)
- Always verify `min_articles_per_child` (2) before creating split children
- Nodes in `growth_state: growing` are protected from MERGE and PRUNE
- Path construction always computed from parent `file` field — never hardcoded
  (the L1..LN layout and the rule: `core/config/tree-modes/reference.md`)

## Output Format (for /tree maintain)

```
## Tree Growth Report — {date}

### Operations Executed
- DECOMPOSE: {parent} → {children} ({N} sections redistributed)
- REDISTRIBUTE: {parent} → content moved to {children_updated}, {new_children} new children
- SPLIT: {parent} → {children} ({N} articles redistributed)
- SPROUT: {node} created under {parent} ({N} articles)
- MERGE: {node} absorbed into {sibling} ({N} articles moved)
- PRUNE: {node} archived (empty leaf)

### Tree Health
{/tree stats output}

### Growth Log (last 5 entries)
{from tree_growth_log}
```

## Chaining

- **Called by**: any skill that needs tree operations, `/reflect-tree-update` (via sub-commands), `/aspirations` consolidation (via `/tree maintain`)
- **Reads**: `world/knowledge/tree/_tree.yaml`, node `.md` files, `core/config/memory-pipeline.yaml`, `core/config/tree.yaml`
- **Writes**: `world/knowledge/tree/_tree.yaml`, node `.md` files, `world/knowledge/archived/`
- **Does NOT call**: any other skills (pure tree operations)

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is the last tree-script call (`tree-find-node.sh`, `tree-add-child-node.sh`,
`tree-update.sh`, etc.) or the Edit/Write of a node `.md` file. Never end with a text
summary — the tree mutation IS the output.
