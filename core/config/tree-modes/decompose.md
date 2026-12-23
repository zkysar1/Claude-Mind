<!-- /tree decompose: read by .claude/skills/tree/SKILL.md only when /tree decompose runs. Moved here verbatim from the skill (LLM-reduction item 414, 2026-12-22) so a load for another sub-command does not carry this body. -->

## Sub-Command: /tree decompose <key>

Break a single large node into children. Same as DECOMPOSE operation but targeted.

```
# 1. Read the node
node=$(bash core/scripts/tree-read.sh --node <key>)
Read {node.file}

# 1.5. COHERENCE GATE (rb-94: triage by coherence, not size). The size
#      threshold over-flags long-form domain nodes. Before clustering, judge:
#      do the ## sections cohere as ONE document (catalog with catalog-wide
#      governance, single-source analysis, thesis, design spec with shared
#      components, living list), or are they multiple INDEPENDENT topics that
#      would each retrieve on their own? If COHERENT, do NOT decompose —
#      mechanical splitting fragments retrieval and orphans cross-cutting
#      sections. Record the judgment so the node never re-surfaces as a
#      false-positive candidate:
#        bash core/scripts/tree-update.sh --set <key> decompose_exempt true
#      and STOP (get_decompose_candidates now skips decompose_exempt nodes).
#      Only proceed to step 2+ when the node is genuinely INCOHERENT.

# 2. Depth guard: abort if depth + 1 > D_max (6)
IF node.depth + 1 > 6: abort "Cannot decompose — at max depth"

# 3. Identify ## sections, cluster into 2-4 groups
# 4. For each cluster:
#    a. Choose kebab-case child name
#    b. Compute child path from parent file field (strip .md, use as dir)
#    c. Create child .md with front matter
#    d. Move relevant ## sections into child
# 5-8. Atomically convert parent + register children + propagate (ONE batch call):
# ⚠ THE node_type SET BELOW LOOKS REDUNDANT AND IS LOAD-BEARING — DO NOT DELETE.
# batch add-child already auto-flips a leaf parent to interior on its own
# (tree.py cmd_batch, g-115-1437, pinned by
# test_batch_add_child_flips_parent_leaf_to_interior), so this op changes no
# state and reads like dead code a cleanup should remove. It is what
# core/scripts/_growth_log.py RECOGNIZES as "this batch is a decompose"
# (g-115-3210) — an explicit set-interior plus add-child on the same key. The
# auto-flip is invisible to that check because it mutates the tree, not the
# ops list. Remove this line and DECOMPOSE rows silently stop being written,
# exactly as they silently were not written for 3.7 months before g-115-3210.
# Pinned by test_growth_log.py::test_producer_batch_shape_still_carries_the_signature.
echo '{"operations": [
  {"op": "set", "key": "<key>", "field": "node_type", "value": "interior"},
  {"op": "set", "key": "<key>", "field": "article_count", "value": 0},
  {"op": "add-child", "key": "<key>", "child": {"key": "<child-1>", "summary": "<summary-1>"}},
  {"op": "add-child", "key": "<key>", "child": {"key": "<child-2>", "summary": "<summary-2>"}},
  {"op": "propagate", "key": "<key>"}
]}' | bash core/scripts/tree-update.sh --batch
# 9. Log: NOTHING TO DO — the batch above writes the tree_growth_log DECOMPOSE
#    row itself (core/scripts/_growth_log.py, g-115-3210). The batch's own
#    shape IS the signature: `set <key> node_type interior` + add-child on that
#    same key. Do NOT hand-append a row; you would duplicate the script's.
#    This step used to read "Append to tree_growth_log: {op: DECOMPOSE, ...}"
#    and was honour-system — it produced 8 rows on 2026-04-04 and nothing for
#    the next 3.7 months, while decomposes kept happening.
```
