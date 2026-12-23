<!-- /tree rename: read by .claude/skills/tree/SKILL.md only when /tree rename runs. Moved here verbatim from the skill (LLM-reduction item 414, 2026-12-22) so a load for another sub-command does not carry this body. "As for a reparent" below means reparent.md beside this file. -->

## Sub-Command: /tree rename <node> <new-key>

Change a node's KEY (reparent moves a node, it never renames one). It works on a node below an L1 only: an
L1 key is also named in `core/config/tree.yaml` `l1_domains`, so `l1-domain-rename.py` owns that rename.

```
result=$(bash core/scripts/tree-update.sh --rename <node> <new-key>)
# Read back before the move below: `tree-read.sh --node <new-key>` must return the node, and
# `tree-read.sh --node <node>` must answer node_not_found (rc 1).
# Returns JSON:
# {
#   "old_key": "<node>", "new_key": "<new-key>", "parent": "<parent-key>",
#   "file_moves": [{"key": "<new-key>", "old": "world/...", "new": "world/..."}, ...]
# }

# The command handles atomically (daemon-only: tree.py has no --rename):
# - Rename the node's entry in _tree.yaml, keeping its place in the index and in its parent's children
# - Repoint every child's parent field, and a self-naming key field where a node has one
# - Change the file path of the node and of every node whose path sits under its directory by
#   replacing the directory prefix (a node re-homed elsewhere keeps its path)
# - depth, child_count, node_type, counters and last_updated stay: nothing propagates
# - Log a PRUNE row for the old key and a RENAME row for the new one, so a box that has not
#   seen the rename cannot bring the old key back at the next merge (guard-1072@ayoai-mind)

# Guards (rejects, writes nothing):
# - Cannot rename root or an L1 domain
# - The new key must be lowercase kebab-case, at most 80 characters, and not already a key
# - The rename cannot put a file on a path another node holds

# AFTER the command succeeds, move the files exactly as for a reparent (never mv, guard-4004@ayoai-mind):
echo "$result" | bash core/scripts/world-move.sh --reason "rename <node> -> <new-key>" --goal <goal-id> --apply
# Then look for what still names the old key: the move repoints backtick path refs only.
#   grep -rl "<node>" over world/ and core/config/ (not .history), then tree-read.sh --validate
# A goal or experience record that names the old key is history: leave it.
```

A node's path is the sum of EVERY ancestor's key, so one rename shortens the paths of that node and its
descendants only. Measured 2026-12-21 by running this op over a copy of the live index (g-115-17531): renaming all 50
keys over the 80-character cap moved 20 of the 139 nodes whose path is over the Windows limit under it, and none of
the 776 nodes over the history-manifest line (rb-12967@ayoai-mind); the rest are deep nodes. To meet the limit,
shorten ancestor keys and count, before each rename, how many over-limit nodes it covers.
