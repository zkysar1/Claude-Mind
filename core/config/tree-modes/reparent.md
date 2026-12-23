<!-- /tree reparent: read by .claude/skills/tree/SKILL.md only when /tree reparent runs; /tree maintain cites it for world-move's exit codes. Moved here verbatim from the skill (LLM-reduction item 414, 2026-12-22) so a load for another sub-command does not carry this body. -->

## Sub-Command: /tree reparent <node> <new-parent>

Move a node (and its entire subtree) to a new parent. Updates all YAML metadata
atomically; world-move.sh then moves the files.

```
result=$(bash core/scripts/tree-update.sh --reparent <node> <new-parent>)
# Returns JSON:
# {
#   "reparented": "<node>",
#   "old_parent": "<old-parent-key>",
#   "new_parent": "<new-parent-key>",
#   "new_depth": N,
#   "file_moves": [{"key": "<node>", "old": "world/...", "new": "world/..."}, ...],
#   "old_chain_propagation": {...},
#   "new_chain_propagation": {...}
# }

# The command handles atomically:
# - Remove node from old parent's children, add to new parent's children
# - Update node's parent field
# - Recursively recompute file paths and depths for entire subtree
# - Update node_type (old parent → leaf if childless, new parent → interior if was leaf)
# - Propagate confidence up both old and new parent chains

# Guards (rejects with exit 1):
# - Cannot reparent root
# - Cannot reparent a node to itself
# - Cannot reparent to a descendant (circular)
# - Cannot reparent to current parent (no-op)
# - Cannot reparent if subtree would exceed D_max

# AFTER the command succeeds, move the files with ONE command, never mv: on an
# own-cloud world mv leaves the old object in the store and the next pull brings
# it back as a stale twin (guard-4004, guard-7748). world-move copies each file
# (an interior node's whole directory too) from the store's bytes, lands it,
# repoints inbound backtick refs (g-115-1830), then retires the old paths
# through world-delete, each new path the successor.
echo "$result" | bash core/scripts/world-move.sh --reason "reparent <node> -> <new-parent>" --goal <goal-id> --apply
# Surface its REPOINTED line. Exit 0 = moved; 2 = refused (see its PLAN lines),
# nothing written; 5 = a file did not land, nothing deleted: re-run once the store
# answers; 7 = landed, old paths kept: its OLD PATHS KEPT line says why (a fleet
# gate refusal is expected). Re-run the same command later; it resumes.
# Never blank an old path into a stub meanwhile.
# Re-home: no date step (tree-retrieval.md)
```
