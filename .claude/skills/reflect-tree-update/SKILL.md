---
name: reflect-tree-update
description: "Implements the Shared Tree Update Protocol used by every reflection path: identifies the affected knowledge-tree node, updates the target's content and metadata, propagates signals upward through parent nodes, and logs capability events. Use whenever any reflection or encoding writes to a tree node and parents must reflect the change (confidence rollup, capability-level propagation). Called automatically by /reflect-on-outcome (Hypothesis mode) and /reflect-on-self (Patterns mode)."
user-invocable: false
parent-skill: reflect
triggers:
  - "/reflect-tree-update"
conventions: [tree-retrieval]
minimum_mode: assistant
revision_id: "skill-bootstrap-reflect-tree-update-7eae29"
previous_revision_id: null
---

# /reflect-tree-update — Tree Update Protocol

This sub-skill implements the shared Tree Update Protocol used by `/reflect-on-outcome` (Hypothesis mode) and `/reflect-on-self` (Patterns mode). It is invoked after any reflection that updates memory tree nodes, to propagate new insights upward through the tree hierarchy. After EVERY reflection, update the memory tree to propagate new insights upward.

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 1: Identify Affected Node (Dynamic Lookup)

Ask the category registry for the node — never hardcode category->path, never search the tree
for the label (`core/config/conventions/category-registry.md`, "The node a step works on"):
```
found=$(bash core/scripts/category-resolve.sh --label "{hypothesis.category}")
IF found.answer == "node":
    node = {key: found.tree_node, file: found.file}
ELSE:   # no-node or no-category
    Output: "no node for category {hypothesis.category} ({found.reason})"
    bash core/scripts/retrieve.sh --category "<the insight in one line>" --depth shallow
    IF one of the tree nodes it returns is where the insight belongs:
        node=$(bash core/scripts/tree-read.sh --node <its key>)   # say in the output that it came from a search
    ELSE:
        echo '{"node_key": null, "reason": "no node for category {hypothesis.category}: <insight in one line>", "source_goal": "<goal-id>", "priority": "MEDIUM", "created": "<today ISO>"}' | bash core/scripts/wm-append.sh knowledge_debt
        bash core/scripts/wm-read.sh knowledge_debt --json   # read-back: verify the row landed; if absent, say so instead of reporting it recorded
        IF the append exits non-zero: Output the insight in one line and "knowledge_debt NOT recorded" so it is not lost
        STOP — no tree update in this run
target_file = node.file
```
Also update performance nodes as needed, each by the same lookup (answer not `node`: skip it):
- Pattern/violation discovery → `bash core/scripts/category-resolve.sh --label "pattern-extraction"`
- Calibration insight → `bash core/scripts/category-resolve.sh --label "calibration-analysis"`
- Accuracy change → `bash core/scripts/category-resolve.sh --label "hypothesis-accuracy"`

## Step 2: Update Target Node (Depth-Generic)

Behavior depends on whether the target node is a leaf or interior node:

**If target is a LEAF node AND insight is substantial (>1 sentence) AND depth < D_max (20):**
1. Create a NEW child .md file under the leaf's directory
2. Register child and convert former leaf to interior:
   echo '{"key":"<child-key>","summary":"<summary>"}' | bash core/scripts/tree-update.sh --add-child <parent-key> --encoding-source reflect-tree-update
   # --encoding-source attributes the new child to the Shared Tree Update Protocol
   # in meta/l1-pick-log.jsonl (S9). Auto-logging fires regardless; this enriches
   # the entry. Pass --encoding-reason "<why this L1>" when there's a 1-line
   # semantic justification worth capturing.
   # The add-child enforces a pre-create dedup gate (Phase 2 curation).
   # On exit 3 (summary overlap with an existing sibling under the new parent),
   # read the rejected JSON from stderr for `sibling_key` and UPDATE that sibling
   # in place with the new insight — do NOT retry with a different key.
   # Exit 2 (exact key match) signals the new-child name collides with a sibling.
   bash core/scripts/tree-update.sh --set <former-leaf-key> node_type interior
3. Move the original leaf content into a child if needed, then add the new child
4. Invoke `/tree validate` to check the structural change

**If target is a LEAF node AND insight is brief (1 sentence or less):**
1. Read the leaf's .md file (use `Edit` to update — never `Write` on existing node files)
2. EXTRACT PRECISION: Scan insight for exact values (numbers, thresholds, code refs,
   formulas, error codes, config values). Build precision items:
     {type, label, value (VERBATIM), unit, context}
   See core/config/conventions/precision-encoding.md for schema and extraction heuristics.
3. IF precision items found:
     Append to "## Verified Values" section (create if missing):
       For each item: - **{label}**: `{value}` {unit} — {context}
4. Add compressed qualitative insight to "Key Insights" section (1-3 sentences)
5. CONSISTENCY SCAN: Re-read the FULL node. If your edit changed a factual claim
   (number, threshold, axis count, status, architecture detail), search the entire
   article for other references to the OLD value. Long articles accumulate references
   to the same fact across multiple sections. Use Edit with replace_all where the
   old string is unambiguous, or fix each occurrence individually. Do not leave
   stale values in historical context — add "(now {new_value})" annotations instead.
6. Count the article:
   echo '{"operations": [
     {"op": "increment", "key": "<node-key>", "field": "article_count"}
   ]}' | bash core/scripts/tree-update.sh --batch
   Do not set accuracy, sample_size or confidence here: `tree-accuracy-sync.sh` recounts them
   from the resolved hypotheses and writes them onto the category's `accuracy_node`.
7. Check growth triggers:
   Read core/config/tree.yaml for split_threshold
   Decompose is STRUCTURAL, not line-count (g-306-13; board msg-20260619-075228-bravo-086).
   Do NOT compute a line count and do NOT set growth_state ready_to_decompose:
   tree.py get_decompose_candidates selects on leaves-under-node >
   K_max^(D_retrieval-1) and never reads decompose_threshold, so a line-count
   flag is INERT — it writes a field no reader acts on. Ask the tool instead:
     bash core/scripts/tree-read.sh --decompose-candidates
     If the node is listed: Invoke /tree maintain
   Elif article_count crossed split_threshold:
     bash core/scripts/tree-update.sh --set <node-key> growth_state ready_to_split
     Invoke `/tree maintain`
8. Check if `capability_level` threshold crossed:
   - EXPLORE (<0.30) → CALIBRATE (0.30-0.60) → EXPLOIT (0.60-0.80) → MASTER (>0.80)

**If target is an INTERIOR node:**
1. Navigate to the most specific child matching the insight's topic
2. Recurse: apply this same Step 2 logic to that child node
3. Continue recursing until a leaf is reached

## Step 3: Propagate Upward (Recursive Parent Chain)

If capability_level changed OR major pattern discovered:
```
result=$(bash core/scripts/tree-propagate.sh <node-key>)
# Returns: {source_node, ancestors_updated, capability_changes}
IF result.capability_changes is non-empty:
  For each changed ancestor: Read ancestor.file (.md), update capability map table in body text
If propagation reaches root and triggers domain-level shift:
  bash core/scripts/tree-update.sh --set root summary "<updated>"
```

## Step 4: Log Capability Events

If a capability level changed:
```
Bash: echo '{"date":"<today>","event":"capability_unlock","details":"{topic} upgraded from {old_level} to {new_level}"}' | bash core/scripts/evolution-log-append.sh
```

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is `evolution-log-append.sh` (capability unlock) or the last
`tree-set.sh` propagation write. Never end with a text summary of the update.
