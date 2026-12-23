# Replay-Facing Exclusion: Sealing A Goal's Capture Entries From The Spark Replay

Core ships the mechanism and no value. The world declares, as DATA, the goal
ids whose capture-lane entries a replay must neither READ nor DRAIN. Same
existence-gated pattern as the sealed-surfaces gate (`sealed-surfaces.md`):
a world that declares nothing gets a mechanism that does nothing.

## Why

The Worker Spark Replay (`aspirations-spark` skill, Worker Spark Replay block)
reads the `spark_capture` slot with `wm-read.sh spark_capture --json`, which
prints every entry, and drains it by goal id. A goal whose held-out status
makes its capture content unreadable to any replay (a sealed exam goal, for
example) therefore needs its entries excluded BEFORE they reach stdout — a
replay that reads the entry can carry its content into the knowledge tree,
the reasoning bank, a guardrail, the board or a goal description, and a
belief in a shared store outlives every session. The exposure scan detects
after the fact; this prevents the read.

## The declaration (world data)

`$WORLD_PATH/conventions/replay-excluded-goal-ids.json`

```json
{"schema": 1, "goal_ids": ["g-..."], "note": "why these ids are here"}
```

A bare JSON list is also accepted. A missing or unparseable file means "this
world declares nothing": the read answers unfiltered and the drain subtracts
everything the batch names (fail-open, like the sealed-surfaces gate). A
declaration that fails to parse is named on stderr so the silence is never
invisible.

## The mechanism (core)

| File | Role |
|---|---|
| `mind_api/src/endpoints/_replay_exclusion.py` | Single source of truth: declaration load, the `goal_id`-or-`goal` matcher, the filter. Both consumers import from here; never inline its logic. |
| `mind_api/src/endpoints/wm.py` | `GET /v1/wm/read` with `exclude_replay=1`: list slots answered minus the excluded goals' entries, before stdout. |
| `mind_api/src/endpoints/wm_write.py` | `POST /v1/wm/drain-goals`: an excluded goal's entries are NEVER subtracted, even when the posted batch names its id. The verdict gains `excluded_kept` (a count only — never the ids). |
| `core/scripts/wm-read.sh` | `--exclude-replay` flag on the read wrapper. |
| `.claude/skills/aspirations-spark/SKILL.md` | The replay block reads through the flag. |

The matcher is `goal_id`-or-`goal` (the drain's own alias rule, g-115-10348)
so the read filter and the drain classify an entry identically: an entry the
read lets through cannot be subtracted unread. An entry with no resolvable
goal id is KEPT by both — the exclusion is a goal-keyed predicate, and an
entry the classifier cannot classify must not be destroyed by it.

## Behavior matrix

| Declaration | `wm-read.sh <slot> --json --exclude-replay` | drain naming an excluded id |
|---|---|---|
| absent / empty / unparseable | every entry (unchanged) | removed (unchanged, fail-open) |
| names the entry's goal | entry omitted | entry KEPT, `excluded_kept` counted |
| names another goal | that goal's entries omitted, others pass | that other goal drained normally |
