# Rationale: /tree edit's three layers, and why tree_growth_log is written by the scripts

Moved word for word from `.claude/skills/tree/SKILL.md` on 2026-12-27 (LLM-reduction item 574, main
at db8e0ead0f): the `/tree edit` sub-command's three-layer note and the history parenthetical that
closed the Constraints' `tree_growth_log` bullet. Neither told the model to do anything: step 3 of the
edit procedure says what Layer A does (now including its `_tree.yaml` write), step 4's Q1-Q3 are
Layer B, and Layer C speaks to callers who skip `/tree edit`. The skill keeps a pointer after the
sub-command's opening sentence, and the growth-log rule itself.

## The three-layer consistency model

From `## Sub-Command: /tree edit <key>`, between its opening sentence and the procedure:

```text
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

## Why tree_growth_log is written by the scripts

The end of the Constraints bullet that begins "`tree_growth_log` is written BY THE SCRIPTS, not by hand
(g-115-3210)", after "add it to `core/scripts/_growth_log.py` so BOTH the CLI and the daemon get it.":

```text
(This line previously read "Always append ... for every structural
change" — an instruction nothing enforced, which is why the log froze for
3.7 months.)
```
