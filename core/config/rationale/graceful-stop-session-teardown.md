# Rationale: Graceful-stop session teardown

Referenced from `.claude/skills/aspirations-graceful-stop/SKILL.md` (D6.65). Why the
stop sequence's final push is shaped as it is.

## Why the stop pushes with every batch threshold at zero

`iteration-push.sh` is deliberately rate-limited on the per-iteration path (g-115-1734,
user directive 2026-07-02): it pushes only when ahead >= ITERATION_PUSH_MIN_COMMITS (5)
or the oldest unpushed commit is >= ITERATION_PUSH_MAX_AGE_MIN (20) old. That batching is
right mid-loop and wrong at shutdown: a session whose final commits sit under both
thresholds leaves them stranded with no later iteration to flush them. Observed on a
downstream deployment: one run made 4 commits over 11 minutes (under 5, under 20 m),
stopped, and 7 commits sat unpushed for about 12 hours. Forcing all three thresholds to
zero turns the batch decision into "push whatever is ahead, now".

`--fetch-interval-min 0` defeats the 10-minute fetch throttle, so the merge and push
decide against a fresh origin ref rather than a cached one: at shutdown there is no next
iteration to correct a stale read.

## Why the push runs before the D6.7 store flush

`iteration-push` does fetch and merge, which rewrites git-tracked files under
`agents/<agent>/` (journal.jsonl, experience.jsonl and changelog.jsonl are tracked; only
session/ and sessions/ are ignored). Those paths are inside the owned set D6.7 pushes to
the store, so a merge landing after the flush would leave the local copy newer than the
store, which is the machine-move stranding D6.7 exists to prevent. Merge-then-flush keeps
the two durability channels consistent. It is safe by construction: on a merge conflict
`iteration-push` runs `git merge --abort` and defers, so D6.7 never gets a conflicted tree.

## Why there is no --strict and no rc-gated branch

The call is fail-soft by construction, not because of `|| true`: without `--strict`,
`soft_exit()` returns 0 on every path including a real push or merge failure, so a branch
gated on its rc would be dead code (guard-775). Adding `--strict` would let a transient
network failure abort the stop. stderr is the visibility channel; `|| true` mirrors
`iteration-close.sh` as belt and braces.

## Cross-references

- g-115-4134: the stranded-commit incident behind the final push
- g-115-4145: D6.62 commits first, so this push carries the stop's own writes
- guard-775: a fail-soft wrapper's rc cannot gate anything
- `.claude/skills/aspirations-graceful-stop/SKILL.md` D6.62, D6.65, D6.7: the consumers
