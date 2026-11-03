# Rationale: The sq-018 Lane Aspiration Is Resolved Per World

Referenced from `.claude/skills/aspirations-spark/SKILL.md` step 2.5 (f). Why the lane
read and the lane filing take their aspiration from `escalation-target.sh` instead of
naming an id.

## Why a literal id fails downstream

The step read `aspirations-read.sh --source world --id asp-115` and filed under asp-115.
asp-115 is the framework-development aspiration of the dev world; a deployment that does
not hold it answers `404 aspiration_not_found`. The skill travels the promotion chain
unchanged, so an id that is right in one deployment is wrong in the next. Measured over
62 fleet runs (the 59-run week plus the 3 fire-1 DEV runs; g-374-150 attribution tables A
and B): 191 refused `GET aspirations/read` rows, and in the 16 runs read row by row 120 of
the 135 refused reads carried `id=asp-115`.

## Why the refusal must show

The read ended in `2>/dev/null`, so the resident saw an empty result instead of the 404,
and the lane went unmeasured on every spark in that world. An empty stdout looks the same
as "no data to measure"; only the daemon's access log told the two apart. The read no
longer discards stderr.

## Why `escalation-target.sh`

It is the resolver every framework canary files through (`_escalation_target.resolve`):
the explicit operator override, then the world's routing convention, then the live
candidates (the upstream aspiration first), then a title heuristic, and only then the
upstream default, which fails loudly. Where the upstream aspiration is live it resolves to
it, so the dev world reads what it always read; in a world without it, the resolved
aspiration is one the world holds. It prints `<asp-id> <source>`, so the read and the
filing take the source flag from the same answer (an agent-queue aspiration needs
`--source agent`).

## How it is pinned

- Static: `lane_read_resolves_its_aspiration` and `filing_target_is_resolved` in
  `core/scripts/tests/test_sq018_lane_depth_gate_invariants.py`, each mutation-proven.
- Behavioural: `core/scripts/tests/test_sq018_lane_read_resolves_per_world.py` runs the
  step's own command text against a real daemon over a scratch world and counts the reads
  in the daemon's access log: 0 reads of the upstream id in a world that lacks it, and the
  literal pre-fix read is logged once, refused.

## Cross-references
- `core/scripts/escalation-target.sh`, `core/scripts/_escalation_target.py` — the resolver
- `.claude/skills/aspirations-spark/SKILL.md` step 2.5 (f) and step 3 — the two call sites
- g-374-600 — the fix; its add-goal 404 now names the ids a source holds, and
  `aspirations-add-goal.sh --help` carries a placeholder id
- g-374-1157 — the remainder: `core/config/monitor-probes.yaml` still ships one
  deployment's `target_asp`
- g-115-4216 — script write sites that hardcode a deployment aspiration id
