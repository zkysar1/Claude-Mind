---
description: "Never git rebase a worker checkout, in any spelling: fold origin in with worker-own-merge.sh or a plain merge pull."
paths:
  - "core/scripts/git-pull-rebase-gate.*"
  - "core/scripts/_git_pull_rebase_predicate.py"
  - "core/scripts/worker-own-merge.sh"
  - "core/scripts/tests/test_git_pull_rebase_gate.py"
---

# Never Rebase — Use the Own-Merge Lane

## Principle

A worker Body must never run `git rebase` (or any spelling that makes a pull
rebase) on its own checkout. A rebase rewrites the surviving commits' shas, so
no local branch holds the carrier tip (`refs/workers/<agent>/<sid>`) anymore and
every carrier push is refused — the publish wedge. Incidents: two Bodies,
2026-12-17 (g-378-19153).

## The rule

1. **Fold, never rewrite.** Integration with origin goes through the own-merge
   lane, which merges without rewriting history:

   ```bash
   bash core/scripts/worker-own-merge.sh start
   ```

   This is the ONLY sanctioned path for absorbing upstream commits. A plain
   `git pull` (merge mode, the repo default) is also safe and approved.

2. **A rebase is refused in every mechanism class**, not just the literal flag:
   - `git rebase`; `git pull --rebase`/`-r`/`--reb[=<val>]` (any unambiguous prefix)
   - a rebasing `pull.rebase`, `branch.<b>.rebase`, `autoSetupRebase` or alias,
     set by `-c`, `--config-env`, `GIT_CONFIG_*` or `git config` on the same line
   - any of these behind `env`/`sudo`/`timeout`/`nohup`/`xargs`/a group/`$( )`/`bash -c`/`sh -c`/`eval`/backticks
   
   **NOT covered** (a command-text gate cannot see these): a config FILE edited
   directly; a script file that runs a rebase; an alias to a plain pull, saved in
   one call and run with the rebase flag in a later one.

   Enforcement: `core/scripts/git-pull-rebase-gate.sh` (PreToolUse[Bash] hook,
   Layer A) + `Bash(git rebase*)`-family entries in `.claude/settings.json`
   permissions.deny (best-effort backstop) + this rule (Layer B). The single
   source of truth for what counts is
   `core/scripts/_git_pull_rebase_predicate.py`.

3. **Repairing an already-wedged checkout**: if a rebase already happened and
   HEAD sits mid-rebase, run the lane's `start` (rule 1). It runs
   `git rebase --quit`, which keeps HEAD and the working tree as they are, then
   goes on or names the switch back to the branch. By hand the deny list
   refuses the quit, override or not.

   NEVER `git rebase --abort` on a carrier branch: it restores the pre-rebase
   refs but discards working-tree state.

4. **Genuine need**: the gate's escape hatch is
   `GIT_PULL_REBASE_OVERRIDE="<why>"` — the justification must be non-empty and
   is logged to `core/logs/git-pull-rebase-overrides.jsonl`. Do not use it
   casually; the audit trail names you.

## Why not just the deny-list?

`permissions.deny` is best-effort pattern matching on the raw string and
misses the config/env mechanisms above. The hook gate is the write-time refusal that decides on
the parsed command, the mechanism class, not on one flag (rb-5390@ayoai-mind / guard-901@ayoai-mind).

## Cross-references

Moved to `core/config/rule-cross-references.md` § `git-pull-rebase.md` (loaded on demand).
