# WHY the Phase 8.8 debt floor compares `unowned_actionable`, not `total`

(g-115-12249.) The floor arm of the tree-maintenance cadence (Phase 8.8 of
`core/config/aspirations-loop-digest.md`) used to read:

```
IF (last_maintain_at older than hours_cadence) OR (debt >= debt_floor):
```

where `debt` = the `tree-read.sh --debt` **total** of actionable distill rows.
That fired `/tree maintain` every cycle on debt a standard pass cannot drain.

## The defect

The OWNERSHIP annotation of `/tree maintain` (and `tree.py
get_distill_candidates`, which joins the live + archive aspiration stores
fail-open via `_distill_owner_index`) licenses a pass to do only two things per
row:

- **CITE** a row already owned by an open goal — but only under the *strongest*
  ownership form, `owner_match == "title" AND owner_open is True`. A
  description-match open owner may be a census/enumeration goal that does not
  carry the distill drain, and a terminal (closed) owner is already spent, so
  neither is citable.
- **ACT** on every other row (decompose, distill, roll up) — the pass may only
  lower debt it can actually reach.

So of the `total` actionable rows, a subset is cite-only (unreachable to a
drain) and the rest is the pass's real work. When the floor compared `total`,
it counted the cite-only rows as debt a pass would go drain. It fired, the pass
ran and moved `0/1/0/0` rows, the number did not drop, and the floor re-fired —
a permanent re-arm on unreachable debt. (Measured in this goal's own history:
four consecutive passes moved `0/1/0/0` rows.)

This is the same defect class as g-115-5421: **a gate predicate that counts
rows the action it forces cannot reach.**

## The fix (strongest form, fail-toward-firing)

`tree.py --debt` now emits the split as code-derived fields, and the floor arm
consumes the reachable number:

```
IF (last_maintain_at older than hours_cadence) OR (unowned_actionable >= debt_floor):
```

- `owned_by_open` — the strongest-form citable rows: `owner_match == "title"`
  AND `owner_open is True`.
- `unowned_actionable` — `total - owned_by_open`: the rows the pass must ACT
  on. This is the number the floor now compares.

Two invariants are load-bearing and pinned in
`core/scripts/tests/test_tree_debt_unowned_floor.py`:

1. **Fail-toward-firing.** A row with no owner annotation (the fail-open join
   misses — `owner_open is None`) counts UNOWNED, never silently exempt. The
   floor must not be able to quiet itself by failing open.
2. **Only the wrong predicate changes.** `owned_by_open` / `unowned_actionable`
   are *additive*; `total`, `threshold`, `backlog_trigger`, and the
   `post_run_debt` byte-compat key order are unchanged. Do not widen a
   narrowing to make a number go down — the backlog-mode arm
   (`--backlog when debt >= debt_floor * 3`) and the `debt > threshold`
   consumers keep `total`.

## Live result

After the fix: `total=106`, `owned_by_open=34`, `unowned_actionable=72`,
`debt_floor=50`. The floor now compares `72 >= 50` — it **still fires**, but on
the reachable number. The gate is honest, not quiet. The 34 cite-only rows are
no longer mistaken for a drain the pass will perform.

A worker deliberately did NOT fire a live `/tree maintain` drain as a side
effect of this predicate fix (stated skip in the execution diary,
`2026-10-14T05:33:00`): a shared-world drain is high-blast-radius, LLM-per-node,
and hard to reverse, and it is not what an INVESTIGATE goal is for. Any live
`total` reduction is a separate, explicitly-authorized maintenance goal with a
dry-run preview, node-level diffs, and a rollback plan.

## g-115-13422 — the floor also skips proactive rows still below the cap

The g-115-12249 split removed the rows a pass may only CITE. The floor kept
re-firing on a second population a pass gets little from ACTING on: **proactive
read-cap rows still below the cap itself.** `crit3` / `crit3_readcap` fire at
`distill_token_ratio` (0.8) of `distill_token_cap` (25,000 est), so a row on the
proactive line (20,000 est) is an early flag, not a node too big to Read. Among
those rows, a recorded `maintain_exempt: [distill]` is the body-read coherence
judgment that a rollup would destroy load-bearing content, and the rest are
pre-emptive flags a pass may roll up but nothing forces.

### The measured defect

Live tree before the change: `total=92`, `owned_by_open=16`,
`unowned_actionable=76` against `debt_floor=50`. All 92 actionable rows were
read-cap arm rows (72 `oversized_append_grown`, 20
`oversized_not_append_grown`), the largest at est 24,957 of the 25,000 cap and
none at or above it, and 27 of them carried a recorded distill exemption. The
floor fired every iteration on rows whose passes moved 0-2 per run (the goal
record's measured pass cost: about 48 minutes and 195k delegate tokens for -6).

### The fix

`tree.py get_distill_candidates` stamps each candidate row with
`floor_excluded`, decided beside the facts it reads (`is_distill_exempt`,
`est_tokens`, the cap):

| label | row |
|---|---|
| `exempt_under_cap` | proactive read-cap row, recorded distill exemption, est below the cap |
| `proactive_under_cap` | proactive read-cap row, no exemption, est below the cap |
| `None` | everything else: the row counts toward the floor |

`tree.py read --debt` reports each group as its own count and takes them out of
`unowned_actionable`:

```
total = owned_by_open + excluded_exempt_under_cap
        + excluded_proactive_under_cap + unowned_actionable
```

- `owned_by_open` has precedence: a row cited by an open title-match goal is
  reported there only, so the four buckets partition `total` and no row is
  subtracted twice.
- `excluded_max_est_tokens` is the largest est among the excluded rows: the
  leading indicator the exclusion would otherwise hide (a filter that reads the
  field it thresholds loses the approach to that threshold). Every call shows
  how close the nearest excluded row is to the cap.
- The ids are one filter away: `--distill-candidates` rows carry
  `floor_excluded`, so selecting on it lists every excluded node.

### What still counts (fail toward firing)

- A row at or above the cap, exempt or not. The comparison is
  `est_tokens < distill_token_cap`, not `<=`. A distill exemption speaks to the
  wrong action for a node too big to Read (the crit3 note in
  `get_distill_candidates`), so it is honoured only while below the cap. est
  runs high by up to ~13.5% (READ-SITE CAVEAT at `CHARS_PER_TOKEN`), so the cap
  itself and the unknown band above it stay counted.
- A `large_mediocre` row, whatever its size: it is no read-cap row, and all of
  them sit below the cap, so labelling them would silently remove every one from
  the floor.
- A row with no label (an older producer, a hand-built row).

### KNOWN LIMIT: dense nodes

est is `chars / 2.3`. g-115-12989 measured two Read truncation notices at 2.08
and 1.62 bytes per token, so on a dense node est UNDER-reports and a row with
est below the cap can already be over the real one. The exclusion hides such a
row from the floor, never from `total`, `--distill-candidates` or the cadence
arm. Keying the exclusion on a recorded acknowledgment (path, bytes, date) that
stops counting when the file grows would close the gap; that is a schema
decision with further consumers (the crit3 exemption rule and the
tree-write-fence OVER-CAP hook text, which prints OVER-CAP as a measured fact on
a Read of a near-cap node), so this change takes the literal est-based
exclusion and names the limit here.

### What did not change

`total`, `threshold`, `backlog_trigger`, `backlog_armed`, `cleared`, the
`post_run_debt` aggregate, the daemon's `tree_write.py` path, the cadence arm
(`last_maintain_at older than hours_cadence`) and Phase 8.7 (`interval_goals`
AND debt above threshold) all still read the full population. Only the input of
the Phase 8.8 floor comparison moved.

### Live result

After the change: `total=92`, `owned_by_open=16`,
`excluded_exempt_under_cap=23`, `excluded_proactive_under_cap=53`,
`excluded_max_est_tokens=24957`, `unowned_actionable=0` against
`debt_floor=50`. The floor reads below its trigger while only exempt or
under-cap rows remain, and the nearest excluded row sits 43 est tokens under the
cap, so its next append returns it to the count without a re-measurement.

Pinned in `core/scripts/tests/test_tree_debt_unowned_floor.py` (section D).
